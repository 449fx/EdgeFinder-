"""Kurzer Verbindungstest zu allen Datenquellen (nur zur Fehlersuche).  python -m edgefinder.check"""
from __future__ import annotations

import os
import time

import requests

from .fetch import UA, scrub

URLS = [
    ("FRED CSV", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=UNRATE&cosd=2025-01-01", False),
    ("FRED API", "https://api.stlouisfed.org/fred/series?series_id=UNRATE", False),
    ("CFTC API", "https://publicreporting.cftc.gov/resource/6dca-aqww.json?$limit=1", False),
    ("CFTC Datei", "https://www.cftc.gov/dea/newcot/deafut.txt", False),
    ("Yahoo", "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=5d&interval=1d", False),
    ("Yahoo (Browser)", "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=5d&interval=1d", True),
    ("Stooq", "https://stooq.com/q/d/l/?s=xauusd&i=d", False),
]


def main() -> None:
    urls = list(URLS)
    key = os.environ.get("FRED_API_KEY", "").strip()
    print(f"FRED-Schlüssel gesetzt: {'ja' if key else 'nein'}", flush=True)
    if key:
        urls.insert(2, ("FRED API + Key", "https://api.stlouisfed.org/fred/series/observations?"
                        f"series_id=UNRATE&file_type=json&observation_start=2026-01-01&api_key={key}", False))
    for name, url, imp in urls:
        t0 = time.monotonic()
        try:
            if imp:
                from curl_cffi import requests as creq
                r = creq.get(url, timeout=15, impersonate="chrome")
            else:
                r = requests.get(url, timeout=(6, 15), headers={"User-Agent": UA})
            head = scrub(r.text[:90].replace("\n", " "))
            print(f"{name:<16} HTTP {r.status_code}  {time.monotonic() - t0:5.1f}s  {head}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"{name:<16} FEHLER {time.monotonic() - t0:5.1f}s  {scrub(type(exc).__name__ + ': ' + str(exc))[:140]}",
                  flush=True)


if __name__ == "__main__":
    main()
