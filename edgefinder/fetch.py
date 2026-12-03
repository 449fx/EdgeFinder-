"""
Datenabruf: US-Makrodaten (FRED), Wirtschaftskalender (TradingView), COT (CFTC),
Retail-Sentiment (Myfxbook) und Kurse (Gold/Silber als USD-Spot über CNBC + Swissquote,
Indizes über Yahoo).

Jede Quelle wird einzeln abgerufen. Schlägt ein Abruf fehl, wird die zuletzt
gespeicherte Kopie aus data/cache verwendet und als "veraltet" markiert.
Die Seite läuft alle 15 Minuten; Quellen, die sich selten ändern (FRED, COT,
Myfxbook), werden nur in ihrem eigenen Takt neu geladen (siehe fetch_log.json).
"""
from __future__ import annotations

import io
import json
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
    live: dict = field(default_factory=dict)     # asset_id -> {"price", "time" (UTC, ISO), "source"}
    screener: dict = field(default_factory=dict)  # asset_id -> TradingView-Gegenprobe (Kurs, SMA50, SMA200)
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


# ---------------------------------------------------------------------------
# Abruf-Takt: Die Seite läuft alle 15 Minuten. Quellen, die sich selten ändern,
# werden nur in ihrem eigenen Takt geladen, sonst aus dem Zwischenspeicher.
# ---------------------------------------------------------------------------
FETCH_LOG = CACHE_DIR / "fetch_log.json"


def _utcnow() -> pd.Timestamp:
    return pd.Timestamp.now(tz="UTC")


def force_refresh() -> bool:
    """Manuelle Läufe und Code-Änderungen laden alles neu."""
    return os.environ.get("FORCE_REFRESH", "").strip().lower() in ("1", "true", "yes")


class FetchLog:
    """Merkt sich, wann welche Quelle zuletzt geladen wurde (data/cache/fetch_log.json)."""

    def __init__(self, path: Path = FETCH_LOG):
        self.path = path
        try:
            self.d = json.loads(path.read_text())
        except Exception:  # noqa: BLE001
            self.d = {}
        self.d.setdefault("groups", {})
        self.d.setdefault("items", {})

    def last(self, group: str) -> pd.Timestamp | None:
        try:
            return pd.Timestamp(self.d["groups"][group])
        except Exception:  # noqa: BLE001
            return None

    def due(self, group: str, minutes: float, now: pd.Timestamp | None = None) -> bool:
        if force_refresh():
            return True
        last = self.last(group)
        now = now if now is not None else _utcnow()
        return last is None or (now - last) >= pd.Timedelta(minutes=minutes) - pd.Timedelta(seconds=30)

    def mark(self, group: str, now: pd.Timestamp | None = None) -> None:
        self.d["groups"][group] = (now if now is not None else _utcnow()).isoformat(timespec="seconds")

    def item(self, key: str) -> dict:
        return self.d["items"].get(key, {})

    def item_ok(self, key: str, source: str) -> None:
        self.d["items"][key] = {"src": source, "ok": _utcnow().isoformat(timespec="seconds"), "err": ""}

    def item_failed(self, key: str, error: str) -> None:
        cur = dict(self.d["items"].get(key, {}))
        cur["err"] = error[:300]
        self.d["items"][key] = cur

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.d, ensure_ascii=False, indent=1, sort_keys=True))


def berlin_hm(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return pd.Timestamp(iso).tz_convert("Europe/Berlin").strftime("%d.%m. %H:%M")
    except Exception:  # noqa: BLE001
        return ""


def _with_cache(kind: str, name: str, label: str, fetchers, bundle: DataBundle,
                log: FetchLog | None = None, due: bool = True):
    """Probiert die Abruf-Funktionen der Reihe nach; sonst Cache.
    due=False: planmäßig nicht neu laden, sondern den Zwischenspeicher nehmen."""
    key = f"{kind}:{name}"
    if not due:
        cached = _load_cache(kind, name)
        if cached is not None and len(cached):
            info = log.item(key) if log else {}
            src = info.get("src") or "Zwischenspeicher"
            when = berlin_hm(info.get("ok"))
            print(f"  {label:<34} {'planmäßig aus Speicher':<26} {len(cached)} Zeilen", flush=True)
            bundle.status.append(SourceStatus(label, True, f"{src}, geladen {when}" if when else src,
                                              len(cached), cached.index.max().strftime("%Y-%m-%d"),
                                              stale=bool(info.get("err")), error=info.get("err", "")))
            return cached, src
    errors = []
    for source_name, fn in fetchers:
        t0 = time.monotonic()
        try:
            obj = fn()
            print(f"  {label:<34} {source_name:<26} ok   {time.monotonic() - t0:5.1f}s "
                  f"{len(obj)} Zeilen", flush=True)
            _save_cache(kind, name, obj)
            if log:
                log.item_ok(key, source_name)
            idx = obj.index
            bundle.status.append(SourceStatus(label, True, source_name, len(obj),
                                              idx.max().strftime("%Y-%m-%d")))
            return obj, source_name
        except Exception as exc:  # noqa: BLE001
            msg = scrub(str(exc))
            print(f"  {label:<34} {source_name:<26} FEHLER {time.monotonic() - t0:5.1f}s {msg}",
                  flush=True)
            errors.append(f"{source_name}: {msg}")
    err = " | ".join(errors)[:400]
    if log:
        log.item_failed(key, err)
    cached = _load_cache(kind, name)
    if cached is not None and len(cached):
        bundle.status.append(SourceStatus(label, True, "Zwischenspeicher", len(cached),
                                          cached.index.max().strftime("%Y-%m-%d"),
                                          stale=True, error=err))
        return cached, "Zwischenspeicher"
    bundle.status.append(SourceStatus(label, False, "", 0, "", error=err))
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
                s = _check_prices(s)
                qt = res.get("meta", {}).get("regularMarketTime")
                if qt:
                    s.attrs["quote_time"] = pd.Timestamp(int(qt), unit="s", tz="UTC").isoformat()
                return s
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
    if kind == "cnbc":
        return fetch_cnbc(symbol)
    if kind == "stooq":
        return fetch_stooq(symbol)
    if kind == "fred":
        return _check_prices(fetch_fred(symbol, start="2009-01-01"))
    raise ValueError(kind)


# ---------------------------------------------------------------------------
# Spotkurse in USD (Gold XAU/USD, Silber XAG/USD):
# Tagesschlusskurse von CNBC (XAU=, XAG=; Tageswechsel 17:00 New York wie beim Broker),
# dazu der aktuelle Kurs (Mitte aus Geld/Brief) von Swissquote.
# ---------------------------------------------------------------------------
CNBC_BARS = "https://ts-api.cnbc.com/harmony/app/bars/{sym}/1D/{start}/{end}/adjusted/EST5EDT.json"
SWISSQUOTE = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{base}/{ccy}"


def parse_cnbc(payload: dict, symbol: str = "") -> pd.Series:
    bars = ((payload or {}).get("barData") or {}).get("priceBars") or []
    if not bars:
        raise RuntimeError("keine Kerzen")
    idx = pd.to_datetime([str(b.get("tradeTime", ""))[:8] for b in bars], format="%Y%m%d", errors="coerce")
    vals = pd.to_numeric(pd.Series([b.get("close") for b in bars]), errors="coerce").to_numpy()
    s = pd.Series(vals, index=idx, name=symbol)
    s = s[s.index.notna()]
    # CNBC liefert seit 2025 auch Samstag/Sonntag (Kopie des Freitagskurses). Weg damit, sonst
    # umfassen 200 "Tage" nur gut 7 statt 9 Monate und die gleitenden Durchschnitte stimmen nicht.
    return s[s.index.dayofweek < 5]


def fetch_cnbc(symbol: str, start: str = "2000-01-01") -> pd.Series:
    end = (_utcnow() + pd.Timedelta(days=1)).strftime("%Y%m%d000000")
    url = CNBC_BARS.format(sym=quote(symbol, safe="."), start=pd.Timestamp(start).strftime("%Y%m%d000000"),
                           end=end)
    r = http_get(url, tries=2)
    return _check_prices(parse_cnbc(r.json(), symbol))


def parse_swissquote(payload) -> dict:
    """Mitte aus Geld/Brief je Handelsplattform; Median über die Plattformen."""
    mids, times = [], []
    for plat in payload or []:
        for p in plat.get("spreadProfilePrices") or []:
            bid, ask = _num(p.get("bid")), _num(p.get("ask"))
            if np.isfinite(bid) and np.isfinite(ask) and 0 < bid <= ask:
                mids.append((bid + ask) / 2)
                break
        ts = _num(plat.get("ts"))
        if np.isfinite(ts) and ts > 0:
            times.append(ts / 1000 if ts > 1e11 else ts)
    if not mids:
        raise RuntimeError("keine Kurse")
    lo, hi = min(mids), max(mids)
    if hi / lo - 1 > 0.003:
        raise RuntimeError(f"Plattformen uneinig ({lo:.4f} bis {hi:.4f})")
    t = pd.Timestamp(max(times), unit="s", tz="UTC") if times else _utcnow()
    return {"price": float(np.median(mids)), "time": t}


def fetch_swissquote(base: str, ccy: str = "USD") -> dict:
    r = http_get(SWISSQUOTE.format(base=base, ccy=ccy), tries=2, timeout=10, max_seconds=15)
    return parse_swissquote(r.json())


def trading_day(ts: pd.Timestamp) -> pd.Timestamp | None:
    """Handelstag eines Zeitpunkts (Tageswechsel 17:00 New York, wie bei Brokern). None am Wochenende."""
    ny = pd.Timestamp(ts).tz_convert("America/New_York")
    d = (ny + pd.Timedelta(hours=7)).tz_localize(None).normalize()
    return d if d.dayofweek < 5 else None


def append_live(hist: pd.Series, q: dict, now: pd.Timestamp | None = None) -> pd.Series:
    """Hängt den aktuellen Kurs als Wert des laufenden Handelstags an (ersetzt ihn, falls vorhanden)."""
    now = now if now is not None else _utcnow()
    if (now - q["time"]) > pd.Timedelta(days=4):
        return hist
    day = trading_day(q["time"])
    if day is None or (len(hist) and day < hist.index.max()):
        return hist
    out = hist.copy()
    out.loc[day] = float(q["price"])
    return out.sort_index()


def fetch_spot(metal: str, live_out: dict, use_cache: bool = False) -> pd.Series:
    """Spotkurs XAU/USD bzw. XAG/USD: Verlauf (CNBC oder Zwischenspeicher) plus Live-Kurs (Swissquote)."""
    if use_cache:
        hist = _load_cache("spot", metal)
        if hist is None or not len(hist):
            raise RuntimeError("kein Spot-Zwischenspeicher")
        hist = _check_prices(hist[hist.index.dayofweek < 5])
    else:
        hist = fetch_cnbc(f"{metal}=")
        _save_cache("spot", metal, hist)
    try:
        q = fetch_swissquote(metal)
    except Exception as exc:  # noqa: BLE001
        print(f"    Live-Kurs {metal}/USD (Swissquote) nicht verfügbar: {scrub(str(exc))}", flush=True)
        if use_cache:
            raise
        return hist
    out = append_live(hist, q)
    live_out.update(price=float(q["price"]), time=q["time"].isoformat(), source="Swissquote")
    return out


# ---------------------------------------------------------------------------
# Gegenprobe: TradingView-Screener (Kurs, SMA50, SMA200) für den Prüflauf
# ---------------------------------------------------------------------------
TV_SCAN = "https://scanner.tradingview.com/global/scan"


def fetch_tv_screener() -> dict:
    tickers = [t for a in config.ASSETS for t in a.get("tv", [])]
    if _elapsed() > RUN_BUDGET_SECONDS:
        raise RuntimeError("Zeitbudget aufgebraucht")
    payload = {"symbols": {"tickers": tickers, "query": {"types": []}},
               "columns": ["close", "SMA50", "SMA200", "change"]}
    r = requests.post(TV_SCAN, json=payload, timeout=(6, 15),
                      headers={"User-Agent": UA, "Origin": "https://www.tradingview.com",
                               "Referer": "https://www.tradingview.com/"})
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    rows = {d.get("s"): d.get("d") for d in r.json().get("data", []) if d.get("s")}
    out = {}
    for a in config.ASSETS:
        for t in a.get("tv", []):
            d = rows.get(t)
            if d and len(d) >= 3 and d[0]:
                out[a["id"]] = {"symbol": t, "close": float(d[0]),
                                "sma50": float(d[1]) if d[1] else None,
                                "sma200": float(d[2]) if d[2] else None,
                                "change": float(d[3]) if len(d) > 3 and d[3] is not None else None}
                break
    return out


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
SOURCE_NAMES = {"yahoo": "Yahoo Finance", "cnbc": "CNBC", "stooq": "Stooq", "fred": "FRED"}


def fred_series_needed() -> list[str]:
    ids = []
    for f in config.MACRO_FACTORS:
        if not f["series"].startswith("cal:"):
            ids.append(f["series"])
        if f.get("fallback_series"):
            ids.append(f["fallback_series"])
    return list(dict.fromkeys(ids))


def expected_cot_date(now: pd.Timestamp) -> pd.Timestamp:
    """Stichtag (Dienstag) des zuletzt fälligen COT-Berichts (erscheint freitags 15:30 New York)."""
    ny = pd.Timestamp(now).tz_convert("America/New_York")
    fri = (ny - pd.Timedelta(days=(ny.dayofweek - 4) % 7)).normalize() + pd.Timedelta(hours=15, minutes=30)
    if fri > ny:
        fri -= pd.Timedelta(days=7)
    return (fri - pd.Timedelta(days=3)).tz_localize(None).normalize()


def cot_due(log: FetchLog, now: pd.Timestamp | None = None) -> bool:
    now = now if now is not None else _utcnow()
    if log.due("cot", config.REFRESH_MINUTES["cot"], now):
        return True
    latest = []
    for a in config.ASSETS:
        c = _load_cache("cot", a["cot"])
        if c is None or not len(c):
            return True
        latest.append(c.index.max())
    # Neuer Bericht fällig, aber noch nicht da (z. B. Feiertag): alle 30 Minuten nachsehen
    return min(latest) < expected_cot_date(now) and log.due("cot", 30, now)


def fred_due(log: FetchLog, calendar: pd.DataFrame | None, now: pd.Timestamp | None = None) -> bool:
    now = now if now is not None else _utcnow()
    if log.due("fred", config.REFRESH_MINUTES["fred"], now):
        return True
    if calendar is not None and not calendar.empty:
        t = now.tz_convert("UTC").tz_localize(None)
        recent = calendar[(calendar["date"] <= t) & (calendar["date"] >= t - pd.Timedelta(hours=4))]
        if len(recent):   # nach einer Veröffentlichung bei jedem Lauf nachsehen, bis FRED nachzieht
            return log.due("fred", 10, now)
    return False


def fetch_all() -> DataBundle:
    b = DataBundle()
    log = FetchLog()
    now = _utcnow()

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

    due = fred_due(log, b.calendar, now)
    print(f"US-Makrodaten (FRED){'' if due else ' – planmäßig aus dem Speicher'}:", flush=True)
    for sid in fred_series_needed():
        s, _ = _with_cache("fred", sid, f"FRED {sid}",
                           [("FRED", lambda sid=sid: fetch_fred(sid))], b, log, due)
        if s is not None:
            b.macro[sid] = s
    print("Prüfreihen (FRED):", flush=True)
    for aid, sid in config.VALIDATION_SERIES.items():
        s, _ = _with_cache("fred", sid, f"FRED {sid} (Prüfung)",
                           [("FRED", lambda sid=sid: fetch_fred(sid, start="2024-01-01"))], b, log, due)
        if s is not None:
            b.validation[aid] = s
    if due:
        log.mark("fred", now)

    print("Retail-Sentiment (Myfxbook):", flush=True)
    label = "Retail-Sentiment (Myfxbook)"
    if myfxbook_configured():
        info = log.item("myfxbook")
        if not log.due("myfxbook", config.REFRESH_MINUTES["myfxbook"], now) and MYFXBOOK_CACHE.exists():
            b.crowd, b.crowd_time = _load_myfxbook()
            print(f"  {'Myfxbook':<34} {'planmäßig aus Speicher':<26} {len(b.crowd)} Symbole "
                  f"(Stand {b.crowd_time})", flush=True)
            b.status.append(SourceStatus(label, bool(b.crowd), f"Myfxbook, geladen {b.crowd_time[-5:]}",
                                         len(b.crowd), b.crowd_time[:10],
                                         stale=bool(info.get("err")), error=info.get("err", "")))
        else:
            log.mark("myfxbook", now)
            stamp = now.tz_convert("Europe/Berlin").strftime("%Y-%m-%d %H:%M")
            try:
                b.crowd = fetch_myfxbook()
                b.crowd_time = stamp
                _store_myfxbook(b.crowd, stamp)
                log.item_ok("myfxbook", "Myfxbook")
                print(f"  {'Myfxbook':<34} {'Community Outlook':<26} ok   {len(b.crowd)} Symbole", flush=True)
                b.status.append(SourceStatus(label, True, "Myfxbook", len(b.crowd), stamp[:10]))
            except Exception as exc:  # noqa: BLE001
                msg = scrub(str(exc))
                log.item_failed("myfxbook", msg)
                print(f"  {'Myfxbook':<34} {'Community Outlook':<26} FEHLER {msg}", flush=True)
                b.crowd, b.crowd_time = _load_myfxbook()
                ok = bool(b.crowd)
                b.status.append(SourceStatus(label, ok, "Zwischenspeicher" if ok else "", len(b.crowd),
                                             b.crowd_time[:10], stale=ok, error=msg))
    else:
        print("  nicht eingerichtet (Ersatz: CFTC-Kleinspekulanten)", flush=True)

    due = cot_due(log, now)
    print(f"COT (CFTC){'' if due else ' – planmäßig aus dem Speicher'}:", flush=True)
    for a in config.ASSETS:
        code = a["cot"]
        df, _ = _with_cache("cot", code, f"COT {a['cot_name']}",
                            [("CFTC API", lambda code=code: fetch_cot_socrata(code)),
                             ("CFTC Jahresdateien", lambda code=code: fetch_cot_zip(code))], b, log, due)
        if df is not None:
            b.cot[a["id"]] = df
    if due:
        log.mark("cot", now)

    print("Kurse:", flush=True)
    for a in config.ASSETS:
        live: dict = {}
        fetchers = []
        for k, sym in a["prices"]:
            if k == "spot":
                fetchers.append((f"CNBC {sym}= + Swissquote", lambda sym=sym, live=live: fetch_spot(sym, live)))
                fetchers.append((f"Spot-Speicher + Swissquote",
                                 lambda sym=sym, live=live: fetch_spot(sym, live, use_cache=True)))
            else:
                fetchers.append((f"{SOURCE_NAMES[k]} {sym}", lambda k=k, sym=sym: fetch_price(k, sym)))
        s, src = _with_cache("price", a["id"], f"Kurse {a['name']}", fetchers, b, log)
        if s is not None:
            b.prices[a["id"]] = s
            b.price_source[a["id"]] = src
            if live and "Swissquote" in src:
                b.live[a["id"]] = live
            elif s.attrs.get("quote_time"):
                b.live[a["id"]] = {"price": float(s.iloc[-1]), "time": s.attrs["quote_time"], "source": src}

    print("Gegenprobe (TradingView-Screener):", flush=True)
    try:
        b.screener = fetch_tv_screener()
        print(f"  {'Screener':<34} {'TradingView':<26} ok   {len(b.screener)} Märkte", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"  {'Screener':<34} {'TradingView':<26} FEHLER {scrub(str(exc))}", flush=True)

    try:
        log.save()
    except Exception as exc:  # noqa: BLE001
        print(f"  Abruf-Protokoll nicht gespeichert: {exc}", flush=True)
    return b
