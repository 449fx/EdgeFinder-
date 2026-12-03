"""
Berechnung der Faktor-Punkte (-2 bis +2) und der Gesamtsumme je Asset.

as_of = None  -> Live-Berechnung mit allen vorhandenen Daten
as_of = Datum -> Rückrechnung: nur Daten, die an diesem Tag schon veröffentlicht
                 waren (ungefähre Veröffentlichungsverzögerung aus config.py)
"""
from __future__ import annotations

import copy
import math
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from . import config

MONTHS_DE = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]


# ---------------------------------------------------------------------------
# Formatierung (deutsch)
# ---------------------------------------------------------------------------
def fmt(v, dec: int = 1, sign: bool = False, unit: str = "") -> str:
    if v is None:
        return "–"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "–"
    if not math.isfinite(v):
        return "–"
    if round(v, dec) == 0:
        v = 0.0
    s = f"{v:+,.{dec}f}" if sign else f"{v:,.{dec}f}"
    s = s.replace(",", " ").replace(".", ",").replace(" ", ".")
    s = s.replace("-", "−")
    return s + unit


def clamp(v: float, lo: int = -2, hi: int = 2) -> int:
    return int(max(lo, min(hi, round(v))))


@dataclass
class Factor:
    key: str
    short: str
    label: str
    kind: str = ""
    score: int = 0                 # Punkte aus Sicht des Assets
    usd_score: int | None = None   # nur Makro: Punkte aus USD-Sicht
    available: bool = False
    value: str = ""
    detail: str = ""
    date: str = ""
    period: str = ""
    metrics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Makro
# ---------------------------------------------------------------------------
def _period_label(ts: pd.Timestamp, freq: str) -> str:
    if freq == "Q":
        return f"Q{(ts.month - 1) // 3 + 1} {ts.year}"
    if freq == "M":
        return f"{MONTHS_DE[ts.month - 1]} {ts.year}"
    return ts.strftime("%d.%m.%Y")


def _transform(s: pd.Series, how: str) -> pd.Series:
    if how == "level":
        return s
    if how == "pct":
        return (s / s.shift(1) - 1.0) * 100.0
    if how == "diff":
        return s.diff()
    if how == "yoy":
        return (s / s.shift(12) - 1.0) * 100.0
    raise ValueError(how)


def momentum_z(x: pd.Series, k: int, window: int):
    """Neuester Wert minus Schnitt der k Werte davor, geteilt durch die
    typische Schwankung dieses Abstands (robust, via Median-Abweichung)."""
    x = x.dropna()
    base = x.shift(1).rolling(k).mean()
    sig = (x - base).dropna()
    if len(sig) < 8:
        return None, None, None
    latest_sig = float(sig.iloc[-1])
    hist = sig.iloc[-(window + 1):-1]
    scale = float((hist - hist.median()).abs().median() * 1.4826)
    if not math.isfinite(scale) or scale <= 1e-12:
        scale = float(hist.std()) if len(hist) > 2 else float("nan")
    if not math.isfinite(scale) or scale <= 1e-12:
        # keine Schwankung in der Vergangenheit: nur die Richtung zählt
        z = 0.0 if abs(latest_sig) <= 1e-12 else math.copysign(10.0, latest_sig)
    else:
        z = latest_sig / scale
    return z, float(x.iloc[-1]), float(base.iloc[-1])


def z_points(z) -> int:
    if z is None or not math.isfinite(z):
        return 0
    if z >= config.Z_STRONG:
        return 2
    if z >= config.Z_MILD:
        return 1
    if z <= -config.Z_STRONG:
        return -2
    if z <= -config.Z_MILD:
        return -1
    return 0


def _describe(f: dict, latest: float, base: float) -> tuple[str, str]:
    t, key = f["transform"], f["key"]
    if t == "pct":
        val, b = fmt(latest, 1, True, " %"), fmt(base, 1, True, " %")
        val += " ggü. Vormonat"
    elif t == "diff":
        val, b = fmt(latest, 0, True, " Tsd."), fmt(base, 0, True, " Tsd.")
    elif key == "sentiment":
        val, b = fmt(latest, 1, False, " Pkt."), fmt(base, 1, False, " Pkt.")
    else:
        val, b = fmt(latest, 1, False, " %"), fmt(base, 1, False, " %")
    span = "Quartale" if f["freq"] == "Q" else "Monate"
    return val, f"Ø der {f['k']} {span} davor: {b}"


def macro_factor(f: dict, s: pd.Series | None, as_of: pd.Timestamp | None = None) -> Factor:
    """Punkte aus USD-Sicht (+ = gut für den Dollar)."""
    res = Factor(key=f["key"], short=f["short"], label=f["label"], kind=f["kind"])
    if s is None or len(s) == 0:
        res.detail = "Keine Daten"
        return res
    s = s.dropna()
    if as_of is not None:
        s = s[s.index + pd.Timedelta(days=f["lag_days"]) <= as_of]
    if len(s) < 15:
        res.detail = "Zu wenige Daten"
        return res
    last_date = s.index[-1]

    if f["transform"] == "change_1m":
        lo, hi = f["thresholds"]
        now, then = float(s.iloc[-1]), float(s.iloc[-22])
        d = now - then
        pts = 2 if d >= hi else 1 if d >= lo else -2 if d <= -hi else -1 if d <= -lo else 0
        res.value = fmt(now, 2, False, " %")
        res.detail = f"{fmt(d, 2, True)} Prozentpunkte in 1 Monat"
        res.metrics = {"latest": now, "change_1m": d}
    else:
        # Nach Kalender ausrichten: fehlende Monate/Quartale werden zu Lücken statt
        # verschoben zu werden. Einzelne Lücken (z. B. Okt 2025, US-Shutdown) werden
        # linear geschätzt und gekennzeichnet.
        raw = s.asfreq("QS" if f["freq"] == "Q" else "MS")
        filled = raw.interpolate(limit=1, limit_area="inside")
        x = _transform(filled, f["transform"])
        z, latest, base = momentum_z(x, f["k"], f["window"])
        if z is None:
            res.detail = "Zu wenige Daten"
            return res
        x_raw = _transform(raw, f["transform"]).dropna()
        used = x.dropna().index[-(f["k"] + 1):]
        estimated = bool(raw.isna().any()) and not used.isin(x_raw.index).all()
        pts = z_points(z)
        if "level" in f:
            hi_lvl, lo_lvl = f["level"]
            if latest >= hi_lvl:
                pts += 1
            elif latest <= lo_lvl:
                pts -= 1
        pts = clamp(pts)
        res.value, res.detail = _describe(f, latest, base)
        if estimated:
            res.detail += " · enthält einen geschätzten Monatswert (Datenlücke)"
        res.metrics = {"latest": latest, "base": base, "z": round(z, 3), "estimated": estimated}

    if f.get("invert"):
        pts = -pts
    res.usd_score = int(pts)
    res.score = int(pts)
    res.available = True
    res.date = last_date.strftime("%Y-%m-%d")
    res.period = _period_label(last_date, f["freq"])
    return res


def macro_snapshot(macro: dict, as_of: pd.Timestamp | None = None) -> list[Factor]:
    return [macro_factor(f, macro.get(f["series"]), as_of) for f in config.MACRO_FACTORS]


# ---------------------------------------------------------------------------
# COT
# ---------------------------------------------------------------------------
def cot_factor(df: pd.DataFrame | None, as_of: pd.Timestamp | None = None) -> Factor:
    res = Factor("cot", "COT", "COT: Positionierung großer Spekulanten", kind="market")
    if df is None or len(df) == 0:
        res.detail = "Keine Daten"
        return res
    if as_of is not None:
        df = df[df.index + pd.Timedelta(days=config.COT_RELEASE_LAG_DAYS) <= as_of]
    if len(df) < 30:
        res.detail = "Zu wenige Daten"
        return res
    df = df.tail(config.COT_LOOKBACK_WEEKS + 5)
    net = df["long"] - df["short"]
    win = net.tail(config.COT_LOOKBACK_WEEKS)
    lo, hi = float(win.min()), float(win.max())
    idx = 50.0 if hi - lo <= 0 else (float(net.iloc[-1]) - lo) / (hi - lo) * 100.0
    oi = float(df["oi"].iloc[-1])
    d2 = float(net.iloc[-1] - net.iloc[-3])
    mom = d2 / oi if oi > 0 else 0.0
    lvl = 1 if idx >= config.COT_INDEX_HIGH else -1 if idx <= config.COT_INDEX_LOW else 0
    m = 1 if mom >= config.COT_MOMENTUM else -1 if mom <= -config.COT_MOMENTUM else 0
    res.score = clamp(lvl + m)
    side = "long" if net.iloc[-1] >= 0 else "short"
    res.value = f"Netto {side} {fmt(abs(float(net.iloc[-1])) / 1000, 1)} Tsd. Kontrakte"
    res.detail = (f"COT-Index {fmt(idx, 0)} von 100 (52 Wochen) · "
                  f"2-Wochen-Veränderung {fmt(mom * 100, 1, True)} % des Open Interest")
    res.available = True
    res.date = df.index[-1].strftime("%Y-%m-%d")
    res.period = f"Stand {df.index[-1].strftime('%d.%m.%Y')}"
    res.metrics = {"net": float(net.iloc[-1]), "cot_index": round(idx, 1),
                   "change_2w_oi": round(mom, 4)}
    return res


# ---------------------------------------------------------------------------
# Saisonalität & Trend
# ---------------------------------------------------------------------------
def _close_at(close: pd.Series, day: pd.Timestamp, max_gap_days: int = 6):
    pos = close.index.searchsorted(day, side="right") - 1
    if pos < 0:
        return None
    if (day - close.index[pos]).days > max_gap_days:
        return None
    return float(close.iloc[pos])


def season_factor(close: pd.Series | None, when: pd.Timestamp) -> Factor:
    res = Factor("season", "Saison", "Saisonalität (nächste 30 Tage)", kind="market")
    if close is None or len(close) == 0:
        res.detail = "Keine Daten"
        return res
    when = pd.Timestamp(when).normalize()
    close = close[close.index <= when]
    rets = []
    for y in range(when.year - config.SEASON_YEARS, when.year):
        try:
            d0 = when.replace(year=y)
        except ValueError:
            d0 = when.replace(year=y, day=28)
        d1 = d0 + pd.Timedelta(days=config.SEASON_HORIZON_DAYS)
        if d1 > when:
            continue
        a, b = _close_at(close, d0), _close_at(close, d1)
        if a and b:
            rets.append(b / a - 1.0)
    n = len(rets)
    if n < 8:
        res.detail = "Zu wenige Jahre Kursdaten"
        return res
    pos = int(sum(r > 0 for r in rets))
    hit = pos / n
    mean = float(np.mean(rets)) * 100.0
    if hit >= 0.70 and mean > 0:
        pts = 2
    elif hit >= 0.58 and mean > 0:
        pts = 1
    elif hit <= 0.30 and mean < 0:
        pts = -2
    elif hit <= 0.42 and mean < 0:
        pts = -1
    else:
        pts = 0
    res.score = pts
    res.available = True
    res.value = f"Ø {fmt(mean, 1, True)} %"
    res.detail = f"In {pos} von {n} Jahren stieg der Kurs in den 30 Tagen ab heute"
    res.date = when.strftime("%Y-%m-%d")
    res.period = f"{n} Jahre"
    res.metrics = {"mean_pct": round(mean, 3), "hit_rate": round(hit, 3), "years": n}
    return res


def trend_factor(close: pd.Series | None, as_of: pd.Timestamp | None = None,
                 decimals: int = 2) -> Factor:
    res = Factor("trend", "Trend", "Trend (gleitende Durchschnitte 50/200)", kind="market")
    if close is None or len(close) == 0:
        res.detail = "Keine Daten"
        return res
    c = close if as_of is None else close[close.index <= as_of]
    need = config.TREND_SLOW + config.TREND_SLOPE_DAYS + 5
    if len(c) < need:
        res.detail = "Zu wenige Kursdaten"
        return res
    tail = c.iloc[-need:]
    fast = tail.rolling(config.TREND_FAST).mean()
    slow = tail.rolling(config.TREND_SLOW).mean()
    last, f, s = float(tail.iloc[-1]), float(fast.iloc[-1]), float(slow.iloc[-1])
    slope = f - float(fast.iloc[-1 - config.TREND_SLOPE_DAYS])
    a = 1 if last > s else -1
    b = 1 if (f > s and slope > 0) else -1 if (f < s and slope < 0) else 0
    res.score = a + b
    res.available = True
    res.value = f"Kurs {'über' if last > s else 'unter'} SMA200"
    res.detail = (f"Kurs {fmt(last, decimals)} · SMA50 {fmt(f, decimals)} "
                  f"({'steigend' if slope > 0 else 'fallend'}) · SMA200 {fmt(s, decimals)}")
    res.date = tail.index[-1].strftime("%Y-%m-%d")
    res.period = f"Stand {tail.index[-1].strftime('%d.%m.%Y')}"
    res.metrics = {"close": last, "sma_fast": f, "sma_slow": s, "slope": slope}
    return res


# ---------------------------------------------------------------------------
# Asset-Gesamtwert
# ---------------------------------------------------------------------------
def score_asset(asset: dict, data, macro: list[Factor], as_of: pd.Timestamp | None = None) -> dict:
    when = as_of if as_of is not None else pd.Timestamp.now().normalize()
    close = data.prices.get(asset["id"])
    factors = {
        "cot": cot_factor(data.cot.get(asset["id"]), as_of),
        "season": season_factor(close, when),
        "trend": trend_factor(close, as_of, asset.get("decimals", 2)),
    }
    for m in macro:
        f = copy.deepcopy(m)
        if f.available:
            f.score = int(asset["macro_sign"][f.kind] * (m.usd_score or 0))
        factors[m.key] = f
    ordered = [factors[k] for k in config.FACTOR_ORDER]
    total = int(sum(f.score for f in ordered if f.available))
    n = int(sum(1 for f in ordered if f.available))
    price = None
    if close is not None and len(close):
        c = close if as_of is None else close[close.index <= as_of]
        if len(c):
            price = {"last": float(c.iloc[-1]), "date": c.index[-1].strftime("%Y-%m-%d")}
    return {
        "id": asset["id"], "name": asset["name"], "ticker": asset["ticker"],
        "total": total, "label": config.bias_label(total) if n else "Keine Daten",
        "n_factors": n, "max_abs": 2 * n,
        "factors": ordered, "price": price,
    }


def snapshot(data, as_of: pd.Timestamp | None = None) -> tuple[list[dict], list[Factor]]:
    macro = macro_snapshot(data.macro, as_of)
    assets = [score_asset(a, data, macro, as_of) for a in config.ASSETS]
    return assets, macro


def history_rows(assets: list[dict], day: pd.Timestamp, kind: str) -> list[dict]:
    rows = []
    for a in assets:
        row = {"date": day.strftime("%Y-%m-%d"), "asset": a["id"], "total": a["total"],
               "label": a["label"], "n": a["n_factors"], "kind": kind}
        for f in a["factors"]:
            row[f.key] = f.score if f.available else ""
        rows.append(row)
    return rows


def backfill(data, end: pd.Timestamp, weeks: int = config.BACKFILL_WEEKS) -> pd.DataFrame:
    """Wöchentliche Rückrechnung (freitags) mit Veröffentlichungsverzögerung."""
    end = pd.Timestamp(end).normalize()
    last_friday = end - pd.Timedelta(days=(end.weekday() - 4) % 7)
    days = [last_friday - pd.Timedelta(weeks=w) for w in range(weeks - 1, -1, -1)]
    days = [d for d in days if d < end]   # heute kommt aus dem Live-Lauf
    rows = []
    for d in days:
        assets, _ = snapshot(data, as_of=d)
        rows.extend(history_rows(assets, d, "rückgerechnet"))
    return pd.DataFrame(rows)
