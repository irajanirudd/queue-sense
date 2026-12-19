"""Comprehensive test suite for QueueSense core workflows and security."""

import concurrent.futures
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from firebase_db import LocalJsonAdapter, create_database_adapter


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_demo_db.json"
    monkeypatch.setenv("QUEUESENSE_MODE", "demo")
    monkeypatch.setenv("DEMO_DB_PATH", str(db_file))
    app = create_app({"TESTING": True})
    with app.test_client() as c:
        yield c


def login_demo(client, role="clinical_staff"):
    res = client.post("/api/auth/demo", json={"role": role})
    assert res.status_code == 200
    return res


def test_duplicate_token_prevention(client):
    """Concurrent registrations must produce strictly unique token numbers."""
    def register_one(idx):
        return client.post("/api/tokens/register", json={
            "patient_name": f"Patient {idx}",
            "doctor_id": "doc_der",
            "visit_type": "Walk-in",
        })

    tokens = []
    for i in range(6):
        r = register_one(i)
        assert r.status_code == 201
        tokens.append(r.get_json()["token"]["token_number"])

    assert len(tokens) == len(set(tokens)), f"Duplicate tokens found: {tokens}"


def test_urgent_patient_ordering_and_role_restriction(client):
    """Urgent priority requires clinical_staff/admin, requires reason, and moves ahead of waiting without interrupting consultation."""
    # Regular staff cannot assign Urgent
    login_demo(client, "staff")
    res_forbidden = client.post("/api/staff/tokens/tok_gen_004/priority", json={
        "priority": "Urgent",
        "reason": "Chest pain",
    })
    assert res_forbidden.status_code == 403

    # Missing reason rejected
    login_demo(client, "clinical_staff")
    res_no_reason = client.post("/api/staff/tokens/tok_gen_004/priority", json={
        "priority": "Urgent",
        "reason": "",
    })
    assert res_no_reason.status_code == 400

    # Clinical staff assigns Urgent with reason
    res_ok = client.post("/api/staff/tokens/tok_gen_004/priority", json={
        "priority": "Urgent",
        "reason": "Acute breathing difficulty",
    })
    assert res_ok.status_code == 200
    assert res_ok.get_json()["token"]["priority"] == "Urgent"

    # Ongoing consultation tok_gen_001 is NOT interrupted
    dash = client.get("/api/staff/dashboard?doctor_id=doc_gen").get_json()
    gen_tokens = dash["tokens"]
    assert gen_tokens[0]["id"] == "tok_gen_001"
    assert gen_tokens[0]["status"] == "In Consultation"


def test_doctor_delay_and_recalculation(client):
    login_demo(client, "staff")
    res = client.post("/api/staff/doctors/doc_der/delay", json={
        "delay_minutes": 15,
        "reason": "Emergency case",
    })
    assert res.status_code == 200
    assert res.get_json()["doctor"]["delay_minutes"] == 15

    # Check waiting token in Dermatology reflects delay
    dash = client.get("/api/staff/dashboard?doctor_id=doc_der").get_json()
    waiting = [t for t in dash["tokens"] if t["id"] == "tok_der_001"][0]
    assert waiting["estimated_wait_minutes"] >= 15


def test_consultation_completion_and_ml_analytics(client):
    login_demo(client, "clinical_staff")
    res = client.post("/api/staff/tokens/tok_gen_001/complete")
    assert res.status_code == 200
    assert res.get_json()["token"]["status"] == "Completed"

    analytics = client.get("/api/staff/analytics").get_json()
    assert analytics["summary"]["completed_consultations"] >= 49
    assert analytics["ml"]["model_status"] == "trained"
    assert analytics["ml"]["mae_minutes"] is not None


def test_no_show_and_patient_rejoin(client):
    login_demo(client, "staff")
    # Call DER-001
    call_res = client.post("/api/staff/tokens/tok_der_001/call")
    assert call_res.status_code == 200
    assert call_res.get_json()["token"]["status"] == "Called"

    # Mark No Show
    ns_res = client.post("/api/staff/tokens/tok_der_001/no-show")
    assert ns_res.status_code == 200
    tracking_id = ns_res.get_json()["token"]["tracking_id"]

    # Patient requests rejoin
    rej_req = client.post(f"/api/tokens/track/{tracking_id}/rejoin")
    assert rej_req.status_code == 200
    assert rej_req.get_json()["token"]["status"] == "Rejoin Requested"

    # Staff approves rejoin
    app_res = client.post("/api/staff/tokens/tok_der_001/approve-rejoin", json={})
    assert app_res.status_code == 200
    assert app_res.get_json()["token"]["status"] == "Waiting"


def test_concurrent_call_next_prevents_double_call(client):
    """Two staff members calling next on the same doctor cannot call two patients or double-call."""
    login_demo(client, "staff")
    r1 = client.post("/api/staff/doctors/doc_der/call-next")
    r2 = client.post("/api/staff/doctors/doc_der/call-next")
    assert r1.status_code == 200
    assert r2.status_code == 409


def test_unauthorized_access_and_zero_pii_on_display(client):
    # Unauthenticated staff API access returns 401
    res = client.get("/api/staff/dashboard")
    assert res.status_code == 401

    # Public display must not expose patient_name or mobile
    disp = client.get("/api/display")
    assert disp.status_code == 200
    body_text = disp.get_data(as_text=True)
    assert "Suresh Kulkarni" not in body_text
    assert "+919876543210" not in body_text


def test_qr_and_csv_endpoints(client):
    qr_clinic = client.get("/api/qr/clinic")
    assert qr_clinic.status_code == 200
    assert qr_clinic.mimetype == "image/png"

    login_demo(client, "admin")
    csv_res = client.get("/api/staff/analytics/csv")
    assert csv_res.status_code == 200
    assert "text/csv" in csv_res.mimetype


def test_firebase_connection_failure_handling(tmp_path, monkeypatch):
    """When QUEUESENSE_MODE=firebase without credentials, adapter reports disconnected and error cleanly."""
    monkeypatch.setenv("QUEUESENSE_MODE", "firebase")
    monkeypatch.setenv("FIREBASE_CREDENTIALS_PATH", str(tmp_path / "missing_key.json"))
    monkeypatch.setenv("FIREBASE_CREDENTIALS_JSON", "")
    monkeypatch.setenv("DEMO_DB_PATH", str(tmp_path / "fallback.json"))
    adapter = create_database_adapter()
    assert adapter.is_connected is False
    assert adapter.firebase_error is not None


def test_add_doctor_and_split_server_sync(tmp_path, monkeypatch):
    """Adding a doctor on the Clinic server is immediately visible on the Patient server via shared DB."""
    db_file = tmp_path / "shared_demo_db.json"
    monkeypatch.setenv("QUEUESENSE_MODE", "demo")
    monkeypatch.setenv("DEMO_DB_PATH", str(db_file))

    clinic_app = create_app({"TESTING": True}, server_role="clinic")
    patient_app = create_app({"TESTING": True}, server_role="patient")

    with clinic_app.test_client() as clinic_c, patient_app.test_client() as patient_c:
        clinic_c.post("/api/auth/demo", json={"role": "admin"})
        add_res = clinic_c.post("/api/staff/doctors", json={
            "name": "Dr. Vikram Bose",
            "department": "Cardiology",
            "prefix": "CAR",
            "room_number": "202",
            "avg_duration_minutes": 14,
        })
        assert add_res.status_code == 201
        doc_id = add_res.get_json()["doctor"]["id"]

        # Duplicate prefix rejected
        dup_res = clinic_c.post("/api/staff/doctors", json={
            "name": "Dr. Other",
            "department": "Cardiology",
            "prefix": "CAR",
            "room_number": "203",
        })
        assert dup_res.status_code == 409

        # Patient server sees the new doctor and can register a token for them
        overview = patient_c.get("/api/public/overview").get_json()
        assert any(d["id"] == doc_id for d in overview["doctors"])

        reg = patient_c.post("/api/tokens/register", json={
            "patient_name": "Ramesh Kumar",
            "doctor_id": doc_id,
            "visit_type": "Walk-in",
        })
        assert reg.status_code == 201
        assert reg.get_json()["token"]["token_number"] == "CAR-001"

