FROM python:3.13.11-slim-trixie@sha256:2b9c9803c6a287cafa0a8c917211dddd23dcd2016f049690ee5219f5d3f1636e
WORKDIR /workspace
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.lock .
RUN python -m pip install --disable-pip-version-check --no-cache-dir -r requirements.lock
COPY app app
COPY docs/spec.md app/static/spec.txt
COPY docs/errors.md docs/errors.md
COPY evals evals
COPY scripts scripts
COPY tests tests
COPY deploy/fingerprint.sql deploy/fingerprint.sql
COPY pyproject.toml .
ENTRYPOINT ["python", "-m", "app.cli"]
CMD ["serve"]

