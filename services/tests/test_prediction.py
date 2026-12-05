"""Prediction service: probes and /api/predict; invalid input gives a clear 4xx, never a 500."""
import json
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from prediction.app import create_app as create_prediction

from .conftest import api_token, config, synthetic_cases


@pytest.fixture()
def client(services):
    return services.prediction.test_client()


@pytest.fixture()
def auth(services):
    return api_token(services, "neuro1")


@pytest.fixture()
def features(model_body):
    return dict(zip(model_body["input_columns"], map(float, synthetic_cases(model_body, 1)[0][0])))


def post(client, auth, body, **kw):
    return client.post("/api/predict", data=body if isinstance(body, (str, bytes)) else json.dumps(body),
                       headers=auth, content_type=kw.get("content_type", "application/json"))


def test_health_and_ready(client):
    assert client.get("/health").get_json() == {"status": "ok"}
    r = client.get("/ready")
    assert r.status_code == 200 and r.get_json()["model_version"] == "v1"


def test_not_ready_without_model(tmp_path):
    app = create_prediction(config(tmp_path, MODEL_PATH=str(tmp_path / "missing.json")))
    c = app.test_client()
    assert c.get("/health").status_code == 200      # alive
    assert c.get("/ready").status_code == 503       # but not able to serve


def test_predict(client, auth, features):
    r = post(client, auth, {"features": features})
    assert r.status_code == 200
    body = r.get_json()
    assert set(body) == {"outcome", "label", "confidence", "prob_p", "model_version"}
    assert body["outcome"] in ("positive", "negative") and 0.5 <= body["confidence"] <= 1
    assert body["confidence"] == pytest.approx(max(body["prob_p"], 1 - body["prob_p"]), abs=1e-4)


def test_who_can_ask_for_a_prediction(services, client, features):
    """The neurologist (API, load tests) and the panels service; nobody else."""
    from common.security import create_service_token
    with services.panels.test_request_context():
        service = {"Authorization": "Bearer " + create_service_token("panels")}
    assert post(client, service, {"features": features}).status_code == 200
    assert post(client, api_token(services, "admin1"), {"features": features}).status_code == 403
    assert post(client, {}, {"features": features}).status_code == 401


def test_token_signed_with_another_key_is_rejected(client, features):
    """A service started with a different SECRET_KEY cannot call this one."""
    now = datetime.now(timezone.utc)
    token = jwt.encode({"sub": "0", "username": "panels", "role": "service", "code": None, "iat": now,
                        "exp": now + timedelta(minutes=5)}, "another-key-another-key-another-key", algorithm="HS256")
    assert post(client, {"Authorization": "Bearer " + token}, {"features": features}).status_code == 401


def test_integers_are_accepted_as_numbers(client, auth, features):
    features[next(iter(features))] = 3
    assert post(client, auth, {"features": features}).status_code == 200


@pytest.mark.parametrize("change", [
    lambda f: f.pop(next(iter(f))),                      # one feature missing
    lambda f: f.update(extra_feature=1.0),               # one feature too many
    lambda f: f.update({next(iter(f)): "12.5"}),         # a string, not a number
    lambda f: f.update({next(iter(f)): None}),
    lambda f: f.update({next(iter(f)): True}),
    lambda f: f.update({next(iter(f)): [1.0]}),
])
def test_invalid_features_give_422(client, auth, features, change):
    change(features)
    r = post(client, auth, {"features": features})
    assert r.status_code == 422
    assert r.get_json()["error"]["code"] == "invalid_input"


@pytest.mark.parametrize("raw", [
    "", "not json", "[]", "{}", '{"features": []}', '{"features": {}}', '{"features": {"a": 1}, "other": 2}',
    '{"features": {"air_time9": NaN}}', '{"features": {"air_time9": Infinity}}', '{"features": {"air_time9": 1e999}}',
])
def test_malformed_bodies_give_422(client, auth, raw):
    r = post(client, auth, raw)
    assert r.status_code == 422, raw
    assert "error" in r.get_json()


def test_nan_inside_complete_input_is_rejected(client, auth, features):
    raw = json.dumps({"features": features}).replace(json.dumps(next(iter(features.values()))), "NaN", 1)
    assert post(client, auth, raw).status_code == 422


def test_wrong_content_type_gives_415(client, auth, features):
    assert post(client, auth, json.dumps({"features": features}), content_type="text/plain").status_code == 415


def test_wrong_method_and_unknown_route_are_json_4xx(client, auth):
    assert client.get("/api/predict", headers=auth).status_code == 405
    r = client.get("/api/nothing")
    assert r.status_code == 404 and r.get_json()["error"]["code"] == "not_found"


def test_too_large_body_gives_413(client, auth):
    assert post(client, auth, b"x" * (3 * 1024 * 1024)).status_code == 413


def test_unexpected_error_is_a_generic_500(services, client, auth, features, monkeypatch):
    """A bug must not leak details to the client."""
    from common.inference import Model
    monkeypatch.setattr(Model, "predict_one", lambda *a: 1 / 0)
    services.prediction.config["PROPAGATE_EXCEPTIONS"] = False
    r = post(client, auth, {"features": features})
    assert r.status_code == 500 and r.get_json() == {"error": {"code": "internal_error", "message": "unexpected error"}}
