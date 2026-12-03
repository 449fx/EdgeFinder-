"""Künstliche Beispieldaten für Tests und die lokale Vorschau (keine echten Marktdaten)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from edgefinder import config
from edgefinder.fetch import DataBundle, SourceStatus


def _walk(rng, n, start, drift, vol):
    steps = rng.normal(drift, vol, n)
    return start * np.exp(np.cumsum(steps))


def make_bundle(seed: int = 7, end: str | None = None) -> DataBundle:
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

    weeks = pd.date_range(end=end_ts, periods=260, freq="W-TUE")
    for a in config.ASSETS:
        oi = 400_000 + rng.normal(0, 20_000, len(weeks)).cumsum() * 0.1
        longs = 200_000 + rng.normal(0, 8_000, len(weeks)).cumsum()
        shorts = 90_000 + rng.normal(0, 6_000, len(weeks)).cumsum()
        b.cot[a["id"]] = pd.DataFrame({"long": np.abs(longs), "short": np.abs(shorts),
                                       "oi": np.abs(oi)}, index=weeks)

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

    for f in config.MACRO_FACTORS:
        s = b.macro[f["series"]]
        b.status.append(SourceStatus(f"FRED {f['series']}", True, "Beispieldaten", len(s),
                                     s.index.max().strftime("%Y-%m-%d")))
    for a in config.ASSETS:
        b.status.append(SourceStatus(f"COT {a['cot_name']}", True, "Beispieldaten", 260,
                                     weeks.max().strftime("%Y-%m-%d")))
        b.status.append(SourceStatus(f"Kurse {a['name']}", True, "Beispieldaten", len(days),
                                     days.max().strftime("%Y-%m-%d")))
    return b
