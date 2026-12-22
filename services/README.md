# Services (WP2, on PostgreSQL for WP3)

The web app that serves the WP1 model (`model/model.json`), divided into three services that follow the
blocks of the logical architecture. Each folder becomes one container image.

| Service | Folder | Port | What it does |
| --- | --- | --- | --- |
| Access | `auth/` | 8002 | Login and logout (pages and `/api/login`), issues the tokens, creates the first users |
| Prediction | `prediction/` | 8001 | `/api/predict`: classifies the features of one subject. Owns the model: registers `model.json` as v1 |
| Panels | `panels/` | 8000 | Patient, doctor and administrator pages; retraining; `/api/metrics` |

`common/` holds the code the three share (configuration, tokens, database, model reading) and goes into
every image.

| Role | What they can do |
| --- | --- |
| Patient | See their own tests and, once the doctor has returned it, the outcome only (positive / negative). |
| Doctor (role `neurologist`) | Register patients, upload a test, see outcome, confidence and the features of their own patients, return a result to the patient. |
| Administrator | See the service status against the SLA, retrain the model, put a version in service, read the operations log. Never sees identities. |

How the services talk to each other:

- The access service is the only one that checks passwords. It signs a token (JWT, HS256); the other two
  verify it on their own with the shared `SECRET_KEY`, without calling the access service.
- The panels ask the prediction service for every classification (`POST /api/predict`), with a short-lived
  token of role `service`. No user account can have that role.
- A test is stored before it is classified. If the prediction service is down or refuses the call, the test
  stays stored and is classified when the doctor reopens the patient page, or with `classify-pending`.
- The three services share one PostgreSQL database, reached through `DATABASE_URL`. Whichever starts first
  creates the tables; the others wait for it and find them ready.

## Run it locally

Requires Python 3.12 or later (the images use 3.13). Commands are run from the **repository root** unless
the step says `services/`.

### 1. Environment (once)

macOS / Linux:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
```

Windows (PowerShell):

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Then, on every system:

```bash
python -m pip install -r services/requirements-dev.txt
```

The `.venv` folder cannot be moved: if the project folder changes place, delete `.venv` and create it again.

### 2. The database

PostgreSQL runs in a container, from the official image. Choose a password and use it in both commands.

```bash
docker run -d --name scc-db \
  -e POSTGRES_DB=scc -e POSTGRES_USER=scc -e POSTGRES_PASSWORD=<password> \
  -p 127.0.0.1:5432:5432 -v scc-db-data:/var/lib/postgresql postgres:18.7
```

In every terminal, before starting a service or the tests (macOS / Linux, then Windows PowerShell):

```bash
export DATABASE_URL=postgresql://scc:<password>@127.0.0.1:5432/scc
```

```powershell
$env:DATABASE_URL = "postgresql://scc:<password>@127.0.0.1:5432/scc"
```

`docker stop scc-db` and `docker start scc-db` stop and restart it; the data stay in the volume.

### 3. One key for all three services

Generate it once and use **the same value** in every terminal. With different keys the services reject
each other's tokens (401) and tests stay waiting to be classified.

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

In every terminal, before starting a service (macOS / Linux, then Windows PowerShell):

```bash
export SECRET_KEY=<the key>
```

```powershell
$env:SECRET_KEY = "<the key>"
```

A running service does not see a key set after it started: stop it and start it again.

### 4. Start the three services, one terminal each, from `services/`

```bash
python -m flask --app prediction.app:create_app run --port 8001
python -m flask --app auth.app:create_app run --port 8002
python -m flask --app panels.app:create_app run --port 8000
```

Start the prediction service first: it registers the v1 model in the database.

### 5. First setup, from `services/`

```bash
python -m flask --app auth.app:create_app create-user neurologist neuro1   # a doctor
python -m flask --app auth.app:create_app create-user admin admin1
python -m flask --app panels.app:create_app load-training ../model/dev_set.csv
```

The password is asked twice and must have at least 8 characters. `load-training` loads the data the v1
model was trained on: it is needed for retraining.

### 6. Try it

Open <http://127.0.0.1:8000> (it sends you to the login page on port 8002).

1. As `neuro1`: register a patient, open it, upload a CSV file with **one row** of features (for example
   the header and one row of `model/holdout_set.csv`). The page shows outcome and confidence.
2. Press "Return this result to the patient", log out, log in as the patient: the outcome is visible.
3. As `admin1`: upload `model/holdout_set.csv` under "Retrain with new cases". Version v1 is evaluated on
   those cases, then v2 is trained and listed as a candidate. Activating it switches the prediction service
   to v2 within `MODEL_REFRESH_SECONDS`.

To see the recovery: stop the prediction service, upload a test (it is saved, not classified), start the
prediction service again and reopen the patient page.

To start again with an empty database: `docker rm -f scc-db`, `docker volume rm scc-db-data`, then step 2.

## Tests

From `services/`:

```bash
python -m pytest tests -s
```

68 tests with invented data. They need the database of step 2 running and `DATABASE_URL` set (or
`TEST_DATABASE_URL`, to use another database). Each test works in a schema of its own, created before the
test and dropped after it, so the tables of the application are not touched. The panels call the
prediction service through its real API, and `test_services.py` also runs it on a real local port, including
the cases of a service that is unreachable or started with another key. If `model/holdout_set.csv` exists,
the comparison with scikit-learn also runs on the real hold-out set. `-s` prints the time of one prediction.

## Configuration (environment variables)

| Variable | Default | Used by | Meaning |
| --- | --- | --- | --- |
| `SECRET_KEY` | random at each start | all | Signs and verifies the tokens. Must be set, and equal everywhere. |
| `DATABASE_URL` | none, required | all | Address of the PostgreSQL database: `postgresql://user:password@host:5432/name`. |
| `MODEL_PATH` | `model/model.json` | prediction | Model registered as v1 when the database has no model yet. |
| `PREDICTION_URL` | `http://127.0.0.1:8001` | panels | Where the prediction service answers. |
| `PREDICTION_TIMEOUT_SECONDS` | `3` | panels | After this time a classification counts as failed and the test stays waiting. |
| `AUTH_URL` | `http://127.0.0.1:8002` | panels | Login page the panels send people to; logout button. |
| `PANELS_URL` | `http://127.0.0.1:8000` | auth | Where people go after logging in. |
| `TOKEN_TTL_MINUTES` | `60` | auth | Duration of a login. |
| `COOKIE_SECURE` | `0` | auth, panels | Set to `1` when served over HTTPS. |
| `MODEL_REFRESH_SECONDS` | `15` | prediction, panels | How often a replica checks for a newly activated model. |

## Known limits, to be handled in WP4

- The database is a single PostgreSQL instance. The redundant storage of WP0 (active-passive, synchronous
  replication) is set up on the cluster.
- Each request opens its own connection to the database. A connection pool is to be evaluated with the load
  tests of WP5.
- The metrics are per replica and in memory; the administrator's panel shows those of the panels replica
  that serves it. Availability and outages need an external monitor.
- HTTPS, request limits per client and login throttling are left to NGINX. In front of NGINX the three
  services will share one address, and `AUTH_URL` / `PANELS_URL` become paths of that address.
