"""Fixtures: the three services built on one temporary database and one shared key.

The tests need a running PostgreSQL: its address is read from TEST_DATABASE_URL or, when that is not set,
from DATABASE_URL, in the form postgresql://user:password@host:5432/name. Each test works in a schema of
its own, created before the test and dropped after it, so the tables of the application are never touched.

The panels call the prediction service through its real API (route, token, JSON body): in most tests
the call goes to the prediction service's test client, so no network is needed. test_services.py also
runs the prediction service on a real local port.
"""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import psycopg
import pytest

from auth.app import create_app as create_auth
from common import storage
from common.security import create_service_token, hash_password
from panels import web as panels_web
from panels.app import create_app as create_panels
from prediction.app import create_app as create_prediction

ROOT = Path(__file__).resolve().parents[2]
MODEL_PATH = ROOT / "model" / "model.json"
PASSWORD = "correct-horse-battery"
KEY = "test-key-test-key-test-key-test-key"


@pytest.fixture(scope="session")
def model_body():
    return json.loads(MODEL_PATH.read_text(encoding="utf-8"))


TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")


def schema_of(tmp_path) -> str:
    """One schema per test: pytest gives every test its own tmp_path."""
    return "test_" + hashlib.sha256(str(tmp_path).encode()).hexdigest()[:16]


def database_url(tmp_path) -> str:
    """The test database, with the schema of this test as the place where tables are created and read."""
    separator = "&" if "?" in TEST_DATABASE_URL else "?"
    return f"{TEST_DATABASE_URL}{separator}options=-csearch_path%3D{schema_of(tmp_path)}"


@pytest.fixture(autouse=True)
def database(tmp_path):
    if not TEST_DATABASE_URL:
        pytest.fail("set TEST_DATABASE_URL (or DATABASE_URL) to the address of a running PostgreSQL", pytrace=False)
    schema = schema_of(tmp_path)
    db = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
    db.execute(f"CREATE SCHEMA {schema}")
    db.close()
    yield
    db = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
    db.execute(f"DROP SCHEMA {schema} CASCADE")
    db.close()


def config(tmp_path, **extra):
    return {"TESTING": True, "DATABASE_URL": database_url(tmp_path), "MODEL_PATH": str(MODEL_PATH),
            "SECRET_KEY": KEY, "MODEL_REFRESH_SECONDS": 0, **extra}


@pytest.fixture()
def services(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    prediction = create_prediction(cfg)        # registers model.json as v1
    auth = create_auth(cfg)
    panels = create_panels(cfg)
    with auth.app_context():
        db = storage.get_db()
        for role, name in (("neurologist", "neuro1"), ("neurologist", "neuro2"), ("admin", "admin1")):
            storage.create_user(db, name, hash_password(PASSWORD), role)

    s = SimpleNamespace(auth=auth, prediction=prediction, panels=panels, prediction_down=False)
    prediction_client = prediction.test_client()

    def predict_via_test_client(features):
        """Same contract as panels.web._predict_remote, through the prediction service's test client."""
        if s.prediction_down:
            raise ConnectionError("prediction service down")
        r = prediction_client.post("/api/predict", json={"features": features},
                                   headers={"Authorization": "Bearer " + create_service_token("panels")})
        if r.status_code != 200:
            raise ConnectionError(f"prediction service answered {r.status_code}")
        return r.get_json()

    monkeypatch.setattr(panels_web, "_predict_remote", predict_via_test_client)
    return s


def login(services, username, password=PASSWORD):
    """Log in on the access service, then use the token cookie on the panels (as a browser does)."""
    a = services.auth.test_client()
    r = a.post("/login", data={"username": username, "password": password})
    assert r.status_code == 302, r.status_code
    c = services.panels.test_client()
    c.set_cookie("access_token", a.get_cookie("access_token").value)
    return c


def api_token(services, username, password=PASSWORD):
    r = services.auth.test_client().post("/api/login", json={"username": username, "password": password})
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


def register_patient(services, neurologist="neuro1", name="Maria Rossi", username="mrossi"):
    c = login(services, neurologist)
    r = c.post("/neurologist/patients", data={"full_name": name, "username": username, "password": PASSWORD})
    assert r.status_code == 302
    return c, r.headers["Location"].rsplit("/", 1)[1]


def send_test(c, code, model_body, seed=0):
    X, _ = synthetic_cases(model_body, 1, seed=seed)
    return c.post(f"/neurologist/patients/{code}/tests", data={"file": (io.BytesIO(to_csv(model_body, X)), "t.csv")},
                  content_type="multipart/form-data", follow_redirects=True)
