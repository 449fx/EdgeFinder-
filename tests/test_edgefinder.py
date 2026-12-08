"""Tests der Scoring-Logik mit künstlichen Daten.  Start: python -m pytest -q"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from edgefinder import config, factors, run, validate
from tests.synthetic import make_bundle

DAYS = pd.bdate_range("2010-01-04", "2026-11-30")
NOW = pd.Timestamp("2026-12-03 07:15", tz="Europe/Berlin")


def _f(key):
    return next(f for f in config.MACRO_FACTORS if f["key"] == key)


def test_trend_up_and_down():
    up = pd.Series(np.linspace(100, 300, len(DAYS)), index=DAYS)
    assert factors.trend_factor(up).score == 2
    down = pd.Series(np.linspace(300, 100, len(DAYS)), index=DAYS)
    assert factors.trend_factor(down).score == -2


def test_season_positive_every_year():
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
    assert factors.cot_factor(df.rename(columns={"long": "short", "short": "long"})).score == -2


def test_cot_twice_weekly_keeps_52_weeks_and_2_weeks():
    # CFTC: ab Ende 2026 zwei Berichte pro Woche (Stichtage Montag und Mittwoch).
    # Der COT-Index muss trotzdem 52 Wochen abdecken und die Veränderung 2 Wochen.
    mondays = pd.date_range("2025-01-06", periods=60, freq="W-MON")
    days = mondays.append(mondays + pd.Timedelta(days=2)).sort_values()
    weeks_back = (days[-1] - days).days.to_numpy() / 7
    net = np.full(len(days), 100_000.0)
    net[(weeks_back > 30) & (weeks_back < 40)] = 300_000.0   # Hoch vor 30-40 Wochen
    net[(weeks_back > 0) & (weeks_back < 1.5)] = 140_000.0   # letzte anderthalb Wochen
    net[-1] = 150_000.0                                       # vor genau 2 Wochen: 100.000
    df = pd.DataFrame({"long": 500_000 + net / 2, "short": 500_000 - net / 2,
                       "oi": np.full(len(days), 1_000_000.0)}, index=days)
    f = factors.cot_factor(df)
    assert f.metrics["cot_index"] == 25.0          # (150 - 100) / (300 - 100)
    assert f.metrics["change_2w_oi"] == 0.05       # 50.000 / 1.000.000 Open Interest


def test_macro_jobs_surprise_and_unemployment_inverted():
    months = pd.date_range("2018-01-01", periods=96, freq="MS")
    rng = np.random.default_rng(1)
    changes = 150 + rng.normal(0, 40, len(months))
    changes[-1] = 450
    payems = pd.Series(140_000 + np.cumsum(changes), index=months)
    assert factors.macro_factor(_f("jobs"), payems).usd_score == 2
    un = pd.Series(4.0 + rng.normal(0, 0.05, len(months)), index=months)
    un.iloc[-1] = 4.8
    assert factors.macro_factor(_f("unemployment"), un).usd_score == -2


def test_inflation_level_component():
    months = pd.date_range("2015-01-01", periods=140, freq="MS")
    cpi = pd.Series(200 * (1.035 ** (np.arange(len(months)) / 12)), index=months)
    assert factors.macro_factor(_f("inflation"), cpi).usd_score == 1


def test_release_lag_in_backfill():
    months = pd.date_range("2015-01-01", "2026-10-01", freq="MS")
    s = pd.Series(np.arange(len(months), dtype=float), index=months)
    res = factors.macro_factor(_f("jobs"), s, as_of=pd.Timestamp("2026-10-20"))
    assert res.date == "2026-09-01"


def test_month_gap_is_not_shifted():
    months = pd.date_range("2018-01-01", "2026-10-01", freq="MS")
    cpi = pd.Series(250 * (1.03 ** (np.arange(len(months)) / 12)), index=months)
    cpi = cpi.drop(pd.Timestamp("2025-10-01"))
    res = factors.macro_factor(_f("inflation"), cpi)
    assert abs(res.metrics["latest"] - 3.0) < 0.02, res.metrics
    assert res.metrics["estimated"] is True and "geschätzt" in res.detail
    assert factors.macro_factor(_f("inflation"), cpi[cpi.index <= "2025-06-01"]).metrics["estimated"] is False


def _cal(rows):
    df = pd.DataFrame(rows, columns=["id", "title", "date", "ref", "period", "actual", "forecast", "previous"])
    df["date"] = pd.to_datetime(df["date"])
    df["ref"] = pd.to_datetime(df["ref"])
    return df


def test_surprise_strong_beat_and_unemployment_inverted():
    rows, rng = [], np.random.default_rng(3)
    for i, m in enumerate(pd.date_range("2023-01-01", "2026-10-01", freq="MS")):
        fc = 150000.0
        act = fc + rng.normal(0, 40000) if m < pd.Timestamp("2026-10-01") else 400000.0
        rows.append([str(i), "Non Farm Payrolls", m + pd.Timedelta(days=36), m, "", act, fc, np.nan])
        un_act = 4.2 if m < pd.Timestamp("2026-10-01") else 4.6
        rows.append([f"u{i}", "Unemployment Rate", m + pd.Timedelta(days=36), m, "", un_act, 4.2, np.nan])
    cal = _cal(rows)
    jobs = factors.macro_surprise(_f("jobs"), cal)
    assert jobs.usd_score == 2 and "Tsd." in jobs.value
    un = factors.macro_surprise(_f("unemployment"), cal)
    assert un.usd_score == -2
    # Rückrechnung: vor dem letzten Termin ist die große Überraschung noch nicht bekannt
    early = factors.macro_surprise(_f("jobs"), cal, as_of=pd.Timestamp("2026-10-15"))
    assert early.date < "2026-11-01"


def test_surprise_month_rate_is_labelled_without_year_rate():
    # Okt 2026: Das BLS veröffentlicht nur die Monatsrate. Ohne "M/M" läse sich 0,4 % wie die Jahresrate.
    rows = []
    for i, m in enumerate(pd.date_range("2025-01-01", "2026-10-01", freq="MS")):
        day = m + pd.Timedelta(days=40)
        rows.append([f"m{i}", "Inflation Rate MoM", day, m, "", 0.4, 0.3, np.nan])
        if m < pd.Timestamp("2026-10-01"):
            rows.append([f"y{i}", "Inflation Rate YoY", day, m, "", 3.7, 3.6, np.nan])
        rows.append([f"i{i}", "Industrial Production MoM", day, m, "", 0.2, 0.1, np.nan])
    cal = _cal(rows)
    assert factors.macro_surprise(_f("inflation"), cal).value == "Ist M/M 0,4 % · Prognose 0,3 %"
    # Faktoren, die es nur als Monatsrate gibt, bleiben ohne Kürzel
    assert factors.macro_surprise(_f("industry"), cal).value == "Ist 0,2 % · Prognose 0,1 %"


def test_calendar_series_prefers_final():
    rows = []
    for i, m in enumerate(pd.date_range("2024-01-01", periods=24, freq="MS")):
        rows.append([f"p{i}", "Michigan Consumer Sentiment Prel", m + pd.Timedelta(days=12), m, "", 50.0, 51, np.nan])
        rows.append([f"f{i}", "Michigan Consumer Sentiment Final", m + pd.Timedelta(days=26), m, "", 60.0, 50, np.nan])
    s = factors.calendar_series(_cal(rows), "cal:umich")
    assert (s == 60.0).all()
    s_early = factors.calendar_series(_cal(rows), "cal:umich", as_of=pd.Timestamp("2025-12-20"))
    assert s_early.iloc[-1] == 50.0   # im Dezember nur der vorläufige Wert bekannt


def test_combine_logic():
    m = factors.Factor("x", "x", "x", kind="growth", usd_score=1, score=1, available=True)
    s = factors.Factor("x", "x", "x", kind="growth", usd_score=2, score=2, available=True)
    assert factors.combine_factor(m, s).usd_score == 2
    s.usd_score = s.score = -1
    assert factors.combine_factor(m, s).usd_score == 0
    s.available = False
    assert factors.combine_factor(m, s).usd_score == 1


def test_crowd_myfxbook_and_cot_fallback():
    b = make_bundle(crowd=True)
    gold = factors.crowd_factor(config.ASSETS[0], b)
    assert gold.source == "Myfxbook" and gold.score == -2       # 78 % long -> kontra -2
    dxy = factors.crowd_factor(config.ASSETS[2], b)
    assert dxy.source == "Myfxbook" and "EURUSD" in dxy.detail
    spx = factors.crowd_factor(config.ASSETS[3], b)              # keine Myfxbook-Daten für Indizes
    assert spx.source == "CFTC" and spx.available
    hist = factors.crowd_factor(config.ASSETS[0], b, as_of=pd.Timestamp("2026-06-05"))
    assert hist.source == "CFTC"                                   # Rückrechnung immer CFTC


def test_asset_sign_mapping_all_variants():
    b = make_bundle()
    snap = factors.snapshot(b)
    for v, _ in config.VARIANTS:
        by_id = {a["id"]: a for a in snap["assets"][v]}
        for m in snap["macro"][v]:
            if not m.available:
                continue
            gold = next(f for f in by_id["XAUUSD"]["factors"] if f.key == m.key)
            dxy = next(f for f in by_id["DXY"]["factors"] if f.key == m.key)
            spx = next(f for f in by_id["SPX500"]["factors"] if f.key == m.key)
            assert dxy.score == m.usd_score and gold.score == -m.usd_score
            assert spx.score == (-m.usd_score if m.kind in ("inflation", "rates") else m.usd_score)
        for a in snap["assets"][v]:
            assert a["total"] == sum(f.score for f in a["factors"] if f.available)
            assert a["label"] == config.bias_label(a["total"])
            assert a["n_factors"] == len(config.FACTOR_ORDER), (v, a["name"], a["n_factors"])


def test_bias_labels():
    v, m = config.VERY_THRESHOLD, config.MILD_THRESHOLD
    assert config.bias_label(v) == "Sehr bullisch"
    assert config.bias_label(m) == "Bullisch"
    assert config.bias_label(m - 1) == "Neutral" and config.bias_label(-(m - 1)) == "Neutral"
    assert config.bias_label(-m) == "Bärisch"
    assert config.bias_label(-v) == "Sehr bärisch"


def test_full_build_with_backfill_checks_and_app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b = make_bundle(crowd=True)
    result = run.build(b, NOW)
    run.write_outputs(result)
    hist = result["history"]
    nv, na = len(config.VARIANTS), len(config.ASSETS)
    assert (hist["kind"] == run.BACKFILL_KIND).sum() == config.BACKFILL_WEEKS * na * nv
    assert (hist["kind"] == "live").sum() == na * nv
    latest = json.loads((tmp_path / "docs/data/latest.json").read_text(encoding="utf-8"))
    assert set(latest["bias"]) == {a["id"] for a in config.ASSETS}
    assert set(latest["variants"]) == {v for v, _ in config.VARIANTS}
    assert latest["check_summary"]["error"] == 0, latest["checks"]
    html = (tmp_path / "docs/index.html").read_text(encoding="utf-8")
    assert 'data-v="combined"' in html and "Prognosen" in html and "Prüfbericht" in html
    assert (tmp_path / "docs/manifest.webmanifest").exists() and (tmp_path / "docs/sw.js").exists()
    r2 = run.build(b, NOW)
    assert (r2["history"]["kind"] == "live").sum() == na * nv and not r2["backfilled"]


def test_backfill_version_triggers_recompute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    b = make_bundle()
    r1 = run.build(b, NOW)
    run.write_outputs(r1)
    assert r1["backfilled"]
    (tmp_path / "docs/data/backfill_version.txt").write_text("1")
    assert run.build(b, NOW)["backfilled"]


def test_validation_detects_problems():
    b = make_bundle()
    snap = factors.snapshot(b)
    snap["assets"]["combined"][0]["total"] += 5          # Rechenfehler einbauen
    b.prices["XAUUSD"].iloc[-1] *= 1.5                   # Kurssprung einbauen
    hist = pd.DataFrame(factors.history_rows(snap, pd.Timestamp("2026-12-03"), "live"))
    hist = pd.concat([hist, hist.iloc[:2]])               # Dubletten
    checks, fixed = validate.run_checks(b, snap, hist, NOW)
    by = {c.name: c for c in checks}
    assert by["Rechenprüfung"].status == "error"
    assert by["Plausibilität Kurse"].status == "warn"
    assert by["Verlauf"].fixed and len(fixed) == len(hist) - 2


def test_spot_parsing_trading_day_and_live_append():
    from edgefinder import fetch
    payload = {"barData": {"priceBars": [{"tradeTime": "20261201000000", "close": "3650.50"},
                                         {"tradeTime": "20261202000000", "close": "3660.74"}]}}
    s = fetch.parse_cnbc(payload, "XAU=")
    assert list(s.index.strftime("%Y-%m-%d")) == ["2026-12-01", "2026-12-02"] and s.iloc[-1] == 3660.74
    sq = [{"ts": 1796307840000, "spreadProfilePrices": [{"spreadProfile": "premium", "bid": 3740.006, "ask": 3740.664}]},
          {"ts": 1796307841000, "spreadProfilePrices": [{"spreadProfile": "premium", "bid": 3740.10, "ask": 3740.70}]}]
    q = fetch.parse_swissquote(sq)
    assert abs(q["price"] - 3740.37) < 0.05
    t = pd.Timestamp("2026-12-03 14:24", tz="UTC")                     # Donnerstag 15:24 Uhr Berlin
    assert fetch.trading_day(t) == pd.Timestamp("2026-12-03")
    assert fetch.trading_day(pd.Timestamp("2026-12-03 22:30", tz="UTC")) == pd.Timestamp("2026-12-04")  # nach 17:00 NY
    assert fetch.trading_day(pd.Timestamp("2026-12-04 22:30", tz="UTC")) is None   # Freitagabend: Wochenende
    assert fetch.trading_day(pd.Timestamp("2026-12-06 23:30", tz="UTC")) == pd.Timestamp("2026-12-07")  # Sonntagabend
    out = fetch.append_live(s, {"price": 3740.37, "time": t}, now=t)
    assert out.index[-1] == pd.Timestamp("2026-12-03") and out.iloc[-1] == 3740.37 and len(out) == 3
    same = fetch.append_live(out, {"price": 3741.0, "time": t}, now=t)
    assert len(same) == 3 and same.iloc[-1] == 3741.0                    # laufender Tag wird ersetzt
    assert len(fetch.append_live(s, {"price": 1.0, "time": t - pd.Timedelta(days=10)}, now=t)) == 2


def test_fetch_schedule(tmp_path, monkeypatch):
    from edgefinder import fetch
    monkeypatch.delenv("FORCE_REFRESH", raising=False)
    log = fetch.FetchLog(tmp_path / "log.json")
    now = pd.Timestamp("2026-12-03 14:17", tz="UTC")
    assert log.due("myfxbook", 25, now)
    log.mark("myfxbook", now)
    log.mark("fred", now)
    log.save()
    log = fetch.FetchLog(tmp_path / "log.json")
    assert not log.due("myfxbook", 25, now + pd.Timedelta(minutes=15))
    assert log.due("myfxbook", 25, now + pd.Timedelta(minutes=30))
    monkeypatch.setenv("FORCE_REFRESH", "true")
    assert log.due("myfxbook", 25, now + pd.Timedelta(minutes=1))
    monkeypatch.delenv("FORCE_REFRESH")
    cal = pd.DataFrame({"date": [pd.Timestamp("2026-12-03 13:30")], "actual": [1.0]})
    assert fetch.fred_due(log, cal, now + pd.Timedelta(minutes=15))           # kurz nach einer Veröffentlichung
    assert not fetch.fred_due(log, cal.assign(date=pd.Timestamp("2026-12-02 13:30")), now + pd.Timedelta(minutes=15))
    assert fetch.fred_due(log, None, now + pd.Timedelta(minutes=60))          # sonst stündlich
    assert fetch.expected_cot_date(pd.Timestamp("2026-12-04 19:00", tz="UTC")) == pd.Timestamp("2026-11-24")
    assert fetch.expected_cot_date(pd.Timestamp("2026-12-04 21:00", tz="UTC")) == pd.Timestamp("2026-12-01")
    assert fetch.expected_cot_date(pd.Timestamp("2026-12-07 09:00", tz="UTC")) == pd.Timestamp("2026-12-01")


def test_price_line_spot_and_future():
    from edgefinder import render
    b = make_bundle()
    b.price_source["XAUUSD"] = "CNBC XAU= + Swissquote"
    b.live["XAUUSD"] = {"price": float(b.prices["XAUUSD"].iloc[-1]), "time": "2026-12-03T14:24:00+00:00",
                        "source": "Swissquote"}
    p = factors._price(b, config.ASSETS[0], None)
    line = render._price_line(p, 2)
    assert p["kind"] == "Spot" and p["unit"] == "USD" and line.startswith("Spot ") and "15:24 Uhr" in line
    b.price_source["XAUUSD"] = "Yahoo Finance GC=F"
    assert factors._price(b, config.ASSETS[0], None)["kind"] == "Future"


def test_tradingview_crosscheck():
    b = make_bundle()
    snap = factors.snapshot(b)
    tr = next(f for f in snap["assets"]["combined"][0]["factors"] if f.key == "trend")
    last = float(b.prices["XAUUSD"].iloc[-1])
    b.screener = {"XAUUSD": {"symbol": "OANDA:XAUUSD", "close": last * 1.001,
                             "sma50": tr.metrics["sma_fast"], "sma200": tr.metrics["sma_slow"]}}
    hist = pd.DataFrame(factors.history_rows(snap, pd.Timestamp("2026-12-03"), "live"))
    by = {c.name: c for c in validate.run_checks(b, snap, hist, NOW)[0]}
    assert by["Gegenprobe TradingView"].status == "ok"
    assert by["Kursquellen"].status == "warn"            # Beispieldaten statt Spot-Quelle
    b.screener["XAUUSD"]["sma200"] = tr.metrics["sma_slow"] * 1.05
    by = {c.name: c for c in validate.run_checks(b, snap, hist, NOW)[0]}
    assert by["Gegenprobe TradingView"].status == "warn"


def test_cnbc_drops_weekend_copies_and_tv_delay_tolerated():
    from edgefinder import fetch
    bars = [{"tradeTime": d.strftime("%Y%m%d000000"), "close": str(100 + i)}
            for i, d in enumerate(pd.date_range("2026-11-16", "2026-11-30"))]
    s = fetch.parse_cnbc({"barData": {"priceBars": bars}})
    assert (s.index.dayofweek < 5).all() and len(s) == 11
    b = make_bundle()
    snap = factors.snapshot(b)
    prev = float(b.prices["SPX500"].iloc[-2])
    b.prices["SPX500"].iloc[-1] = prev * 0.99                       # Eröffnung: -1 %, TradingView noch alt
    b.screener = {"SPX500": {"symbol": "SP:SPX", "close": prev, "change": 0.1, "sma50": None, "sma200": None}}
    hist = pd.DataFrame(factors.history_rows(snap, pd.Timestamp("2026-12-03"), "live"))
    by = {c.name: c for c in validate.run_checks(b, snap, hist, NOW)[0]}
    assert by["Gegenprobe TradingView"].status == "ok"
    b.screener["SPX500"]["close"] = prev * 1.03                     # echter Fehler wird erkannt
    by = {c.name: c for c in validate.run_checks(b, snap, hist, NOW)[0]}
    assert by["Gegenprobe TradingView"].status == "warn"


def test_run_skipped_when_last_run_is_recent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FORCE_REFRESH", raising=False)
    monkeypatch.delenv("BACKFILL", raising=False)
    (tmp_path / "docs/data").mkdir(parents=True)
    now = pd.Timestamp.now(tz="Europe/Berlin")
    (tmp_path / "docs/data/version.json").write_text(json.dumps({"generated_at": now.isoformat(timespec="minutes")}))
    called = []
    monkeypatch.setattr(run.fetch, "fetch_all", lambda: called.append(1))
    assert run.main() == 0 and not called                      # kurz hintereinander: übersprungen
    old = (now - pd.Timedelta(minutes=14)).isoformat(timespec="minutes")
    (tmp_path / "docs/data/version.json").write_text(json.dumps({"generated_at": old}))
    assert 13 < run.minutes_since_last_run(now) < 15
