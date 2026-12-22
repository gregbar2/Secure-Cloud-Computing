"""Panels service: roles, what each panel shows, and the test stored before it is classified."""
import io
import json
import threading

import pytest

from common import storage

from .conftest import PASSWORD, database_url, login, register_patient, send_test


# ---------- access ----------
def test_pages_require_login(services):
    c = services.panels.test_client()
    for path in ("/", "/patient", "/neurologist", "/admin"):
        r = c.get(path)
        assert r.status_code == 302 and r.headers["Location"] == services.panels.config["AUTH_URL"] + "/login"
    assert c.get("/api/metrics").status_code == 401


def test_probes(services):
    c = services.panels.test_client()
    assert c.get("/health").get_json() == {"status": "ok"}
    assert c.get("/ready").get_json()["model_version"] == "v1"


def test_each_role_sees_only_its_panel(services):
    register_patient(services)
    allowed = {"mrossi": "/patient", "neuro1": "/neurologist", "admin1": "/admin"}
    for username, own in allowed.items():
        c = login(services, username)
        for path in allowed.values():
            assert c.get(path).status_code == (200 if path == own else 403), (username, path)


def test_logout_button_points_to_the_access_service(services):
    page = login(services, "neuro1").get("/neurologist").data
    assert (services.panels.config["AUTH_URL"] + "/logout").encode() in page


def test_the_role_neurologist_is_shown_as_doctor(services):
    """Internally the role stays "neurologist"; the pages say "doctor" (general practitioner)."""
    page = login(services, "neuro1").get("/neurologist").data
    assert "neuro1 · doctor".encode() in page and b"neurologist" not in page.lower().replace(b"/neurologist", b"")
    register_patient(services)
    page = login(services, "mrossi").get("/patient").data
    assert b"your doctor" in page.lower() and b"neurologist" not in page.lower()


# ---------- neurologist and patient ----------
def test_full_flow(services, model_body):
    neuro, code = register_patient(services)
    assert code.startswith("PT-")
    page = send_test(neuro, code, model_body)
    assert page.status_code == 200 and b"confidence" in page.data and b"Measured features by task" in page.data
    assert b"total_time" in page.data and b"Task 9" in page.data

    patient = login(services, "mrossi")
    page = patient.get("/patient").data
    assert b"awaiting review" in page and b"badge" not in page       # no outcome before the neurologist returns it
    assert b"confidence" not in page and b"total_time" not in page   # never the confidence or the features

    neuro.post("/neurologist/tests/1/release", data={"code": code})
    page = patient.get("/patient").data
    assert (b"positive" in page) != (b"negative" in page)
    assert b"confidence" not in page


def test_neurologist_cannot_reach_another_neurologists_patient(services, model_body):
    _, code = register_patient(services)
    other = login(services, "neuro2")
    assert other.get(f"/neurologist/patients/{code}").status_code == 404
    assert send_test(other, code, model_body).status_code == 404
    assert other.post("/neurologist/tests/1/release", data={"code": code}).status_code == 404
    assert b"Maria Rossi" not in other.get("/neurologist").data


def test_patient_sees_only_own_tests(services, model_body):
    neuro, code_a = register_patient(services)
    _, code_b = register_patient(services, name="Luca Bianchi", username="lbianchi")
    send_test(neuro, code_a, model_body)
    neuro.post("/neurologist/tests/1/release", data={"code": code_a})
    page = login(services, "lbianchi").get("/patient").data
    assert b"No tests yet" in page and code_a.encode() not in page


def test_invalid_upload_is_reported_not_crashed(services, model_body):
    neuro, code = register_patient(services)
    r = neuro.post(f"/neurologist/patients/{code}/tests", data={"file": (io.BytesIO(b"a,b\n1,2\n"), "t.csv")},
                   content_type="multipart/form-data", follow_redirects=True)
    n = len(model_body["input_columns"])                                  # 198 with the 11 tasks of WP1
    assert r.status_code == 200 and f"expected exactly the {n} features".encode() in r.data
    r = neuro.post(f"/neurologist/patients/{code}/tests", data={}, follow_redirects=True)
    assert r.status_code == 200 and b"choose a CSV file" in r.data


def test_duplicate_username_and_short_password(services):
    neuro, _ = register_patient(services)
    r = neuro.post("/neurologist/patients", data={"full_name": "X", "username": "mrossi", "password": PASSWORD}, follow_redirects=True)
    assert b"already taken" in r.data
    r = neuro.post("/neurologist/patients", data={"full_name": "X", "username": "new", "password": "short"}, follow_redirects=True)
    assert b"at least 8 characters" in r.data


# ---------- administrator: no identities, append-only log ----------
def test_admin_never_sees_identities(services, model_body):
    neuro, code = register_patient(services)
    send_test(neuro, code, model_body)
    page = login(services, "admin1").get("/admin").data
    assert b"Maria Rossi" not in page
    assert code.encode() in page and b"test_classified" in page    # the log carries the code only


def test_audit_log_is_append_only(services):
    with services.panels.app_context():
        db = storage.get_db()
        storage.audit(db, "x", "admin", "something")
        for statement in ("UPDATE audit_log SET action = 'changed'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
            with pytest.raises(storage.IntegrityError):
                db.execute(statement)
        assert len(storage.list_audit(db)) >= 1                         # the entry is still there


def test_security_headers(services):
    h = login(services, "neuro1").get("/neurologist").headers
    assert h["X-Content-Type-Options"] == "nosniff" and h["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in h["Content-Security-Policy"] and h["Cache-Control"] == "no-store"


# ---------- the request is stored before it is classified ----------
def test_prediction_service_down_keeps_the_test_and_recovers_it(services, model_body):
    neuro, code = register_patient(services)
    services.prediction_down = True                                    # the prediction service stops
    page = send_test(neuro, code, model_body)
    assert page.status_code == 200 and b"has been saved" in page.data and b"Saved, not classified yet" in page.data
    with services.panels.app_context():
        db = storage.get_db()
        (pending,) = storage.pending_tests(db)                         # patient code and features are stored
        assert len(json.loads(pending["features"])) == len(model_body["input_columns"])
        assert storage.release_test(db, pending["id"], 1) is False     # nothing to return to the patient yet
    assert b"awaiting review" in login(services, "mrossi").get("/patient").data

    services.prediction_down = False                                   # it is back
    page = neuro.get(f"/neurologist/patients/{code}").data             # opening the page classifies it
    assert b"confidence" in page and b"Saved, not classified yet" not in page
    with services.panels.app_context():
        assert storage.pending_tests(storage.get_db()) == []


def test_classify_pending_command(services, model_body):
    neuro, code = register_patient(services)
    services.prediction_down = True
    send_test(neuro, code, model_body)
    services.prediction_down = False
    result = services.panels.test_cli_runner().invoke(args=["classify-pending"])
    assert "classified 1 of 1 pending tests" in result.output


def test_schema_is_created_once_by_services_starting_together(tmp_path):
    """Several services (or replicas) create the schema at the same moment: none fails, no data is lost."""
    url = database_url(tmp_path)
    errors = []

    def start():
        try:
            storage.init_db(url)
        except Exception as exc:   # collected and checked below: an exception in a thread is not seen by pytest
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    db = storage.connect(url)
    try:
        assert storage.add_test(db, "PT-1", {"a": 1.0}) == 1
        storage.init_db(url)                                            # running it again changes nothing
        assert len(storage.pending_tests(db)) == 1
    finally:
        db.close()
