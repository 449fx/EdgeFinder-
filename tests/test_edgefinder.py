"""Tests der Scoring-Logik mit künstlichen Daten.  Start: python -m pytest -q"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from edgefinder import config, factors, run
from tests.synthetic import make_bundle

DAYS = pd.bdate_range("2010-01-04", "2026-11-30")


def test_trend_up_and_down():
    up = pd.Series(np.linspace(100, 300, len(DAYS)), index=DAYS)
    assert factors.trend_factor(up).score == 2
    down = pd.Series(np.linspace(300, 100, len(DAYS)), index=DAYS)
    assert factors.trend_factor(down).score == -2


def test_season_positive_every_year():
    # Kurs steigt jedes Jahr ab Anfang Dezember deutlich
    base = pd.Series(100.0, index=DAYS)
    for y in range(2010, 2026):
        mask = (DAYS >= pd.Timestamp(f"{y}-12-03")) & (DAYS < pd.Timestamp(f"{y + 1}-01-15"))
        base[mask] = 110.0
    f = factors.season_factor(base, pd.Timestamp("2026-12-01"))
    assert f.available and f.score == 2, f


def test_cot_long_and_rising():
    weeks = pd.date_range("2022-01-04", periods=120, freq="W-TUE")
    net = np.linspace(-50_000, 200_000, len(weeks))
    df = pd.DataFrame({"long": 300_000 + net / 2, "short": 300_000 - net / 2,
                       "oi": np.full(len(weeks), 150_000.0)}, index=weeks)
    f = factors.cot_factor(df)
    assert f.score == 2 and f.metrics["cot_index"] == 100
    f_short = factors.cot_factor(df.rename(columns={"long": "short", "short": "long"}))
    assert f_short.score == -2


def test_macro_jobs_surprise_and_unemployment_inverted():
    months = pd.date_range("2018-01-01", periods=96, freq="MS")
    rng = np.random.default_rng(1)
    changes = 150 + rng.normal(0, 40, len(months))
    changes[-1] = 450  # sehr starker Bericht
    payems = pd.Series(140_000 + np.cumsum(changes), index=months)
    jobs = next(f for f in config.MACRO_FACTORS if f["key"] == "jobs")
    assert factors.macro_factor(jobs, payems).usd_score == 2

    un = pd.Series(4.0 + rng.normal(0, 0.05, len(months)), index=months)
    un.iloc[-1] = 4.8  # Arbeitslosigkeit springt hoch -> schlecht für USD
    unf = next(f for f in config.MACRO_FACTORS if f["key"] == "unemployment")
    assert factors.macro_factor(unf, un).usd_score == -2


def test_inflation_level_component():
    months = pd.date_range("2015-01-01", periods=140, freq="MS")
    cpi = pd.Series(200 * (1.035 ** (np.arange(len(months)) / 12)), index=months)  # stabil 3,5 %
    infl = next(f for f in config.MACRO_FACTORS if f["key"] == "inflation")
    res = factors.macro_factor(infl, cpi)
    assert res.usd_score == 1, res  # kein Momentum, aber Niveau >= 3 %


def test_release_lag_in_backfill():
    months = pd.date_range("2015-01-01", "2026-10-01", freq="MS")
    s = pd.Series(np.arange(len(months), dtype=float), index=months)
    jobs = next(f for f in config.MACRO_FACTORS if f["key"] == "jobs")
    # Oktober-Daten (01.10.) sind am 20.10. noch nicht veröffentlicht
    res = factors.macro_factor(jobs, s, as_of=pd.Timestamp("2026-10-20"))
    assert res.date == "2026-09-01"


def test_asset_sign_mapping():
    b = make_bundle()
    assets, macro = factors.snapshot(b)
    by_id = {a["id"]: a for a in assets}
    for m in macro:
        if not m.available:
            continue
        gold = next(f for f in by_id["XAUUSD"]["factors"] if f.key == m.key)
        dxy = next(f for f in by_id["DXY"]["factors"] if f.key == m.key)
        spx = next(f for f in by_id["SPX500"]["factors"] if f.key == m.key)
        assert dxy.score == m.usd_score
        assert gold.score == -m.usd_score
        expected = -m.usd_score if m.kind in ("inflation", "rates") else m.usd_score
        assert spx.score == expected
    for a in assets:
        assert a["total"] == sum(f.score for f in a["factors"] if f.available)
        assert a["label"] == config.bias_label(a["total"])  # alle Faktoren vorhanden


def test_bias_labels():
    assert config.bias_label(8) == "Very bullish"
    assert config.bias_label(3) == "Bullish"
    assert config.bias_label(2) == "Neutral"
    assert config.bias_label(-2) == "Neutral"
    assert config.bias_label(-3) == "Bearish"
    assert config.bias_label(-8) == "Very bearish"


def test_full_build_with_backfill(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b = make_bundle()
    now = pd.Timestamp("2026-12-03 07:15", tz="Europe/Berlin")
    result = run.build(b, now)
    run.write_outputs(result)
    hist = result["history"]
    assert (hist["kind"] == run.BACKFILL_KIND).sum() == config.BACKFILL_WEEKS * len(config.ASSETS)
    assert (hist["kind"] == "live").sum() == len(config.ASSETS)
    latest = json.loads((tmp_path / "docs/data/latest.json").read_text(encoding="utf-8"))
    assert set(latest["bias"]) == {a["id"] for a in config.ASSETS}
    html = (tmp_path / "docs/index.html").read_text(encoding="utf-8")
    assert "Gold" in html and "<html" in html
    # zweiter Lauf am selben Tag ersetzt die Live-Zeilen statt sie zu verdoppeln
    result2 = run.build(b, now)
    assert (result2["history"]["kind"] == "live").sum() == len(config.ASSETS)


def test_month_gap_is_not_shifted():
    # CPI steigt gleichmäßig 3 % p. a.; Oktober 2025 fehlt (wie nach dem US-Shutdown)
    months = pd.date_range("2018-01-01", "2026-10-01", freq="MS")
    cpi = pd.Series(250 * (1.03 ** (np.arange(len(months)) / 12)), index=months)
    cpi = cpi.drop(pd.Timestamp("2025-10-01"))
    infl = next(f for f in config.MACRO_FACTORS if f["key"] == "inflation")
    res = factors.macro_factor(infl, cpi)
    assert abs(res.metrics["latest"] - 3.0) < 0.02, res.metrics   # nicht 13-Monats-Rate (~3,25 %)
    assert res.metrics["estimated"] is True
    assert "geschätzt" in res.detail
    # ohne Lücke im benutzten Zeitraum: kein Hinweis
    res2 = factors.macro_factor(infl, cpi[cpi.index <= "2025-06-01"])
    assert res2.metrics["estimated"] is False


def test_backfill_version_triggers_recompute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b = make_bundle()
    now = pd.Timestamp("2026-12-03 07:15", tz="Europe/Berlin")
    r1 = run.build(b, now)
    run.write_outputs(r1)
    assert r1["backfilled"]
    r2 = run.build(b, now)
    assert not r2["backfilled"]
    (tmp_path / "docs/data/backfill_version.txt").write_text("1")
    r3 = run.build(b, now)
    assert r3["backfilled"]
