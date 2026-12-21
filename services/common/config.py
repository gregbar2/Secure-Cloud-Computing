"""Configuration: everything comes from environment variables (no secrets in the code or in the image)."""
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # services/common/config.py -> project root

# Service Level Agreement targets (WP0)
SLA_RESPONSE_TIME_S = 1.0      # 99th percentile
SLA_RELIABILITY = 0.995        # share of requests served without server errors


def load_config() -> dict:
    secret = os.environ.get("SECRET_KEY")
    return {
        # Signs the access tokens. All replicas must share the same key.
        # Without it a random key is generated: fine in local development only.
        "SECRET_KEY": secret or secrets.token_hex(32),
        "SECRET_KEY_IS_EPHEMERAL": secret is None,
        # Address of the PostgreSQL database, password included: postgresql://user:password@host:5432/name
        # No default: a password must not be written in the code.
        "DATABASE_URL": os.environ.get("DATABASE_URL"),
        # 1: the service creates the tables at startup (WP3, tests). 0: the tables already exist,
        # created by the db-setup Job, and the service connects with a user that cannot create them (WP4).
        "DB_INIT": os.environ.get("DB_INIT", "1") == "1",
        "MODEL_PATH": os.environ.get("MODEL_PATH", str(ROOT / "model" / "model.json")),
        "TOKEN_TTL_MINUTES": int(os.environ.get("TOKEN_TTL_MINUTES", "60")),
        # Set to 1 when the app is served over HTTPS (behind NGINX in WP4).
        "COOKIE_SECURE": os.environ.get("COOKIE_SECURE", "0") == "1",
        # How often a replica checks whether the administrator activated a new model.
        "MODEL_REFRESH_SECONDS": float(os.environ.get("MODEL_REFRESH_SECONDS", "15")),
        "MAX_CONTENT_LENGTH": 2 * 1024 * 1024,   # uploads larger than 2 MB are rejected (413)
        # Public addresses of the services, used for the redirects between them (WP3).
        "AUTH_URL": os.environ.get("AUTH_URL", "http://127.0.0.1:8002"),
        "PANELS_URL": os.environ.get("PANELS_URL", "http://127.0.0.1:8000"),
        # Address of the prediction service, called by the panels (WP3).
        "PREDICTION_URL": os.environ.get("PREDICTION_URL", "http://127.0.0.1:8001"),
        "PREDICTION_TIMEOUT_SECONDS": float(os.environ.get("PREDICTION_TIMEOUT_SECONDS", "3")),
    }
