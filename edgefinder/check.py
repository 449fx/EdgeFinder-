"""Kurzer Verbindungstest zu allen Datenquellen (nur zur Fehlersuche).  python -m edgefinder.check"""
from __future__ import annotations

import json
import os
import time
from collections import Counter

import requests

from .fetch import UA, scrub

URLS = [
    ("FRED CSV", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=UNRATE&cosd=2025-01-01", False),
    ("FRED API", "https://api.stlouisfed.org/fred/series?series_id=UNRATE", False),
    ("CFTC API", "https://publicreporting.cftc.gov/resource/6dca-aqww.json?$limit=1", False),
    ("Yahoo", "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=5d&interval=1d", False),
    ("Myfxbook", "https://www.myfxbook.com/api/get-community-outlook.json?session=test", False),
    ("Yahoo XAUUSD=X", "https://query1.finance.yahoo.com/v8/finance/chart/XAUUSD%3DX?range=1y&interval=1d", False),
    ("Yahoo XAGUSD=X", "https://query1.finance.yahoo.com/v8/finance/chart/XAGUSD%3DX?range=1y&interval=1d", False),
    ("Yahoo XAU=X", "https://query1.finance.yahoo.com/v8/finance/chart/XAU%3DX?range=1y&interval=1d", False),
    ("Swissquote XAU", "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD", False),
    ("Swissquote XAG", "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAG/USD", False),
    ("goldprice.org", "https://data-asg.goldprice.org/dbXRates/USD", False),
    ("Stooq XAUUSD", "https://stooq.com/q/d/l/?s=xauusd&i=d", True),
]

TV_URL = "https://economic-calendar.tradingview.com/events"
TV_HEADERS = {"Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/",
              "User-Agent": UA, "Accept": "application/json"}


def _get(url, imp=False, headers=None, params=None):
    if imp:
        from curl_cffi import requests as creq
        return creq.get(url, timeout=20, impersonate="chrome", headers=headers, params=params)
    return requests.get(url, timeout=(6, 20), headers=headers or {"User-Agent": UA}, params=params)


def probe_tradingview() -> None:
    for label, frm, to in [("TV aktuell", "2026-10-01", "2026-12-04"), ("TV 2023", "2023-06-01", "2023-08-31")]:
        params = {"from": f"{frm}T00:00:00.000Z", "to": f"{to}T23:59:59.000Z", "countries": "US"}
        for imp in (False, True):
            t0 = time.monotonic()
            try:
                r = _get(TV_URL, imp=imp, headers=TV_HEADERS, params=params)
                print(f"{label:<12}{' cffi' if imp else '     '} HTTP {r.status_code} {time.monotonic() - t0:4.1f}s",
                      flush=True)
                if r.status_code != 200:
                    print("   ", r.text[:200].replace("\n", " "))
                    continue
                d = r.json()
                res = d.get("result", []) if isinstance(d, dict) else d
                print(f"    {len(res)} Termine; Felder: {sorted(res[0].keys()) if res else '-'}")
                if label == "TV aktuell":
                    cnt = Counter(e.get("title") for e in res)
                    for title in sorted(t for t in cnt if t):
                        ex = [e for e in res if e.get("title") == title][-1]
                        print(f"    · {title} | ind={ex.get('indicator')} | imp={ex.get('importance')} | "
                              f"act={ex.get('actual')} fc={ex.get('forecast')} prev={ex.get('previous')} | "
                              f"actRaw={ex.get('actualRaw')} fcRaw={ex.get('forecastRaw')} unit={ex.get('unit')} "
                              f"scale={ex.get('scale')} period={ex.get('period')} date={ex.get('date')}")
                break
            except Exception as exc:  # noqa: BLE001
                print(f"{label:<12} FEHLER {type(exc).__name__}: {str(exc)[:150]}", flush=True)


def probe_dukascopy() -> None:
    import lzma
    import struct
    for sym in ("XAUUSD", "XAGUSD"):
        for path in ("2025/BID_candles_day_1.bi5", "2026/10/BID_candles_hour_1.bi5", "2026/11/02/BID_candles_min_1.bi5"):
            url = f"https://datafeed.dukascopy.com/datafeed/{sym}/{path}"
            t0 = time.monotonic()
            try:
                r = _get(url)
                info = f"HTTP {r.status_code} {len(r.content)} Bytes"
                if r.status_code == 200 and r.content:
                    raw = lzma.decompress(r.content)
                    n = len(raw) // 24
                    recs = [struct.unpack(">5if", raw[i * 24:(i + 1) * 24]) for i in (0, n - 1)]
                    info += f" -> {n} Kerzen, erste {recs[0]}, letzte {recs[-1]}"
                print(f"Dukascopy {sym} {path}: {info} ({time.monotonic() - t0:.1f}s)", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"Dukascopy {sym} {path}: FEHLER {type(exc).__name__}: {str(exc)[:120]}", flush=True)


def main() -> None:
    key = os.environ.get("FRED_API_KEY", "").strip()
    print(f"FRED-Schlüssel gesetzt: {'ja' if key else 'nein'}", flush=True)
    print(f"Myfxbook-Zugang gesetzt: {'ja' if os.environ.get('MYFXBOOK_EMAIL') else 'nein'}", flush=True)
    for name, url, imp in URLS:
        t0 = time.monotonic()
        try:
            r = _get(url, imp=imp)
            head = scrub(r.text[:160].replace("\n", " "))
            if name.startswith("Yahoo X") and r.status_code == 200:
                try:
                    res = r.json()["chart"]["result"][0]
                    q = res["indicators"]["quote"][0]["close"]
                    head = (f"{len(res.get('timestamp') or [])} Tage, letzter {q[-1]}, "
                            f"meta={res['meta'].get('instrumentType')}/{res['meta'].get('exchangeName')}")
                except Exception as exc:  # noqa: BLE001
                    head = f"kein Verlauf: {exc} {head[:80]}"
            print(f"{name:<16} HTTP {r.status_code}  {time.monotonic() - t0:5.1f}s  {head}", flush=True)
            if name == "FF Woche" and r.status_code == 200:
                ev = [e for e in r.json() if e.get("country") == "USD"][:3]
                print("    FF Beispiel:", json.dumps(ev, ensure_ascii=False)[:500])
        except Exception as exc:  # noqa: BLE001
            print(f"{name:<16} FEHLER {time.monotonic() - t0:5.1f}s  "
                  f"{scrub(type(exc).__name__ + ': ' + str(exc))[:140]}", flush=True)
    probe_dukascopy()


if __name__ == "__main__":
    main()
