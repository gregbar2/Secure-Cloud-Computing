"""Data storage (SQLite for local development).

Pseudonymisation: identities live only in `patient_identity`; tests, training cases and the audit
log carry the patient code alone. Only the neurologist's routes read `patient_identity`.

With several replicas (WP4) this module is the one to point at an external, shared database.
"""
import json
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('patient', 'neurologist', 'admin')),
    patient_code TEXT UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS patient_identity (
    patient_code TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    neurologist_id INTEGER NOT NULL REFERENCES users (id)
);
-- A test is stored as soon as it arrives (patient code + features). The result columns stay empty
-- until the model has classified it, so a failure in between loses nothing: it is classified later.
CREATE TABLE IF NOT EXISTS tests (
    id INTEGER PRIMARY KEY,
    patient_code TEXT NOT NULL,
    features TEXT NOT NULL,
    prob_p REAL,
    label TEXT,
    model_version TEXT,
    created_at TEXT NOT NULL,
    classified_at TEXT,
    released_at TEXT
);
CREATE TABLE IF NOT EXISTS models (
    version TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 0,
    n_train INTEGER,
    cv_accuracy REAL
);
CREATE TABLE IF NOT EXISTS training_cases (
    id INTEGER PRIMARY KEY,
    features TEXT NOT NULL,
    label INTEGER NOT NULL,
    batch TEXT NOT NULL,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batch_evaluations (
    id INTEGER PRIMARY KEY,
    batch TEXT NOT NULL,
    model_version TEXT NOT NULL,
    n INTEGER NOT NULL,
    accuracy REAL, sensitivity REAL, specificity REAL, roc_auc REAL,
    evaluated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    role TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
-- the operations log is append-only: nobody can change or delete an entry
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE_PATH"])
    return g.db


def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(path: str) -> None:
    db = connect(path)
    # Databases created by the first version required a result on every test: rebuild that table.
    columns = {r["name"]: r for r in db.execute("PRAGMA table_info(tests)")}
    old = bool(columns) and bool(columns["prob_p"]["notnull"])
    if old:
        db.execute("ALTER TABLE tests RENAME TO tests_old")
    db.executescript(SCHEMA)
    if old:
        db.executescript(
            "INSERT INTO tests (id, patient_code, features, prob_p, label, model_version, created_at, classified_at, released_at) "
            "SELECT id, patient_code, features, prob_p, label, model_version, created_at, created_at, released_at FROM tests_old; "
            "DROP TABLE tests_old;")
    db.commit()
    db.close()


# ---------- users and identities ----------
def create_user(db, username: str, password_hash: str, role: str, patient_code=None) -> int:
    with db:
        cur = db.execute(
            "INSERT INTO users (username, password_hash, role, patient_code, created_at) VALUES (?, ?, ?, ?, ?)",
            (username, password_hash, role, patient_code, now()))
    return cur.lastrowid


def get_user_by_username(db, username: str):
    return db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def create_patient(db, full_name: str, username: str, password_hash: str, neurologist_id: int) -> str:
    code = "PT-" + secrets.token_hex(4).upper()
    with db:   # one transaction: account and identity are created together or not at all
        db.execute(
            "INSERT INTO users (username, password_hash, role, patient_code, created_at) VALUES (?, ?, 'patient', ?, ?)",
            (username, password_hash, code, now()))
        db.execute("INSERT INTO patient_identity (patient_code, full_name, neurologist_id) VALUES (?, ?, ?)",
                   (code, full_name, neurologist_id))
    return code


def patients_of(db, neurologist_id: int):
    return db.execute(
        """SELECT p.patient_code, p.full_name, COUNT(t.id) AS n_tests, MAX(t.created_at) AS last_test
           FROM patient_identity p LEFT JOIN tests t ON t.patient_code = p.patient_code
           WHERE p.neurologist_id = ? GROUP BY p.patient_code ORDER BY p.full_name""",
        (neurologist_id,)).fetchall()


def get_patient(db, patient_code: str, neurologist_id: int):
    """None when the patient does not exist or is followed by another neurologist."""
    return db.execute("SELECT * FROM patient_identity WHERE patient_code = ? AND neurologist_id = ?",
                      (patient_code, neurologist_id)).fetchone()


# ---------- tests ----------
def add_test(db, patient_code: str, features: dict) -> int:
    """Store the request before classifying it. Committed immediately."""
    with db:
        cur = db.execute("INSERT INTO tests (patient_code, features, created_at) VALUES (?, ?, ?)",
                         (patient_code, json.dumps(features), now()))
    return cur.lastrowid


def complete_test(db, test_id: int, result: dict) -> bool:
    """Write the result of a stored test. False when it had already been classified."""
    with db:
        cur = db.execute(
            "UPDATE tests SET prob_p = ?, label = ?, model_version = ?, classified_at = ? WHERE id = ? AND label IS NULL",
            (result["prob_p"], result["label"], result["model_version"], now(), test_id))
    return cur.rowcount == 1


def pending_tests(db, patient_code=None):
    """Tests received but not yet classified (all of them, or those of one patient)."""
    if patient_code is None:
        return db.execute("SELECT id, features FROM tests WHERE label IS NULL ORDER BY id").fetchall()
    return db.execute("SELECT id, features FROM tests WHERE label IS NULL AND patient_code = ? ORDER BY id",
                      (patient_code,)).fetchall()


def usage_statistics(db, low_confidence: float):
    """Per model version, with no identities: how many tests it classified and how sure it was."""
    return db.execute(
        """SELECT model_version, COUNT(*) AS n, SUM(label = 'P') AS n_positive,
                  AVG(MAX(prob_p, 1 - prob_p)) AS mean_confidence,
                  SUM(MAX(prob_p, 1 - prob_p) < ?) AS n_low_confidence,
                  MIN(classified_at) AS first_test, MAX(classified_at) AS last_test
           FROM tests WHERE label IS NOT NULL GROUP BY model_version ORDER BY MIN(id)""",
        (low_confidence,)).fetchall()


def tests_of(db, patient_code: str):
    return db.execute("SELECT * FROM tests WHERE patient_code = ? ORDER BY id DESC", (patient_code,)).fetchall()


def release_test(db, test_id: int, neurologist_id: int) -> bool:
    """The neurologist returns the result to the patient. Only for their own patients."""
    with db:
        cur = db.execute(
            """UPDATE tests SET released_at = ? WHERE id = ? AND released_at IS NULL AND label IS NOT NULL AND patient_code IN
               (SELECT patient_code FROM patient_identity WHERE neurologist_id = ?)""",
            (now(), test_id, neurologist_id))
    return cur.rowcount == 1


# ---------- models ----------
def active_model_version(db):
    row = db.execute("SELECT version FROM models WHERE active = 1").fetchone()
    return row["version"] if row else None


def get_model_body(db, version: str):
    row = db.execute("SELECT body FROM models WHERE version = ?", (version,)).fetchone()
    return json.loads(row["body"]) if row else None


def add_model(db, body: dict, active: bool, n_train=None, cv_accuracy=None) -> None:
    with db:
        if active:
            db.execute("UPDATE models SET active = 0")
        db.execute("INSERT INTO models (version, body, created_at, active, n_train, cv_accuracy) VALUES (?, ?, ?, ?, ?, ?)",
                   (body["model_version"], json.dumps(body), now(), int(active), n_train, cv_accuracy))


def activate_model(db, version: str) -> bool:
    with db:
        if db.execute("SELECT 1 FROM models WHERE version = ?", (version,)).fetchone() is None:
            return False
        db.execute("UPDATE models SET active = (version = ?)", (version,))
    return True


def list_models(db):
    return db.execute("SELECT version, created_at, active, n_train, cv_accuracy FROM models ORDER BY created_at, version").fetchall()


# ---------- training data ----------
def add_training_cases(db, X, y, batch: str) -> None:
    ts = now()
    with db:
        db.executemany("INSERT INTO training_cases (features, label, batch, added_at) VALUES (?, ?, ?, ?)",
                       [(json.dumps([float(v) for v in row]), int(label), batch, ts) for row, label in zip(X, y)])


def training_data(db):
    rows = db.execute("SELECT features, label FROM training_cases ORDER BY id").fetchall()
    return [json.loads(r["features"]) for r in rows], [r["label"] for r in rows]


def training_summary(db):
    return db.execute("SELECT batch, COUNT(*) AS n, SUM(label) AS n_p, MIN(added_at) AS added_at "
                      "FROM training_cases GROUP BY batch ORDER BY MIN(id)").fetchall()


def add_batch_evaluation(db, batch: str, version: str, m: dict) -> None:
    with db:
        db.execute(
            "INSERT INTO batch_evaluations (batch, model_version, n, accuracy, sensitivity, specificity, roc_auc, evaluated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (batch, version, m["n"], m["accuracy"], m["sensitivity"], m["specificity"], m["roc_auc"], now()))


def list_batch_evaluations(db):
    return db.execute("SELECT * FROM batch_evaluations ORDER BY id DESC LIMIT 50").fetchall()


# ---------- audit ----------
def audit(db, actor: str, role: str, action: str, detail: str = "") -> None:
    with db:
        db.execute("INSERT INTO audit_log (ts, actor, role, action, detail) VALUES (?, ?, ?, ?, ?)",
                   (now(), actor, role, action, detail))


def list_audit(db, limit: int = 50):
    return db.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
