# Prediction service. Build from the repository root:
#   docker build -f docker/prediction.Dockerfile -t scc-prediction:1.1 .
FROM python:3.13-slim

# No .pyc files in the image; log lines reach `docker logs` as soon as they are written.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Security updates of the system packages released after the base image was built.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app/services

# Libraries first: this layer is rebuilt only when requirements.txt changes.
# pip is needed only to install them: once done it is removed, together with the libraries bundled
# inside it, so the running image carries no package installer.
COPY services/prediction/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt \
    && pip uninstall -y pip setuptools

# Then the code: the part shared by the three services and this service alone.
COPY services/common ./common
COPY services/prediction ./prediction

# The model exported by WP1: registered as version v1 when the database has no model yet.
COPY model/model.json /app/model/model.json

# The process does not run as root.
RUN useradd --system --no-create-home --uid 10001 app
USER 10001

EXPOSE 8001

# The container is healthy when /ready answers 200 (the database answers, the model is loaded).
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/ready', timeout=2)"]

# One process with four threads: enough for one container, replicas are added by running more containers.
CMD ["gunicorn", "--bind", "0.0.0.0:8001", "--workers", "1", "--threads", "4", "prediction.app:create_app()"]
