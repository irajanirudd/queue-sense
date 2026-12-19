"""Lightweight Scikit-learn consultation duration and waiting-time predictor."""

from datetime import datetime, timezone
import numpy as np
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder


CATEGORICAL_COLS = ["doctor_id", "department", "consultation_type", "priority"]
NUMERIC_COLS = ["hour_of_day", "day_of_week"]


class WaitTimePredictor:
    """Predicts consultation durations using RandomForestRegressor with cold-start fallback."""

    def __init__(self, db):
        self.db = db
        self.pipeline = None
        self.model_status = "uninitialized"
        self.mae_minutes = None
        self.sample_count = 0
        self.synthetic_count = 0
        self.last_trained_at = None
        self._completions_since_train = 0

    def train(self, force=False):
        """Train or refresh the RandomForestRegressor from completed consultations."""
        records = self.db.query_docs("consultations")
        valid = [
            r for r in records
            if isinstance(r.get("actual_duration_minutes"), (int, float))
            and r.get("actual_duration_minutes") > 0
        ]
        self.sample_count = len(valid)
        self.synthetic_count = sum(1 for r in valid if r.get("is_synthetic"))

        if self.sample_count < 15:
            self.pipeline = None
            self.model_status = "cold_start_fallback"
            self.mae_minutes = None
            self.last_trained_at = datetime.now(timezone.utc).isoformat()
            self._completions_since_train = 0
            return self.get_metadata()

        X = np.array([
            [
                str(r.get("doctor_id", "unknown")),
                str(r.get("department", "General Medicine")),
                str(r.get("consultation_type", "Walk-in")),
                str(r.get("priority", "Normal")),
                int(r.get("hour_of_day", 10)),
                int(r.get("day_of_week", 0)),
            ]
            for r in valid
        ], dtype=object)
        y = np.array([float(r["actual_duration_minutes"]) for r in valid], dtype=float)

        preprocessor = ColumnTransformer(
            transformers=[
                ("cat", OneHotEncoder(handle_unknown="ignore"), [0, 1, 2, 3]),
                ("num", "passthrough", [4, 5]),
            ]
        )

        # Compute held-out test MAE only when sufficient data is available
        if len(valid) >= 20:
            X_train, X_test, y_train, y_test = train_test_split(
                X, y, test_size=0.2, random_state=42
            )
            eval_pipe = Pipeline([
                ("prep", preprocessor),
                ("reg", RandomForestRegressor(n_estimators=60, max_depth=8, random_state=42)),
            ])
            eval_pipe.fit(X_train, y_train)
            preds = eval_pipe.predict(X_test)
            self.mae_minutes = round(float(mean_absolute_error(y_test, preds)), 2)
        else:
            self.mae_minutes = None

        final_pipe = Pipeline([
            ("prep", preprocessor),
            ("reg", RandomForestRegressor(n_estimators=80, max_depth=8, random_state=42)),
        ])
        final_pipe.fit(X, y)
        self.pipeline = final_pipe
        self.model_status = "trained"
        self.last_trained_at = datetime.now(timezone.utc).isoformat()
        self._completions_since_train = 0
        return self.get_metadata()

    def notify_new_completion(self, retrain_interval=5):
        """Increment counter and retrain automatically when threshold is reached."""
        self._completions_since_train += 1
        if self._completions_since_train >= retrain_interval or self.pipeline is None:
            self.train()

    def predict_duration(self, doctor, visit_type="Walk-in", priority="Normal", dt=None):
        """Predict single consultation duration in minutes."""
        fallback = float(doctor.get("avg_duration_minutes", 10.0) or 10.0)
        if self.pipeline is None:
            return fallback

        dt = dt or datetime.now(timezone.utc)
        row = np.array([[
            str(doctor.get("id", "unknown")),
            str(doctor.get("department", "General Medicine")),
            str(visit_type or "Walk-in"),
            str(priority or "Normal"),
            int(dt.hour),
            int(dt.weekday()),
        ]], dtype=object)
        try:
            pred = float(self.pipeline.predict(row)[0])
            return max(3.0, round(pred, 1))
        except Exception:
            return fallback

    def get_metadata(self):
        """Return honest model status and metrics without fabricating accuracy."""
        return {
            "model_type": "RandomForestRegressor",
            "model_status": self.model_status,
            "sample_count": self.sample_count,
            "synthetic_count": self.synthetic_count,
            "mae_minutes": self.mae_minutes,
            "last_trained_at": self.last_trained_at,
        }
