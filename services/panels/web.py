"""Web pages: login and the three panels (patient, neurologist, administrator)."""
import json
import logging
import sqlite3
import urllib.error
import urllib.request

from flask import Blueprint, abort, current_app, flash, make_response, redirect, render_template, request, url_for

from common import storage
from common.inference import InputError
from common.security import (COOKIE, create_service_token, MIN_PASSWORD_LENGTH, create_token, current_user, hash_password,
                       require_role, set_token_cookie, verify_password)

from .app import get_model
from .retrain import retrain

bp = Blueprint("web", __name__)
log = logging.getLogger("app")
LOW_CONFIDENCE = 0.65   # below this the model is considered uncertain about a case
HOME = {"patient": "web.patient", "neurologist": "web.neurologist", "admin": "web.admin"}


@bp.app_context_processor
def _inject_user():
    return {"user": current_user()}


def _audit(action: str, detail: str = "") -> None:
    user = current_user()
    storage.audit(storage.get_db(), user["username"], user["role"], action, detail)


def _predict_remote(features: dict) -> dict:
    """Ask the prediction service (WP3) to classify one subject. Raises on any failure."""
    url = current_app.config["PREDICTION_URL"].rstrip("/") + "/api/predict"
    req = urllib.request.Request(
        url, data=json.dumps({"features": features}).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + create_service_token("panels")})
    with urllib.request.urlopen(req, timeout=current_app.config["PREDICTION_TIMEOUT_SECONDS"]) as response:
        return json.loads(response.read())


def _classify(db, test_id: int, features: dict):
    """Classify a stored test. On any failure (service down, timeout, error) the test stays stored,
    to be classified later."""
    try:
        result = _predict_remote(features)
        storage.complete_test(db, test_id, result)
        return result
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        # expected when the prediction service is down or slow: one line in the log is enough
        log.warning("prediction service unreachable for test %s (%s); it stays pending", test_id, exc)
        return None
    except Exception:
        log.exception("classification of test %s failed; it stays pending", test_id)
        return None


def classify_pending(db, patient_code=None) -> int:
    """Recovery: classify the tests that were received but not classified. Returns how many succeeded."""
    done = 0
    for t in storage.pending_tests(db, patient_code):
        done += _classify(db, t["id"], json.loads(t["features"])) is not None
    return done


def _uploaded_file() -> bytes:
    f = request.files.get("file")
    if f is None or not f.filename:
        raise InputError("choose a CSV file")
    return f.read()


# ---------- login ----------
@bp.get("/")
def index():
    user = current_user()
    return redirect(url_for(HOME[user["role"]]) if user else url_for("web.login"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")
    username, password = request.form.get("username", ""), request.form.get("password", "")
    db = storage.get_db()
    user = storage.get_user_by_username(db, username)
    if not verify_password(user["password_hash"] if user else None, password):
        storage.audit(db, username[:64], "-", "login_failed", "web")
        flash("Wrong username or password.", "error")
        return render_template("login.html"), 401
    storage.audit(db, user["username"], user["role"], "login", "web")
    return set_token_cookie(redirect(url_for(HOME[user["role"]])), create_token(user))


@bp.post("/logout")
def logout():
    response = make_response(redirect(url_for("web.login")))
    response.delete_cookie(COOKIE)
    return response


# ---------- patient: own tests, and only the outcome the neurologist returned ----------
@bp.get("/patient")
@require_role("patient")
def patient():
    user = current_user()
    db = storage.get_db()
    tests = [{"created_at": t["created_at"],
              "tasks": storage.get_model_body(db, t["model_version"])["selected_tasks"] if t["model_version"] else [],
              "outcome": ("positive" if t["label"] == "P" else "negative") if t["released_at"] else None}
             for t in storage.tests_of(db, user["code"])]
    return render_template("patient.html", code=user["code"], tests=tests)


# ---------- neurologist: their patients, identities, features and results ----------
@bp.get("/neurologist")
@require_role("neurologist")
def neurologist():
    return render_template("neurologist.html", patients=storage.patients_of(storage.get_db(), current_user()["id"]),
                           min_password=MIN_PASSWORD_LENGTH)


@bp.post("/neurologist/patients")
@require_role("neurologist")
def create_patient():
    full_name = request.form.get("full_name", "").strip()
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not full_name or not username or len(password) < MIN_PASSWORD_LENGTH:
        flash(f"Name, username and a password of at least {MIN_PASSWORD_LENGTH} characters are required.", "error")
        return redirect(url_for("web.neurologist"))
    try:
        code = storage.create_patient(storage.get_db(), full_name, username, hash_password(password), current_user()["id"])
    except sqlite3.IntegrityError:
        flash("This username is already taken.", "error")
        return redirect(url_for("web.neurologist"))
    _audit("patient_created", code)   # the log carries the code, never the name
    flash(f"Patient registered with code {code}.", "ok")
    return redirect(url_for("web.patient_detail", code=code))


def _own_patient(code: str):
    patient_row = storage.get_patient(storage.get_db(), code, current_user()["id"])
    if patient_row is None:
        abort(404)   # also for another neurologist's patient: its existence is not revealed
    return patient_row


@bp.get("/neurologist/patients/<code>")
@require_role("neurologist")
def patient_detail(code):
    patient_row = _own_patient(code)
    db = storage.get_db()
    model = get_model()
    classify_pending(db, code)   # recover tests whose classification had failed
    tests = []
    for t in storage.tests_of(db, code):
        classified = t["label"] is not None
        positive = t["label"] == "P"
        tests.append({"id": t["id"], "created_at": t["created_at"], "released_at": t["released_at"],
                      "classified": classified,
                      "outcome": ("positive" if positive else "negative") if classified else None,
                      "confidence": (t["prob_p"] if positive else 1 - t["prob_p"]) if classified else None,
                      "model_version": t["model_version"],
                      "table": model.features_by_task(json.loads(t["features"])) if model else None})
    return render_template("patient_detail.html", patient=patient_row, tests=tests, low_confidence=LOW_CONFIDENCE,
                           n_features=len(model.columns) if model else 0)


@bp.post("/neurologist/patients/<code>/tests")
@require_role("neurologist")
def submit_test(code):
    _own_patient(code)
    model = get_model()
    if model is None:
        abort(503)
    try:
        features = model.parse_csv_row(_uploaded_file())
    except InputError as exc:
        flash(exc.message, "error")
        return redirect(url_for("web.patient_detail", code=code))
    db = storage.get_db()
    test_id = storage.add_test(db, code, features)          # 1. the request is stored first
    _audit("test_received", f"{code} test {test_id}")
    result = _classify(db, test_id, features)               # 2. then the prediction service classifies it
    if result is None:
        flash("The test has been saved, but it could not be classified now. It will be classified "
              "automatically the next time this page is opened.", "error")
    else:
        _audit("test_classified", f"{code} test {test_id} model {result['model_version']}")
        flash(f"Result: {result['outcome']}, confidence {result['confidence']:.0%}.", "ok")
    return redirect(url_for("web.patient_detail", code=code))


@bp.post("/neurologist/tests/<int:test_id>/release")
@require_role("neurologist")
def release_test(test_id):
    code = request.form.get("code", "")
    _own_patient(code)
    if storage.release_test(storage.get_db(), test_id, current_user()["id"]):
        _audit("result_released", f"{code} test {test_id}")
        flash("The result is now visible to the patient.", "ok")
    return redirect(url_for("web.patient_detail", code=code))


# ---------- administrator: service status against the SLA, models, retraining, log. No identities. ----------
@bp.get("/admin")
@require_role("admin")
def admin():
    db = storage.get_db()
    model = get_model()
    return render_template("admin.html", m=current_app.extensions["metrics"].snapshot(),
                           models=storage.list_models(db), evaluations=storage.list_batch_evaluations(db),
                           training=storage.training_summary(db), audit=storage.list_audit(db),
                           usage=storage.usage_statistics(db, LOW_CONFIDENCE), low_confidence=LOW_CONFIDENCE,
                           n_pending=len(storage.pending_tests(db)),
                           active_version=model.version if model else None)


@bp.post("/admin/retrain")
@require_role("admin")
def admin_retrain():
    model = get_model()
    if model is None:
        abort(503)
    try:
        X, y = model.parse_csv_labelled(_uploaded_file())
        out = retrain(storage.get_db(), model, X, y)
    except InputError as exc:
        flash(exc.message, "error")
        return redirect(url_for("web.admin"))
    _audit("model_retrained", f"{out['version']} on {out['n_train']} cases ({out['n_new']} new, {out['batch']})")
    flash(f"Version {out['version']} trained on {out['n_train']} cases (CV accuracy {out['cv_accuracy']:.3f}). "
          "It is a candidate: activate it to put it in service.", "ok")
    return redirect(url_for("web.admin"))


@bp.post("/admin/models/<version>/activate")
@require_role("admin")
def admin_activate(version):
    if not storage.activate_model(storage.get_db(), version):
        abort(404)
    current_app.extensions["model_cache"]["checked"] = 0.0   # this replica switches now, the others within the refresh interval
    _audit("model_activated", version)
    flash(f"Version {version} is now in service.", "ok")
    return redirect(url_for("web.admin"))
