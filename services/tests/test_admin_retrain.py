"""Administrator (panels service): service status against the SLA and retraining (test-then-train)."""
import io

from common import storage

from .conftest import api_token, login, register_patient, send_test, synthetic_cases, to_csv


def seed_training(services, model_body, n=120):
    X, y = synthetic_cases(model_body, n, seed=10)
    with services.panels.app_context():
        storage.add_training_cases(storage.get_db(), X, y, "development")


def upload(c, model_body, n=40, seed=11):
    X, y = synthetic_cases(model_body, n, seed=seed)
    return c.post("/admin/retrain", data={"file": (io.BytesIO(to_csv(model_body, X, y)), "new.csv")},
                  content_type="multipart/form-data", follow_redirects=True)


def test_metrics_against_sla(services):
    admin = login(services, "admin1")
    for _ in range(20):
        admin.get("/admin")
        admin.get("/health")                       # probes are not counted
    m = admin.get("/api/metrics", headers=api_token(services, "admin1")).get_json()
    assert m["requests"] >= 20 and m["server_errors"] == 0
    assert m["reliability"] == 1.0 and m["reliability_ok"] is True
    assert m["response_time_p99_s"] < 1.0 and m["response_time_ok"] is True
    page = admin.get("/admin").data
    assert b"within SLA" in page and b"99th percentile" in page
    assert services.panels.test_client().get("/api/metrics", headers=api_token(services, "neuro1")).status_code == 403


def test_server_errors_lower_reliability(services):
    metrics = services.panels.extensions["metrics"]
    for status in [200] * 9 + [500]:
        metrics.record("/neurologist", status, 0.01)
    snap = metrics.snapshot()
    assert snap["reliability"] == 0.9 and snap["reliability_ok"] is False


def test_retrain_needs_training_data(services, model_body):
    r = upload(login(services, "admin1"), model_body)
    assert b"training data is empty" in r.data
    with services.panels.app_context():
        assert [m["version"] for m in storage.list_models(storage.get_db())] == ["v1"]


def test_retrain_evaluates_first_then_trains_a_candidate(services, model_body):
    seed_training(services, model_body)
    admin = login(services, "admin1")
    r = upload(admin, model_body)
    assert b"Version v2 trained on 160 cases" in r.data
    with services.panels.app_context():
        db = storage.get_db()
        models = {m["version"]: m for m in storage.list_models(db)}
        assert models["v1"]["active"] == 1 and models["v2"]["active"] == 0    # a candidate, not yet in service
        evaluations = storage.list_batch_evaluations(db)
        assert [(e["model_version"], e["n"]) for e in evaluations] == [("v1", 40)]   # only v1 was tested on these cases
        body = storage.get_model_body(db, "v2")
        assert body["input_columns"] == model_body["input_columns"] and body["model"]["C"] == model_body["model"]["C"]
        assert body["model"]["coef"] != model_body["model"]["coef"] and body["training_data"]["n_subjects"] == 160
    assert services.prediction.test_client().get("/ready").get_json()["model_version"] == "v1"

    # second set of new cases: v1 and v2 are compared on the same set, as WP1 requires
    upload(admin, model_body, seed=12)
    with services.panels.app_context():
        latest = list(storage.list_batch_evaluations(storage.get_db()))[:2]
        assert {e["model_version"] for e in latest} == {"v1", "v2"} and len({e["batch"] for e in latest}) == 1


def test_activation_switches_the_model_of_the_prediction_service(services, model_body):
    """The administrator activates v2 in the panels; the prediction service serves it at its next check."""
    seed_training(services, model_body)
    admin = login(services, "admin1")
    upload(admin, model_body)
    r = admin.post("/admin/models/v2/activate", follow_redirects=True)
    assert b"Version v2 is now in service" in r.data
    prediction = services.prediction.test_client()
    assert prediction.get("/ready").get_json()["model_version"] == "v2"
    features = dict(zip(model_body["input_columns"], map(float, synthetic_cases(model_body, 1)[0][0])))
    r = prediction.post("/api/predict", json={"features": features}, headers=api_token(services, "neuro1"))
    assert r.get_json()["model_version"] == "v2"
    assert admin.post("/admin/models/v9/activate").status_code == 404


def test_invalid_retraining_file(services, model_body):
    seed_training(services, model_body)
    admin = login(services, "admin1")
    X, _ = synthetic_cases(model_body, 3)
    r = admin.post("/admin/retrain", data={"file": (io.BytesIO(to_csv(model_body, X)), "x.csv")},   # no 'class' column
                   content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200 and b"must be P or H" in r.data


def test_only_admin_can_retrain(services, model_body):
    assert upload(login(services, "neuro1"), model_body).status_code == 403


def test_usage_statistics_help_decide_when_to_retrain(services, model_body):
    admin = login(services, "admin1")
    assert b"No test has been classified yet" in admin.get("/admin").data
    neuro, code = register_patient(services)
    for seed in range(6):
        send_test(neuro, code, model_body, seed=seed)
    with services.panels.app_context():
        (u,) = storage.usage_statistics(storage.get_db(), 0.65)
    assert (u["model_version"], u["n"]) == ("v1", 6)
    assert 0 <= u["n_positive"] <= 6 and 0 <= u["n_low_confidence"] <= 6 and 0.5 <= u["mean_confidence"] <= 1
    page = admin.get("/admin").data
    assert b"Use of the model" in page and b"v1 (in service)" in page and b"0 tests received and waiting" in page
    assert b"Maria Rossi" not in page
