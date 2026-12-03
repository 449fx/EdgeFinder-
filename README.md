# EdgeFinder

Eigener Makro-Bias-Scanner nach dem Vorbild des A1 Trading EdgeFinder.
Bewertet Gold, Silber, Dollar-Index, S&P 500 und Nasdaq 100 automatisch
von **Very bearish** bis **Very bullish**.

**Dashboard / App:** https://449fx.github.io/EdgeFinder-/

Auf dem Handy als App installieren: Seite öffnen, dann im Browser-Menü
„Zum Startbildschirm hinzufügen“ (Android/Chrome) bzw. „Teilen → Zum Home-Bildschirm“ (iPhone/Safari).

## So funktioniert es

- GitHub Actions rechnet automatisch: Mo–Sa ca. 06:20 Uhr, Mo–Fr ca. 16:20 Uhr (nach den US-Daten)
  und ca. 22:40 Uhr (nach Börsenschluss und COT am Freitag).
- 15 Faktoren vergeben je −2 bis +2 Punkte:
  - Markt: COT, Retail-Sentiment (kontra), Saisonalität, Trend
  - US-Makro: BIP, Industrieproduktion, ISM Industrie, ISM Dienstleistung, Einzelhandel,
    Verbraucherstimmung, Neue Stellen, Arbeitslosenquote, Inflation, Zinserwartung, Realzins
- Makrodaten in drei Ansichten (Umschalter oben auf der Seite):
  **Vormonate** (Momentum), **Prognosen** (Ist vs. Analystenkonsens) und **Kombiniert** (Standard).
- Prüflauf bei jedem Update: Aktualität, Plausibilität, Nachrechnen der Summen und Quervergleiche
  zwischen unabhängigen Quellen. Ergebnis steht im Prüfbericht auf der Seite.

## Datenquellen

FRED (Fed St. Louis), Wirtschaftskalender von TradingView (Prognosen und ISM),
CFTC Commitments of Traders, Myfxbook Community Outlook, Kurse von Yahoo Finance.

## Einrichtung (einmalig)

1. **Webseite:** Settings → Pages → Branch `main`, Ordner `/docs` → Save.
2. **FRED-Schlüssel:** kostenlos unter https://fredaccount.stlouisfed.org/apikeys,
   dann Settings → Secrets and variables → Actions → *New repository secret*, Name `FRED_API_KEY`.
3. **Retail-Sentiment (optional):** kostenloses Konto auf myfxbook.com, dann zwei Secrets
   `MYFXBOOK_EMAIL` und `MYFXBOOK_PASSWORD`. Ohne Konto werden ersatzweise die
   CFTC-Kleinspekulanten (wöchentlich) genutzt.

## Anpassen

Märkte, Faktoren und Schwellenwerte stehen in `edgefinder/config.py`.
Manuell starten: Reiter **Actions** → **EdgeFinder Update** → **Run workflow**.

## Für Expert Advisors

`https://449fx.github.io/EdgeFinder-/data/latest.json` enthält unter `bias` je Markt
die Punktzahl und das Label der kombinierten Ansicht, z. B. `"XAUUSD": {"total": -7, "label": "Bearish"}`.

## Hinweis

Analyse-Werkzeug, keine Anlageberatung. Der Verlauf vor dem Start ist rückwirkend
berechnet (Näherung ohne Datenrevisionen).
