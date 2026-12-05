"""Issues 2.4 and 2.5: login, roles, and what each panel shows."""
import io
import sqlite3
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app import storage

from .conftest import PASSWORD, api_token, login, synthetic_cases, to_csv


def register_patient(app, neurologist="neuro1", name="Maria Rossi", username="mrossi"):
    c = login(app, neurologist)
    r = c.post("/neurologist/patients", data={"full_name": name, "username": username, "password": PASSWORD})
    assert r.status_code == 302
    return c, r.headers["Location"].rsplit("/", 1)[1]


def send_test(c, code, model_body, seed=0):
    X, _ = synthetic_cases(model_body, 1, seed=seed)
    return c.post(f"/neurologist/patients/{code}/tests", data={"file": (io.BytesIO(to_csv(model_body, X)), "t.csv")},
                  content_type="multipart/form-data", follow_redirects=True)


# ---------- authentication ----------
def test_pages_require_login(client):
    for path in ("/patient", "/neurologist", "/admin"):
        r = client.get(path)
        assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert client.post("/api/predict", json={}).status_code == 401
    assert client.get("/api/metrics").status_code == 401


def test_wrong_password(app, client):
    assert client.post("/login", data={"username": "neuro1", "password": "wrong"}).status_code == 401
    assert client.post("/login", data={"username": "nobody", "password": "wrong"}).status_code == 401
    assert client.post("/api/login", json={"username": "neuro1", "password": "wrong"}).status_code == 401
    assert client.post("/api/login", json={"username": 5}).status_code == 422


def test_passwords_are_stored_hashed(app):
    with app.app_context():
        row = storage.get_user_by_username(storage.get_db(), "neuro1")
    assert PASSWORD not in row["password_hash"] and row["password_hash"].startswith("scrypt:")


def test_cookie_is_httponly_and_strict(app):
    c = app.test_client()
    cookie = c.post("/login", data={"username": "neuro1", "password": PASSWORD}).headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie


def test_forged_and_expired_tokens_are_rejected(app, client):
    claims = {"sub": "1", "username": "admin1", "role": "admin", "code": None}
    forged = jwt.encode({**claims, "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, "another-key-another-key-another-key", algorithm="HS256")
    expired = jwt.encode({**claims, "exp": datetime.now(timezone.utc) - timedelta(seconds=5)}, app.config["SECRET_KEY"], algorithm="HS256")
    unsigned = jwt.encode({**claims, "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, None, algorithm="none")
    for token in (forged, expired, unsigned, "garbage"):
        assert client.get("/api/metrics", headers={"Authorization": "Bearer " + token}).status_code == 401


def test_logout(app):
    c = login(app, "neuro1")
    assert c.get("/neurologist").status_code == 200
    c.post("/logout")
    assert c.get("/neurologist").status_code == 302


# ---------- roles ----------
def test_each_role_sees_only_its_panel(app):
    register_patient(app)
    allowed = {"mrossi": "/patient", "neuro1": "/neurologist", "admin1": "/admin"}
    for username, own in allowed.items():
        c = login(app, username)
        for path in allowed.values():
            assert c.get(path).status_code == (200 if path == own else 403), (username, path)


def test_api_roles(app, client):
    assert client.post("/api/predict", json={}, headers=api_token(client, "admin1")).status_code == 403
    assert client.get("/api/metrics", headers=api_token(client, "neuro1")).status_code == 403
    assert client.get("/api/metrics", headers=api_token(client, "admin1")).status_code == 200


# ---------- neurologist and patient ----------
def test_full_flow(app, model_body):
    neuro, code = register_patient(app)
    assert code.startswith("PT-")
    page = send_test(neuro, code, model_body)
    assert page.status_code == 200 and b"confidence" in page.data and b"Measured features by task" in page.data
    assert b"total_time" in page.data and b"Task 9" in page.data

    patient = login(app, "mrossi")
    page = patient.get("/patient").data
    assert b"awaiting review" in page and b"badge" not in page       # no outcome before the neurologist returns it
    assert b"confidence" not in page and b"total_time" not in page   # never the confidence or the features

    neuro.post("/neurologist/tests/1/release", data={"code": code})
    page = patient.get("/patient").data
    assert (b"positive" in page) != (b"negative" in page)
    assert b"confidence" not in page


def test_neurologist_cannot_reach_another_neurologists_patient(app, model_body):
    _, code = register_patient(app)
    other = login(app, "neuro2")
    assert other.get(f"/neurologist/patients/{code}").status_code == 404
    assert send_test(other, code, model_body).status_code == 404
    assert other.post("/neurologist/tests/1/release", data={"code": code}).status_code == 404
    assert b"Maria Rossi" not in other.get("/neurologist").data


def test_patient_sees_only_own_tests(app, model_body):
    neuro, code_a = register_patient(app)
    _, code_b = register_patient(app, name="Luca Bianchi", username="lbianchi")
    send_test(neuro, code_a, model_body)
    neuro.post("/neurologist/tests/1/release", data={"code": code_a})
    page = login(app, "lbianchi").get("/patient").data
    assert b"No tests yet" in page and code_a.encode() not in page


def test_invalid_upload_is_reported_not_crashed(app):
    neuro, code = register_patient(app)
    r = neuro.post(f"/neurologist/patients/{code}/tests", data={"file": (io.BytesIO(b"a,b\n1,2\n"), "t.csv")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200 and b"expected exactly the 90 features" in r.data
    r = neuro.post(f"/neurologist/patients/{code}/tests", data={}, follow_redirects=True)
    assert r.status_code == 200 and b"choose a CSV file" in r.data


def test_duplicate_username_and_short_password(app):
    neuro, _ = register_patient(app)
    r = neuro.post("/neurologist/patients", data={"full_name": "X", "username": "mrossi", "password": PASSWORD}, follow_redirects=True)
    assert b"already taken" in r.data
    r = neuro.post("/neurologist/patients", data={"full_name": "X", "username": "new", "password": "short"}, follow_redirects=True)
    assert b"at least 8 characters" in r.data


# ---------- administrator: no identities, append-only log ----------
def test_admin_never_sees_identities(app, model_body):
    neuro, code = register_patient(app)
    send_test(neuro, code, model_body)
    page = login(app, "admin1").get("/admin").data
    assert b"Maria Rossi" not in page
    assert code.encode() in page and b"test_classified" in page    # the log carries the code only


def test_audit_log_is_append_only(app):
    with app.app_context():
        db = storage.get_db()
        storage.audit(db, "x", "admin", "something")
        for statement in ("UPDATE audit_log SET action = 'changed'", "DELETE FROM audit_log"):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)


def test_security_headers(client):
    h = client.get("/login").headers
    assert h["X-Content-Type-Options"] == "nosniff" and h["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in h["Content-Security-Policy"] and h["Cache-Control"] == "no-store"


# ---------- the request is stored before it is classified ----------
def test_failed_classification_keeps_the_test_and_recovers_it(app, model_body, monkeypatch):
    from app.inference import Model
    neuro, code = register_patient(app)
    working = Model.predict_one
    monkeypatch.setattr(Model, "predict_one", lambda *a: 1 / 0)       # the model breaks right after the upload
    page = send_test(neuro, code, model_body)
    assert page.status_code == 200 and b"has been saved" in page.data and b"Saved, not classified yet" in page.data
    with app.app_context():
        db = storage.get_db()
        (pending,) = storage.pending_tests(db)                         # patient code and features are stored
        assert len(__import__("json").loads(pending["features"])) == 90
        assert storage.release_test(db, pending["id"], 1) is False     # nothing to return to the patient yet
    assert b"awaiting review" in login(app, "mrossi").get("/patient").data

    monkeypatch.setattr(Model, "predict_one", working)                 # the model works again
    page = neuro.get(f"/neurologist/patients/{code}").data             # opening the page classifies it
    assert b"confidence" in page and b"Saved, not classified yet" not in page
    with app.app_context():
        assert storage.pending_tests(storage.get_db()) == []


def test_classify_pending_command(app, model_body, monkeypatch):
    from app.inference import Model
    neuro, code = register_patient(app)
    working = Model.predict_one
    monkeypatch.setattr(Model, "predict_one", lambda *a: 1 / 0)
    send_test(neuro, code, model_body)
    monkeypatch.setattr(Model, "predict_one", working)
    result = app.test_cli_runner().invoke(args=["classify-pending"])
    assert "classified 1 of 1 pending tests" in result.output


def test_database_of_the_first_version_is_upgraded(tmp_path):
    """A database created before this change (result required on every test) keeps its data."""
    import sqlite3
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE tests (id INTEGER PRIMARY KEY, patient_code TEXT NOT NULL, features TEXT NOT NULL,
        prob_p REAL NOT NULL, label TEXT NOT NULL, model_version TEXT NOT NULL, created_at TEXT NOT NULL, released_at TEXT);
        INSERT INTO tests VALUES (7, 'PT-1', '{}', 0.9, 'P', 'v1', '2026-11-28 10:00:00', NULL);""")
    db.commit(); db.close()
    storage.init_db(path)
    db = storage.connect(path)
    row = db.execute("SELECT * FROM tests").fetchone()
    assert (row["id"], row["label"], row["classified_at"]) == (7, "P", "2026-11-28 10:00:00")
    assert storage.add_test(db, "PT-1", {"a": 1.0}) == 8 and len(storage.pending_tests(db)) == 1
    storage.init_db(path)                                               # running it again changes nothing
    assert db.execute("SELECT COUNT(*) FROM tests").fetchone()[0] == 2
