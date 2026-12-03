"""
Prüflauf: Bei jedem Update werden die Daten auf Aktualität, Plausibilität und
Widersprüche zwischen unabhängigen Quellen geprüft. Einfache Fehler werden
automatisch korrigiert (z. B. doppelte Einträge, Ausweichen auf gespeicherte
Daten), alles andere steht im Prüfbericht auf der Seite.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from . import config, factors


@dataclass
class Check:
    name: str
    status: str          # ok | info | warn | error
    message: str
    fixed: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _max_age(name: str) -> int:
    if name.startswith("Kurse"):
        return 5
    if name.startswith("COT"):
        return 12
    if name.startswith("Wirtschaftskalender"):
        return 10
    if name.startswith("Retail"):
        return 2
    if "DGS2" in name or "DFII10" in name or "Prüfung" in name:
        return 6
    if "A191RL1Q225SBEA" in name:
        return 200
    return 80   # Monatsdaten (Stichtag = Monatsanfang)


def _sources(data, today) -> list[Check]:
    out = []
    failed = [s for s in data.status if not s.ok]
    stale = [s for s in data.status if s.ok and s.stale]
    if failed:
        out.append(Check("Quellen erreichbar", "error",
                         f"{len(failed)} nicht erreichbar: {', '.join(s.name for s in failed)}"))
    elif stale:
        out.append(Check("Quellen erreichbar", "warn",
                         f"Ausgewichen auf gespeicherte Daten: {', '.join(s.name for s in stale)}", fixed=True))
    else:
        out.append(Check("Quellen erreichbar", "ok", f"Alle {len(data.status)} Datenquellen geantwortet"))
    old = []
    for s in data.status:
        if not s.last:
            continue
        age = (today - pd.Timestamp(s.last)).days
        if age > _max_age(s.name):
            old.append(f"{s.name} ({age} Tage)")
    if old:
        out.append(Check("Aktualität", "warn", "Länger nicht aktualisiert: " + ", ".join(old)))
    else:
        out.append(Check("Aktualität", "ok", "Alle Daten im erwarteten Zeitfenster"))
    return out


_RANGES = {"gdp": (-40, 40), "industry": (-15, 15), "ism_mfg": (25, 80), "ism_svc": (25, 80),
           "consumer": (-25, 25), "sentiment": (30, 120), "jobs": (-2500, 2500),
           "unemployment": (2, 16), "inflation": (-3, 15), "rates": (-1, 12), "realrates": (-4, 8)}
_MAX_DAY_MOVE = {"XAUUSD": 0.08, "XAGUSD": 0.12, "DXY": 0.03, "SPX500": 0.08, "NAS100": 0.10}


def _plausibility(snap, data) -> list[Check]:
    out, bad = [], []
    for m in snap["macro"]["momentum"]:
        v = m.metrics.get("latest") if m.available else None
        lo, hi = _RANGES.get(m.key, (-math.inf, math.inf))
        if v is not None and not (lo <= v <= hi):
            bad.append(f"{m.label} = {factors.fmt(v, 2)}")
    if bad:
        out.append(Check("Plausibilität Makro", "error", "Unplausible Werte: " + "; ".join(bad)))
    else:
        out.append(Check("Plausibilität Makro", "ok", "Alle Makrowerte im üblichen Bereich"))
    jumps = []
    for a in config.ASSETS:
        c = data.prices.get(a["id"])
        if c is None or len(c) < 10:
            continue
        tail = c.iloc[-6:]
        r = float((tail / tail.shift(1) - 1).abs().max())
        if r > _MAX_DAY_MOVE[a["id"]]:
            jumps.append(f"{a['name']} {factors.fmt(r * 100, 1)} %")
    if jumps:
        out.append(Check("Plausibilität Kurse", "warn",
                         "Ungewöhnlich große Tagesbewegung, bitte prüfen: " + ", ".join(jumps)))
    else:
        out.append(Check("Plausibilität Kurse", "ok", "Keine auffälligen Kurssprünge in den letzten Tagen"))
    return out


def _cross_prices(data) -> list[Check]:
    res, bad = [], []
    for aid, ref in data.validation.items():
        p = data.prices.get(aid)
        if p is None or ref is None:
            continue
        common = p.index.intersection(ref.index)
        if not len(common):
            continue
        d = common.max()
        diff = abs(float(p[d]) / float(ref[d]) - 1) * 100
        name = next(a["name"] for a in config.ASSETS if a["id"] == aid)
        res.append(f"{name} {factors.fmt(diff, 2)} %")
        if diff > 0.5:
            bad.append(f"{name}: Yahoo {factors.fmt(float(p[d]), 1)} vs. FRED {factors.fmt(float(ref[d]), 1)}")
    if not res:
        return [Check("Quervergleich Kurse", "info", "Keine Vergleichsdaten verfügbar")]
    if bad:
        return [Check("Quervergleich Kurse", "warn", "Abweichung zwischen Quellen: " + "; ".join(bad))]
    return [Check("Quervergleich Kurse", "ok", "Yahoo und FRED stimmen überein (" + ", ".join(res) + ")")]


def _price_sources(data) -> list[Check]:
    """Gold und Silber sollen als USD-Spot kommen (wie XAUUSD/XAGUSD beim Broker)."""
    fallback, nolive = [], []
    for a in config.ASSETS:
        if a["prices"][0][0] != "spot":
            continue
        src = data.price_source.get(a["id"], "")
        if "Swissquote" not in src:
            fallback.append(f"{a['name']} ({src or 'keine Kurse'})")
        elif a["id"] not in data.live:
            nolive.append(a["name"])
    if fallback:
        return [Check("Kursquellen", "warn", "Spot-Quelle nicht erreichbar, ersatzweise: " + ", ".join(fallback))]
    if nolive:
        return [Check("Kursquellen", "info",
                      "Kein Live-Kurs von Swissquote, Stand ist der letzte Tagesschluss: " + ", ".join(nolive))]
    return [Check("Kursquellen", "ok", "Gold und Silber als USD-Spot (Tagesschluss CNBC, live Swissquote), "
                                       "S&P 500 und Nasdaq 100 als Kassa-Index, Dollar-Index von ICE")]


_TV_TOL = {"XAUUSD": 0.5, "XAGUSD": 0.8, "DXY": 0.3, "SPX500": 0.6, "NAS100": 0.7}   # Prozent
_TV_SMA_TOL = 1.5


def _tv_cross(data, snap) -> list[Check]:
    """Gegenprobe mit TradingView: aktueller Kurs und gleitende Durchschnitte (Trend-Faktor)."""
    scr = getattr(data, "screener", {}) or {}
    if not scr:
        return [Check("Gegenprobe TradingView", "info", "Vergleichskurse von TradingView gerade nicht verfügbar")]
    trend = {a["id"]: next((f for f in a["factors"] if f.key == "trend"), None)
             for a in snap["assets"][config.DEFAULT_VARIANT]}
    parts, bad = [], []
    for a in config.ASSETS:
        ref, p = scr.get(a["id"]), data.prices.get(a["id"])
        if not ref or p is None or not len(p) or not ref.get("close"):
            continue
        dec = a.get("decimals", 2)
        ours = float(p.iloc[-1])
        cands = [abs(ours / ref["close"] - 1)]
        if len(p) > 1:   # TradingView noch auf dem Vortagesschluss (Verzögerung zur Börseneröffnung)
            cands.append(abs(float(p.iloc[-2]) / ref["close"] - 1))
        if ref.get("change") is not None and ref["change"] > -99:   # unsere Quelle noch auf dem Vortag
            cands.append(abs(ours / (ref["close"] / (1 + ref["change"] / 100)) - 1))
        diff = min(cands) * 100
        part = f"{a['name']} {factors.fmt(diff, 2)} %"
        if diff > _TV_TOL.get(a["id"], 0.5):
            bad.append(f"{a['name']}: Kurs hier {factors.fmt(ours, dec)}, TradingView {factors.fmt(ref['close'], dec)}")
        f = trend.get(a["id"])
        if f is not None and f.available:
            for key, label in (("sma_slow", "sma200"), ("sma_fast", "sma50")):
                r = ref.get(label)
                if r:
                    d = abs(f.metrics[key] / r - 1) * 100
                    if d > _TV_SMA_TOL:
                        bad.append(f"{a['name']}: {label.upper()} hier {factors.fmt(f.metrics[key], dec)}, "
                                   f"TradingView {factors.fmt(r, dec)}")
        parts.append(part)
    if not parts:
        return [Check("Gegenprobe TradingView", "info", "Keine Vergleichswerte von TradingView")]
    if bad:
        return [Check("Gegenprobe TradingView", "warn", "Abweichung zu TradingView: " + "; ".join(bad))]
    return [Check("Gegenprobe TradingView", "ok",
                  "Kurse sowie 50- und 200-Tage-Linien stimmen mit TradingView überein (Kursabweichung: "
                  + ", ".join(parts) + ")")]


def _cal_value(cal, pattern: str, month: pd.Timestamp, div: float = 1.0):
    ev = factors._cal_events(cal, pattern)
    if ev.empty:
        return None
    ev = ev.dropna(subset=["ref"])
    hit = ev[ev["ref"].dt.to_period("M").dt.to_timestamp() == month]
    return None if hit.empty else float(hit["actual"].iloc[-1]) / div


def _cross_macro(data) -> list[Check]:
    cal = data.calendar
    if cal is None or cal.empty:
        return [Check("Quervergleich Makro", "info", "Kein Kalender für den Abgleich")]
    pairs, bad = [], []

    def compare(label, fred_val, cal_val, tol, unit):
        if fred_val is None or cal_val is None or not np.isfinite(fred_val):
            return
        pairs.append(label)
        if abs(fred_val - cal_val) > tol:
            bad.append(f"{label}: FRED {factors.fmt(fred_val, 2)}{unit} vs. Kalender {factors.fmt(cal_val, 2)}{unit}")

    p = data.macro.get("PAYEMS")
    if p is not None and len(p) > 2:
        m = p.index[-1]
        compare("Neue Stellen", float(p.iloc[-1] - p.iloc[-2]),
                _cal_value(cal, r"^Non Farm Payrolls$", m, 1000.0), 3.0, " Tsd.")
    u = data.macro.get("UNRATE")
    if u is not None and len(u):
        compare("Arbeitslosenquote", float(u.iloc[-1]), _cal_value(cal, r"^Unemployment Rate$", u.index[-1]),
                0.051, " %")
    c = data.macro.get("CPIAUCSL")
    if c is not None and len(c) > 2:
        m = c.index[-1]
        prev = c.get(m - pd.DateOffset(months=1))
        if prev is not None:
            compare("Inflation M/M", (float(c.iloc[-1]) / float(prev) - 1) * 100,
                    _cal_value(cal, r"^Inflation Rate MoM$", m), 0.06, " %")
    g = data.macro.get("A191RL1Q225SBEA")
    if g is not None and len(g):
        q = g.index[-1]
        ev = factors._cal_events(cal, config.MACRO_FACTORS[0]["cal"][0]).dropna(subset=["ref"])
        ev = ev[ev["ref"].dt.to_period("Q").dt.start_time == q]
        if len(ev):
            compare("BIP", float(g.iloc[-1]), float(ev["actual"].iloc[-1]), 0.11, " %")
    if not pairs:
        return [Check("Quervergleich Makro", "info", "Keine gemeinsamen Werte für den Abgleich")]
    if bad:
        return [Check("Quervergleich Makro", "warn",
                      "FRED und Kalender weichen ab (oft Revisionen): " + "; ".join(bad))]
    return [Check("Quervergleich Makro", "ok",
                  f"FRED und Wirtschaftskalender stimmen überein ({', '.join(pairs)})")]


def _calendar_mapping(data, today) -> list[Check]:
    cal = data.calendar
    if cal is None or cal.empty:
        return [Check("Kalender-Zuordnung", "warn", "Kein Wirtschaftskalender verfügbar, Prognosen fehlen")]
    missing = []
    for f in config.MACRO_FACTORS:
        if not f.get("cal"):
            continue
        days = 200 if f["freq"] == "Q" else 75
        ok = False
        for pat in f["cal"]:
            ev = factors._cal_events(cal, pat)
            if len(ev) and (today - ev["date"].max()).days <= days:
                ok = True
        if not ok:
            missing.append(f["label"])
    if missing:
        return [Check("Kalender-Zuordnung", "warn",
                      "Keine aktuellen Termine gefunden (Titel geändert?): " + ", ".join(missing))]
    return [Check("Kalender-Zuordnung", "ok", "Alle Indikatoren im Kalender gefunden")]


def _gaps(snap) -> list[Check]:
    est = [m.label for m in snap["macro"]["momentum"] if m.metrics.get("estimated")]
    if est:
        return [Check("Datenlücken", "info",
                      "Fehlender Monat geschätzt (z. B. US-Shutdown Okt. 2025): " + ", ".join(est), fixed=True)]
    return [Check("Datenlücken", "ok", "Keine Lücken in den verwendeten Daten")]


def _consistency(snap) -> list[Check]:
    bad, few = [], []
    for v, _ in config.VARIANTS:
        for a in snap["assets"][v]:
            s = sum(f.score for f in a["factors"] if f.available)
            n = a["n_factors"]
            if s != a["total"] or abs(a["total"]) > 2 * n or (n and a["label"] != config.bias_label(a["total"])):
                bad.append(f"{a['name']} ({v})")
            if v == config.DEFAULT_VARIANT and n < len(config.FACTOR_ORDER) - 2:
                few.append(f"{a['name']} {n}/{len(config.FACTOR_ORDER)}")
    out = []
    if bad:
        out.append(Check("Rechenprüfung", "error", "Summe oder Einstufung passt nicht: " + ", ".join(bad)))
    else:
        out.append(Check("Rechenprüfung", "ok", "Alle Summen und Einstufungen nachgerechnet"))
    if few:
        out.append(Check("Faktoren vollständig", "warn", "Weniger Faktoren als üblich: " + ", ".join(few)))
    else:
        out.append(Check("Faktoren vollständig", "ok", "Alle Märkte mit (fast) allen Faktoren bewertet"))
    return out


def _history(hist: pd.DataFrame) -> tuple[list[Check], pd.DataFrame]:
    out = []
    before = len(hist)
    hist = hist.drop_duplicates(["date", "asset", "variant"], keep="last")
    if len(hist) < before:
        out.append(Check("Verlauf", "info", f"{before - len(hist)} doppelte Einträge entfernt", fixed=True))
    h = hist[hist["variant"] == config.DEFAULT_VARIANT].sort_values("date")
    jumps = []
    for aid, g in h.groupby("asset"):
        if len(g) >= 2:
            d = int(g["total"].iloc[-1]) - int(g["total"].iloc[-2])
            if abs(d) >= 8:
                name = next(a["name"] for a in config.ASSETS if a["id"] == aid)
                changed = [k for k in config.FACTOR_ORDER if k in g.columns
                           and str(g[k].iloc[-1]) != str(g[k].iloc[-2])]
                jumps.append(f"{name} {d:+d} (geändert: {', '.join(changed[:6])})")
    if jumps:
        out.append(Check("Sprünge im Verlauf", "info", "Große Veränderung zum letzten Stand: " + "; ".join(jumps)))
    elif not out:
        out.append(Check("Verlauf", "ok", "Verlauf vollständig, keine Dubletten"))
    return out, hist


def _crowd(data) -> list[Check]:
    if data.crowd:
        try:
            when = pd.Timestamp(data.crowd_time).strftime("%d.%m.%Y, %H:%M Uhr")
        except Exception:  # noqa: BLE001
            when = data.crowd_time
        return [Check("Retail-Sentiment", "ok", f"Myfxbook-Daten vom {when}")]
    return [Check("Retail-Sentiment", "info",
                  "Myfxbook nicht eingerichtet, Ersatz: CFTC-Kleinspekulanten (wöchentlich)")]


def run_checks(data, snap: dict, hist: pd.DataFrame, now: pd.Timestamp) -> tuple[list[Check], pd.DataFrame]:
    today = now.tz_localize(None).normalize() if now.tzinfo else now.normalize()
    checks: list[Check] = []
    checks += _sources(data, today)
    checks += _plausibility(snap, data)
    checks += _price_sources(data)
    checks += _cross_prices(data)
    checks += _tv_cross(data, snap)
    checks += _cross_macro(data)
    checks += _calendar_mapping(data, today)
    checks += _gaps(snap)
    checks += _consistency(snap)
    hc, hist = _history(hist)
    checks += hc
    checks += _crowd(data)
    return checks, hist


def summary(checks: list[Check]) -> dict:
    cnt = {k: sum(1 for c in checks if c.status == k) for k in ("ok", "info", "warn", "error")}
    worst = "error" if cnt["error"] else "warn" if cnt["warn"] else "ok"
    return {**cnt, "total": len(checks), "worst": worst}
