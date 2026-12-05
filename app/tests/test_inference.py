"""Issue 2.2: the model loaded from model.json gives the same probabilities as scikit-learn."""
import csv
import time
from pathlib import Path

import numpy as np
import pytest

from app.inference import InputError, Model

from .conftest import ROOT, synthetic_cases, to_csv

TOLERANCE = 1e-9   # declared numerical tolerance on the probabilities
HOLDOUT = ROOT / "model" / "holdout_set.csv"


def sklearn_pipeline(body):
    """The scikit-learn model rebuilt from the saved parameters."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    scaler = StandardScaler()
    scaler.mean_, scaler.scale_ = np.array(body["scaler"]["mean"]), np.array(body["scaler"]["scale"])
    clf = LogisticRegression()
    clf.coef_, clf.intercept_, clf.classes_ = np.array([body["model"]["coef"]]), np.array([body["model"]["intercept"]]), np.array([0, 1])
    return lambda X: clf.predict_proba(scaler.transform(X))[:, 1]


def test_same_probabilities_as_sklearn(model_body):
    model = Model(model_body)
    if HOLDOUT.exists():   # the real hold-out set, when it is available locally (it is not in the repository)
        with open(HOLDOUT, newline="") as f:
            X = np.array([[float(r[c]) for c in model.columns] for r in csv.DictReader(f)])
    else:
        X, _ = synthetic_cases(model_body, 200)
    assert np.abs(model.predict_proba(X) - sklearn_pipeline(model_body)(X)).max() <= TOLERANCE


def test_outcome_and_confidence(model_body):
    model = Model(model_body)
    X, _ = synthetic_cases(model_body, 50, seed=1)
    for row in X:
        r = model.predict_one(dict(zip(model.columns, row)))
        assert r["outcome"] == ("positive" if r["prob_p"] >= 0.5 else "negative")
        assert 0.5 <= r["confidence"] <= 1.0
        assert r["confidence"] == pytest.approx(max(r["prob_p"], 1 - r["prob_p"]))
        assert r["model_version"] == "v1"


def test_invalid_model_file_is_refused(model_body):
    broken = dict(model_body, input_columns=model_body["input_columns"][:-1])
    with pytest.raises(ValueError):
        Model(broken)


def test_csv_row_ignores_other_columns_but_requires_all_features(model_body):
    model = Model(model_body)
    X, _ = synthetic_cases(model_body, 2)
    assert len(model.parse_csv_row(to_csv(model_body, X[:1]))) == len(model.columns)
    with pytest.raises(InputError):
        model.parse_csv_row(to_csv(model_body, X))            # two rows
    with pytest.raises(InputError):
        model.parse_csv_row(b"ID,air_time9\nid_1,3.0\n")      # features missing
    with pytest.raises(InputError):
        model.parse_csv_row(to_csv(model_body, X[:1]).replace(repr(float(X[0][0])).encode(), b"abc"))


def test_prediction_time(model_body):
    """Issue 2.6: indicative time of one prediction, to compare with the 1 s limit of the SLA."""
    model = Model(model_body)
    features = dict(zip(model.columns, synthetic_cases(model_body, 1)[0][0]))
    t0 = time.perf_counter()
    for _ in range(1000):
        model.predict_one(features)
    per_call = (time.perf_counter() - t0) / 1000
    print(f"\none prediction: {per_call * 1e6:.0f} microseconds")
    assert per_call < 0.01
