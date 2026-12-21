"""Prediction service (WP3): classifies the features of one subject. Nothing is stored.

It owns the model: at startup it registers model.json as version v1 if the database has no model yet,
then every MODEL_REFRESH_SECONDS it checks which version the administrator put in service.
"""
import logging
import time

from flask import Flask, current_app, jsonify, request
from werkzeug.exceptions import HTTPException

from common import storage
from common.config import load_config
from common.inference import InputError, Model
from common.security import require_role

log = logging.getLogger("prediction")


def get_model():
    """The active model, kept in memory; the database is asked only every MODEL_REFRESH_SECONDS."""
    cache = current_app.extensions["model_cache"]
    if cache["model"] is None or time.monotonic() - cache["checked"] > current_app.config["MODEL_REFRESH_SECONDS"]:
        db = storage.get_db()
        version = storage.active_model_version(db)
        if version and (cache["model"] is None or cache["model"].version != version):
            cache["model"] = Model(storage.get_model_body(db, version))
            log.info("model %s loaded", version)
        cache["checked"] = time.monotonic()
    return cache["model"]


def _register_first_model(app):
    """Version v1 comes from the file exported by WP1, if the database has no model yet."""
    db = storage.connect(app.config["DATABASE_URL"])
    try:
        if storage.active_model_version(db) is None:
            try:
                first = Model.from_file(app.config["MODEL_PATH"])
                storage.add_model(db, first.body, active=True,
                                  n_train=first.body.get("training_data", {}).get("n_subjects"),
                                  cv_accuracy=first.body.get("metrics", {}).get("cv_accuracy"))
            except storage.IntegrityError:
                log.info("the first model was registered by another replica")
            except (OSError, ValueError) as exc:
                log.error("no model available: %s", exc)   # /ready answers 503 until there is one
    finally:
        db.close()


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(load_config())
    app.config.update(overrides or {})
    app.extensions["model_cache"] = {"model": None, "checked": 0.0}

    if app.config["DB_INIT"]:
        storage.init_db(app.config["DATABASE_URL"])
        _register_first_model(app)
    with app.app_context():
        get_model()          # loaded once, at startup
        storage.close_db()
    app.teardown_appcontext(storage.close_db)

    @app.get("/health")
    def health():
        """Liveness: the process answers."""
        return jsonify(status="ok")

    @app.get("/ready")
    def ready():
        """Readiness: the model is loaded and the database answers."""
        try:
            model = get_model()
            storage.get_db().execute("SELECT 1")
        except Exception:
            model = None
        if model is None:
            return jsonify(status="not ready"), 503
        return jsonify(status="ready", model_version=model.version)

    @app.post("/api/predict")
    @require_role("neurologist", "service", api=True)
    def predict():
        if not request.is_json:
            return jsonify(error={"code": "unsupported_media_type", "message": "Content-Type must be application/json"}), 415
        model = get_model()
        if model is None:
            return jsonify(error={"code": "not_ready", "message": "no model is loaded"}), 503
        features = model.parse_json(request.get_data())   # InputError -> 422
        result = model.predict_one(features)
        return jsonify(outcome=result["outcome"], label=result["label"],
                       confidence=round(result["confidence"], 4), prob_p=result["prob_p"],
                       model_version=result["model_version"])

    @app.after_request
    def _headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.errorhandler(InputError)
    def _input_error(exc):
        return jsonify(error={"code": "invalid_input", "message": exc.message, "details": exc.details}), 422

    @app.errorhandler(HTTPException)
    def _http_error(exc):
        return jsonify(error={"code": exc.name.lower().replace(" ", "_"), "message": exc.description}), exc.code

    @app.errorhandler(Exception)
    def _unexpected(exc):
        log.exception("unhandled error")   # details go to the log, never to the client
        return jsonify(error={"code": "internal_error", "message": "unexpected error"}), 500

    return app
