"""The panels call the prediction service over real HTTP, on a local port (no test client in between)."""
import io
import threading

import pytest
from werkzeug.serving import make_server

from auth.app import create_app as create_auth
from common import storage
from common.security import hash_password
from panels.app import create_app as create_panels
from prediction.app import create_app as create_prediction

from .conftest import PASSWORD, config, synthetic_cases, to_csv


@pytest.fixture()
def running_prediction(tmp_path):
    """The prediction service on a free local port, in a thread. Yields a function to build the other two."""
    servers = []

    def start(key):
        app = create_prediction(config(tmp_path, SECRET_KEY=key))
        server = make_server("127.0.0.1", 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for s in servers:
        s.shutdown()


def upload_one_test(tmp_path, model_body, prediction_url, key):
    cfg = config(tmp_path, PREDICTION_URL=prediction_url, SECRET_KEY=key)
    create_prediction(cfg)       # registers v1 in the database (the panels need it to read the CSV)
    auth, panels = create_auth(cfg), create_panels(cfg)
    with auth.app_context():
        storage.create_user(storage.get_db(), "neuro1", hash_password(PASSWORD), "neurologist")
    a = auth.test_client()
    a.post("/login", data={"username": "neuro1", "password": PASSWORD})
    c = panels.test_client()
    c.set_cookie("access_token", a.get_cookie("access_token").value)
    code = c.post("/neurologist/patients", data={"full_name": "Maria Rossi", "username": "mrossi",
                                                 "password": PASSWORD}).headers["Location"].rsplit("/", 1)[1]
    X, _ = synthetic_cases(model_body, 1)
    page = c.post(f"/neurologist/patients/{code}/tests", data={"file": (io.BytesIO(to_csv(model_body, X)), "t.csv")},
                  content_type="multipart/form-data", follow_redirects=True).data
    with panels.app_context():
        return page, storage.pending_tests(storage.get_db())


KEY = "shared-key-shared-key-shared-key-123"


def test_classification_over_http(tmp_path, model_body, running_prediction):
    page, pending = upload_one_test(tmp_path, model_body, running_prediction(KEY), KEY)
    assert b"Result: " in page and pending == []


def test_different_keys_leave_the_test_pending(tmp_path, model_body, running_prediction):
    """Services started with different SECRET_KEYs: the prediction service refuses the call (401)
    and the test stays stored, to be classified later."""
    page, pending = upload_one_test(tmp_path, model_body, running_prediction("another-key-another-key-another-1"), KEY)
    assert b"could not be classified now" in page and len(pending) == 1


def test_prediction_service_unreachable(tmp_path, model_body):
    page, pending = upload_one_test(tmp_path, model_body, "http://127.0.0.1:9", KEY)   # nothing listens there
    assert b"could not be classified now" in page and len(pending) == 1
