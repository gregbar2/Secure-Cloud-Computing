"""Retraining by the administrator, following the test-then-train scheme of WP1.

For a new set of labelled cases:
  1. every stored model version is first evaluated on it (none of them has seen these cases, so the
     versions are compared on the same set);
  2. the cases join the training data;
  3. a new version is trained with the same tasks and hyperparameters; scaler and coefficients are
     recomputed. It is stored as a candidate: the administrator decides whether to activate it.

scikit-learn is imported here only: prediction never needs it.
"""
import time

import numpy as np

from common import storage
from common.inference import InputError, Model

MIN_PER_CLASS = 5   # below this a 5-fold stratified CV is not possible


def evaluate(model: Model, X, y) -> dict:
    from sklearn.metrics import roc_auc_score
    prob = model.predict_proba(X)
    pred = (prob >= model.threshold).astype(int)
    tp = int(((pred == 1) & (y == 1)).sum()); fn = int(((pred == 0) & (y == 1)).sum())
    tn = int(((pred == 0) & (y == 0)).sum()); fp = int(((pred == 1) & (y == 0)).sum())
    return {
        "n": int(len(y)),
        "accuracy": (tp + tn) / len(y),
        "sensitivity": tp / (tp + fn) if tp + fn else None,
        "specificity": tn / (tn + fp) if tn + fp else None,
        "roc_auc": float(roc_auc_score(y, prob)) if len(set(y.tolist())) == 2 else None,
    }


def next_version(existing) -> str:
    numbers = [int(v[1:]) for v in existing if v[:1] == "v" and v[1:].isdigit()]
    return f"v{max(numbers, default=0) + 1}"


def retrain(db, active: Model, X_new, y_new) -> dict:
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold, cross_val_score
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler

    X_old, y_old = storage.training_data(db)
    if not X_old:
        raise InputError("the training data is empty: load the development set first (see README, 'load-training')")

    X = np.vstack([np.asarray(X_old, dtype=float), X_new])
    y = np.concatenate([np.asarray(y_old, dtype=int), y_new])
    if min(int((y == 0).sum()), int((y == 1).sum())) < MIN_PER_CLASS:
        raise InputError(f"at least {MIN_PER_CLASS} cases per class are needed to retrain")

    versions = [m["version"] for m in storage.list_models(db)]
    batch = "batch-" + time.strftime("%Y%m%d-%H%M%S")

    # 1. test: all versions on the same new cases, before anyone trains on them
    evaluations = {}
    for v in versions:
        evaluations[v] = evaluate(Model(storage.get_model_body(db, v)), X_new, y_new)
        storage.add_batch_evaluation(db, batch, v, evaluations[v])

    # 2. then train: the new cases join the training data
    storage.add_training_cases(db, X_new, y_new, batch)

    # 3. same tasks and hyperparameters; scaler and coefficients are recomputed
    params = active.body["model"]
    make = lambda: Pipeline([("scaler", StandardScaler()),
                             ("clf", LogisticRegression(C=params["C"], max_iter=params["max_iter"]))])
    seed = active.body.get("training_data", {}).get("seed", 42)
    cv = cross_val_score(make(), X, y, scoring="accuracy",
                         cv=StratifiedKFold(n_splits=5, shuffle=True, random_state=seed))
    fitted = make().fit(X, y)
    scaler, clf = fitted.named_steps["scaler"], fitted.named_steps["clf"]

    version = next_version(versions)
    body = dict(active.body)
    body.update({
        "model_version": version,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": {**params, "coef": [float(v) for v in clf.coef_[0]], "intercept": float(clf.intercept_[0])},
        "scaler": {"type": "StandardScaler", "mean": [float(v) for v in scaler.mean_],
                   "scale": [float(v) for v in scaler.scale_]},
        "training_data": {"set": f"all training cases up to {batch}", "n_subjects": int(len(y)), "seed": seed},
        "evaluation_data": {"set": "next set of new cases (not yet available)"},
        "metrics": {"cv_accuracy": float(cv.mean()), "cv_accuracy_std": float(cv.std())},
        "retrained_from": active.version,
    })
    Model(body)   # refuse to store a model the app could not load
    storage.add_model(db, body, active=False, n_train=int(len(y)), cv_accuracy=float(cv.mean()))
    return {"batch": batch, "version": version, "n_new": int(len(y_new)), "n_train": int(len(y)),
            "cv_accuracy": float(cv.mean()), "evaluations": evaluations}
