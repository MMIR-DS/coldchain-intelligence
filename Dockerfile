FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir paho-mqtt psycopg2-binary

COPY . .

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app
ENV USE_INPROCESS_BUS=false

CMD ["python", "scripts/run_demo.py", "--duration", "120", "--interval", "5"]