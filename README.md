# EdgeFinder

Eigener Makro-Bias-Scanner nach dem Vorbild des A1 Trading EdgeFinder.
Bewertet Gold, Silber, Dollar-Index, S&P 500 und Nasdaq 100 jeden Tag automatisch
von **Very bearish** bis **Very bullish**.

**Dashboard:** https://449fx.github.io/EdgeFinder-/

## So funktioniert es

- GitHub Actions startet das Skript automatisch (Mo–Sa morgens, Mo–Fr abends).
- Es holt kostenlose Daten: US-Makrodaten von FRED (Fed St. Louis), COT-Daten der CFTC
  und Kurse von Yahoo Finance bzw. Stooq.
- 12 Faktoren vergeben je −2 bis +2 Punkte (COT, Saisonalität, Trend, BIP, Industrie,
  Konsum, Verbraucherstimmung, Jobs, Arbeitslosenquote, Inflation, Zinsen, Realzins).
  Die Summe ergibt den Bias. Details stehen auf der Seite unter „So wird gerechnet“.
- Ergebnis: `docs/index.html` (Dashboard), `docs/data/latest.json` (aktueller Stand)
  und `docs/data/history.csv` (Verlauf).

## Einrichtung (einmalig)

1. **Webseite:** Settings → Pages → Branch `main`, Ordner `/docs` → Save.
2. **FRED-Schlüssel:** kostenlos unter https://fredaccount.stlouisfed.org/apikeys anfordern,
   dann Settings → Secrets and variables → Actions → *New repository secret*,
   Name `FRED_API_KEY`. Ohne Schlüssel blockiert FRED die Abrufe von GitHubs Servern.

## Anpassen

Märkte, Faktoren und Schwellenwerte stehen in `edgefinder/config.py`.
Nach einer Änderung läuft die Berechnung automatisch neu.

Manuell starten: Reiter **Actions** → **EdgeFinder Update** → **Run workflow**.
Optional „Verlauf komplett neu rückwärts berechnen“ anhaken.

## Für Expert Advisors

`https://449fx.github.io/EdgeFinder-/data/latest.json` enthält unter `bias` je Markt
die Punktzahl und das Label, z. B. `"XAUUSD": {"total": -5, "label": "Bearish"}`.
In MT5 lässt sich das per `WebRequest` abrufen (URL in den Terminal-Optionen freigeben).

## Hinweis

Analyse-Werkzeug, keine Anlageberatung. Der Verlauf vor dem Start ist rückwirkend
berechnet (Näherung ohne Datenrevisionen).
