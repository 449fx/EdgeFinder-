# EdgeFinder

Eigener Makro-Bias-Scanner nach dem Vorbild des A1 Trading EdgeFinder.
Bewertet Gold, Silber, Dollar-Index, S&P 500 und Nasdaq 100 automatisch
von **sehr bärisch** bis **sehr bullisch**.

**Dashboard / App:** https://449fx.github.io/EdgeFinder-/

Auf dem Handy als App installieren: Seite öffnen, dann im Browser-Menü
„Zum Startbildschirm hinzufügen“ (Android/Chrome) bzw. „Teilen → Zum Home-Bildschirm“ (iPhone/Safari).

## So funktioniert es

- GitHub Actions rechnet alle 15 Minuten neu (Mo–Fr rund um die Uhr, Sonntagabend ab Markteröffnung,
  Samstag früh einmal), jeweils 2 Minuten nach der Viertelstunde. GitHub startet geplante Läufe oft ein
  paar Minuten später; neue Zahlen sind meist 5–10 Minuten nach der Viertelstunde auf der Seite.
  Eine offene Seite lädt sich von selbst neu, sobald es ein Update gibt.
- Takt je Quelle: Kurse und Wirtschaftskalender bei jedem Lauf, FRED stündlich (nach Veröffentlichungen
  bei jedem Lauf), Myfxbook etwa alle 30 Minuten (kostenlos max. 100 Abrufe/Tag), COT nach Erscheinen.
- 15 Faktoren vergeben je −2 bis +2 Punkte:
  - Markt: COT, Retail-Sentiment (kontra), Saisonalität, Trend
  - US-Makro: BIP, Industrieproduktion, ISM Industrie, ISM Dienstleistung, Einzelhandel,
    Verbraucherstimmung, Neue Stellen, Arbeitslosenquote, Inflation, Zinserwartung, Realzins
- Makrodaten in drei Ansichten (Umschalter oben auf der Seite):
  **Vormonate** (Momentum), **Prognosen** (Ist vs. Analystenkonsens) und **Kombiniert** (Standard).
- Prüflauf bei jedem Update: Aktualität, Plausibilität, Nachrechnen der Summen und Quervergleiche
  zwischen unabhängigen Quellen (Kurse und 50/200-Tage-Linien gegen TradingView, Indizes Yahoo gegen FRED,
  Makro FRED gegen Kalender). Ergebnis steht im Prüfbericht auf der Seite.

## Datenquellen

FRED (Fed St. Louis), Wirtschaftskalender von TradingView (Prognosen und ISM),
CFTC Commitments of Traders, Myfxbook Community Outlook.
Kurse: Gold und Silber als USD-Spot (XAU/USD, XAG/USD) mit Tagesschlusskursen von CNBC und
Live-Kurs von Swissquote; S&P 500 und Nasdaq 100 als Kassa-Index und Dollar-Index über Yahoo Finance.

## Einrichtung (einmalig)

1. **Webseite:** Settings → Pages → Branch `main`, Ordner `/docs` → Save.
2. **FRED-Schlüssel:** kostenlos unter https://fredaccount.stlouisfed.org/apikeys,
   dann Settings → Secrets and variables → Actions → *New repository secret*, Name `FRED_API_KEY`.
3. **Retail-Sentiment (optional):** kostenloses Konto auf myfxbook.com, dann zwei Secrets
   `MYFXBOOK_EMAIL` und `MYFXBOOK_PASSWORD`. Ohne Konto werden ersatzweise die
   CFTC-Kleinspekulanten (wöchentlich) genutzt.

## Anpassen

Märkte, Faktoren und Schwellenwerte stehen in `edgefinder/config.py`.
Manuell starten: Reiter **Actions** → **EdgeFinder Update** → **Run workflow**
(Häkchen „Alle Quellen sofort neu laden“ für einen kompletten Neuabruf, sonst gilt der Takt je Quelle).

## Zuverlässiger 15-Minuten-Takt (optional)

GitHub startet geplante Läufe ohne Garantie: oft ein paar Minuten zu spät, bei neuen Konten
manchmal stundenlang gar nicht. Ein kostenloser externer Wecker stößt den Lauf pünktlich an:

1. GitHub → Profilbild → **Settings** → **Developer settings** → **Personal access tokens** →
   **Fine-grained tokens** → **Generate new token**. Name z. B. `EdgeFinder Takt`,
   Ablauf 1 Jahr, *Repository access*: **Only select repositories** → `EdgeFinder-`,
   *Permissions* → *Repository permissions* → **Actions: Read and write**. Token kopieren.
2. Auf https://cron-job.org ein kostenloses Konto anlegen → **Create cronjob**:
   - URL: `https://api.github.com/repos/449fx/EdgeFinder-/actions/workflows/update.yml/dispatches`
   - Zeitplan: benutzerdefiniert, Minuten `2,17,32,47`, Stunden alle, Wochentage Mo–Fr
   - Erweitert: Methode **POST**, Header `Authorization: Bearer <Token>`,
     `Accept: application/vnd.github+json`, Body `{"ref":"main"}`
   - Testlauf: Antwort **204** heißt, es klappt.

Laufen beide Zeitgeber kurz hintereinander, wird der zweite Lauf automatisch übersprungen.

## Für Expert Advisors

`https://449fx.github.io/EdgeFinder-/data/latest.json` enthält unter `bias` je Markt
die Punktzahl und das Label der kombinierten Ansicht, z. B. `"XAUUSD": {"total": -7, "label": "Bärisch"}`.
Labels: `Sehr bullisch`, `Bullisch`, `Neutral`, `Bärisch`, `Sehr bärisch`.

## Hinweis

Analyse-Werkzeug, keine Anlageberatung. Der Verlauf vor dem Start ist rückwirkend
berechnet (Näherung ohne Datenrevisionen).
