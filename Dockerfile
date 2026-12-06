FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    USE_INPROCESS_BUS=false \
    COLDCHAIN_DATA=/data \
    COLDCHAIN_DB=/data/coldchain.db \
    COLDCHAIN_SPOOL=/data/ingestion_spool \
    GATEWAY_BUFFER=/data/gateway_buffer.db

WORKDIR /app

# Install the complete, CI-verified dependency lock. psycopg2-binary avoids
# compiling PostgreSQL client libraries in the runtime image.
COPY requirements.lock .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.lock

RUN groupadd --gid 10001 coldchain \
    && useradd --uid 10001 --gid coldchain --no-create-home --shell /usr/sbin/nologin coldchain \
    && mkdir -p /data \
    && chown -R coldchain:coldchain /data

COPY --chown=coldchain:coldchain . .

USER 10001:10001

HEALTHCHECK --interval=30s --timeout=8s --start-period=25s --retries=3 \
    CMD ["python", "scripts/healthcheck.py"]

CMD ["python", "scripts/run_demo.py", "--duration", "120", "--interval", "5"]
