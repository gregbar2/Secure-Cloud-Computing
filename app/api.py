"""JSON API: health probes, login, prediction, service metrics."""
from flask import Blueprint, current_app, jsonify, request

from . import get_model, storage
from .security import create_token, current_user, require_role, verify_password

bp = Blueprint("api", __name__)


@bp.get("/health")
def health():
    """Liveness: the process answers."""
    return jsonify(status="ok")


@bp.get("/ready")
def ready():
    """Readiness: the model is loaded and the database answers, so requests can be served."""
    try:
        model = get_model()
        storage.get_db().execute("SELECT 1")
    except Exception:
        model = None
    if model is None:
        return jsonify(status="not ready"), 503
    return jsonify(status="ready", model_version=model.version)


@bp.post("/api/login")
def api_login():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("username"), str) or not isinstance(body.get("password"), str):
        return jsonify(error={"code": "invalid_input", "message": "send JSON with 'username' and 'password'"}), 422
    db = storage.get_db()
    user = storage.get_user_by_username(db, body["username"])
    if not verify_password(user["password_hash"] if user else None, body["password"]):
        storage.audit(db, body["username"][:64], "-", "login_failed", "api")
        return jsonify(error={"code": "unauthorized", "message": "wrong username or password"}), 401
    storage.audit(db, user["username"], user["role"], "login", "api")
    return jsonify(access_token=create_token(user), token_type="Bearer",
                   expires_in=current_app.config["TOKEN_TTL_MINUTES"] * 60, role=user["role"])


@bp.post("/api/predict")
@require_role("neurologist", api=True)
def predict():
    """Pure inference on the features of one subject. Nothing is stored and no identity is involved."""
    if not request.is_json:
        return jsonify(error={"code": "unsupported_media_type", "message": "Content-Type must be application/json"}), 415
    model = get_model()
    if model is None:
        return jsonify(error={"code": "not_ready", "message": "no model is loaded"}), 503
    features = model.parse_json(request.get_data())   # InputError -> 422
    result = model.predict_one(features)
    return jsonify(outcome=result["outcome"], label=result["label"],
                   confidence=round(result["confidence"], 4), model_version=result["model_version"])


@bp.get("/api/metrics")
@require_role("admin", api=True)
def metrics():
    return jsonify(current_app.extensions["metrics"].snapshot())


@bp.get("/api/me")
@require_role("patient", "neurologist", "admin", api=True)
def me():
    user = current_user()
    return jsonify(username=user["username"], role=user["role"])
