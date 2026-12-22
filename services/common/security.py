"""Authentication and role-based access.

Stateless: the server keeps no session. After login the client holds a signed token (JWT, HS256)
with the user's id and role; any replica can verify it with the shared SECRET_KEY.
Passwords are stored only as salted hashes (scrypt, via Werkzeug).
"""
from datetime import datetime, timedelta, timezone
from functools import wraps

import jwt
from flask import current_app, g, jsonify, redirect, render_template, request
from werkzeug.security import check_password_hash, generate_password_hash

COOKIE = "access_token"
ROLES = ("patient", "neurologist", "admin", "service")   # "service": calls between services, never a user
MIN_PASSWORD_LENGTH = 8
# How each role is shown in the pages. The internal name stays "neurologist" (database, routes,
# tokens); users see "doctor", the general practitioner who follows the patient.
ROLE_LABELS = {"patient": "patient", "neurologist": "doctor", "admin": "admin", "service": "service"}


def role_label(role) -> str:
    return ROLE_LABELS.get(role, role)

hash_password = generate_password_hash
# Compared against when the username does not exist, so that a failed login takes the same time
# whether or not the account exists.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


def verify_password(stored_hash, password: str) -> bool:
    return check_password_hash(stored_hash or _DUMMY_HASH, password) and stored_hash is not None


def create_token(user) -> str:
    now = datetime.now(timezone.utc)
    claims = {"sub": str(user["id"]), "username": user["username"], "role": user["role"],
              "code": user["patient_code"], "iat": now,
              "exp": now + timedelta(minutes=current_app.config["TOKEN_TTL_MINUTES"])}
    return jwt.encode(claims, current_app.config["SECRET_KEY"], algorithm="HS256")


def create_service_token(service: str, minutes: int = 5) -> str:
    """Short-lived token with which one service calls another (e.g. panels -> prediction).
    No user account can have this role: the users table accepts only the three user roles."""
    now = datetime.now(timezone.utc)
    claims = {"sub": "0", "username": service, "role": "service", "code": None,
              "iat": now, "exp": now + timedelta(minutes=minutes)}
    return jwt.encode(claims, current_app.config["SECRET_KEY"], algorithm="HS256")


def current_user():
    """Claims of the valid token sent with the request (cookie or Authorization header), or None."""
    if "user" not in g:
        token = request.cookies.get(COOKIE)
        header = request.headers.get("Authorization", "")
        if header.startswith("Bearer "):
            token = header[7:]
        g.user = None
        if token:
            try:
                claims = jwt.decode(token, current_app.config["SECRET_KEY"], algorithms=["HS256"],
                                    options={"require": ["exp", "sub", "role"]})
                if claims["role"] in ROLES:
                    claims["id"] = int(claims["sub"])
                    g.user = claims
            except (jwt.InvalidTokenError, ValueError):
                g.user = None
    return g.user


def require_role(*roles, api: bool = False):
    """Protect a route: 401 without a valid token, 403 with a role that is not allowed."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                if api:
                    return jsonify(error={"code": "unauthorized", "message": "authentication required"}), 401
                return redirect(current_app.config["AUTH_URL"].rstrip("/") + "/login")
            if user["role"] not in roles:
                if api:
                    return jsonify(error={"code": "forbidden", "message": "your role cannot use this endpoint"}), 403
                return render_template("error.html", code=403, message="You are not allowed to see this page."), 403
            return view(*args, **kwargs)
        return wrapped
    return decorator


def set_token_cookie(response, token: str):
    # HttpOnly: scripts cannot read it. SameSite=Strict: other sites cannot make the browser send it.
    response.set_cookie(COOKIE, token, httponly=True, samesite="Strict",
                        secure=current_app.config["COOKIE_SECURE"],
                        max_age=current_app.config["TOKEN_TTL_MINUTES"] * 60)
    return response
