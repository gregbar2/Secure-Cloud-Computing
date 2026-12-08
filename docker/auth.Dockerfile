# Access service. Build from the repository root:
#   docker build -f docker/auth.Dockerfile -t scc-auth:1.1 .
FROM python:3.13-slim

# No .pyc files in the image; log lines reach `docker logs` as soon as they are written.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Security updates of the system packages released after the base image was built.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app/services

# Libraries first: this layer is rebuilt only when requirements.txt changes.
# pip is needed only to install them: once done it is removed, together with the libraries bundled
# inside it, so the running image carries no package installer.
COPY services/auth/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt \
    && pip uninstall -y pip setuptools

# Then the code: the part shared by the three services and this service alone.
COPY services/common ./common
COPY services/auth ./auth

# The process does not run as root.
RUN useradd --system --no-create-home --uid 10001 app
USER 10001

EXPOSE 8002

# The container is healthy when /ready answers 200 (the database answers).
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/ready', timeout=2)"]

# One process with four threads: enough for one container, replicas are added by running more containers.
CMD ["gunicorn", "--bind", "0.0.0.0:8002", "--workers", "1", "--threads", "4", "auth.app:create_app()"]
