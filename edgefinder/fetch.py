"""
Datenabruf: US-Makrodaten (FRED), COT (CFTC) und Kurse (Yahoo / Stooq / FRED).

Jede Quelle wird einzeln abgerufen. Schlägt ein Abruf fehl, wird die zuletzt
gespeicherte Kopie aus data/cache verwendet und als "veraltet" markiert.
"""
from __future__ import annotations

import io
import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests

from . import config

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CACHE_DIR = Path("data/cache")
HISTORY_START = "2005-01-01"


@dataclass
class SourceStatus:
    name: str
    ok: bool = False
    source: str = ""
    rows: int = 0
    last: str = ""
    stale: bool = False
    error: str = ""


@dataclass
class DataBundle:
    macro: dict = field(default_factory=dict)    # series_id -> pd.Series
    cot: dict = field(default_factory=dict)      # asset_id -> DataFrame(long, short, oi, small_long, small_short)
    prices: dict = field(default_factory=dict)   # asset_id -> pd.Series (Close)
    price_source: dict = field(default_factory=dict)
    calendar: pd.DataFrame | None = None         # Wirtschaftskalender (Ist, Prognose, Vorwert)
    crowd: dict = field(default_factory=dict)    # Myfxbook: Symbol -> {"long": %, "short": %, ...}
    crowd_time: str = ""                         # Zeitpunkt des Myfxbook-Abrufs
    validation: dict = field(default_factory=dict)  # Zusatzreihen für den Prüflauf
    status: list = field(default_factory=list)   # [SourceStatus]


# ---------------------------------------------------------------------------
# HTTP (mit harten Zeitlimits, damit ein hängender Server nicht alles blockiert)
# ---------------------------------------------------------------------------
_HOST_FAILS: dict[str, int] = {}
_DEAD_HOSTS: set[str] = set()
RUN_START = time.monotonic()
RUN_BUDGET_SECONDS = 9 * 60   # danach nur noch Zwischenspeicher


class _Resp:
    def __init__(self, status_code: int, content: bytes):
        self.status_code = status_code
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        import json as _json
        return _json.loads(self.text)


def _elapsed() -> float:
    return time.monotonic() - RUN_START


SECRET_ENV = ("FRED_API_KEY", "MYFXBOOK_EMAIL", "MYFXBOOK_PASSWORD")


def scrub(msg: str) -> str:
    """Entfernt Schlüssel, Passwörter und Sitzungen aus Meldungen (die landen öffentlich auf der Seite)."""
    for name in SECRET_ENV:
        val = os.environ.get(name, "").strip()
        if val:
            msg = msg.replace(val, "***")
            msg = msg.replace(quote(val, safe=""), "***")
    return re.sub(r"((?:api_key|password|email|session)=)[^&\s'\"]+", r"\1***", msg)


def http_get(url: str, params: dict | None = None, timeout: int = 20, tries: int = 2,
             impersonate: bool = False, max_seconds: int = 45, headers: dict | None = None) -> _Resp:
    from urllib.parse import urlparse
    host = urlparse(url).netloc
    if host in _DEAD_HOSTS:
        raise RuntimeError(f"{host} übersprungen (vorher nicht erreichbar)")
    if _elapsed() > RUN_BUDGET_SECONDS:
        raise RuntimeError("Zeitbudget aufgebraucht")
    last_err = "unbekannter Fehler"
    for attempt in range(tries):
        t0 = time.monotonic()
        try:
            hdr = {"User-Agent": UA, "Accept": "*/*", **(headers or {})}
            if impersonate:
                from curl_cffi import requests as creq  # Browser-ähnlicher Abruf (Yahoo)
                r = creq.get(url, params=params, timeout=timeout, impersonate="chrome",
                             headers=headers or None)
                status, content = r.status_code, r.content
            else:
                with requests.get(url, params=params, timeout=(8, timeout), stream=True,
                                  headers=hdr) as r:
                    status = r.status_code
                    chunks = []
                    for chunk in r.iter_content(65536):
                        chunks.append(chunk)
                        if time.monotonic() - t0 > max_seconds:
                            raise TimeoutError(f"Download dauert über {max_seconds}s")
                    content = b"".join(chunks)
            if status == 200:
                _HOST_FAILS[host] = 0
                return _Resp(status, content)
            last_err = f"HTTP {status}"
            if status in (400, 401, 403, 404):
                break
        except Exception as exc:  # noqa: BLE001
            last_err = scrub(f"{type(exc).__name__}: {exc}")[:200]
            low = last_err.lower()
            if any(w in low for w in ("timeout", "timed out", "connection", "resolve", "dauert")):
                _HOST_FAILS[host] = _HOST_FAILS.get(host, 0) + 1
                if _HOST_FAILS[host] >= 3:
                    _DEAD_HOSTS.add(host)
                    break
        time.sleep(1.5)
    raise RuntimeError(last_err)


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
def _cache_path(kind: str, name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    return CACHE_DIR / f"{kind}_{safe}.csv"


def _save_cache(kind: str, name: str, obj) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _cache_path(kind, name)
    if isinstance(obj, pd.Series):
        obj.rename("value").to_frame().to_csv(path, index_label="date", float_format="%.10g")
    else:
        obj.to_csv(path, index_label="date", float_format="%.10g")


def _load_cache(kind: str, name: str):
    path = _cache_path(kind, name)
    if not path.exists():
        return None
    df = pd.read_csv(path, parse_dates=["date"], index_col="date")
    if list(df.columns) == ["value"]:
        return df["value"].astype(float)
    return df.astype(float)


def _with_cache(kind: str, name: str, label: str, fetchers, bundle: DataBundle):
    """Probiert die Abruf-Funktionen der Reihe nach; sonst Cache."""
    errors = []
    for source_name, fn in fetchers:
        t0 = time.monotonic()
        try:
            obj = fn()
            print(f"  {label:<34} {source_name:<26} ok   {time.monotonic() - t0:5.1f}s "
                  f"{len(obj)} Zeilen", flush=True)
            _save_cache(kind, name, obj)
            idx = obj.index
            bundle.status.append(SourceStatus(label, True, source_name, len(obj),
                                              idx.max().strftime("%Y-%m-%d")))
            return obj, source_name
        except Exception as exc:  # noqa: BLE001
            msg = scrub(str(exc))
            print(f"  {label:<34} {source_name:<26} FEHLER {time.monotonic() - t0:5.1f}s {msg}",
                  flush=True)
            errors.append(f"{source_name}: {msg}")
    cached = _load_cache(kind, name)
    if cached is not None and len(cached):
        bundle.status.append(SourceStatus(label, True, "Zwischenspeicher", len(cached),
                                          cached.index.max().strftime("%Y-%m-%d"),
                                          stale=True, error=" | ".join(errors)[:400]))
        return cached, "Zwischenspeicher"
    bundle.status.append(SourceStatus(label, False, "", 0, "", error=" | ".join(errors)[:400]))
    return None, ""


# ---------------------------------------------------------------------------
# FRED
# ---------------------------------------------------------------------------
def fetch_fred(series_id: str, start: str = HISTORY_START) -> pd.Series:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        r = http_get("https://api.stlouisfed.org/fred/series/observations",
                     params={"series_id": series_id, "api_key": key, "file_type": "json",
                             "observation_start": start})
        obs = r.json().get("observations", [])
        dates = [o["date"] for o in obs]
        values = [o["value"] for o in obs]
    else:
        r = http_get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                     params={"id": series_id, "cosd": start})
        text = r.text.lstrip("﻿")
        df = pd.read_csv(io.StringIO(text))
        if df.shape[1] < 2:
            raise RuntimeError("unerwartetes CSV-Format")
        dates = df.iloc[:, 0].tolist()
        values = df.iloc[:, 1].tolist()
    s = pd.Series(pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(),
                  index=pd.to_datetime(pd.Series(dates), errors="coerce"), name=series_id)
    s = s[s.index.notna()].dropna().sort_index()
    s = s[~s.index.duplicated(keep="last")]
    if len(s) < 8:
        raise RuntimeError(f"zu wenige Werte ({len(s)})")
    return s.astype(float)


# ---------------------------------------------------------------------------
# COT (CFTC, Legacy Futures Only, Non-Commercials)
# ---------------------------------------------------------------------------
def _norm(col: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(col).lower())


def _pick(columns, must: list[str], exclude: list[str]) -> str:
    for c in columns:
        n = _norm(c)
        if all(m in n for m in must) and not any(x in n for x in exclude):
            return c
    raise KeyError(f"Spalte {must} nicht gefunden")


_COT_EXCLUDE = ["change", "pct", "trader", "old", "other", "spread", "conc"]


def _cot_frame(df: pd.DataFrame, date_col: str) -> pd.DataFrame:
    long_col = _pick(df.columns, ["noncomm", "long", "all"], _COT_EXCLUDE)
    short_col = _pick(df.columns, ["noncomm", "short", "all"], _COT_EXCLUDE)
    oi_col = _pick(df.columns, ["openinterest", "all"], _COT_EXCLUDE)
    # Kleinspekulanten ("nonreportable"): Näherung für die Positionierung privater Trader
    small_long_col = _pick(df.columns, ["nonrep", "long", "all"], _COT_EXCLUDE)
    small_short_col = _pick(df.columns, ["nonrep", "short", "all"], _COT_EXCLUDE)
    dates = pd.to_datetime(df[date_col].astype(str).str.slice(0, 10), errors="coerce")
    out = pd.DataFrame({
        "long": pd.to_numeric(df[long_col], errors="coerce").to_numpy(),
        "short": pd.to_numeric(df[short_col], errors="coerce").to_numpy(),
        "oi": pd.to_numeric(df[oi_col], errors="coerce").to_numpy(),
        "small_long": pd.to_numeric(df[small_long_col], errors="coerce").to_numpy(),
        "small_short": pd.to_numeric(df[small_short_col], errors="coerce").to_numpy(),
    }, index=pd.DatetimeIndex(dates))
    out = out[out.index.notna()].dropna().sort_index()
    out = out[~out.index.duplicated(keep="last")]
    if len(out) < 30:
        raise RuntimeError(f"zu wenige COT-Wochen ({len(out)})")
    return out.astype(float)


def fetch_cot_socrata(code: str) -> pd.DataFrame:
    r = http_get("https://publicreporting.cftc.gov/resource/6dca-aqww.json",
                 params={"cftc_contract_market_code": code,
                         "$order": "report_date_as_yyyy_mm_dd DESC",
                         "$limit": 400})
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("keine Zeilen")
    df = pd.DataFrame(rows)
    date_col = _pick(df.columns, ["reportdate"], [])
    return _cot_frame(df, date_col)


_COT_ZIP_CACHE: dict[int, pd.DataFrame] = {}


def fetch_cot_zip(code: str, years: int = 5) -> pd.DataFrame:
    this_year = pd.Timestamp.now().year
    frames = []
    for y in range(this_year - years + 1, this_year + 1):
        if y not in _COT_ZIP_CACHE:
            try:
                r = http_get(f"https://www.cftc.gov/files/dea/history/deacot{y}.zip")
                z = zipfile.ZipFile(io.BytesIO(r.content))
                _COT_ZIP_CACHE[y] = pd.read_csv(z.open(z.namelist()[0]), dtype=str,
                                                low_memory=False)
            except Exception:  # noqa: BLE001
                _COT_ZIP_CACHE[y] = pd.DataFrame()
        if len(_COT_ZIP_CACHE[y]):
            frames.append(_COT_ZIP_CACHE[y])
    if not frames:
        raise RuntimeError("keine Jahresdateien")
    df = pd.concat(frames, ignore_index=True)
    code_col = _pick(df.columns, ["contractmarketcode"], [])
    df = df[df[code_col].astype(str).str.strip() == code]
    date_col = _pick(df.columns, ["yyyymmdd"], [])
    return _cot_frame(df, date_col)


# ---------------------------------------------------------------------------
# Kurse
# ---------------------------------------------------------------------------
def _check_prices(s: pd.Series) -> pd.Series:
    s = s.dropna()
    s = s[s > 0]
    s = s[~s.index.duplicated(keep="last")].sort_index()
    if len(s) < 400:
        raise RuntimeError(f"zu wenige Kurse ({len(s)})")
    age = (pd.Timestamp.now().normalize() - s.index.max()).days
    if age > 10:
        raise RuntimeError(f"letzter Kurs {age} Tage alt")
    return s.astype(float)


def fetch_yahoo(symbol: str, years: int = 17) -> pd.Series:
    now = int(time.time())
    start = now - int(years * 365.25 * 86400)
    params = {"period1": start, "period2": now, "interval": "1d",
              "includePrePost": "false", "events": "div,splits"}
    errors = []
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}"
        for imp in (True, False):
            try:
                r = http_get(url, params=params, tries=2, impersonate=imp)
                res = r.json()["chart"]["result"][0]
                ts = np.asarray(res["timestamp"], dtype="int64")
                off = int(res.get("meta", {}).get("gmtoffset") or 0)
                close = res["indicators"]["quote"][0]["close"]
                idx = pd.to_datetime(ts + off, unit="s").normalize()
                s = pd.Series(pd.to_numeric(pd.Series(close), errors="coerce").to_numpy(),
                              index=idx, name=symbol)
                return _check_prices(s)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}{'/cffi' if imp else ''}: {exc}")
    raise RuntimeError("; ".join(errors)[:300])


def fetch_stooq(symbol: str) -> pd.Series:
    r = http_get("https://stooq.com/q/d/l/", params={"s": symbol, "i": "d"})
    text = r.text.strip()
    if not text.lower().startswith("date"):
        raise RuntimeError(text[:80] or "leere Antwort")
    df = pd.read_csv(io.StringIO(text))
    s = pd.Series(pd.to_numeric(df["Close"], errors="coerce").to_numpy(),
                  index=pd.to_datetime(df["Date"]), name=symbol)
    return _check_prices(s)


def fetch_price(kind: str, symbol: str) -> pd.Series:
    if kind == "yahoo":
        return fetch_yahoo(symbol)
    if kind == "stooq":
        return fetch_stooq(symbol)
    if kind == "fred":
        return _check_prices(fetch_fred(symbol, start="2009-01-01"))
    raise ValueError(kind)


# ---------------------------------------------------------------------------
# Wirtschaftskalender (TradingView): Ist-Wert, Analystenprognose, Vorwert
# ---------------------------------------------------------------------------
TV_URL = "https://economic-calendar.tradingview.com/events"
TV_HEADERS = {"Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/",
              "Accept": "application/json"}
CALENDAR_START = pd.Timestamp("2019-01-01")
CALENDAR_CACHE = CACHE_DIR / "calendar_US.csv"
CALENDAR_COLUMNS = ["id", "title", "date", "ref", "period", "actual", "forecast", "previous"]


def calendar_patterns() -> list[str]:
    pats = []
    for f in config.MACRO_FACTORS:
        pats += f.get("cal", [])
    for v in config.CALENDAR_SERIES.values():
        pats += v
    return sorted(set(pats))


def _num(v) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return float("nan")
    return x if np.isfinite(x) else float("nan")


def _utc_naive(values) -> pd.Series:
    return pd.to_datetime(pd.Series(values), errors="coerce", utc=True).dt.tz_convert(None)


def _tv_chunk(frm: pd.Timestamp, to: pd.Timestamp, rx: re.Pattern) -> list[dict]:
    r = http_get(TV_URL, headers=TV_HEADERS, max_seconds=60,
                 params={"from": frm.strftime("%Y-%m-%dT00:00:00.000Z"),
                         "to": to.strftime("%Y-%m-%dT23:59:59.000Z"), "countries": "US"})
    d = r.json()
    res = d.get("result") if isinstance(d, dict) else d
    if not isinstance(res, list):
        raise RuntimeError("unerwartetes Kalender-Format")
    rows = []
    for e in res:
        title = str(e.get("title") or "").strip()
        if not rx.search(title):
            continue
        rows.append({"id": str(e.get("id")), "title": title, "date": e.get("date"),
                     "ref": e.get("referenceDate"), "period": str(e.get("period") or ""),
                     "actual": _num(e.get("actualRaw")), "forecast": _num(e.get("forecastRaw")),
                     "previous": _num(e.get("previousRaw"))})
    return rows


def _calendar_frame(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=CALENDAR_COLUMNS)
    if df.empty:
        return df
    df["date"] = _utc_naive(df["date"]).to_numpy()
    df["ref"] = _utc_naive(df["ref"]).dt.normalize().to_numpy()
    for c in ("actual", "forecast", "previous"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["date"])


def load_calendar_cache() -> pd.DataFrame | None:
    if not CALENDAR_CACHE.exists():
        return None
    df = pd.read_csv(CALENDAR_CACHE, dtype={"id": str, "title": str, "period": str})
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["ref"] = pd.to_datetime(df["ref"], errors="coerce")
    return df


def fetch_calendar() -> pd.DataFrame:
    rx = re.compile("|".join(f"(?:{p})" for p in calendar_patterns()))
    cached = load_calendar_cache()
    now = pd.Timestamp.now().normalize()
    end = now + pd.Timedelta(days=21)
    full = cached is None or cached.empty or cached["date"].min() > CALENDAR_START + pd.Timedelta(days=45)
    start = CALENDAR_START if full else now - pd.Timedelta(days=75)
    rows, t = [], start
    while t <= end:
        t2 = min(t + pd.Timedelta(days=91), end)
        rows += _tv_chunk(t, t2, rx)
        t = t2 + pd.Timedelta(days=1)
    new = _calendar_frame(rows)
    recent = new[(new["date"] >= now - pd.Timedelta(days=60)) & new["actual"].notna()]
    if len(recent) < 5:
        raise RuntimeError(f"zu wenige aktuelle Termine ({len(recent)})")
    if cached is not None and not cached.empty and not full:
        new = pd.concat([cached[~cached["id"].isin(new["id"])], new], ignore_index=True)
    new = new.sort_values("date").drop_duplicates("id", keep="last").reset_index(drop=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    new.to_csv(CALENDAR_CACHE, index=False, float_format="%.10g")
    return new


# ---------------------------------------------------------------------------
# Retail-Sentiment: Myfxbook Community Outlook (kostenloses Konto nötig)
# ---------------------------------------------------------------------------
MYFXBOOK_API = "https://www.myfxbook.com/api"
MYFXBOOK_CACHE = CACHE_DIR / "myfxbook.json"
MYFXBOOK_HISTORY = CACHE_DIR / "myfxbook_history.csv"


def myfxbook_configured() -> bool:
    return bool(os.environ.get("MYFXBOOK_EMAIL", "").strip() and os.environ.get("MYFXBOOK_PASSWORD", "").strip())


def fetch_myfxbook() -> dict:
    from urllib.parse import unquote
    email = os.environ.get("MYFXBOOK_EMAIL", "").strip()
    password = os.environ.get("MYFXBOOK_PASSWORD", "").strip()
    r = http_get(f"{MYFXBOOK_API}/login.json", params={"email": email, "password": password}, tries=1)
    j = r.json()
    if j.get("error"):
        raise RuntimeError(f"Login fehlgeschlagen: {j.get('message', '')}")
    session = unquote(str(j.get("session", "")))
    try:
        r2 = http_get(f"{MYFXBOOK_API}/get-community-outlook.json", params={"session": session}, tries=1)
        j2 = r2.json()
        if j2.get("error"):
            raise RuntimeError(f"Outlook: {j2.get('message', '')}")
        out = {}
        for s in j2.get("symbols", []):
            name = re.sub(r"[^A-Z0-9]", "", str(s.get("name", "")).upper())
            long_pct, short_pct = _num(s.get("longPercentage")), _num(s.get("shortPercentage"))
            if name and np.isfinite(long_pct) and np.isfinite(short_pct):
                out[name] = {"long": long_pct, "short": short_pct,
                             "long_pos": _num(s.get("longPositions")),
                             "short_pos": _num(s.get("shortPositions"))}
        if not out:
            raise RuntimeError("keine Symbole")
        return out
    finally:
        try:
            http_get(f"{MYFXBOOK_API}/logout.json", params={"session": session}, tries=1)
        except Exception:  # noqa: BLE001
            pass


def _store_myfxbook(symbols: dict, when: str) -> None:
    import json as _json
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    MYFXBOOK_CACHE.write_text(_json.dumps({"time": when, "symbols": symbols}, ensure_ascii=False))
    keep = set(config.DXY_BASKET)
    for a in config.ASSETS:
        if isinstance(a["myfxbook"], list):
            keep.update(a["myfxbook"])
    rows = [{"time": when, "symbol": k, "long": v["long"], "short": v["short"]}
            for k, v in symbols.items() if k in keep]
    if rows:
        new = pd.DataFrame(rows)
        if MYFXBOOK_HISTORY.exists():
            new = pd.concat([pd.read_csv(MYFXBOOK_HISTORY), new], ignore_index=True)
        new.drop_duplicates(["time", "symbol"], keep="last").to_csv(MYFXBOOK_HISTORY, index=False)


def _load_myfxbook() -> tuple[dict, str]:
    import json as _json
    if not MYFXBOOK_CACHE.exists():
        return {}, ""
    d = _json.loads(MYFXBOOK_CACHE.read_text())
    return d.get("symbols", {}), d.get("time", "")


# ---------------------------------------------------------------------------
# Alles abrufen
# ---------------------------------------------------------------------------
SOURCE_NAMES = {"yahoo": "Yahoo Finance", "stooq": "Stooq", "fred": "FRED"}


def fred_series_needed() -> list[str]:
    ids = []
    for f in config.MACRO_FACTORS:
        if not f["series"].startswith("cal:"):
            ids.append(f["series"])
        if f.get("fallback_series"):
            ids.append(f["fallback_series"])
    return list(dict.fromkeys(ids))


def fetch_all() -> DataBundle:
    b = DataBundle()

    print("US-Makrodaten (FRED):", flush=True)
    for sid in fred_series_needed():
        s, _ = _with_cache("fred", sid, f"FRED {sid}",
                           [("FRED", lambda sid=sid: fetch_fred(sid))], b)
        if s is not None:
            b.macro[sid] = s

    print("Wirtschaftskalender (TradingView):", flush=True)
    t0 = time.monotonic()
    try:
        b.calendar = fetch_calendar()
        n = int(b.calendar["actual"].notna().sum())
        print(f"  {'Kalender':<34} {'TradingView':<26} ok   {time.monotonic() - t0:5.1f}s "
              f"{len(b.calendar)} Termine", flush=True)
        b.status.append(SourceStatus("Wirtschaftskalender (Prognosen)", True, "TradingView", n,
                                     b.calendar.loc[b.calendar["actual"].notna(), "date"].max()
                                     .strftime("%Y-%m-%d")))
    except Exception as exc:  # noqa: BLE001
        msg = scrub(str(exc))
        print(f"  {'Kalender':<34} {'TradingView':<26} FEHLER {msg}", flush=True)
        cached = load_calendar_cache()
        if cached is not None and not cached.empty:
            b.calendar = cached
            b.status.append(SourceStatus("Wirtschaftskalender (Prognosen)", True, "Zwischenspeicher",
                                         int(cached["actual"].notna().sum()),
                                         cached["date"].max().strftime("%Y-%m-%d"), stale=True, error=msg))
        else:
            b.status.append(SourceStatus("Wirtschaftskalender (Prognosen)", False, error=msg))

    print("Prüfreihen (FRED):", flush=True)
    for aid, sid in config.VALIDATION_SERIES.items():
        s, _ = _with_cache("fred", sid, f"FRED {sid} (Prüfung)",
                           [("FRED", lambda sid=sid: fetch_fred(sid, start="2024-01-01"))], b)
        if s is not None:
            b.validation[aid] = s

    print("Retail-Sentiment (Myfxbook):", flush=True)
    if myfxbook_configured():
        now = pd.Timestamp.now(tz="Europe/Berlin").strftime("%Y-%m-%d %H:%M")
        try:
            b.crowd = fetch_myfxbook()
            b.crowd_time = now
            _store_myfxbook(b.crowd, now)
            print(f"  {'Myfxbook':<34} {'Community Outlook':<26} ok   {len(b.crowd)} Symbole", flush=True)
            b.status.append(SourceStatus("Retail-Sentiment (Myfxbook)", True, "Myfxbook", len(b.crowd),
                                         now[:10]))
        except Exception as exc:  # noqa: BLE001
            msg = scrub(str(exc))
            print(f"  {'Myfxbook':<34} {'Community Outlook':<26} FEHLER {msg}", flush=True)
            b.crowd, b.crowd_time = _load_myfxbook()
            ok = bool(b.crowd)
            b.status.append(SourceStatus("Retail-Sentiment (Myfxbook)", ok,
                                         "Zwischenspeicher" if ok else "", len(b.crowd),
                                         b.crowd_time[:10], stale=ok, error=msg))
    else:
        print("  nicht eingerichtet (Ersatz: CFTC-Kleinspekulanten)", flush=True)

    print("COT (CFTC):", flush=True)
    for a in config.ASSETS:
        code = a["cot"]
        df, _ = _with_cache("cot", code, f"COT {a['cot_name']}",
                            [("CFTC API", lambda code=code: fetch_cot_socrata(code)),
                             ("CFTC Jahresdateien", lambda code=code: fetch_cot_zip(code))], b)
        if df is not None:
            b.cot[a["id"]] = df

    print("Kurse:", flush=True)
    for a in config.ASSETS:
        fetchers = [(f"{SOURCE_NAMES[k]} {sym}", lambda k=k, sym=sym: fetch_price(k, sym))
                    for k, sym in a["prices"]]
        s, src = _with_cache("price", a["id"], f"Kurse {a['name']}", fetchers, b)
        if s is not None:
            b.prices[a["id"]] = s
            b.price_source[a["id"]] = src

    return b
