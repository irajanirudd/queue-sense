"""QueueSense — Smart Clinic Queue Manager Flask Application."""

import csv
import io
import os
from datetime import datetime, timezone
from functools import wraps

import qrcode
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from firebase_db import create_database_adapter
from notifications import (
    build_whatsapp_link,
    format_token_message,
    integration_status,
    send_optional_external_notification,
)
from predictor import WaitTimePredictor
from queue_manager import QueueError, QueueManager
from seed_demo import seed_demo_data

load_dotenv(override=True)


def create_app(test_config=None, server_role="all"):
    app = Flask(__name__)
    app.secret_key = os.getenv("FLASK_SECRET_KEY", "queuesense-dev-secret-change-me")
    server_role = (server_role or os.getenv("QUEUESENSE_SERVER_ROLE", "all")).strip().lower()

    if test_config:
        app.config.update(test_config)

    db = create_database_adapter()
    if db.mode == "demo":
        seed_demo_data(db, force=False)

    predictor = WaitTimePredictor(db)
    qm = QueueManager(db, predictor)
    try:
        predictor.train()
        for doc in db.query_docs("doctors"):
            qm.recalculate_doctor_queue(doc["id"])
    except Exception as exc:
        db.is_connected = False
        db.firebase_error = str(exc)
        print(f"[QueueSense] Warning during startup sync: {exc}")

    app.extensions["db"] = db
    app.extensions["predictor"] = predictor
    app.extensions["qm"] = qm

    def get_firebase_web_config():
        return {
            "apiKey": os.getenv("FIREBASE_API_KEY", ""),
            "authDomain": os.getenv("FIREBASE_AUTH_DOMAIN", ""),
            "projectId": os.getenv("FIREBASE_PROJECT_ID", ""),
            "storageBucket": os.getenv("FIREBASE_STORAGE_BUCKET", ""),
            "messagingSenderId": os.getenv("FIREBASE_MESSAGING_SENDER_ID", ""),
            "appId": os.getenv("FIREBASE_APP_ID", ""),
        }

    def current_user():
        return session.get("user")

    def require_staff(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                # Check Bearer token for API clients
                auth_header = request.headers.get("Authorization", "")
                if auth_header.startswith("Bearer ") and db.mode == "firebase":
                    token = auth_header.split(" ", 1)[1].strip()
                    try:
                        decoded = db.verify_id_token(token)
                        uid = decoded.get("uid")
                        user_doc = db.get_doc("users", uid) or {}
                        role = user_doc.get("role", "staff")
                        user = {
                            "uid": uid,
                            "email": decoded.get("email", ""),
                            "name": user_doc.get("name") or decoded.get("email", "Staff"),
                            "role": role,
                            "is_demo": False,
                        }
                    except Exception:
                        user = None
            if not user:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Authentication required."}), 401
                return redirect(url_for("login_page"))
            return f(*args, **kwargs)

        return wrapper

    @app.errorhandler(QueueError)
    def handle_queue_error(err):
        return jsonify({"error": str(err)}), err.status_code

    @app.context_processor
    def inject_globals():
        settings = qm.get_settings()
        if server_role == "patient":
            patient_url = "/"
            clinic_url = os.getenv("CLINIC_SERVER_URL", "http://127.0.0.1:5002/login")
            display_url = "/display"
        elif server_role == "clinic":
            patient_url = os.getenv("PATIENT_SERVER_URL", "http://127.0.0.1:5001/")
            clinic_url = "/login"
            display_url = os.getenv("PATIENT_SERVER_URL", "http://127.0.0.1:5001").rstrip("/") + "/display"
        else:
            patient_url = "/"
            clinic_url = "/login"
            display_url = "/display"

        return {
            "clinic_name": settings.get("clinic_name", "QueueSense Medical Center"),
            "app_mode": db.mode,
            "server_role": server_role,
            "patient_portal_url": patient_url,
            "clinic_portal_url": clinic_url,
            "display_url": display_url,
            "current_user": current_user(),
            "firebase_web_config": get_firebase_web_config(),
        }

    # ------------------------------------------------------------------
    # Page Routes
    # ------------------------------------------------------------------

    @app.route("/")
    def index_page():
        if server_role == "clinic":
            return redirect(url_for("staff_page") if current_user() else url_for("login_page"))
        return render_template("index.html")

    @app.route("/track/<tracking_id>")
    def patient_track_page(tracking_id):
        token = _find_token_by_tracking(db, tracking_id)
        if not token:
            return render_template("patient.html", tracking_id=tracking_id, not_found=True), 404
        return render_template("patient.html", tracking_id=tracking_id, not_found=False)

    @app.route("/login")
    def login_page():
        if current_user():
            return redirect(url_for("staff_page"))
        return render_template("login.html")

    @app.route("/staff")
    @require_staff
    def staff_page():
        return render_template("staff.html", active_nav="overview")

    @app.route("/doctors")
    @require_staff
    def doctors_page():
        return render_template("doctors.html", active_nav="doctors")

    @app.route("/analytics")
    @require_staff
    def analytics_page():
        return render_template("analytics.html", active_nav="analytics")

    @app.route("/display")
    def display_page():
        return render_template("display.html")

    # ------------------------------------------------------------------
    # Auth API
    # ------------------------------------------------------------------

    @app.route("/api/auth/demo", methods=["POST"])
    def auth_demo():
        if db.mode != "demo":
            return jsonify({"error": "Demo login is disabled when Firebase mode is active."}), 403
        data = request.get_json(silent=True) or {}
        role_key = data.get("role", "clinical_staff")
        uid_map = {
            "admin": "demo_admin",
            "clinical_staff": "demo_nurse",
            "staff": "demo_staff",
        }
        uid = uid_map.get(role_key, "demo_nurse")
        user_doc = db.get_doc("users", uid)
        if not user_doc:
            return jsonify({"error": "Demo user not found."}), 404
        session["user"] = {
            "uid": uid,
            "email": user_doc["email"],
            "name": user_doc["name"],
            "role": user_doc["role"],
            "title": user_doc.get("title", "Staff"),
            "is_demo": True,
        }
        return jsonify({"user": session["user"]})

    @app.route("/api/auth/firebase", methods=["POST"])
    def auth_firebase():
        if db.mode != "firebase":
            return jsonify({"error": "Firebase mode is not active."}), 400
        data = request.get_json(silent=True) or {}
        id_token = data.get("idToken", "")
        if not id_token:
            return jsonify({"error": "Missing Firebase ID token."}), 400
        try:
            decoded = db.verify_id_token(id_token)
            uid = decoded["uid"]
            user_doc = db.get_doc("users", uid)
            if not user_doc or user_doc.get("role") not in ("admin", "clinical_staff", "staff"):
                return jsonify({"error": "Account is not authorized for clinic staff access."}), 403
            session["user"] = {
                "uid": uid,
                "email": decoded.get("email", ""),
                "name": user_doc.get("name") or decoded.get("email", "Staff"),
                "role": user_doc["role"],
                "title": user_doc.get("title", "Staff"),
                "is_demo": False,
            }
            return jsonify({"user": session["user"]})
        except Exception as exc:
            return jsonify({"error": f"Token verification failed: {exc}"}), 401

    @app.route("/api/auth/logout", methods=["POST"])
    def auth_logout():
        session.pop("user", None)
        return jsonify({"ok": True})

    # ------------------------------------------------------------------
    # Public & Patient API
    # ------------------------------------------------------------------

    @app.route("/api/health")
    def api_health():
        return jsonify({
            "status": "ok",
            "mode": db.mode,
            "connected": db.is_connected,
            "firebase_error": db.firebase_error,
            "ml": predictor.get_metadata(),
            "notifications": integration_status(),
            "server_time": datetime.now(timezone.utc).isoformat(),
        })

    @app.route("/api/public/overview")
    def api_public_overview():
        doctors = db.query_docs("doctors")
        tokens = db.query_docs("tokens")
        doc_views = []
        for d in doctors:
            waiting_cnt = sum(
                1 for t in tokens
                if t.get("doctor_id") == d["id"] and t.get("status") in ("Checked In", "Waiting", "Called")
            )
            doc_views.append({
                "id": d["id"],
                "name": d["name"],
                "department": d["department"],
                "room_number": d["room_number"],
                "status": d["status"],
                "delay_minutes": d.get("delay_minutes", 0),
                "delay_reason": d.get("delay_reason", ""),
                "waiting_count": waiting_cnt,
                "estimated_new_wait": qm.get_doctor_wait_estimate(d["id"]),
            })

        announcements = [
            a for a in db.query_docs("announcements", order_by="-created_at", limit=5)
            if a.get("active", True)
        ]
        return jsonify({
            "clinic_name": qm.get_settings().get("clinic_name", "QueueSense Medical Center"),
            "crowd": qm.get_crowd_indicator(),
            "doctors": doc_views,
            "announcements": announcements,
            "mode": db.mode,
            "server_time": datetime.now(timezone.utc).isoformat(),
        })

    @app.route("/api/qr/clinic")
    def api_qr_clinic():
        target_url = request.host_url.rstrip("/") + "/"
        return _qr_png_response(target_url)

    @app.route("/api/qr/token/<tracking_id>")
    def api_qr_token(tracking_id):
        token = _find_token_by_tracking(db, tracking_id)
        if not token:
            return jsonify({"error": "Token not found."}), 404
        # Never embed private patient info in QR; only secure tracking URL
        target_url = request.host_url.rstrip("/") + f"/track/{tracking_id}"
        return _qr_png_response(target_url)

    @app.route("/api/tokens/register", methods=["POST"])
    def api_register_patient():
        data = request.get_json(silent=True) or {}
        token = qm.register_patient(
            patient_name=data.get("patient_name", ""),
            doctor_id=data.get("doctor_id", ""),
            visit_type=data.get("visit_type", "Walk-in"),
            mobile=data.get("mobile", ""),
            actor="patient_portal",
        )
        doctor = db.get_doc("doctors", token["doctor_id"]) or {}
        alt = qm.get_recommended_alternative(token["doctor_id"])
        track_url = request.host_url.rstrip("/") + f"/track/{token['tracking_id']}"
        msg = format_token_message(token, doctor.get("name"))
        wa_link = build_whatsapp_link(token.get("mobile", ""), msg + f" Track: {track_url}")
        ext_res = send_optional_external_notification(token.get("mobile", ""), msg)

        return jsonify({
            "token": token,
            "doctor": {
                "id": doctor.get("id"),
                "name": doctor.get("name"),
                "department": doctor.get("department"),
                "room_number": doctor.get("room_number"),
                "status": doctor.get("status"),
            },
            "tracking_url": track_url,
            "qr_url": f"/api/qr/token/{token['tracking_id']}",
            "whatsapp_link": wa_link,
            "recommended_alternative": alt,
            "notification_delivery": ext_res,
        }), 201

    @app.route("/api/tokens/track/<tracking_id>")
    def api_track_token(tracking_id):
        token = _find_token_by_tracking(db, tracking_id)
        if not token:
            return jsonify({"error": "Token not found."}), 404

        doctor = db.get_doc("doctors", token["doctor_id"]) or {}
        announcements = [
            a for a in db.query_docs("announcements", order_by="-created_at", limit=3)
            if a.get("active", True)
        ]
        track_url = request.host_url.rstrip("/") + f"/track/{tracking_id}"
        msg = format_token_message(token, doctor.get("name"))
        wa_link = build_whatsapp_link(token.get("mobile", ""), msg + f" Track: {track_url}")

        # Return ONLY the requesting patient's information
        safe_token = {
            "id": token["id"],
            "token_number": token["token_number"],
            "tracking_id": token["tracking_id"],
            "patient_name": token["patient_name"],
            "status": token["status"],
            "priority": token["priority"],
            "visit_type": token["visit_type"],
            "estimated_wait_minutes": token.get("estimated_wait_minutes", 0),
            "estimated_wait_range": token.get("estimated_wait_range", "0-2 min"),
            "patients_ahead": token.get("patients_ahead", 0),
            "wait_change_reason": token.get("wait_change_reason", ""),
            "prediction_updated_at": token.get("prediction_updated_at"),
            "grace_expires_at": token.get("grace_expires_at"),
            "created_at": token.get("created_at"),
        }
        return jsonify({
            "token": safe_token,
            "doctor": {
                "id": doctor.get("id"),
                "name": doctor.get("name"),
                "department": doctor.get("department"),
                "room_number": doctor.get("room_number"),
                "status": doctor.get("status"),
                "delay_minutes": doctor.get("delay_minutes", 0),
                "delay_reason": doctor.get("delay_reason", ""),
            },
            "announcements": announcements,
            "qr_url": f"/api/qr/token/{tracking_id}",
            "tracking_url": track_url,
            "whatsapp_link": wa_link,
            "server_time": datetime.now(timezone.utc).isoformat(),
        })

    @app.route("/api/tokens/track/<tracking_id>/check-in", methods=["POST"])
    def api_patient_check_in(tracking_id):
        token = _find_token_by_tracking(db, tracking_id)
        if not token:
            return jsonify({"error": "Token not found."}), 404
        updated = qm.check_in_patient(token["id"], actor="patient")
        return jsonify({"token": updated})

    @app.route("/api/tokens/track/<tracking_id>/rejoin", methods=["POST"])
    def api_patient_rejoin(tracking_id):
        token = _find_token_by_tracking(db, tracking_id)
        if not token:
            return jsonify({"error": "Token not found."}), 404
        updated = qm.request_rejoin(token["id"], actor="patient")
        return jsonify({"token": updated})

    @app.route("/api/tokens/track/<tracking_id>/cancel", methods=["POST"])
    def api_patient_cancel(tracking_id):
        token = _find_token_by_tracking(db, tracking_id)
        if not token:
            return jsonify({"error": "Token not found."}), 404
        updated = qm.cancel_token(token["id"], actor="patient")
        return jsonify({"token": updated})

    @app.route("/api/display")
    def api_public_display():
        """Public waiting room TV data — strictly zero PII (no names or phone numbers)."""
        doctors = db.query_docs("doctors")
        tokens = db.query_docs("tokens")

        now_serving = []
        upcoming_by_doc = []
        for d in doctors:
            doc_tokens = [t for t in tokens if t.get("doctor_id") == d["id"]]
            active_tok = next(
                (t for t in doc_tokens if t.get("status") in ("In Consultation", "Called")),
                None,
            )
            if active_tok:
                now_serving.append({
                    "token_number": active_tok["token_number"],
                    "status": active_tok["status"],
                    "doctor_name": d["name"],
                    "department": d["department"],
                    "room_number": d["room_number"],
                })

            waiting = qm._sort_queue([
                t for t in doc_tokens if t.get("status") in ("Waiting", "Checked In")
            ])
            upcoming_by_doc.append({
                "doctor_id": d["id"],
                "doctor_name": d["name"],
                "department": d["department"],
                "room_number": d["room_number"],
                "status": d["status"],
                "delay_minutes": d.get("delay_minutes", 0),
                "upcoming_tokens": [
                    {
                        "token_number": t["token_number"],
                        "priority": t["priority"],
                        "estimated_wait_range": t.get("estimated_wait_range", ""),
                    }
                    for t in waiting[:5]
                ],
            })

        announcements = [
            a for a in db.query_docs("announcements", order_by="-created_at", limit=4)
            if a.get("active", True)
        ]
        return jsonify({
            "clinic_name": qm.get_settings().get("clinic_name", "QueueSense Medical Center"),
            "now_serving": now_serving,
            "doctors": upcoming_by_doc,
            "announcements": announcements,
            "crowd": qm.get_crowd_indicator(),
            "server_time": datetime.now(timezone.utc).isoformat(),
        })

    # ------------------------------------------------------------------
    # Staff Dashboard API (Protected)
    # ------------------------------------------------------------------

    @app.route("/api/staff/dashboard")
    @require_staff
    def api_staff_dashboard():
        doctor_filter = request.args.get("doctor_id", "").strip()
        status_filter = request.args.get("status", "").strip()
        search = request.args.get("q", "").strip().lower()

        doctors = db.query_docs("doctors")
        all_tokens = db.query_docs("tokens")
        audit_logs = db.query_docs("audit_logs", order_by="-created_at", limit=15)
        announcements = db.query_docs("announcements", order_by="-created_at", limit=10)

        # Summary metrics
        waiting_count = sum(1 for t in all_tokens if t.get("status") in ("Waiting", "Checked In", "Registered"))
        consulting_count = sum(1 for t in all_tokens if t.get("status") == "In Consultation")
        completed_today = [t for t in all_tokens if t.get("status") == "Completed"]
        wait_vals = [t.get("estimated_wait_minutes", 0) for t in all_tokens if t.get("status") in ("Waiting", "Checked In")]
        avg_wait = round(sum(wait_vals) / len(wait_vals), 1) if wait_vals else 0.0
        available_docs = sum(1 for d in doctors if d.get("status") in ("Available", "Consulting"))

        # Filtered queue list
        filtered = []
        for t in all_tokens:
            if doctor_filter and t.get("doctor_id") != doctor_filter:
                continue
            if status_filter == "active":
                if t.get("status") not in ("Registered", "Checked In", "Waiting", "Called", "In Consultation", "Rejoin Requested"):
                    continue
            elif status_filter and t.get("status") != status_filter:
                continue
            if search:
                hay = f"{t.get('token_number', '')} {t.get('patient_name', '')} {t.get('mobile', '')}".lower()
                if search not in hay:
                    continue
            filtered.append(t)

        # Sort active items by status importance + priority + queue_order
        status_weight = {
            "In Consultation": 0,
            "Called": 1,
            "Rejoin Requested": 2,
            "Waiting": 3,
            "Checked In": 4,
            "Registered": 5,
            "No Show": 6,
            "Completed": 7,
            "Cancelled": 8,
        }
        filtered.sort(key=lambda t: (
            status_weight.get(t.get("status"), 9),
            int(t.get("priority_rank", 3)),
            int(t.get("queue_order", 999999)),
        ))

        return jsonify({
            "metrics": {
                "patients_waiting": waiting_count,
                "currently_consulting": consulting_count,
                "avg_waiting_time": avg_wait,
                "completed_consultations": len(completed_today),
                "doctors_available": available_docs,
                "total_doctors": len(doctors),
            },
            "crowd": qm.get_crowd_indicator(),
            "doctors": doctors,
            "tokens": filtered,
            "audit_logs": audit_logs,
            "announcements": announcements,
            "settings": qm.get_settings(),
            "ml": predictor.get_metadata(),
            "notifications": integration_status(),
            "user": current_user(),
            "mode": db.mode,
            "server_time": datetime.now(timezone.utc).isoformat(),
        })

    @app.route("/api/staff/tokens/register", methods=["POST"])
    @require_staff
    def api_staff_register():
        data = request.get_json(silent=True) or {}
        user = current_user()
        token = qm.register_patient(
            patient_name=data.get("patient_name", ""),
            doctor_id=data.get("doctor_id", ""),
            visit_type=data.get("visit_type", "Walk-in"),
            mobile=data.get("mobile", ""),
            actor=user["email"],
        )
        if data.get("auto_checkin", True):
            token = qm.check_in_patient(token["id"], actor=user["email"])
        return jsonify({"token": token}), 201

    @app.route("/api/staff/tokens/lookup")
    @require_staff
    def api_staff_lookup():
        code = request.args.get("code", "").strip()
        if not code:
            return jsonify({"error": "Token number or tracking code is required."}), 400
        # Handle full URL from QR scan like https://host/track/qs-xxxx
        if "/track/" in code:
            code = code.split("/track/")[-1].split("?")[0].strip()

        tokens = db.query_docs("tokens")
        match = next(
            (t for t in tokens if t.get("tracking_id") == code or t.get("token_number", "").upper() == code.upper()),
            None,
        )
        if not match:
            return jsonify({"error": f"No token found matching '{code}'."}), 404
        return jsonify({"token": match})

    @app.route("/api/staff/tokens/<token_id>/check-in", methods=["POST"])
    @require_staff
    def api_staff_check_in(token_id):
        updated = qm.check_in_patient(token_id, actor=current_user()["email"])
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/priority", methods=["POST"])
    @require_staff
    def api_staff_priority(token_id):
        data = request.get_json(silent=True) or {}
        user = current_user()
        updated = qm.assign_priority(
            token_id,
            priority=data.get("priority", ""),
            reason=data.get("reason", ""),
            actor=user["email"],
            actor_role=user["role"],
        )
        return jsonify({"token": updated})

    @app.route("/api/staff/doctors/<doctor_id>/call-next", methods=["POST"])
    @require_staff
    def api_staff_call_next(doctor_id):
        updated = qm.call_next_patient(doctor_id, actor=current_user()["email"])
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/call", methods=["POST"])
    @require_staff
    def api_staff_call_specific(token_id):
        token = db.get_doc("tokens", token_id)
        if not token:
            return jsonify({"error": "Token not found."}), 404
        updated = qm.call_next_patient(
            token["doctor_id"],
            actor=current_user()["email"],
            specific_token_id=token_id,
        )
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/start", methods=["POST"])
    @require_staff
    def api_staff_start(token_id):
        updated = qm.start_consultation(token_id, actor=current_user()["email"])
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/complete", methods=["POST"])
    @require_staff
    def api_staff_complete(token_id):
        updated = qm.complete_consultation(token_id, actor=current_user()["email"])
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/no-show", methods=["POST"])
    @require_staff
    def api_staff_no_show(token_id):
        updated = qm.mark_no_show(token_id, actor=current_user()["email"])
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/approve-rejoin", methods=["POST"])
    @require_staff
    def api_staff_approve_rejoin(token_id):
        data = request.get_json(silent=True) or {}
        user = current_user()
        updated = qm.approve_rejoin(
            token_id,
            actor=user["email"],
            actor_role=user["role"],
            front_override=bool(data.get("front_override", False)),
        )
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/cancel", methods=["POST"])
    @require_staff
    def api_staff_cancel(token_id):
        updated = qm.cancel_token(token_id, actor=current_user()["email"])
        return jsonify({"token": updated})

    @app.route("/api/staff/tokens/<token_id>/transfer", methods=["POST"])
    @require_staff
    def api_staff_transfer(token_id):
        data = request.get_json(silent=True) or {}
        updated = qm.transfer_patient(
            token_id,
            target_doctor_id=data.get("target_doctor_id", ""),
            actor=current_user()["email"],
        )
        return jsonify({"token": updated})

    @app.route("/api/staff/doctors/<doctor_id>/delay", methods=["POST"])
    @require_staff
    def api_staff_delay(doctor_id):
        data = request.get_json(silent=True) or {}
        updated = qm.add_doctor_delay(
            doctor_id,
            delay_minutes=data.get("delay_minutes", 0),
            reason=data.get("reason", ""),
            actor=current_user()["email"],
        )
        return jsonify({"doctor": updated})

    @app.route("/api/staff/doctors/<doctor_id>/break", methods=["POST"])
    @require_staff
    def api_staff_break(doctor_id):
        data = request.get_json(silent=True) or {}
        updated = qm.toggle_doctor_break(
            doctor_id,
            on_break=bool(data.get("on_break", True)),
            break_minutes=int(data.get("break_minutes", 15)),
            actor=current_user()["email"],
        )
        return jsonify({"doctor": updated})

    @app.route("/api/staff/doctors/<doctor_id>/status", methods=["POST"])
    @require_staff
    def api_staff_doc_status(doctor_id):
        data = request.get_json(silent=True) or {}
        updated = qm.set_doctor_status(
            doctor_id,
            status=data.get("status", "Available"),
            actor=current_user()["email"],
        )
        return jsonify({"doctor": updated})

    @app.route("/api/staff/doctors", methods=["POST"])
    @require_staff
    def api_staff_add_doctor():
        data = request.get_json(silent=True) or {}
        doctor = qm.add_doctor(
            name=data.get("name", ""),
            department=data.get("department", ""),
            prefix=data.get("prefix", ""),
            room_number=data.get("room_number", ""),
            avg_duration_minutes=data.get("avg_duration_minutes", 10),
            actor=current_user()["email"],
        )
        return jsonify({"doctor": doctor}), 201

    @app.route("/api/staff/announcements", methods=["POST"])
    @require_staff
    def api_staff_announcements():
        data = request.get_json(silent=True) or {}
        msg = (data.get("message") or "").strip()
        if not msg:
            return jsonify({"error": "Announcement message is required."}), 400
        ann_id = db.add_doc("announcements", {
            "title": (data.get("title") or "Clinic Announcement").strip(),
            "message": msg,
            "severity": data.get("severity", "info"),
            "active": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
        return jsonify({"id": ann_id}), 201

    @app.route("/api/staff/settings", methods=["POST"])
    @require_staff
    def api_staff_settings():
        user = current_user()
        if user.get("role") != "admin":
            return jsonify({"error": "Only administrators can update clinic settings."}), 403
        data = request.get_json(silent=True) or {}
        current = qm.get_settings()
        current.update({
            "clinic_name": (data.get("clinic_name") or current.get("clinic_name", "QueueSense Medical Center")).strip(),
            "grace_period_seconds": max(30, int(data.get("grace_period_seconds", current.get("grace_period_seconds", 120)))),
            "high_wait_threshold_minutes": max(10, int(data.get("high_wait_threshold_minutes", current.get("high_wait_threshold_minutes", 25)))),
            "updated_at": db.server_timestamp(),
        })
        db.set_doc("settings", "clinic", current)
        return jsonify({"settings": current})

    @app.route("/api/staff/demo/reset", methods=["POST"])
    @require_staff
    def api_demo_reset():
        if db.mode != "demo":
            return jsonify({"error": "Demo reset is only allowed in Demo Mode."}), 403
        seed_demo_data(db, force=True)
        predictor.train(force=True)
        for d in db.query_docs("doctors"):
            qm.recalculate_doctor_queue(d["id"])
        return jsonify({"ok": True, "message": "Demo data reset to initial state."})

    # ------------------------------------------------------------------
    # Analytics & CSV Export API (Protected)
    # ------------------------------------------------------------------

    @app.route("/api/staff/analytics")
    @require_staff
    def api_staff_analytics():
        start_date = request.args.get("start_date", "").strip()
        end_date = request.args.get("end_date", "").strip()

        consultations = db.query_docs("consultations")
        tokens = db.query_docs("tokens")
        doctors = db.query_docs("doctors")
        doc_map = {d["id"]: d for d in doctors}

        if start_date:
            consultations = [c for c in consultations if (c.get("date") or "") >= start_date]
            tokens = [t for t in tokens if (t.get("queue_date") or "") >= start_date]
        if end_date:
            consultations = [c for c in consultations if (c.get("date") or "") <= end_date]
            tokens = [t for t in tokens if (t.get("queue_date") or "") <= end_date]

        hourly_counts = {h: 0 for h in range(8, 20)}
        for c in consultations:
            h = int(c.get("hour_of_day", 10))
            if h in hourly_counts:
                hourly_counts[h] += 1

        peak_hour = max(hourly_counts, key=lambda k: hourly_counts[k]) if consultations else None
        avg_wait = round(
            sum(float(c.get("actual_wait_minutes", 0)) for c in consultations) / len(consultations), 1
        ) if consultations else 0.0
        avg_dur = round(
            sum(float(c.get("actual_duration_minutes", 0)) for c in consultations) / len(consultations), 1
        ) if consultations else 0.0

        no_shows = sum(1 for t in tokens if t.get("status") == "No Show")
        total_tokens = len(tokens)
        no_show_pct = round((no_shows / total_tokens) * 100, 1) if total_tokens else 0.0

        doc_dist = {}
        for c in consultations:
            dname = doc_map.get(c.get("doctor_id"), {}).get("name", c.get("doctor_id", "Unknown"))
            doc_dist[dname] = doc_dist.get(dname, 0) + 1

        est_vs_actual = [
            {
                "label": c.get("token_number", ""),
                "estimated": float(c.get("estimated_wait_minutes", 0)),
                "actual": float(c.get("actual_wait_minutes", 0)),
            }
            for c in consultations[-15:]
        ]

        return jsonify({
            "summary": {
                "completed_consultations": len(consultations),
                "avg_wait_minutes": avg_wait,
                "avg_duration_minutes": avg_dur,
                "no_show_percentage": no_show_pct,
                "peak_hour": f"{peak_hour:02d}:00" if peak_hour is not None else "N/A",
                "synthetic_records": sum(1 for c in consultations if c.get("is_synthetic")),
            },
            "hourly_arrivals": {
                "labels": [f"{h:02d}:00" for h in hourly_counts.keys()],
                "values": list(hourly_counts.values()),
            },
            "doctor_distribution": {
                "labels": list(doc_dist.keys()),
                "values": list(doc_dist.values()),
            },
            "est_vs_actual": est_vs_actual,
            "ml": predictor.get_metadata(),
        })

    @app.route("/api/staff/analytics/csv")
    @require_staff
    def api_staff_analytics_csv():
        consultations = db.query_docs("consultations")
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Token",
            "Doctor ID",
            "Department",
            "Consultation Type",
            "Priority",
            "Date",
            "Hour",
            "Estimated Wait (min)",
            "Actual Wait (min)",
            "Actual Duration (min)",
            "Synthetic",
        ])
        for c in consultations:
            writer.writerow([
                c.get("token_number", ""),
                c.get("doctor_id", ""),
                c.get("department", ""),
                c.get("consultation_type", ""),
                c.get("priority", ""),
                c.get("date", ""),
                c.get("hour_of_day", ""),
                c.get("estimated_wait_minutes", ""),
                c.get("actual_wait_minutes", ""),
                c.get("actual_duration_minutes", ""),
                bool(c.get("is_synthetic", False)),
            ])
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=queuesense_analytics.csv"},
        )

    return app


def _find_token_by_tracking(db, tracking_id):
    matches = db.query_docs("tokens", filters=[("tracking_id", "==", tracking_id)], limit=1)
    return matches[0] if matches else None


def _qr_png_response(url_text):
    img = qrcode.make(url_text)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png")


if __name__ == "__main__":
    application = create_app()
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "true").lower() == "true"
    application.run(host="0.0.0.0", port=port, debug=debug)
