"""Live PostgreSQL/TimescaleDB integration checks.

CI sets COLDCHAIN_REQUIRE_INTEGRATION=1; local runs may omit the service and skip.
"""
from __future__ import annotations

import os
import uuid

import pytest

from database.postgres_db import PostgresDatabase
from shared.config import AppConfig
from shared.message_envelope import EXAMPLE_VALID, SensorReadingEnvelope

DSN = os.getenv("COLDCHAIN_DB_URL")
REQUIRED = os.getenv("COLDCHAIN_REQUIRE_INTEGRATION") == "1"
if not DSN:
    if REQUIRED:
        raise RuntimeError("COLDCHAIN_DB_URL is required for mandatory integration tests")
    pytest.skip("COLDCHAIN_DB_URL not configured", allow_module_level=True)


@pytest.fixture(scope="module")
def db():
    return PostgresDatabase(DSN, AppConfig())


def make_env(sequence: int, quality: str = "OK"):
    data = dict(EXAMPLE_VALID)
    data["msg_id"] = f"pg-it-{uuid.uuid4()}"
    data["sequence_number"] = sequence
    data["quality_status"] = quality
    return SensorReadingEnvelope.from_dict(data)


def test_postgres_persists_valid_reading_and_deduplicates(db):
    env = make_env(880001)
    assert db.persist_accepted_reading(env) is True
    assert db.persist_accepted_reading(env) is False


def test_postgres_invalid_reading_and_quarantine_commit_together(db):
    env = make_env(880002, "INVALID")
    assert db.persist_accepted_reading(env) is True
    assert db.count_raw() >= 1
    assert db.count_quarantine() >= 1
    assert db.query(
        "SELECT COUNT(*) AS n FROM sensor_readings_validated WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 0
    assert db.query(
        "SELECT COUNT(*) AS n FROM alarm_eval_outbox WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 0


def test_postgres_invalid_quarantine_failure_rolls_back_raw_and_identity(db):
    env = make_env(880003, "INVALID")
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE OR REPLACE FUNCTION ci_fail_invalid_quarantine()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.record_id = %s THEN
                        RAISE EXCEPTION 'injected quarantine failure';
                    END IF;
                    RETURN NEW;
                END;
                $$;
                CREATE OR REPLACE TRIGGER ci_fail_invalid_quarantine
                BEFORE INSERT ON message_quarantine
                FOR EACH ROW EXECUTE FUNCTION ci_fail_invalid_quarantine();
            """, (f"quality-status:{env.logical_identity}",))
    try:
        with pytest.raises(Exception, match="injected quarantine failure"):
            db.persist_accepted_reading(env)
    finally:
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DROP TRIGGER IF EXISTS ci_fail_invalid_quarantine ON message_quarantine")
                cur.execute("DROP FUNCTION IF EXISTS ci_fail_invalid_quarantine()")
    assert db.query(
        "SELECT COUNT(*) AS n FROM sensor_readings_raw WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 0
    assert db.query(
        "SELECT COUNT(*) AS n FROM message_identity WHERE logical_identity=?",
        (env.logical_identity,),
    )[0]["n"] == 0
