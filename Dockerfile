ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY scripts/import_legacy.py scripts/import_legacy.py
COPY data data
COPY deploy/sync_memberships.py deploy/sync_memberships.py
USER 10001:10001
CMD ["gunicorn","--bind","0.0.0.0:8765","--workers","2","--threads","1","--timeout","35","--error-logfile","-","app.server:application"]
