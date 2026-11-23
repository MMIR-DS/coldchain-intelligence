from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from shared.config import AppConfig
from database.db import Database
from business import EnergyAnalytics, BusinessKPIService


def _db(tmp):
    cfg = AppConfig()
    cfg.sqlite_db_path = str(tmp / "e.db")
    return Database(cfg)


def test_no_temperature_inference_api(tmp_path):
    en = EnergyAnalytics(_db(tmp_path))
    assert not hasattr(en, "from_temperature")
    assert not hasattr(en, "estimate_from_alarm")


def test_summary_separates_meter_and_synthetic(tmp_path):
    db = _db(tmp_path)
    en = EnergyAnalytics(db)
    en.record(
        site_id="site-1", period_start="2026-11-01T00:00:00Z", period_end="2026-11-02T00:00:00Z",
        kwh=100, cost_minor=1000, source="meter",
    )
    en.record(
        site_id="site-1", period_start="2026-11-01T00:00:00Z", period_end="2026-11-02T00:00:00Z",
        kwh=50, cost_minor=500, source="synthetic",
    )
    s = en.summary("site-1")
    assert s["meter"]["total_kwh"] == 100
    assert s["synthetic"]["total_kwh"] == 50
    assert "mixes" in s["all_sources_combined"]["warning"].lower() or "synthetic" in s["all_sources_combined"]["warning"].lower()


def test_intensity_requires_denominator(tmp_path):
    db = _db(tmp_path)
    en = EnergyAnalytics(db)
    en.record(
        site_id="site-1", period_start="2026-11-01T00:00:00Z", period_end="2026-11-02T00:00:00Z",
        kwh=100, cost_minor=1000, source="meter",
    )
    with pytest.raises(ValueError):
        en.intensity(site_id="site-1", product_quantity=0, source="meter")
    r = en.intensity(site_id="site-1", product_quantity=50, product_unit="kg", source="meter")
    assert r["status"] == "COMPUTED"
    assert r["intensity"] == 2.0
    assert r["intensity_unit"] == "kWh/kg"


def test_reject_negative_kwh(tmp_path):
    with pytest.raises(ValueError):
        EnergyAnalytics(_db(tmp_path)).record(
            site_id="site-1", period_start="2026-11-01T00:00:00Z", period_end="2026-11-02T00:00:00Z",
            kwh=-1, source="meter",
        )


def test_kpi_catalog_and_energy_incomplete(tmp_path):
    db = _db(tmp_path)
    kpi = BusinessKPIService(db)
    cat = kpi.catalog()
    assert "exposure_value" in cat
    assert cat["actual_loss"]["limitations"]
    e = kpi.energy_kpi(site_id="site-1")
    assert e["intensity"]["status"] == "INCOMPLETE"
