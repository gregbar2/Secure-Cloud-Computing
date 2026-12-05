# Web app (WP2)

Flask application that serves the WP1 model (`model/model.json`) with three panels:

| Role | What they can do |
| --- | --- |
| Patient | See their own tests and, once the neurologist has returned it, the outcome only (positive / negative). |
| Neurologist | Register patients, send the features of a test to the model, see outcome, confidence and the measured features of their own patients, return a result to the patient. |
| Administrator | See the service status against the SLA, retrain the model with new cases, put a version in service, read the operations log. Never sees identities. |

All commands are run from the repository root.

## Run it locally from scratch

Requires Python 3.12 or later. Run the commands one at a time.

Create the environment and install the dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r app/requirements-dev.txt
```

Set the key that signs the login tokens. It must be set again in every new terminal, and it stays out
of the repository:

```bash
export SECRET_KEY=$(python -c "import secrets; print(secrets.token_hex(32))")
```

Create the first users. The password is asked twice and must have at least 8 characters:

```bash
python3 -m flask --app app create-user neurologist neuro1
python3 -m flask --app app create-user admin admin1
```

Put `model.json`, `dev_set.csv` and `holdout_set.csv` (produced by the WP1 notebook) in `model/`, then
load the data the v1 model was trained on. It is needed for retraining:

```bash
python3 -m flask --app app load-training model/dev_set.csv
```

Start the app:

```bash
python3 -m flask --app app run --port 8000
```

The `.venv` folder cannot be moved: if the project folder changes place, delete `.venv` and create it again.

Open <http://127.0.0.1:8000> and log in.

1. As `neuro1`: register a patient, open it, upload a CSV file with **one row** of features
   (for example one row of `holdout_set.csv`, header included). The page shows outcome and confidence.
2. Press "Return this result to the patient", log out, log in as the patient: the outcome is visible.
3. As `admin1`: upload `holdout_set.csv` under "Retrain with new cases". Version v1 is evaluated on
   those cases (accuracy 71.2%, as in the WP1 report), then v2 is trained and listed as a candidate.

The database is created in `instance/app.db`. Delete that file to start again.

A test is stored as soon as it is uploaded and classified right after. If the classification fails, the test
stays stored and is classified when the neurologist reopens the patient page, or with
`flask --app app classify-pending`.

## Tests

```bash
python -m pytest app/tests -s
```

The tests use invented data. If `model/holdout_set.csv` exists, the comparison with scikit-learn
also runs on the real hold-out set. `-s` prints the measured time of one prediction.

## Configuration (environment variables)

| Variable | Default | Meaning |
| --- | --- | --- |
| `SECRET_KEY` | random at each start | Signs the tokens. Must be set, and equal on all replicas. |
| `DATABASE_PATH` | `instance/app.db` | SQLite file. |
| `MODEL_PATH` | `model/model.json` | Model loaded as v1 when the database has no model yet. |
| `TOKEN_TTL_MINUTES` | `60` | Duration of a login. |
| `COOKIE_SECURE` | `0` | Set to `1` when served over HTTPS. |
| `MODEL_REFRESH_SECONDS` | `15` | How often a replica checks for a newly activated model. |


