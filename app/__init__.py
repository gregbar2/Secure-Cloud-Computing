"""Web app of the Alzheimer screening service (WP2). Entry point: create_app()."""
import logging
import time

from flask import Flask, current_app, g, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from . import storage
from .config import load_config
from .inference import InputError, Model
from .metrics import Metrics

log = logging.getLogger("app")


def get_model():
    """The active model, kept in memory. The database is asked only every MODEL_REFRESH_SECONDS
    whether the administrator activated another version: never a file read per request."""
    cache = current_app.extensions["model_cache"]
    if cache["model"] is None or time.monotonic() - cache["checked"] > current_app.config["MODEL_REFRESH_SECONDS"]:
        db = storage.get_db()
        version = storage.active_model_version(db)
        if version and (cache["model"] is None or cache["model"].version != version):
            cache["model"] = Model(storage.get_model_body(db, version))
            log.info("model %s loaded", version)
        cache["checked"] = time.monotonic()
    return cache["model"]


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(load_config())
    app.config.update(overrides or {})
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_COOKIE_SECURE=app.config["COOKIE_SECURE"])
    if app.config.get("SECRET_KEY_IS_EPHEMERAL") and not app.config.get("TESTING"):
        log.warning("SECRET_KEY is not set: using a random key, logins end when the app restarts")

    app.extensions["metrics"] = Metrics()
    app.extensions["model_cache"] = {"model": None, "checked": 0.0}

    # Database schema and first model: version v1 comes from the file exported by WP1.
    storage.init_db(app.config["DATABASE_PATH"])
    db = storage.connect(app.config["DATABASE_PATH"])
    try:
        if storage.active_model_version(db) is None:
            try:
                first = Model.from_file(app.config["MODEL_PATH"])
                storage.add_model(db, first.body, active=True,
                                  n_train=first.body.get("training_data", {}).get("n_subjects"),
                                  cv_accuracy=first.body.get("metrics", {}).get("cv_accuracy"))
            except (OSError, ValueError) as exc:
                log.error("no model available: %s", exc)   # /ready answers 503 until there is one
    finally:
        db.close()
    with app.app_context():
        get_model()          # loaded once, at startup
        storage.close_db()
    app.teardown_appcontext(storage.close_db)

    from .api import bp as api_bp
    from .cli import register_cli
    from .web import bp as web_bp
    app.register_blueprint(api_bp)
    app.register_blueprint(web_bp)
    register_cli(app)

    @app.before_request
    def _start_timer():
        g.t0 = time.perf_counter()

    @app.after_request
    def _finish(response):
        app.extensions["metrics"].record(request.path, response.status_code, time.perf_counter() - g.get("t0", time.perf_counter()))
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        if not request.path.startswith("/static"):
            response.headers.setdefault("Cache-Control", "no-store")   # health data must not stay in caches
        return response

    def wants_json() -> bool:
        return request.path.startswith("/api") or request.path in ("/health", "/ready")

    @app.errorhandler(InputError)
    def _input_error(exc):
        return jsonify(error={"code": "invalid_input", "message": exc.message, "details": exc.details}), 422

    @app.errorhandler(HTTPException)
    def _http_error(exc):
        if wants_json():
            return jsonify(error={"code": exc.name.lower().replace(" ", "_"), "message": exc.description}), exc.code
        return render_template("error.html", code=exc.code, message=exc.description), exc.code

    @app.errorhandler(Exception)
    def _unexpected(exc):
        log.exception("unhandled error")   # details go to the log, never to the client
        if wants_json():
            return jsonify(error={"code": "internal_error", "message": "unexpected error"}), 500
        return render_template("error.html", code=500, message="Unexpected error."), 500

    return app
