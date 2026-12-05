"""Issue 2.3: prediction and health endpoints; invalid input gives a clear 4xx, never a 500."""
import json

import pytest

from .conftest import api_token, synthetic_cases


@pytest.fixture()
def auth(client):
    return api_token(client, "neuro1")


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
    from app import create_app
    app = create_app({"TESTING": True, "DATABASE_PATH": str(tmp_path / "x.db"), "MODEL_PATH": str(tmp_path / "missing.json")})
    c = app.test_client()
    assert c.get("/health").status_code == 200      # alive
    assert c.get("/ready").status_code == 503       # but not able to serve


def test_predict(client, auth, features):
    r = post(client, auth, {"features": features})
    assert r.status_code == 200
    body = r.get_json()
    assert set(body) == {"outcome", "label", "confidence", "model_version"}
    assert body["outcome"] in ("positive", "negative") and 0.5 <= body["confidence"] <= 1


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


def test_unexpected_error_is_a_generic_500(app, client, auth, features, monkeypatch):
    """A bug must not leak details to the client."""
    from app.inference import Model
    monkeypatch.setattr(Model, "predict_one", lambda *a: 1 / 0)
    app.config["PROPAGATE_EXCEPTIONS"] = False
    r = post(client, auth, {"features": features})
    assert r.status_code == 500 and r.get_json() == {"error": {"code": "internal_error", "message": "unexpected error"}}
