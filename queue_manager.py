"""Core queue management, state transitions, atomic operations, and wait-time recalculation."""

import uuid
from datetime import datetime, timedelta, timezone

PRIORITY_MAP = {"Urgent": 1, "High": 2, "Normal": 3}

ALLOWED_TRANSITIONS = {
    "Registered": {"Checked In", "Waiting", "Cancelled"},
    "Checked In": {"Waiting", "Called", "Cancelled"},
    "Waiting": {"Called", "No Show", "Cancelled"},
    "Called": {"In Consultation", "No Show", "Cancelled"},
    "In Consultation": {"Completed"},
    "No Show": {"Rejoin Requested", "Cancelled"},
    "Rejoin Requested": {"Waiting", "Cancelled"},
    "Completed": set(),
    "Cancelled": set(),
}

ACTIVE_QUEUE_STATUSES = {"Registered", "Checked In", "Waiting", "Called", "In Consultation"}
WAITING_QUEUE_STATUSES = {"Checked In", "Waiting"}
CLINICAL_URGENT_ROLES = {"admin", "clinical_staff"}


def utc_now():
    return datetime.now(timezone.utc)


def parse_iso(ts):
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


class QueueError(Exception):
    """Domain error with HTTP status code."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


class QueueManager:
    """Manages doctor queues, patient lifecycle, transfers, and wait-time updates."""

    def __init__(self, db, predictor):
        self.db = db
        self.predictor = predictor

    def _log_audit(self, action, actor, details, token_id=None, doctor_id=None):
        self.db.add_doc("audit_logs", {
            "action": action,
            "actor": actor or "system",
            "details": details,
            "token_id": token_id,
            "doctor_id": doctor_id,
            "created_at": utc_now().isoformat(),
        })

    def get_settings(self):
        return self.db.get_doc("settings", "clinic") or {
            "clinic_name": "QueueSense Medical Center",
            "grace_period_seconds": 120,
            "retrain_interval_completions": 5,
            "crowd_moderate_threshold": 6,
            "crowd_busy_threshold": 12,
            "high_wait_threshold_minutes": 25,
        }

    def _sort_queue(self, tokens):
        return sorted(
            tokens,
            key=lambda t: (
                int(t.get("priority_rank", 3)),
                int(t.get("queue_order", 999999)),
                str(t.get("created_at", "")),
            ),
        )

    def register_patient(self, patient_name, doctor_id, visit_type="Walk-in", mobile="", actor="patient"):
        """Register a patient and atomically generate a unique daily token."""
        name = (patient_name or "").strip()
        if not name:
            raise QueueError("Patient name is required.", 400)

        doctor = self.db.get_doc("doctors", doctor_id)
        if not doctor:
            raise QueueError("Selected doctor not found.", 404)
        if doctor.get("status") == "Offline":
            raise QueueError("Selected doctor is currently offline.", 400)

        vtype = "Appointment" if str(visit_type).lower() == "appointment" else "Walk-in"
        today_str = utc_now().strftime("%Y-%m-%d")
        prefix = doctor.get("prefix", "GEN")
        counter_id = f"{today_str}_{prefix}"
        tracking_id = f"qs-{uuid.uuid4().hex[:16]}"
        token_id = f"tok_{uuid.uuid4().hex[:12]}"
        now_iso = utc_now().isoformat()

        def _tx_register(tx):
            counter = tx.get("counters", counter_id)
            next_num = (counter.get("count", 0) if counter else 0) + 1
            tx.set("counters", counter_id, {
                "count": next_num,
                "date": today_str,
                "prefix": prefix,
            })
            token_number = f"{prefix}-{next_num:03d}"
            token_data = {
                "token_number": token_number,
                "tracking_id": tracking_id,
                "patient_name": name,
                "mobile": (mobile or "").strip(),
                "doctor_id": doctor_id,
                "department": doctor.get("department", "General"),
                "visit_type": vtype,
                "priority": "Normal",
                "priority_rank": PRIORITY_MAP["Normal"],
                "priority_reason": "",
                "status": "Registered",
                "queue_date": today_str,
                "queue_order": next_num,
                "estimated_wait_minutes": 0,
                "estimated_wait_range": "Calculating...",
                "wait_change_reason": "",
                "prediction_updated_at": now_iso,
                "created_at": now_iso,
                "checked_in_at": None,
                "called_at": None,
                "consultation_started_at": None,
                "completed_at": None,
                "grace_expires_at": None,
            }
            tx.set("tokens", token_id, token_data)
            token_data["id"] = token_id
            return token_data

        token = self.db.run_transaction(_tx_register)
        self._log_audit(
            "TOKEN_REGISTERED",
            actor,
            f"Registered {token['token_number']} ({vtype}) for {doctor['name']}",
            token_id=token_id,
            doctor_id=doctor_id,
        )
        self.recalculate_doctor_queue(doctor_id, reason="New patient joined queue")
        return self.db.get_doc("tokens", token_id)

    def check_in_patient(self, token_id, actor="patient"):
        """Check in a registered patient and place them into the active Waiting queue."""
        token = self.db.get_doc("tokens", token_id)
        if not token:
            raise QueueError("Token not found.", 404)
        if token["status"] == "Waiting":
            return token
        if "Checked In" not in ALLOWED_TRANSITIONS.get(token["status"], set()):
            raise QueueError(f"Cannot check in from status '{token['status']}'.", 400)

        now_iso = utc_now().isoformat()
        self.db.update_doc("tokens", token_id, {
            "status": "Waiting",
            "checked_in_at": now_iso,
        })
        self._log_audit(
            "PATIENT_CHECKED_IN",
            actor,
            f"{token['token_number']} checked in and entered Waiting queue.",
            token_id=token_id,
            doctor_id=token["doctor_id"],
        )
        self.recalculate_doctor_queue(token["doctor_id"])
        return self.db.get_doc("tokens", token_id)

    def assign_priority(self, token_id, priority, reason, actor="staff", actor_role="staff"):
        """Assign priority level with role check for Urgent and mandatory reason."""
        if priority not in PRIORITY_MAP:
            raise QueueError("Invalid priority level.", 400)
        reason_text = (reason or "").strip()
        if not reason_text:
            raise QueueError("A reason is required for priority changes.", 400)
        if priority == "Urgent" and actor_role not in CLINICAL_URGENT_ROLES:
            raise QueueError("Only authorized clinical staff can assign Urgent priority.", 403)

        token = self.db.get_doc("tokens", token_id)
        if not token:
            raise QueueError("Token not found.", 404)
        if token["status"] in ("Completed", "Cancelled", "In Consultation"):
            raise QueueError(f"Cannot change priority when status is '{token['status']}'.", 400)

        old_prio = token.get("priority", "Normal")
        self.db.update_doc("tokens", token_id, {
            "priority": priority,
            "priority_rank": PRIORITY_MAP[priority],
            "priority_reason": reason_text,
        })
        self._log_audit(
            "PRIORITY_CHANGED",
            actor,
            f"{token['token_number']} priority changed {old_prio} -> {priority}. Reason: {reason_text}",
            token_id=token_id,
            doctor_id=token["doctor_id"],
        )
        change_msg = f"Urgent patient prioritized ({token['token_number']})" if priority == "Urgent" else f"Queue priority updated ({token['token_number']} -> {priority})"
        self.recalculate_doctor_queue(token["doctor_id"], reason=change_msg)
        return self.db.get_doc("tokens", token_id)

    def call_next_patient(self, doctor_id, actor="staff", specific_token_id=None):
        """Atomically call the next eligible patient (or a specific waiting patient) for a doctor."""
        settings = self.get_settings()
        grace_sec = int(settings.get("grace_period_seconds", 120))
        now = utc_now()
        now_iso = now.isoformat()
        grace_iso = (now + timedelta(seconds=grace_sec)).isoformat()

        def _tx_call(tx):
            doctor = tx.get("doctors", doctor_id)
            if not doctor:
                raise QueueError("Doctor not found.", 404)
            if doctor.get("status") == "Offline":
                raise QueueError("Doctor is offline.", 400)

            all_doc_tokens = self.db.query_docs("tokens", filters=[("doctor_id", "==", doctor_id)])
            # Re-read inside transaction by ID for strict atomicity
            active_consult = [t for t in all_doc_tokens if t.get("status") == "In Consultation"]
            if active_consult:
                raise QueueError("Complete the ongoing consultation before calling the next patient.", 409)

            already_called = [t for t in all_doc_tokens if t.get("status") == "Called"]
            if already_called:
                raise QueueError(f"Token {already_called[0]['token_number']} is already called.", 409)

            if specific_token_id:
                target = tx.get("tokens", specific_token_id)
                if not target or target.get("doctor_id") != doctor_id:
                    raise QueueError("Target token not found for this doctor.", 404)
                if target.get("status") not in ("Waiting", "Checked In"):
                    raise QueueError(f"Token {target['token_number']} is '{target['status']}', not ready to be called.", 409)
            else:
                eligible = [t for t in all_doc_tokens if t.get("status") in ("Waiting", "Checked In")]
                if not eligible:
                    raise QueueError("No waiting patients in this doctor's queue.", 404)
                sorted_eligible = self._sort_queue(eligible)
                target = tx.get("tokens", sorted_eligible[0]["id"])
                if not target or target.get("status") not in ("Waiting", "Checked In"):
                    raise QueueError("Selected patient was already called by another staff member.", 409)

            tx.update("tokens", target["id"], {
                "status": "Called",
                "called_at": now_iso,
                "grace_expires_at": grace_iso,
            })
            return target["id"], target["token_number"]

        token_id, token_number = self.db.run_transaction(_tx_call)
        self._log_audit(
            "PATIENT_CALLED",
            actor,
            f"Called {token_number} to Room (grace period {grace_sec}s).",
            token_id=token_id,
            doctor_id=doctor_id,
        )
        self.recalculate_doctor_queue(doctor_id)
        return self.db.get_doc("tokens", token_id)

    def start_consultation(self, token_id, actor="staff"):
        """Transition a Called patient into In Consultation atomically."""
        now_iso = utc_now().isoformat()

        def _tx_start(tx):
            token = tx.get("tokens", token_id)
            if not token:
                raise QueueError("Token not found.", 404)
            if "In Consultation" not in ALLOWED_TRANSITIONS.get(token["status"], set()):
                raise QueueError(f"Cannot start consultation from status '{token['status']}'.", 400)

            doctor_id = token["doctor_id"]
            doctor = tx.get("doctors", doctor_id)
            if not doctor:
                raise QueueError("Doctor not found.", 404)
            if doctor.get("current_token_id") and doctor.get("current_token_id") != token_id:
                raise QueueError("Doctor already has an ongoing consultation.", 409)

            tx.update("tokens", token_id, {
                "status": "In Consultation",
                "consultation_started_at": now_iso,
                "grace_expires_at": None,
                "estimated_wait_minutes": 0,
                "estimated_wait_range": "Now Serving",
            })
            tx.update("doctors", doctor_id, {
                "status": "Consulting",
                "current_token_id": token_id,
                "updated_at": now_iso,
            })
            return token

        token = self.db.run_transaction(_tx_start)
        self._log_audit(
            "CONSULTATION_STARTED",
            actor,
            f"Consultation started for {token['token_number']}.",
            token_id=token_id,
            doctor_id=token["doctor_id"],
        )
        self.recalculate_doctor_queue(token["doctor_id"])
        return self.db.get_doc("tokens", token_id)

    def complete_consultation(self, token_id, actor="staff"):
        """Complete an ongoing consultation, record history, and trigger ML retrain if needed."""
        now = utc_now()
        now_iso = now.isoformat()

        def _tx_complete(tx):
            token = tx.get("tokens", token_id)
            if not token:
                raise QueueError("Token not found.", 404)
            if "Completed" not in ALLOWED_TRANSITIONS.get(token["status"], set()):
                raise QueueError(f"Cannot complete consultation from status '{token['status']}'.", 400)

            started = parse_iso(token.get("consultation_started_at")) or now
            actual_dur = max(1.0, round((now - started).total_seconds() / 60.0, 1))
            checked_in = parse_iso(token.get("checked_in_at")) or parse_iso(token.get("created_at")) or started
            actual_wait = max(0.0, round((started - checked_in).total_seconds() / 60.0, 1))

            tx.update("tokens", token_id, {
                "status": "Completed",
                "completed_at": now_iso,
                "actual_duration_minutes": actual_dur,
                "actual_wait_minutes": actual_wait,
            })
            tx.update("doctors", token["doctor_id"], {
                "status": "Available",
                "current_token_id": None,
                "updated_at": now_iso,
            })
            return token, actual_dur, actual_wait

        token, actual_dur, actual_wait = self.db.run_transaction(_tx_complete)

        self.db.add_doc("consultations", {
            "doctor_id": token["doctor_id"],
            "department": token.get("department", "General"),
            "token_number": token["token_number"],
            "consultation_type": token.get("visit_type", "Walk-in"),
            "priority": token.get("priority", "Normal"),
            "hour_of_day": now.hour,
            "day_of_week": now.weekday(),
            "estimated_wait_minutes": float(token.get("estimated_wait_minutes", 0) or 0),
            "actual_wait_minutes": actual_wait,
            "actual_duration_minutes": actual_dur,
            "date": now.strftime("%Y-%m-%d"),
            "completed_at": now_iso,
            "is_synthetic": False,
        })

        settings = self.get_settings()
        self.predictor.notify_new_completion(int(settings.get("retrain_interval_completions", 5)))

        self._log_audit(
            "CONSULTATION_COMPLETED",
            actor,
            f"Completed {token['token_number']} in {actual_dur} min (actual wait: {actual_wait} min).",
            token_id=token_id,
            doctor_id=token["doctor_id"],
        )
        self.recalculate_doctor_queue(token["doctor_id"], reason="Consultation completed")
        return self.db.get_doc("tokens", token_id)

    def mark_no_show(self, token_id, actor="staff"):
        """Mark a Called or Waiting patient as No Show and recalculate queue."""
        token = self.db.get_doc("tokens", token_id)
        if not token:
            raise QueueError("Token not found.", 404)
        if "No Show" not in ALLOWED_TRANSITIONS.get(token["status"], set()):
            raise QueueError(f"Cannot mark No Show from status '{token['status']}'.", 400)

        self.db.update_doc("tokens", token_id, {
            "status": "No Show",
            "grace_expires_at": None,
            "wait_change_reason": "Marked as No Show",
        })
        self._log_audit(
            "MARKED_NO_SHOW",
            actor,
            f"Marked {token['token_number']} as No Show.",
            token_id=token_id,
            doctor_id=token["doctor_id"],
        )
        self.recalculate_doctor_queue(token["doctor_id"], reason=f"No-show removed ({token['token_number']})")
        return self.db.get_doc("tokens", token_id)

    def request_rejoin(self, token_id, actor="patient"):
        """Allow a No Show patient to request rejoining using their original token."""
        token = self.db.get_doc("tokens", token_id)
        if not token:
            raise QueueError("Token not found.", 404)
        if "Rejoin Requested" not in ALLOWED_TRANSITIONS.get(token["status"], set()):
            raise QueueError(f"Rejoin can only be requested when status is 'No Show' (current: '{token['status']}').", 400)

        self.db.update_doc("tokens", token_id, {
            "status": "Rejoin Requested",
            "rejoin_requested_at": utc_now().isoformat(),
        })
        self._log_audit(
            "REJOIN_REQUESTED",
            actor,
            f"{token['token_number']} requested to rejoin the queue.",
            token_id=token_id,
            doctor_id=token["doctor_id"],
        )
        return self.db.get_doc("tokens", token_id)

    def approve_rejoin(self, token_id, actor="staff", actor_role="staff", front_override=False):
        """Approve a rejoin request; places patient at end of their priority group unless overridden."""
        token = self.db.get_doc("tokens", token_id)
        if not token:
            raise QueueError("Token not found.", 404)
        if token["status"] != "Rejoin Requested":
            raise QueueError(f"Token is '{token['status']}', not 'Rejoin Requested'.", 400)

        if front_override and actor_role not in CLINICAL_URGENT_ROLES:
            raise QueueError("Only authorized clinical staff can override rejoin queue position.", 403)

        doctor_id = token["doctor_id"]
        doc_tokens = self.db.query_docs("tokens", filters=[("doctor_id", "==", doctor_id)])
        max_order = max((int(t.get("queue_order", 0)) for t in doc_tokens), default=0)
        new_order = 0 if front_override else max_order + 1

        self.db.update_doc("tokens", token_id, {
            "status": "Waiting",
            "queue_order": new_order,
            "wait_change_reason": "Rejoin approved" + (" (priority override)" if front_override else " (placed at end of priority group)"),
        })
        self._log_audit(
            "REJOIN_APPROVED",
            actor,
            f"Approved rejoin for {token['token_number']}" + (" with position override." if front_override else " at end of priority group."),
            token_id=token_id,
            doctor_id=doctor_id,
        )
        self.recalculate_doctor_queue(doctor_id, reason=f"Patient rejoined ({token['token_number']})")
        return self.db.get_doc("tokens", token_id)

    def cancel_token(self, token_id, actor="patient"):
        """Cancel a token if not already completed or in consultation."""
        token = self.db.get_doc("tokens", token_id)
        if not token:
            raise QueueError("Token not found.", 404)
        if "Cancelled" not in ALLOWED_TRANSITIONS.get(token["status"], set()):
            raise QueueError(f"Cannot cancel token from status '{token['status']}'.", 400)

        self.db.update_doc("tokens", token_id, {
            "status": "Cancelled",
            "grace_expires_at": None,
            "wait_change_reason": "Token cancelled",
        })
        self._log_audit(
            "TOKEN_CANCELLED",
            actor,
            f"{token['token_number']} was cancelled.",
            token_id=token_id,
            doctor_id=token["doctor_id"],
        )
        self.recalculate_doctor_queue(token["doctor_id"], reason=f"Token cancelled ({token['token_number']})")
        return self.db.get_doc("tokens", token_id)

    def transfer_patient(self, token_id, target_doctor_id, actor="staff"):
        """Transfer a waiting patient to another doctor and recalculate both queues."""
        token = self.db.get_doc("tokens", token_id)
        if not token:
            raise QueueError("Token not found.", 404)
        if token["status"] not in ("Registered", "Checked In", "Waiting"):
            raise QueueError(f"Cannot transfer patient in status '{token['status']}'.", 400)

        source_doctor_id = token["doctor_id"]
        if source_doctor_id == target_doctor_id:
            raise QueueError("Target doctor must be different from current doctor.", 400)

        target_doctor = self.db.get_doc("doctors", target_doctor_id)
        if not target_doctor:
            raise QueueError("Target doctor not found.", 404)
        if target_doctor.get("status") == "Offline":
            raise QueueError("Target doctor is offline.", 400)

        target_tokens = self.db.query_docs("tokens", filters=[("doctor_id", "==", target_doctor_id)])
        max_order = max((int(t.get("queue_order", 0)) for t in target_tokens), default=0)

        self.db.update_doc("tokens", token_id, {
            "doctor_id": target_doctor_id,
            "department": target_doctor.get("department", token.get("department")),
            "queue_order": max_order + 1,
            "wait_change_reason": f"Transferred to {target_doctor['name']}",
        })
        self._log_audit(
            "PATIENT_TRANSFERRED",
            actor,
            f"Transferred {token['token_number']} from {source_doctor_id} to {target_doctor['name']}.",
            token_id=token_id,
            doctor_id=target_doctor_id,
        )
        self.recalculate_doctor_queue(source_doctor_id, reason="Patient transferred out")
        self.recalculate_doctor_queue(target_doctor_id, reason="Patient transferred in")
        return self.db.get_doc("tokens", token_id)

    def add_doctor_delay(self, doctor_id, delay_minutes, reason="", actor="staff"):
        """Add or update doctor delay and recalculate affected queue."""
        doctor = self.db.get_doc("doctors", doctor_id)
        if not doctor:
            raise QueueError("Doctor not found.", 404)
        delay = max(0, int(delay_minutes))
        reason_text = (reason or "").strip() or (f"Doctor delayed by {delay} min" if delay > 0 else "Delay cleared")
        self.db.update_doc("doctors", doctor_id, {
            "delay_minutes": delay,
            "delay_reason": reason_text if delay > 0 else "",
            "updated_at": utc_now().isoformat(),
        })
        if delay > 0:
            self.db.add_doc("announcements", {
                "title": f"Delay Notice: {doctor['name']}",
                "message": f"{doctor['name']} ({doctor['department']}, Room {doctor['room_number']}) is delayed by {delay} minutes. {reason_text}",
                "severity": "warning",
                "active": True,
                "created_at": utc_now().isoformat(),
            })
        self._log_audit(
            "DOCTOR_DELAY_UPDATED",
            actor,
            f"Set delay for {doctor['name']} to {delay} min. {reason_text}",
            doctor_id=doctor_id,
        )
        self.recalculate_doctor_queue(doctor_id, reason=reason_text)
        return self.db.get_doc("doctors", doctor_id)

    def toggle_doctor_break(self, doctor_id, on_break, break_minutes=15, actor="staff"):
        """Start or end a doctor break."""
        doctor = self.db.get_doc("doctors", doctor_id)
        if not doctor:
            raise QueueError("Doctor not found.", 404)
        if on_break:
            if doctor.get("current_token_id"):
                raise QueueError("Cannot start break while a consultation is in progress.", 409)
            mins = max(5, int(break_minutes))
            until_iso = (utc_now() + timedelta(minutes=mins)).isoformat()
            self.db.update_doc("doctors", doctor_id, {
                "status": "On Break",
                "break_until": until_iso,
                "updated_at": utc_now().isoformat(),
            })
            self._log_audit("DOCTOR_BREAK_STARTED", actor, f"{doctor['name']} started a {mins} min break.", doctor_id=doctor_id)
            self.recalculate_doctor_queue(doctor_id, reason=f"Doctor on {mins} min break")
        else:
            new_status = "Consulting" if doctor.get("current_token_id") else "Available"
            self.db.update_doc("doctors", doctor_id, {
                "status": new_status,
                "break_until": None,
                "updated_at": utc_now().isoformat(),
            })
            self._log_audit("DOCTOR_BREAK_ENDED", actor, f"{doctor['name']} resumed consultations.", doctor_id=doctor_id)
            self.recalculate_doctor_queue(doctor_id, reason="Doctor resumed from break")
        return self.db.get_doc("doctors", doctor_id)

    def set_doctor_status(self, doctor_id, status, actor="staff"):
        """Update doctor availability status."""
        if status not in ("Available", "Consulting", "On Break", "Offline"):
            raise QueueError("Invalid doctor status.", 400)
        doctor = self.db.get_doc("doctors", doctor_id)
        if not doctor:
            raise QueueError("Doctor not found.", 404)
        self.db.update_doc("doctors", doctor_id, {
            "status": status,
            "updated_at": utc_now().isoformat(),
        })
        self._log_audit("DOCTOR_STATUS_UPDATED", actor, f"{doctor['name']} status set to {status}.", doctor_id=doctor_id)
        self.recalculate_doctor_queue(doctor_id)
        return self.db.get_doc("doctors", doctor_id)

    def add_doctor(self, name, department, prefix, room_number, avg_duration_minutes=10, actor="staff"):
        """Create a new doctor queue in the clinic."""
        clean_name = (name or "").strip()
        clean_dept = (department or "").strip()
        clean_prefix = (prefix or "").strip().upper()
        clean_room = (room_number or "").strip()

        if not clean_name or not clean_dept or not clean_prefix or not clean_room:
            raise QueueError("Name, department, token prefix, and room number are required.", 400)
        if not clean_prefix.isalnum() or not (2 <= len(clean_prefix) <= 5):
            raise QueueError("Token prefix must be 2 to 5 alphanumeric characters (e.g., CAR, ORTH).", 400)

        try:
            avg_dur = max(3, min(120, int(avg_duration_minutes)))
        except (TypeError, ValueError):
            raise QueueError("Average consultation duration must be a valid number.", 400)

        existing = self.db.query_docs("doctors")
        if any(d.get("prefix", "").upper() == clean_prefix for d in existing):
            raise QueueError(f"Token prefix '{clean_prefix}' is already assigned to another doctor.", 409)

        doc_id = f"doc_{clean_prefix.lower()}_{uuid.uuid4().hex[:6]}"
        doc_data = {
            "name": clean_name,
            "department": clean_dept,
            "prefix": clean_prefix,
            "room_number": clean_room,
            "avg_duration_minutes": avg_dur,
            "status": "Available",
            "delay_minutes": 0,
            "delay_reason": "",
            "break_until": None,
            "current_token_id": None,
            "updated_at": utc_now().isoformat(),
        }
        self.db.set_doc("doctors", doc_id, doc_data)
        self._log_audit(
            "DOCTOR_ADDED",
            actor,
            f"Added {clean_name} ({clean_dept}, Prefix {clean_prefix}, Room {clean_room}).",
            doctor_id=doc_id,
        )
        return self.db.get_doc("doctors", doc_id)

    def recalculate_doctor_queue(self, doctor_id, reason=None):
        """Recalculate estimated waiting times and ranges for all active patients of a doctor."""
        doctor = self.db.get_doc("doctors", doctor_id)
        if not doctor:
            return

        now = utc_now()
        now_iso = now.isoformat()
        doc_tokens = self.db.query_docs("tokens", filters=[("doctor_id", "==", doctor_id)])

        # Remaining duration of ongoing consultation
        ongoing_rem = 0.0
        for t in doc_tokens:
            if t.get("status") == "In Consultation":
                started = parse_iso(t.get("consultation_started_at")) or now
                elapsed = max(0.0, (now - started).total_seconds() / 60.0)
                pred_dur = self.predictor.predict_duration(doctor, t.get("visit_type"), t.get("priority"), now)
                ongoing_rem = max(1.0, pred_dur - elapsed)
                break

        # Active break remaining
        break_rem = 0.0
        if doctor.get("status") == "On Break" and doctor.get("break_until"):
            b_until = parse_iso(doctor.get("break_until"))
            if b_until and b_until > now:
                break_rem = max(0.0, (b_until - now).total_seconds() / 60.0)

        delay_mins = float(doctor.get("delay_minutes", 0) or 0)
        base_overhead = ongoing_rem + break_rem + delay_mins

        # Ordered active queue (Called + Waiting + Checked In + Registered)
        called = [t for t in doc_tokens if t.get("status") == "Called"]
        waiting = self._sort_queue([t for t in doc_tokens if t.get("status") in WAITING_QUEUE_STATUSES])
        registered = self._sort_queue([t for t in doc_tokens if t.get("status") == "Registered"])

        # Called patients are next immediately
        for t in called:
            self.db.update_doc("tokens", t["id"], {
                "estimated_wait_minutes": 0,
                "estimated_wait_range": "0-2 min (Called)",
                "patients_ahead": 0,
                "prediction_updated_at": now_iso,
            })

        cumulative = base_overhead
        if called:
            cumulative += self.predictor.predict_duration(doctor, called[0].get("visit_type"), called[0].get("priority"), now)

        mae = self.predictor.mae_minutes
        ahead_count = len(called)

        for t in waiting + registered:
            est_mins = max(0, round(cumulative))
            margin = max(2, round(mae if mae else max(2, est_mins * 0.2)))
            low = max(0, est_mins - margin)
            high = est_mins + margin
            est_range = f"{low}-{high} min" if est_mins > 0 else "0-2 min"

            old_est = int(t.get("estimated_wait_minutes", est_mins) or 0)
            update_payload = {
                "estimated_wait_minutes": est_mins,
                "estimated_wait_range": est_range,
                "patients_ahead": ahead_count,
                "prediction_updated_at": now_iso,
            }
            if reason and (abs(est_mins - old_est) >= 3 or not t.get("wait_change_reason")):
                update_payload["wait_change_reason"] = reason

            self.db.update_doc("tokens", t["id"], update_payload)

            pred_dur = self.predictor.predict_duration(doctor, t.get("visit_type"), t.get("priority"), now)
            cumulative += pred_dur
            ahead_count += 1

    def get_crowd_indicator(self):
        """Return clinic crowd level: Low, Moderate, or Busy."""
        settings = self.get_settings()
        all_tokens = self.db.query_docs("tokens")
        waiting_count = sum(1 for t in all_tokens if t.get("status") in ("Registered", "Checked In", "Waiting", "Called"))
        mod_th = int(settings.get("crowd_moderate_threshold", 6))
        busy_th = int(settings.get("crowd_busy_threshold", 12))
        if waiting_count >= busy_th:
            level = "Busy"
        elif waiting_count >= mod_th:
            level = "Moderate"
        else:
            level = "Low"
        return {"level": level, "active_waiting": waiting_count}

    def get_doctor_wait_estimate(self, doctor_id):
        """Estimate wait time for a brand-new patient joining this doctor's queue."""
        doctor = self.db.get_doc("doctors", doctor_id)
        if not doctor or doctor.get("status") == "Offline":
            return None
        doc_tokens = self.db.query_docs("tokens", filters=[("doctor_id", "==", doctor_id)])
        waiting = [t for t in doc_tokens if t.get("status") in ("Checked In", "Waiting", "Called", "Registered")]
        if not waiting:
            return int(doctor.get("delay_minutes", 0) or 0)
        last_est = max(int(t.get("estimated_wait_minutes", 0) or 0) for t in waiting)
        return last_est + int(doctor.get("avg_duration_minutes", 10) or 10)

    def get_recommended_alternative(self, doctor_id):
        """Suggest an alternative doctor if the selected doctor's wait time is high."""
        settings = self.get_settings()
        threshold = int(settings.get("high_wait_threshold_minutes", 25))
        current_wait = self.get_doctor_wait_estimate(doctor_id)
        if current_wait is None or current_wait < threshold:
            return None

        doctors = self.db.query_docs("doctors")
        best = None
        best_wait = current_wait
        for d in doctors:
            if d["id"] == doctor_id or d.get("status") in ("Offline", "On Break"):
                continue
            est = self.get_doctor_wait_estimate(d["id"])
            if est is not None and est + 5 < best_wait:
                best_wait = est
                best = {
                    "doctor_id": d["id"],
                    "name": d["name"],
                    "department": d["department"],
                    "room_number": d["room_number"],
                    "estimated_wait_minutes": est,
                }
        return best
