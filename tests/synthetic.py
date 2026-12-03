"""Künstliche Beispieldaten für Tests und die lokale Vorschau (keine echten Marktdaten)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from edgefinder import config
from edgefinder.fetch import DataBundle, SourceStatus


def _walk(rng, n, start, drift, vol):
    steps = rng.normal(drift, vol, n)
    return start * np.exp(np.cumsum(steps))


# Titel wie im TradingView-Kalender, Startwert, Schwankung, Veröffentlichung (Tage nach Monatsende)
CAL_SPECS = [
    ("ISM Manufacturing PMI", 52.0, 1.5, 1, None),
    ("ISM Services PMI", 53.0, 1.5, 3, None),
    ("Michigan Consumer Sentiment Prel", 65.0, 3.0, -15, None),
    ("Michigan Consumer Sentiment Final", 65.0, 3.0, -8, None),
    ("Industrial Production MoM", 0.1, 0.4, 16, None),
    ("Retail Sales MoM", 0.3, 0.6, 15, None),
    ("Non Farm Payrolls", 150000.0, 80000.0, 5, None),
    ("Unemployment Rate", 4.2, 0.1, 5, None),
    ("Inflation Rate YoY", 3.0, 0.2, 12, None),
    ("Inflation Rate MoM", 0.3, 0.15, 12, None),
]


def make_calendar(rng, end_ts: pd.Timestamp) -> pd.DataFrame:
    rows, eid = [], 1
    months = pd.date_range("2019-01-01", end_ts, freq="MS")
    for title, start, vol, rel, _ in CAL_SPECS:
        level = start
        for m in months:
            release = m + pd.offsets.MonthEnd(0) + pd.Timedelta(days=rel, hours=13, minutes=30)
            level = level + rng.normal(0, vol * 0.3) if "PMI" in title or "Sentiment" in title else start + rng.normal(0, vol)
            forecast = level + rng.normal(0, vol * 0.5)
            actual = level if release <= end_ts else np.nan
            rows.append({"id": str(eid), "title": title, "date": release, "ref": m,
                         "period": m.strftime("%b. %Y"), "actual": actual, "forecast": forecast,
                         "previous": np.nan})
            eid += 1
    for q in pd.date_range("2019-01-01", end_ts, freq="QS"):
        release = q + pd.offsets.QuarterEnd(0) + pd.Timedelta(days=28, hours=13, minutes=30)
        rows.append({"id": str(eid), "title": "GDP Growth Rate QoQ Adv", "date": release, "ref": q,
                     "period": f"Q{(q.month - 1) // 3 + 1} {q.year}",
                     "actual": 2.0 + rng.normal(0, 1.0) if release <= end_ts else np.nan,
                     "forecast": 2.0 + rng.normal(0, 0.6), "previous": np.nan})
        eid += 1
    return pd.DataFrame(rows).sort_values("date").reset_index(drop=True)


def make_bundle(seed: int = 7, end: str | None = None, crowd: bool = False) -> DataBundle:
    rng = np.random.default_rng(seed)
    end_ts = pd.Timestamp(end) if end else pd.Timestamp.now().normalize() - pd.Timedelta(days=1)
    b = DataBundle()

    days = pd.bdate_range("2009-01-02", end_ts)
    specs = {"XAUUSD": (900, 0.0005, 0.011), "XAGUSD": (11, 0.0004, 0.02),
             "DXY": (82, 0.00004, 0.004), "SPX500": (900, 0.0004, 0.011),
             "NAS100": (1200, 0.0005, 0.013)}
    for aid, (start, drift, vol) in specs.items():
        b.prices[aid] = pd.Series(_walk(rng, len(days), start, drift, vol), index=days)
        b.price_source[aid] = "Beispieldaten"
    b.validation = {"SPX500": b.prices["SPX500"].iloc[-300:] * 1.001,
                    "NAS100": b.prices["NAS100"].iloc[-300:] * 0.999}

    weeks = pd.date_range(end=end_ts, periods=260, freq="W-TUE")
    for a in config.ASSETS:
        oi = 400_000 + rng.normal(0, 20_000, len(weeks)).cumsum() * 0.1
        longs = 200_000 + rng.normal(0, 8_000, len(weeks)).cumsum()
        shorts = 90_000 + rng.normal(0, 6_000, len(weeks)).cumsum()
        sl = 40_000 + rng.normal(0, 3_000, len(weeks)).cumsum()
        ss = 35_000 + rng.normal(0, 3_000, len(weeks)).cumsum()
        b.cot[a["id"]] = pd.DataFrame({"long": np.abs(longs), "short": np.abs(shorts), "oi": np.abs(oi),
                                       "small_long": np.abs(sl), "small_short": np.abs(ss)}, index=weeks)

    months = pd.date_range("2005-01-01", end_ts - pd.DateOffset(months=1), freq="MS")
    m = len(months)
    b.macro["INDPRO"] = pd.Series(_walk(rng, m, 95, 0.0005, 0.006), index=months)
    b.macro["RSAFS"] = pd.Series(_walk(rng, m, 350_000, 0.003, 0.006), index=months)
    b.macro["UMCSENT"] = pd.Series(np.clip(70 + rng.normal(0, 3, m).cumsum() * 0.3, 50, 100), index=months)
    b.macro["PAYEMS"] = pd.Series(130_000 + np.cumsum(rng.normal(150, 90, m)), index=months)
    b.macro["UNRATE"] = pd.Series(np.clip(4.5 + rng.normal(0, 0.12, m).cumsum() * 0.3, 3.4, 9), index=months)
    b.macro["CPIAUCSL"] = pd.Series(_walk(rng, m, 190, 0.002, 0.002), index=months)
    quarters = pd.date_range("2005-01-01", end_ts - pd.DateOffset(months=4), freq="QS")
    b.macro["A191RL1Q225SBEA"] = pd.Series(2.0 + rng.normal(0, 1.2, len(quarters)), index=quarters)
    ddays = pd.bdate_range("2010-01-01", end_ts)
    b.macro["DGS2"] = pd.Series(np.clip(2 + rng.normal(0, 0.03, len(ddays)).cumsum(), 0.1, 6), index=ddays)
    b.macro["DFII10"] = pd.Series(1 + rng.normal(0, 0.025, len(ddays)).cumsum() * 0.5, index=ddays)
    b.calendar = make_calendar(rng, end_ts)

    if crowd:
        b.crowd = {"XAUUSD": {"long": 78.0, "short": 22.0}, "XAGUSD": {"long": 55.0, "short": 45.0},
                   "EURUSD": {"long": 30.0, "short": 70.0}, "USDJPY": {"long": 70.0, "short": 30.0},
                   "GBPUSD": {"long": 40.0, "short": 60.0}, "USDCAD": {"long": 50.0, "short": 50.0},
                   "USDCHF": {"long": 50.0, "short": 50.0}}
        b.crowd_time = end_ts.strftime("%Y-%m-%d") + " 07:15"

    for sid, s in b.macro.items():
        b.status.append(SourceStatus(f"FRED {sid}", True, "Beispieldaten", len(s), s.index.max().strftime("%Y-%m-%d")))
    b.status.append(SourceStatus("Wirtschaftskalender (Prognosen)", True, "Beispieldaten", len(b.calendar),
                                 end_ts.strftime("%Y-%m-%d")))
    for a in config.ASSETS:
        b.status.append(SourceStatus(f"COT {a['cot_name']}", True, "Beispieldaten", 260,
                                     weeks.max().strftime("%Y-%m-%d")))
        b.status.append(SourceStatus(f"Kurse {a['name']}", True, "Beispieldaten", len(days),
                                     days.max().strftime("%Y-%m-%d")))
    return b
