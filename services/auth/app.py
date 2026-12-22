"""Access service (WP3): login, logout and the creation of the first users.

It is the only service that checks passwords and issues tokens. The other services verify the tokens
on their own with the shared SECRET_KEY, without calling this one.
"""
import logging

import click
from flask import Flask, current_app, flash, jsonify, make_response, redirect, render_template, request
from werkzeug.exceptions import HTTPException

from common import storage
from common.config import load_config
from common.security import (COOKIE, MIN_PASSWORD_LENGTH, create_token, current_user, hash_password,
                             role_label, set_token_cookie, verify_password)

log = logging.getLogger("auth")
HOME = {"patient": "/patient", "neurologist": "/neurologist", "admin": "/admin"}   # pages of the panels service


def _home_of(role: str) -> str:
    return current_app.config["PANELS_URL"].rstrip("/") + HOME[role]


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.jinja_env.filters["role_label"] = role_label   # "neurologist" is shown as "doctor"
    app.config.update(load_config())
    app.config.update(overrides or {})
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_COOKIE_SECURE=app.config["COOKIE_SECURE"])
    if app.config.get("SECRET_KEY_IS_EPHEMERAL") and not app.config.get("TESTING"):
        log.warning("SECRET_KEY is not set: using a random key, logins end when the app restarts")

    if app.config["DB_INIT"]:
        storage.init_db(app.config["DATABASE_URL"])
    app.teardown_appcontext(storage.close_db)

    @app.context_processor
    def _inject_user():
        return {"user": current_user(), "logout_url": "/logout"}

    # ---------- probes ----------
    @app.get("/health")
    def health():
        """Liveness: the process answers."""
        return jsonify(status="ok")

    @app.get("/ready")
    def ready():
        """Readiness: the database (users) answers."""
        try:
            storage.get_db().execute("SELECT 1")
        except Exception:
            return jsonify(status="not ready"), 503
        return jsonify(status="ready")

    # ---------- login for people (web pages) ----------
    @app.get("/")
    def index():
        return redirect("/login")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            user = current_user()
            if user and user["role"] in HOME:
                return redirect(_home_of(user["role"]))   # already logged in
            return render_template("login.html")
        username, password = request.form.get("username", ""), request.form.get("password", "")
        db = storage.get_db()
        user = storage.get_user_by_username(db, username)
        if not verify_password(user["password_hash"] if user else None, password):
            storage.audit(db, username[:64], "-", "login_failed", "web")
            flash("Wrong username or password.", "error")
            return render_template("login.html"), 401
        storage.audit(db, user["username"], user["role"], "login", "web")
        return set_token_cookie(redirect(_home_of(user["role"])), create_token(user))

    @app.post("/logout")
    def logout():
        response = make_response(redirect("/login"))
        response.delete_cookie(COOKIE)
        return response

    # ---------- login for programs (JSON API, used by wrk in WP5) ----------
    @app.post("/api/login")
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

    # ---------- first setup ----------
    @app.cli.command("create-user")
    @click.argument("role", type=click.Choice(["neurologist", "admin"]))
    @click.argument("username")
    @click.password_option()
    def create_user(role, username, password):
        """Create a doctor (role: neurologist) or an administrator. Patients are registered by their doctor."""
        if len(password) < MIN_PASSWORD_LENGTH:
            raise click.ClickException(f"the password must have at least {MIN_PASSWORD_LENGTH} characters")
        db = storage.get_db()
        if storage.get_user_by_username(db, username):
            raise click.ClickException("this username already exists")
        storage.create_user(db, username, hash_password(password), role)
        storage.audit(db, "cli", "-", "user_created", f"{role} {username}")
        click.echo(f"created {role} '{username}'")

    # ---------- headers and errors ----------
    @app.after_request
    def _headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    def wants_json() -> bool:
        return request.path.startswith("/api") or request.path in ("/health", "/ready")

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
