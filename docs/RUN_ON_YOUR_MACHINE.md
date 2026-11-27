# اجرای ColdChain Intelligence روی سیستم خودتان

## مسیر A — بدون Docker (پیشنهادی برای شروع)

فقط Python 3.10+ لازم است.

### Windows (PowerShell)

```powershell
cd coldchain-intelligence
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python -m pytest tests/ -v
python scripts\run_demo.py --duration 60 --interval 2 --seed 42
python scripts\health_check.py
```

یا با Git Bash / WSL:

```bash
bash scripts/verify_local.sh
```

### Linux / macOS

```bash
cd coldchain-intelligence
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
bash scripts/verify_local.sh
```

**خروجی مورد انتظار:** `155 passed` و Demo با `Identity in DB: True`.

---

## مسیر B — با Docker Desktop (پشته کامل)

1. نصب [Docker Desktop](https://www.docker.com/products/docker-desktop/) برای Windows/Mac
2. از پوشه پروژه:

```bash
cp .env.example .env
docker compose up -d
bash scripts/verify_e2e.sh
```

سپس مرورگر:

| سرویس | آدرس |
|--------|------|
| Grafana | http://localhost:3000 (admin / مقدار `.env`) |
| n8n | http://localhost:5678 |
| Mailpit | http://localhost:8025 |

توقف:

```bash
docker compose down
```

---

## مسیر C — بدون Docker ولی با سرویس‌های native (جایگزین Docker)

اگر نمی‌خواهید Docker نصب کنید ولی MQTT/DB واقعی می‌خواهید:

### ۱) فقط هسته (همان مسیر A)
کافی است؛ برای پورتفولیو هسته کافی است اگر محدودیت را بنویسید.

### ۲) Mosquitto native
- Windows: نصب از installer Eclipse Mosquitto یا `winget install EclipseFoundation.Mosquitto`
- سپس:

```powershell
$env:USE_INPROCESS_BUS="false"
$env:MQTT_HOST="localhost"
$env:MQTT_PORT="1883"
# بدون COLDCHAIN_DB_URL → هنوز SQLite
python scripts\run_demo.py --duration 30
```

توجه: Demo در حالت فعلی اگر `--require-integration` نباشد و `USE_INPROCESS_BUS=false` باشد، به Paho وصل می‌شود. اگر Mosquitto بالا نباشد، fatal می‌شود.

### ۳) PostgreSQL native (بدون Timescale)
می‌توانید PostgreSQL معمولی نصب کنید و `schema_postgres.sql` را تا حد ممکن اعمال کنید؛ دستورات `create_hypertable` فقط با افزونه Timescale کار می‌کنند. برای بدون Timescale باید آن خطوط را حذف/شرطی کنید — در نسخه فعلی schema برای Timescale نوشته شده است.

### ۴) Podman به جای Docker
روی Linux اغلب جایگزین مستقیم است:

```bash
podman compose up -d
```

---

## متغیرهای مهم محیط

| متغیر | معنی |
|--------|------|
| `USE_INPROCESS_BUS=true` | bus داخلی (پیش‌فرض محلی) |
| `USE_INPROCESS_BUS=false` | Paho → Mosquitto |
| `COLDCHAIN_DB_URL=postgresql://...` | اجبار Postgres؛ شکست = FATAL |
| `SAMPLING_INTERVAL` | فاصله نمونه‌برداری برای KPI completeness |
| `MQTT_HOST` / `MQTT_PORT` | آدرس بروکر |

---

## عیب‌یابی سریع

| مشکل | کار |
|------|-----|
| `pytest` پیدا نمی‌شود | `pip install -r requirements.txt` داخل venv |
| پورت 1883 اشغال | Mosquitto دیگر را ببندید یا پورت را عوض کنید |
| Postgres connection refused | `docker compose ps` و لاگ timescaledb |
| `--require-integration` بدون URL | طبیعی است که FATAL بدهد |
