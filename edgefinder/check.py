"""Kurzer Verbindungstest zu allen Datenquellen (nur zur Fehlersuche).  python -m edgefinder.check"""
from __future__ import annotations

import json
import os
import time

import requests

from .fetch import UA, scrub

URLS = [
    ("FRED API", "https://api.stlouisfed.org/fred/series?series_id=UNRATE", False),
    ("CFTC API", "https://publicreporting.cftc.gov/resource/6dca-aqww.json?$limit=1", False),
    ("Yahoo", "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=5d&interval=1d", False),
    ("TradingView Kal.", "https://economic-calendar.tradingview.com/events?countries=US", False),
    ("Myfxbook (Netz)", "https://www.myfxbook.com/api/get-community-outlook.json?session=test", False),
    ("Swissquote XAU", "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD", False),
]

SPOT_PROBES = [
    ("LBMA Gold PM", "https://prices.lbma.org.uk/json/gold_pm.json"),
    ("LBMA Silber", "https://prices.lbma.org.uk/json/silver.json"),
    ("CNBC XAU=", "https://ts-api.cnbc.com/harmony/app/bars/XAU%3D/1D/20080101000000/{end}/adjusted/EST5EDT.json"),
    ("CNBC XAG=", "https://ts-api.cnbc.com/harmony/app/bars/XAG%3D/1D/20080101000000/{end}/adjusted/EST5EDT.json"),
    ("CNBC .SPX", "https://ts-api.cnbc.com/harmony/app/bars/.SPX/1D/20240101000000/{end}/adjusted/EST5EDT.json"),
    ("jsDelivr XAU", "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/xau.json"),
]


def _get(url, imp=False, headers=None, params=None):
    if imp:
        from curl_cffi import requests as creq
        return creq.get(url, timeout=20, impersonate="chrome", headers=headers, params=params)
    return requests.get(url, timeout=(6, 20), headers=headers or {"User-Agent": UA}, params=params)


def _summary(name: str, r) -> str:
    """Kurzbeschreibung eines Verlaufs: Anzahl, erster und letzter Wert."""
    d = r.json()
    if name.startswith("LBMA"):
        return f"{len(d)} Tage, erster {d[0].get('d')} {d[0].get('v')}, letzter {d[-1].get('d')} {d[-1].get('v')}"
    if name.startswith("CNBC"):
        bars = (d.get("barData") or {}).get("priceBars") or []
        if not bars:
            return "keine Kerzen: " + json.dumps(d)[:200]
        return (f"{len(bars)} Kerzen, erste {bars[0].get('tradeTime')} {bars[0].get('close')}, "
                f"letzte {bars[-1].get('tradeTime')} {bars[-1].get('close')}; Felder {sorted(bars[-1].keys())}")
    if name.startswith("jsDelivr"):
        return f"Datum {d.get('date')}, 1 XAU = {d.get('xau', {}).get('usd')} USD"
    return json.dumps(d)[:200]


def probe_spot() -> None:
    end = time.strftime("%Y%m%d000000", time.gmtime(time.time() + 86400))
    for name, url in SPOT_PROBES:
        url = url.replace("{end}", end)
        for imp in (False, True):
            t0 = time.monotonic()
            try:
                r = _get(url, imp=imp)
                info = f"HTTP {r.status_code}"
                if r.status_code == 200:
                    info += " · " + _summary(name, r)
                else:
                    info += " · " + r.text[:120].replace("\n", " ")
                print(f"{name:<14}{' cffi' if imp else ''} {info} ({time.monotonic() - t0:.1f}s)", flush=True)
                if r.status_code == 200:
                    break
            except Exception as exc:  # noqa: BLE001
                print(f"{name:<14}{' cffi' if imp else ''} FEHLER {type(exc).__name__}: {str(exc)[:140]}",
                      flush=True)
    # TradingView-Screener: Spotkurs und gleitende Durchschnitte als Gegenprobe
    try:
        payload = {"symbols": {"tickers": ["OANDA:XAUUSD", "OANDA:XAGUSD", "TVC:DXY", "SP:SPX", "NASDAQ:NDX"],
                               "query": {"types": []}},
                   "columns": ["close", "SMA50", "SMA200", "change"]}
        r = requests.post("https://scanner.tradingview.com/global/scan", json=payload, timeout=(6, 20),
                          headers={"User-Agent": UA, "Origin": "https://www.tradingview.com",
                                   "Referer": "https://www.tradingview.com/"})
        print(f"TV Screener    HTTP {r.status_code} · {r.text[:400]}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"TV Screener    FEHLER {type(exc).__name__}: {str(exc)[:140]}", flush=True)
    # Swissquote: Aufbau der Antwort
    try:
        r = _get("https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD")
        d = r.json()
        first = d[0] if d else {}
        print(f"Swissquote Felder: {sorted(first.keys())}; Profil: {first.get('spreadProfilePrices', [{}])[0]}; "
              f"{len(d)} Plattformen", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"Swissquote     FEHLER {type(exc).__name__}: {str(exc)[:140]}", flush=True)


def main() -> None:
    key = os.environ.get("FRED_API_KEY", "").strip()
    print(f"FRED-Schlüssel gesetzt: {'ja' if key else 'nein'}", flush=True)
    print(f"Myfxbook-Zugang gesetzt: {'ja' if os.environ.get('MYFXBOOK_EMAIL') else 'nein'}", flush=True)
    for name, url, imp in URLS:
        t0 = time.monotonic()
        try:
            r = _get(url, imp=imp)
            head = scrub(r.text[:120].replace("\n", " "))
            print(f"{name:<16} HTTP {r.status_code}  {time.monotonic() - t0:5.1f}s  {head}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"{name:<16} FEHLER {time.monotonic() - t0:5.1f}s  "
                  f"{scrub(type(exc).__name__ + ': ' + str(exc))[:140]}", flush=True)
    probe_spot()


if __name__ == "__main__":
    main()
