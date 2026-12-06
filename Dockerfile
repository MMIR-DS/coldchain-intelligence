FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    USE_INPROCESS_BUS=false \
    COLDCHAIN_DATA=/data \
    COLDCHAIN_DB=/data/coldchain.db \
    COLDCHAIN_SPOOL=/data/ingestion_spool \
    GATEWAY_BUFFER=/data/gateway_buffer.db

WORKDIR /app

# Dependencies are declared once in requirements.txt; psycopg2-binary avoids
# compiling PostgreSQL client libraries in the runtime image.
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

RUN groupadd --gid 10001 coldchain \
    && useradd --uid 10001 --gid coldchain --no-create-home --shell /usr/sbin/nologin coldchain \
    && mkdir -p /data \
    && chown -R coldchain:coldchain /data

COPY --chown=coldchain:coldchain . .

USER 10001:10001

HEALTHCHECK --interval=30s --timeout=8s --start-period=25s --retries=3 \
    CMD ["python", "scripts/healthcheck.py"]

CMD ["python", "scripts/run_demo.py", "--duration", "120", "--interval", "5"]
