import csv
import io
import json
from pathlib import Path

import numpy as np
import pytest

from app import create_app, storage
from app.security import hash_password

ROOT = Path(__file__).resolve().parents[2]
MODEL_PATH = ROOT / "model" / "model.json"
PASSWORD = "correct-horse-battery"


@pytest.fixture(scope="session")
def model_body():
    return json.loads(MODEL_PATH.read_text(encoding="utf-8"))


@pytest.fixture()
def app(tmp_path):
    app = create_app({"TESTING": True, "DATABASE_PATH": str(tmp_path / "app.db"), "MODEL_PATH": str(MODEL_PATH),
                      "SECRET_KEY": "test-key-test-key-test-key-test-key", "MODEL_REFRESH_SECONDS": 0})
    with app.app_context():
        db = storage.get_db()
        for role, name in (("neurologist", "neuro1"), ("neurologist", "neuro2"), ("admin", "admin1")):
            storage.create_user(db, name, hash_password(PASSWORD), role)
    return app


@pytest.fixture()
def client(app):
    return app.test_client()


def login(app, username, password=PASSWORD):
    c = app.test_client()
    r = c.post("/login", data={"username": username, "password": password})
    assert r.status_code == 302, r.status_code
    return c


def api_token(client, username, password=PASSWORD):
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": "Bearer " + r.get_json()["access_token"]}


def synthetic_cases(body, n, seed=0):
    """Invented subjects (no real data in the tests): labelled by the v1 model plus noise."""
    rng = np.random.default_rng(seed)
    mean, scale = np.array(body["scaler"]["mean"]), np.array(body["scaler"]["scale"])
    X = mean + scale * rng.normal(size=(n, len(mean)))
    z = ((X - mean) / scale) @ np.array(body["model"]["coef"]) + body["model"]["intercept"]
    y = (z + rng.normal(scale=0.5, size=n) > 0).astype(int)
    return X, y


def to_csv(body, X, y=None) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID"] + body["input_columns"] + (["class"] if y is not None else []))
    for i, row in enumerate(X):
        w.writerow([f"id_{i}"] + [repr(float(v)) for v in row] + (["P" if y[i] else "H"] if y is not None else []))
    return buf.getvalue().encode()
