"""
Berechnung der Faktor-Punkte (-2 bis +2) und der Gesamtsumme je Asset.

as_of = None  -> Live-Berechnung mit allen vorhandenen Daten
as_of = Datum -> Rückrechnung: nur Daten, die an diesem Tag schon veröffentlicht
                 waren (Kalender: echtes Veröffentlichungsdatum, FRED: geschätzte
                 Verzögerung aus config.py)

Makrodaten gibt es in drei Varianten:
  momentum  neuester Wert ggü. den Vormonaten
  surprise  Ist-Wert ggü. Analystenprognose
  combined  Summe beider (begrenzt auf ±2): beide gleich -> starkes Signal,
            widersprüchlich -> neutral
"""
from __future__ import annotations

import copy
import math
import re
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from . import config

MONTHS_DE = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]
_EN_DE = {"Mar": "Mär", "May": "Mai", "Oct": "Okt", "Dec": "Dez"}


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


def num(v) -> str:
    v = int(v)
    return f"+{v}" if v > 0 else ("−" + str(abs(v)) if v < 0 else "0")


def clamp(v: float, lo: int = -2, hi: int = 2) -> int:
    return int(max(lo, min(hi, round(v))))


def date_de(ts) -> str:
    try:
        return pd.Timestamp(ts).strftime("%d.%m.%Y")
    except Exception:  # noqa: BLE001
        return ""


def period_de(p: str) -> str:
    p = str(p or "").replace(".", "")
    for en, de in _EN_DE.items():
        p = re.sub(rf"\b{en}\b", de, p)
    return p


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
    source: str = ""
    metrics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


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


def _robust_scale(x: pd.Series) -> float:
    x = pd.Series(x).dropna()
    if len(x) < 3:
        return float("nan")
    s = float((x - x.median()).abs().median() * 1.4826)
    if not math.isfinite(s) or s <= 1e-12:
        s = float(x.std())
    return s


# ---------------------------------------------------------------------------
# Wirtschaftskalender
# ---------------------------------------------------------------------------
_SEL_CACHE: dict = {}


def _cal_events(cal: pd.DataFrame | None, pattern: str) -> pd.DataFrame:
    """Alle veröffentlichten Termine (mit Ist-Wert) zu einem Titel-Muster, nach Datum sortiert."""
    if cal is None or cal.empty:
        return pd.DataFrame(columns=["title", "date", "ref", "period", "actual", "forecast"])
    key = (id(cal), len(cal), pattern)
    if key not in _SEL_CACHE:
        rx = re.compile(pattern)
        mask = cal["title"].astype(str).map(lambda t: bool(rx.search(t)))
        _SEL_CACHE[key] = cal[mask & cal["actual"].notna()].sort_values("date")
    return _SEL_CACHE[key]


def _before(df: pd.DataFrame, as_of: pd.Timestamp | None) -> pd.DataFrame:
    if as_of is None:
        return df
    return df[df["date"] < as_of + pd.Timedelta(days=1)]


def calendar_series(cal: pd.DataFrame | None, key: str, as_of: pd.Timestamp | None = None):
    """Monatsreihe der Ist-Werte aus dem Kalender (Final vor vorläufig)."""
    parts = []
    for prio, pat in enumerate(config.CALENDAR_SERIES[key]):
        ev = _before(_cal_events(cal, pat), as_of)
        if len(ev):
            e = ev[["ref", "actual", "date"]].copy()
            e["prio"] = prio
            parts.append(e)
    if not parts:
        return None
    df = pd.concat(parts).dropna(subset=["ref"])
    df["month"] = df["ref"].dt.to_period("M").dt.to_timestamp()
    best = df.sort_values(["month", "prio", "date"]).groupby("month").first()
    s = best["actual"].astype(float)
    s.index = pd.DatetimeIndex(s.index)
    return s


# ---------------------------------------------------------------------------
# Makro: Vergleich mit den Vormonaten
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
        z = 0.0 if abs(latest_sig) <= 1e-12 else math.copysign(10.0, latest_sig)
    else:
        z = latest_sig / scale
    return z, float(x.iloc[-1]), float(base.iloc[-1])


def _describe(f: dict, latest: float, base: float) -> tuple[str, str]:
    t, key = f["transform"], f["key"]
    if t == "pct":
        val, b = fmt(latest, 1, True, " %") + " ggü. Vormonat", fmt(base, 1, True, " %")
    elif t == "diff":
        val, b = fmt(latest, 0, True, " Tsd."), fmt(base, 0, True, " Tsd.")
    elif key in ("sentiment", "ism_mfg", "ism_svc"):
        val, b = fmt(latest, 1, False, " Pkt."), fmt(base, 1, False, " Pkt.")
    else:
        val, b = fmt(latest, 1, False, " %"), fmt(base, 1, False, " %")
    span = "Quartale" if f["freq"] == "Q" else "Monate"
    return val, f"Ø der {f['k']} {span} davor: {b}"


def macro_from_series(f: dict, s: pd.Series | None, source: str = "FRED") -> Factor:
    """Punkte aus USD-Sicht (+ = gut für den Dollar) aus einer bereits gefilterten Reihe."""
    res = Factor(key=f["key"], short=f["short"], label=f["label"], kind=f["kind"], source=source)
    if s is None or len(s) == 0:
        res.detail = "Keine Daten"
        return res
    s = s.dropna()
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
        # Nach Kalender ausrichten: fehlende Monate werden zu Lücken statt verschoben zu
        # werden. Einzelne Lücken (z. B. Okt 2025, US-Shutdown) werden geschätzt.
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
    res.usd_score = res.score = int(pts)
    res.available = True
    res.date = last_date.strftime("%Y-%m-%d")
    res.period = _period_label(last_date, f["freq"])
    return res


def macro_factor(f: dict, s: pd.Series | None, as_of: pd.Timestamp | None = None) -> Factor:
    """Wie macro_from_series, filtert vorher nach geschätzter Veröffentlichung (FRED)."""
    if s is not None and as_of is not None:
        s = s[s.index + pd.Timedelta(days=f["lag_days"]) <= as_of]
    return macro_from_series(f, s)


def macro_momentum(f: dict, data, as_of: pd.Timestamp | None = None) -> Factor:
    sid = f["series"]
    if sid.startswith("cal:"):
        s = calendar_series(data.calendar, sid, as_of)
        if s is not None and len(s) >= 15:
            return macro_from_series(f, s, "Kalender (TradingView)")
        fb = f.get("fallback_series")
        if fb and fb in data.macro:
            return macro_factor(f, data.macro[fb], as_of)
        return macro_from_series(f, s, "Kalender (TradingView)")
    return macro_factor(f, data.macro.get(sid), as_of)


# ---------------------------------------------------------------------------
# Makro: Vergleich mit Analystenprognosen
# ---------------------------------------------------------------------------
def _unit_div(f: dict) -> float:
    return 1000.0 if f.get("cal_unit") == "k" else 1.0


def _val(f: dict, v: float, sign: bool = False) -> str:
    u = f.get("cal_unit")
    if u == "k":
        return fmt(v, 0, sign, " Tsd.")
    if u == "%":
        return fmt(v, 1, sign, " %")
    return fmt(v, 1, sign)


def macro_surprise(f: dict, cal: pd.DataFrame | None, as_of: pd.Timestamp | None = None) -> Factor:
    res = Factor(key=f["key"], short=f["short"], label=f["label"], kind=f["kind"], source="Prognosen")
    div = _unit_div(f)
    found = []
    for pat in f.get("cal", []):
        ev = _before(_cal_events(cal, pat), as_of)
        ev = ev[ev["forecast"].notna()]
        if ev.empty:
            continue
        surprises = (ev["actual"] - ev["forecast"]) / div
        last = ev.iloc[-1]
        scale = _robust_scale(surprises.iloc[-25:-1]) if len(ev) >= 7 else float("nan")
        scale = max(scale if math.isfinite(scale) else 0.0, f["cal_min_scale"])
        found.append({"ev": last, "s": float(surprises.iloc[-1]), "z": float(surprises.iloc[-1]) / scale})
    if not found:
        res.detail = "Keine Prognosedaten"
        return res
    newest = max(x["ev"]["date"] for x in found)
    use = [x for x in found if (newest - x["ev"]["date"]).days <= 3]
    z = float(np.mean([x["z"] for x in use]))
    pts = z_points(z)
    if f.get("invert"):
        pts = -pts
    parts, devs = [], []
    for x in use:
        e = x["ev"]
        # Bei Faktoren mit Jahres- und Monatsrate (Inflation) steht das Kürzel immer dabei, auch wenn nur
        # eine erschienen ist (Okt 2026: keine Jahresrate vom BLS, weil der Okt 2025 fehlt).
        tag = " J/J" if "YoY" in e["title"] else (" M/M" if "MoM" in e["title"] and len(f["cal"]) > 1 else "")
        parts.append(f"Ist{tag} {_val(f, e['actual'] / div)} · Prognose {_val(f, e['forecast'] / div)}")
        devs.append(_val(f, x["s"], True))
    e0 = use[0]["ev"]
    res.value = " | ".join(parts)
    res.detail = (f"Abweichung {' / '.join(devs)} · {e0['title']} vom {date_de(e0['date'])}")
    res.usd_score = res.score = int(pts)
    res.available = True
    res.date = pd.Timestamp(e0["date"]).strftime("%Y-%m-%d")
    res.period = period_de(e0["period"])
    res.metrics = {"z": round(z, 3), "surprise": [round(x["s"], 4) for x in use],
                   "actual": [float(x["ev"]["actual"]) / div for x in use],
                   "forecast": [float(x["ev"]["forecast"]) / div for x in use]}
    return res


def combine_factor(m: Factor, s: Factor | None) -> Factor:
    if s is None:
        c = copy.deepcopy(m)
        c.source = "Marktdaten"
        return c
    if m.available and s.available:
        c = copy.deepcopy(m)
        pts = clamp((m.usd_score or 0) + (s.usd_score or 0))
        c.usd_score = c.score = pts
        c.value = f"Vormonate {num(m.usd_score)} · Prognose {num(s.usd_score)}"
        c.detail = f"{m.value} ({m.detail}) · {s.value}"
        c.date = max(m.date, s.date)
        c.period = s.period or m.period
        c.source = "Kombiniert"
        c.metrics = {"momentum": m.usd_score, "surprise": s.usd_score}
        return c
    c = copy.deepcopy(s if s.available else m)
    c.source = "Kombiniert"
    return c


def macro_variants(data, as_of: pd.Timestamp | None = None) -> dict[str, list[Factor]]:
    mom, sur, comb = [], [], []
    for f in config.MACRO_FACTORS:
        m = macro_momentum(f, data, as_of)
        s = macro_surprise(f, data.calendar, as_of) if f.get("cal") else None
        mom.append(m)
        if s is None:
            sm = copy.deepcopy(m)
            sm.source = "Marktdaten"
            sm.detail = (sm.detail + " · keine Prognosen, Marktdaten").strip(" ·")
            sur.append(sm)
        else:
            sur.append(s)
        comb.append(combine_factor(m, s))
    return {"momentum": mom, "surprise": sur, "combined": comb}


# ---------------------------------------------------------------------------
# COT und Retail-Sentiment
# ---------------------------------------------------------------------------
def _cot_released(df: pd.DataFrame, as_of: pd.Timestamp | None) -> pd.DataFrame:
    if as_of is None:
        return df
    return df[df.index + pd.Timedelta(days=config.COT_RELEASE_LAG_DAYS) <= as_of]


# Zeitfenster nach Kalenderwochen statt nach Zeilenzahl: Die CFTC will den COT-Bericht bis Ende
# 2026 zweimal pro Woche veröffentlichen (Stichtage Montag und Mittwoch), dann gibt es zwei Zeilen
# je Woche. Bei wöchentlichen Daten ergibt sich genau dasselbe wie bisher mit tail(52) / iloc[-3].
def _range_index(net: pd.Series, weeks: int) -> float:
    # 3 Tage Spielraum: Feiertags-Stichtage (Montag statt Dienstag) verschieben das Fenster nicht
    win = net[net.index >= net.index[-1] - pd.Timedelta(days=7 * weeks - 3)]
    lo, hi = float(win.min()), float(win.max())
    return 50.0 if hi - lo <= 0 else (float(net.iloc[-1]) - lo) / (hi - lo) * 100.0


def _weeks_ago(s: pd.Series, weeks: int) -> float:
    """Wert des Berichts, dessen Stichtag am nächsten an „letzter Stichtag minus weeks Wochen“ liegt."""
    target = s.index[-1] - pd.Timedelta(weeks=weeks)
    return float(s.iloc[s.index.get_indexer([target], method="nearest")[0]])


def cot_factor(df: pd.DataFrame | None, as_of: pd.Timestamp | None = None) -> Factor:
    res = Factor("cot", "COT", "COT: Positionierung großer Spekulanten", kind="market", source="CFTC")
    if df is None or len(df) == 0:
        res.detail = "Keine Daten"
        return res
    df = _cot_released(df, as_of)
    if len(df) < 30:
        res.detail = "Zu wenige Daten"
        return res
    net = df["long"] - df["short"]
    idx = _range_index(net, config.COT_LOOKBACK_WEEKS)
    oi = float(df["oi"].iloc[-1])
    d2 = float(net.iloc[-1]) - _weeks_ago(net, 2)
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
    res.metrics = {"net": float(net.iloc[-1]), "cot_index": round(idx, 1), "change_2w_oi": round(mom, 4)}
    return res


def _crowd_points(long_pct: float) -> int:
    s, m = config.CROWD_LONG_STRONG, config.CROWD_LONG_MILD
    if long_pct >= s:
        return -2
    if long_pct >= m:
        return -1
    if long_pct <= 100 - s:
        return 2
    if long_pct <= 100 - m:
        return 1
    return 0


def myfxbook_long(asset: dict, crowd: dict) -> tuple[float | None, str]:
    if not crowd:
        return None, ""
    if asset["myfxbook"] == "DXY_BASKET":
        tot, wsum, used = 0.0, 0.0, []
        for sym, (w, sign) in config.DXY_BASKET.items():
            if sym in crowd:
                usd_long = crowd[sym]["long"] if sign > 0 else crowd[sym]["short"]
                tot += w * usd_long
                wsum += w
                used.append(sym)
        if wsum < 0.5:
            return None, ""
        return tot / wsum, f"USD-Positionierung aus {', '.join(used)} (gewichtet wie der DXY)"
    for sym in asset["myfxbook"]:
        if sym in crowd:
            return float(crowd[sym]["long"]), f"Myfxbook {sym}"
    return None, ""


def crowd_factor(asset: dict, data, as_of: pd.Timestamp | None = None) -> Factor:
    res = Factor("crowd", "Retail", "Retail-Sentiment (kontra)", kind="market")
    if as_of is None and data.crowd:
        long_pct, src = myfxbook_long(asset, data.crowd)
        if long_pct is not None:
            res.score = _crowd_points(long_pct)
            res.available = True
            res.value = f"{fmt(long_pct, 0)} % long · {fmt(100 - long_pct, 0)} % short"
            res.detail = f"{src} · kontra: viele Privattrader long = bärisch"
            res.source = "Myfxbook"
            res.date = data.crowd_time[:10]
            res.period = f"Stand {data.crowd_time[8:10]}.{data.crowd_time[5:7]}. {data.crowd_time[11:16]}"
            res.metrics = {"long_pct": round(long_pct, 1)}
            return res
    df = data.cot.get(asset["id"])
    if df is None or "small_long" not in df.columns:
        res.detail = "Keine Daten"
        return res
    df = _cot_released(df, as_of).dropna(subset=["small_long", "small_short"])
    if len(df) < 30:
        res.detail = "Zu wenige Daten"
        return res
    net = df["small_long"] - df["small_short"]
    idx = _range_index(net, config.COT_LOOKBACK_WEEKS)
    s, m = config.CROWD_COT_STRONG, config.CROWD_COT_MILD
    pts = -2 if idx >= s else -1 if idx >= m else 2 if idx <= 100 - s else 1 if idx <= 100 - m else 0
    total = float(df["small_long"].iloc[-1] + df["small_short"].iloc[-1])
    long_share = float(df["small_long"].iloc[-1]) / total * 100 if total > 0 else 50.0
    res.score = pts
    res.available = True
    lage = ("so long wie selten" if idx >= 65 else "so wenig long wie selten" if idx <= 35 else "durchschnittlich")
    res.value = f"Kleinspekulanten {lage} (Index {fmt(idx, 0)}/100)"
    res.detail = (f"{fmt(long_share, 0)} % ihrer Positionen long; Index = Lage in der 52-Wochen-Spanne · "
                  f"CFTC, nicht meldepflichtige Positionen · kontra: ungewöhnlich viele Longs = bärisch")
    res.source = "CFTC"
    res.date = df.index[-1].strftime("%Y-%m-%d")
    res.period = f"Stand {df.index[-1].strftime('%d.%m.%Y')}"
    res.metrics = {"small_index": round(idx, 1), "long_share": round(long_share, 1)}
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
    res = Factor("season", "Saison", "Saisonalität (nächste 30 Tage)", kind="market", source="Kurse")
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
    res = Factor("trend", "Trend", "Trend (gleitende Durchschnitte 50/200)", kind="market", source="Kurse")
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
def market_factors(asset: dict, data, as_of: pd.Timestamp | None = None) -> dict[str, Factor]:
    when = as_of if as_of is not None else pd.Timestamp.now().normalize()
    close = data.prices.get(asset["id"])
    return {
        "cot": cot_factor(data.cot.get(asset["id"]), as_of),
        "crowd": crowd_factor(asset, data, as_of),
        "season": season_factor(close, when),
        "trend": trend_factor(close, as_of, asset.get("decimals", 2)),
    }


def score_asset(asset: dict, market: dict[str, Factor], macro: list[Factor], price) -> dict:
    factors = dict(market)
    for m in macro:
        f = copy.deepcopy(m)
        if f.available:
            f.score = int(asset["macro_sign"][f.kind] * (m.usd_score or 0))
        factors[m.key] = f
    ordered = [factors[k] for k in config.FACTOR_ORDER]
    total = int(sum(f.score for f in ordered if f.available))
    n = int(sum(1 for f in ordered if f.available))
    return {
        "id": asset["id"], "name": asset["name"], "ticker": asset["ticker"],
        "total": total, "label": config.bias_label(total) if n else "Keine Daten",
        "n_factors": n, "max_abs": 2 * n, "factors": ordered, "price": price,
    }


def _price(data, asset: dict, as_of) -> dict | None:
    close = data.prices.get(asset["id"])
    if close is None or not len(close):
        return None
    c = close if as_of is None else close[close.index <= as_of]
    if not len(c):
        return None
    out = {"last": float(c.iloc[-1]), "date": c.index[-1].strftime("%Y-%m-%d")}
    if as_of is None:
        src = (getattr(data, "price_source", {}) or {}).get(asset["id"], "")
        unit, kind = asset.get("quote", ("", ""))
        if "=F" in src:
            kind = "Future"
        out.update(unit=unit, kind=kind, source=src)
        live = (getattr(data, "live", {}) or {}).get(asset["id"])
        if live and live.get("time"):
            out["time"] = live["time"]
    return out


def snapshot(data, as_of: pd.Timestamp | None = None) -> dict:
    """{'macro': {variante: [Factor]}, 'assets': {variante: [asset-dict]}}"""
    macro = macro_variants(data, as_of)
    out = {"macro": macro, "assets": {v: [] for v, _ in config.VARIANTS}}
    for a in config.ASSETS:
        market = market_factors(a, data, as_of)
        price = _price(data, a, as_of)
        for v, _ in config.VARIANTS:
            out["assets"][v].append(score_asset(a, market, macro[v], price))
    return out


def history_rows(snap: dict, day: pd.Timestamp, kind: str) -> list[dict]:
    rows = []
    for v, _ in config.VARIANTS:
        for a in snap["assets"][v]:
            row = {"date": day.strftime("%Y-%m-%d"), "asset": a["id"], "variant": v, "total": a["total"],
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
        rows.extend(history_rows(snapshot(data, as_of=d), d, "rückgerechnet"))
    return pd.DataFrame(rows)
