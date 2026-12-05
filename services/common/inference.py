"""Model loading and inference.

The model is a Logistic Regression exported by the WP1 notebook as model.json (numbers and strings
only: loading it cannot execute code). Inference needs NumPy alone: standardise, linear combination,
sigmoid.
"""
import csv
import io
import json
import math
import re

import numpy as np
from pydantic import BaseModel, ConfigDict, ValidationError


class InputError(ValueError):
    """Invalid input from the client: becomes a 4xx response, never a 500."""

    def __init__(self, message: str, details=None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class PredictRequest(BaseModel):
    # strict: "1.2" (a string) or true are not numbers; NaN and Infinity are rejected
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    features: dict[str, float]


class Model:
    def __init__(self, body: dict):
        try:
            self.version = str(body["model_version"])
            self.columns = list(body["input_columns"])
            self.tasks = [int(t) for t in body["selected_tasks"]]
            self.threshold = float(body["threshold"])
            self.labels = {0: body["label_mapping"]["0"], 1: body["label_mapping"]["1"]}
            self._coef = np.asarray(body["model"]["coef"], dtype=float)
            self._intercept = float(body["model"]["intercept"])
            self._mean = np.asarray(body["scaler"]["mean"], dtype=float)
            self._scale = np.asarray(body["scaler"]["scale"], dtype=float)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"model file is not valid: {exc!r}") from exc
        n = len(self.columns)
        if not (self._coef.shape == self._mean.shape == self._scale.shape == (n,)) or n == 0:
            raise ValueError("model file is not valid: coefficients, scaler and columns differ in length")
        self.body = body

    @classmethod
    def from_file(cls, path) -> "Model":
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    def predict_proba(self, X) -> np.ndarray:
        """Probability of class P for each row of X (columns in the order of self.columns)."""
        X = np.asarray(X, dtype=float)
        z = ((X - self._mean) / self._scale) @ self._coef + self._intercept
        return 1.0 / (1.0 + np.exp(-z))

    def predict_one(self, features: dict) -> dict:
        prob_p = float(self.predict_proba([[features[c] for c in self.columns]])[0])
        positive = prob_p >= self.threshold
        return {
            "outcome": "positive" if positive else "negative",
            "label": self.labels[1 if positive else 0],
            "confidence": prob_p if positive else 1.0 - prob_p,   # probability of the predicted class
            "prob_p": prob_p,
            "model_version": self.version,
        }

    # ---------- input validation ----------
    def _check_columns(self, features: dict, allow_extra: bool) -> None:
        missing = [c for c in self.columns if c not in features]
        extra = [] if allow_extra else [c for c in features if c not in set(self.columns)]
        if missing or extra:
            raise InputError(
                f"expected exactly the {len(self.columns)} features of the model",
                {"missing_count": len(missing), "missing": missing[:10],
                 "unexpected_count": len(extra), "unexpected": extra[:10]})

    def parse_json(self, raw: bytes) -> dict:
        """Validate the body of POST /api/predict and return {column: float}."""
        try:
            req = PredictRequest.model_validate_json(raw)
        except ValidationError as exc:
            errors = [{"field": ".".join(str(p) for p in e["loc"]), "problem": e["msg"]}
                      for e in exc.errors()[:10]]
            raise InputError("the request body is not valid", {"errors": errors}) from exc
        self._check_columns(req.features, allow_extra=False)
        return req.features

    def parse_csv_row(self, raw: bytes) -> dict:
        """One patient per file, columns named as in the DARWIN dataset. Other columns are ignored."""
        rows = self._read_csv(raw)
        if len(rows) != 1:
            raise InputError(f"the file must contain exactly one row of data, found {len(rows)}")
        return self._row_to_features(rows[0], line=2)

    def parse_csv_labelled(self, raw: bytes):
        """Several labelled cases (column 'class' = P or H): used for retraining."""
        rows = self._read_csv(raw)
        if not rows:
            raise InputError("the file contains no rows of data")
        X, y = [], []
        for i, row in enumerate(rows, start=2):
            label = (row.get("class") or "").strip().upper()
            if label not in ("P", "H"):
                raise InputError(f"line {i}: column 'class' must be P or H")
            feats = self._row_to_features(row, line=i)
            X.append([feats[c] for c in self.columns])
            y.append(1 if label == "P" else 0)
        return np.asarray(X, dtype=float), np.asarray(y, dtype=int)

    @staticmethod
    def _read_csv(raw: bytes) -> list:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InputError("the file is not UTF-8 text") from exc
        try:
            return [r for r in csv.DictReader(io.StringIO(text)) if any((v or "").strip() for v in r.values())]
        except csv.Error as exc:
            raise InputError(f"the file is not a valid CSV: {exc}") from exc

    def _row_to_features(self, row: dict, line: int) -> dict:
        self._check_columns(row, allow_extra=True)
        out = {}
        for c in self.columns:
            try:
                v = float(row[c])
            except (TypeError, ValueError):
                raise InputError(f"line {line}: column '{c}' is not a number") from None
            if not math.isfinite(v):
                raise InputError(f"line {line}: column '{c}' is not a finite number")
            out[c] = v
        return out

    # ---------- presentation ----------
    def features_by_task(self, features: dict) -> dict:
        """{'tasks': [9, 23, ...], 'rows': [(feature_name, [value per task])]} for the neurologist's table."""
        base = lambda c: re.sub(r"\d+$", "", c)
        task = lambda c: int(re.search(r"(\d+)$", c).group(1))
        names = list(dict.fromkeys(base(c) for c in self.columns))
        table = {(base(c), task(c)): features.get(c) for c in self.columns}
        return {"tasks": self.tasks, "rows": [(n, [table.get((n, t)) for t in self.tasks]) for n in names]}
