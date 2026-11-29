FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml .
COPY app/ app/
RUN python -m pip install --no-cache-dir --prefer-binary .
COPY alembic.ini .
COPY alembic/ alembic/
COPY infrastructure/docker/healthcheck.py infrastructure/docker/

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s \
  CMD ["python", "infrastructure/docker/healthcheck.py"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
