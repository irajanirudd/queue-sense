"""Seed realistic synthetic demonstration data for QueueSense."""

import random
import uuid
from datetime import datetime, timedelta, timezone


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def seed_demo_data(db, force=False):
    """Populate database with demo doctors, tokens, synthetic consultations, and settings."""
    existing_doctors = db.query_docs("doctors")
    if existing_doctors and not force:
        return False

    if force and hasattr(db, "reset_all"):
        db.reset_all()

    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")

    # 1. Clinic settings
    db.set_doc("settings", "clinic", {
        "clinic_name": "QueueSense Medical Center",
        "grace_period_seconds": 120,
        "retrain_interval_completions": 5,
        "crowd_moderate_threshold": 6,
        "crowd_busy_threshold": 12,
        "high_wait_threshold_minutes": 25,
        "is_demo": True,
        "updated_at": db.server_timestamp(),
    })

    # 2. Demo staff & admin users (used ONLY in Demo Mode)
    demo_users = {
        "demo_admin": {
            "email": "admin@queuesense.demo",
            "name": "Dr. Kavita Menon",
            "role": "admin",
            "title": "Clinic Director",
            "is_demo": True,
        },
        "demo_staff": {
            "email": "staff@queuesense.demo",
            "name": "Rohan Deshmukh",
            "role": "staff",
            "title": "Front Desk Coordinator",
            "is_demo": True,
        },
        "demo_nurse": {
            "email": "nurse@queuesense.demo",
            "name": "Ananya Iyer",
            "role": "clinical_staff",
            "title": "Triage Nurse",
            "is_demo": True,
        },
    }
    for uid, udata in demo_users.items():
        db.set_doc("users", uid, udata)

    # 3. Three Doctors across Three Departments
    doctors = {
        "doc_gen": {
            "name": "Dr. Meera Nair",
            "department": "General Medicine",
            "prefix": "GEN",
            "room_number": "101",
            "avg_duration_minutes": 10,
            "status": "Consulting",
            "delay_minutes": 0,
            "delay_reason": "",
            "break_until": None,
            "current_token_id": "tok_gen_001",
            "is_demo": True,
            "updated_at": db.server_timestamp(),
        },
        "doc_der": {
            "name": "Dr. Arjun Rao",
            "department": "Dermatology",
            "prefix": "DER",
            "room_number": "104",
            "avg_duration_minutes": 12,
            "status": "Available",
            "delay_minutes": 0,
            "delay_reason": "",
            "break_until": None,
            "current_token_id": None,
            "is_demo": True,
            "updated_at": db.server_timestamp(),
        },
        "doc_ped": {
            "name": "Dr. Priya Sharma",
            "department": "Pediatrics",
            "prefix": "PED",
            "room_number": "108",
            "avg_duration_minutes": 15,
            "status": "Available",
            "delay_minutes": 5,
            "delay_reason": "Morning rounds running 5 min late",
            "break_until": None,
            "current_token_id": None,
            "is_demo": True,
            "updated_at": db.server_timestamp(),
        },
    }
    for doc_id, ddata in doctors.items():
        db.set_doc("doctors", doc_id, ddata)

    # 4. Daily Counters
    db.set_doc("counters", f"{today_str}_GEN", {"count": 5, "date": today_str, "prefix": "GEN"})
    db.set_doc("counters", f"{today_str}_DER", {"count": 2, "date": today_str, "prefix": "DER"})
    db.set_doc("counters", f"{today_str}_PED", {"count": 2, "date": today_str, "prefix": "PED"})

    # 5. Active & Recent Tokens
    sample_tokens = [
        {
            "id": "tok_gen_001",
            "token_number": "GEN-001",
            "tracking_id": "qs-demo-gen-001-" + uuid.uuid4().hex[:8],
            "patient_name": "Suresh Kulkarni",
            "mobile": "+919876543210",
            "doctor_id": "doc_gen",
            "department": "General Medicine",
            "visit_type": "Appointment",
            "priority": "Normal",
            "priority_rank": 3,
            "status": "In Consultation",
            "queue_date": today_str,
            "queue_order": 1,
            "estimated_wait_minutes": 0,
            "estimated_wait_range": "0 min",
            "wait_change_reason": "",
            "created_at": _iso(now - timedelta(minutes=28)),
            "checked_in_at": _iso(now - timedelta(minutes=24)),
            "called_at": _iso(now - timedelta(minutes=7)),
            "consultation_started_at": _iso(now - timedelta(minutes=6)),
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
        {
            "id": "tok_gen_002",
            "token_number": "GEN-002",
            "tracking_id": "qs-demo-gen-002-" + uuid.uuid4().hex[:8],
            "patient_name": "Lakshmi Narayanan",
            "mobile": "+919811223344",
            "doctor_id": "doc_gen",
            "department": "General Medicine",
            "visit_type": "Walk-in",
            "priority": "Urgent",
            "priority_rank": 1,
            "priority_reason": "High fever and dizziness at triage",
            "status": "Waiting",
            "queue_date": today_str,
            "queue_order": 2,
            "estimated_wait_minutes": 4,
            "estimated_wait_range": "3-6 min",
            "wait_change_reason": "Prioritized due to urgent triage assessment",
            "created_at": _iso(now - timedelta(minutes=18)),
            "checked_in_at": _iso(now - timedelta(minutes=16)),
            "called_at": None,
            "consultation_started_at": None,
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
        {
            "id": "tok_gen_003",
            "token_number": "GEN-003",
            "tracking_id": "qs-demo-gen-003-" + uuid.uuid4().hex[:8],
            "patient_name": "Vikram Aditya",
            "mobile": "+919822334455",
            "doctor_id": "doc_gen",
            "department": "General Medicine",
            "visit_type": "Appointment",
            "priority": "High",
            "priority_rank": 2,
            "priority_reason": "Senior citizen follow-up",
            "status": "Waiting",
            "queue_date": today_str,
            "queue_order": 3,
            "estimated_wait_minutes": 14,
            "estimated_wait_range": "11-17 min",
            "wait_change_reason": "Urgent patient ahead in queue",
            "created_at": _iso(now - timedelta(minutes=22)),
            "checked_in_at": _iso(now - timedelta(minutes=20)),
            "called_at": None,
            "consultation_started_at": None,
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
        {
            "id": "tok_gen_004",
            "token_number": "GEN-004",
            "tracking_id": "qs-demo-gen-004-" + uuid.uuid4().hex[:8],
            "patient_name": "Neha Verma",
            "mobile": "",
            "doctor_id": "doc_gen",
            "department": "General Medicine",
            "visit_type": "Walk-in",
            "priority": "Normal",
            "priority_rank": 3,
            "status": "Waiting",
            "queue_date": today_str,
            "queue_order": 4,
            "estimated_wait_minutes": 24,
            "estimated_wait_range": "20-28 min",
            "wait_change_reason": "",
            "created_at": _iso(now - timedelta(minutes=12)),
            "checked_in_at": _iso(now - timedelta(minutes=10)),
            "called_at": None,
            "consultation_started_at": None,
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
        {
            "id": "tok_gen_005",
            "token_number": "GEN-005",
            "tracking_id": "qs-demo-gen-005-" + uuid.uuid4().hex[:8],
            "patient_name": "Karthik Reddy",
            "mobile": "+919844556677",
            "doctor_id": "doc_gen",
            "department": "General Medicine",
            "visit_type": "Walk-in",
            "priority": "Normal",
            "priority_rank": 3,
            "status": "No Show",
            "queue_date": today_str,
            "queue_order": 5,
            "estimated_wait_minutes": 0,
            "estimated_wait_range": "0 min",
            "wait_change_reason": "Missed call grace period",
            "created_at": _iso(now - timedelta(minutes=35)),
            "checked_in_at": _iso(now - timedelta(minutes=33)),
            "called_at": _iso(now - timedelta(minutes=15)),
            "consultation_started_at": None,
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
        {
            "id": "tok_der_001",
            "token_number": "DER-001",
            "tracking_id": "qs-demo-der-001-" + uuid.uuid4().hex[:8],
            "patient_name": "Divya Krishnan",
            "mobile": "+919855667788",
            "doctor_id": "doc_der",
            "department": "Dermatology",
            "visit_type": "Appointment",
            "priority": "Normal",
            "priority_rank": 3,
            "status": "Waiting",
            "queue_date": today_str,
            "queue_order": 1,
            "estimated_wait_minutes": 0,
            "estimated_wait_range": "0-2 min",
            "wait_change_reason": "",
            "created_at": _iso(now - timedelta(minutes=10)),
            "checked_in_at": _iso(now - timedelta(minutes=8)),
            "called_at": None,
            "consultation_started_at": None,
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
        {
            "id": "tok_der_002",
            "token_number": "DER-002",
            "tracking_id": "qs-demo-der-002-" + uuid.uuid4().hex[:8],
            "patient_name": "Farhan Siddiqui",
            "mobile": "",
            "doctor_id": "doc_der",
            "department": "Dermatology",
            "visit_type": "Walk-in",
            "priority": "Normal",
            "priority_rank": 3,
            "status": "Registered",
            "queue_date": today_str,
            "queue_order": 2,
            "estimated_wait_minutes": 12,
            "estimated_wait_range": "10-15 min",
            "wait_change_reason": "",
            "created_at": _iso(now - timedelta(minutes=4)),
            "checked_in_at": None,
            "called_at": None,
            "consultation_started_at": None,
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
        {
            "id": "tok_ped_001",
            "token_number": "PED-001",
            "tracking_id": "qs-demo-ped-001-" + uuid.uuid4().hex[:8],
            "patient_name": "Aarav Patel",
            "mobile": "+919866778899",
            "doctor_id": "doc_ped",
            "department": "Pediatrics",
            "visit_type": "Appointment",
            "priority": "High",
            "priority_rank": 2,
            "priority_reason": "Infant immunization slot",
            "status": "Waiting",
            "queue_date": today_str,
            "queue_order": 1,
            "estimated_wait_minutes": 5,
            "estimated_wait_range": "4-7 min",
            "wait_change_reason": "Doctor delayed by 5 min",
            "created_at": _iso(now - timedelta(minutes=14)),
            "checked_in_at": _iso(now - timedelta(minutes=12)),
            "called_at": None,
            "consultation_started_at": None,
            "completed_at": None,
            "grace_expires_at": None,
            "is_demo": True,
        },
    ]

    for tok in sample_tokens:
        tid = tok.pop("id")
        db.set_doc("tokens", tid, tok)

    # 6. Synthetic Historical Consultations (clearly labeled is_synthetic=True)
    rng = random.Random(42)
    doc_profiles = [
        ("doc_gen", "General Medicine", 10.0),
        ("doc_der", "Dermatology", 12.0),
        ("doc_ped", "Pediatrics", 15.0),
    ]
    for i in range(48):
        doc_id, dept, base_dur = doc_profiles[i % 3]
        days_ago = i % 7
        hour = rng.choice([9, 10, 11, 12, 14, 15, 16, 17])
        vtype = rng.choice(["Appointment", "Walk-in"])
        prio = rng.choices(["Normal", "High", "Urgent"], weights=[0.7, 0.2, 0.1])[0]

        # Realistic variation by hour, visit type, and priority
        peak_factor = 1.5 if hour in (10, 11, 16) else 0.0
        type_factor = 2.0 if vtype == "Walk-in" else -0.5
        prio_factor = 2.5 if prio == "Urgent" else 0.0
        actual_dur = max(4.0, round(base_dur + peak_factor + type_factor + prio_factor + rng.uniform(-2.5, 3.0), 1))

        est_wait = round(rng.uniform(5, 28), 1)
        actual_wait = max(1.0, round(est_wait + rng.uniform(-4.0, 5.0), 1))

        consult_dt = (now - timedelta(days=days_ago)).replace(hour=hour, minute=rng.randint(0, 50), second=0, microsecond=0)
        db.set_doc("consultations", f"synth_consult_{i+1:03d}", {
            "doctor_id": doc_id,
            "department": dept,
            "token_number": f"{dept[:3].upper()}-H{i+1:02d}",
            "consultation_type": vtype,
            "priority": prio,
            "hour_of_day": hour,
            "day_of_week": consult_dt.weekday(),
            "estimated_wait_minutes": est_wait,
            "actual_wait_minutes": actual_wait,
            "actual_duration_minutes": actual_dur,
            "date": consult_dt.strftime("%Y-%m-%d"),
            "completed_at": _iso(consult_dt),
            "is_synthetic": True,
            "is_demo": True,
        })

    # 7. Clinic Announcements
    db.set_doc("announcements", "ann_001", {
        "title": "Morning OPD Operational",
        "message": "Dr. Priya Sharma (Pediatrics, Room 108) is running 5 minutes behind schedule due to morning rounds.",
        "severity": "info",
        "active": True,
        "created_at": _iso(now - timedelta(minutes=15)),
        "is_demo": True,
    })

    # 8. Initial Audit Log
    db.set_doc("audit_logs", "audit_seed_001", {
        "action": "DEMO_SEEDED",
        "actor": "system",
        "details": "Initialized synthetic demo clinic data (3 doctors, 8 tokens, 48 synthetic consultation records).",
        "created_at": _iso(now - timedelta(minutes=30)),
        "is_demo": True,
    })

    return True
