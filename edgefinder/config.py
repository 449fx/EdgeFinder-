"""
EdgeFinder – Konfiguration.

Hier kannst du Märkte, Faktoren und Schwellenwerte anpassen.
Jeder Faktor vergibt -2 bis +2 Punkte. Die Summe ergibt den Bias.
"""

# ---------------------------------------------------------------------------
# Bias-Stufen (Gesamtsumme aller Faktoren, 15 Faktoren -> maximal ±30)
# ---------------------------------------------------------------------------
VERY_THRESHOLD = 10   # ab +10 "Sehr bullisch", ab -10 "Sehr bärisch"
MILD_THRESHOLD = 4    # ab +4 "Bullisch", ab -4 "Bärisch", dazwischen "Neutral"


LABELS = ["Sehr bärisch", "Bärisch", "Neutral", "Bullisch", "Sehr bullisch"]


def bias_label(total: float) -> str:
    if total >= VERY_THRESHOLD:
        return "Sehr bullisch"
    if total >= MILD_THRESHOLD:
        return "Bullisch"
    if total > -MILD_THRESHOLD:
        return "Neutral"
    if total > -VERY_THRESHOLD:
        return "Bärisch"
    return "Sehr bärisch"


# Abruf-Häufigkeit: Kurse und Wirtschaftskalender bei jedem Lauf (alle 15 Minuten),
# langsamere Quellen seltener (schont die Anbieter, Myfxbook erlaubt 100 Abfragen pro Tag)
# Abruf-Takt in Minuten. Die Seite läuft alle 15 Minuten; Kurse und Wirtschaftskalender
# werden jedes Mal geladen, diese Quellen nur in ihrem eigenen Takt:
#   FRED: stündlich (nach einer Veröffentlichung bei jedem Lauf, bis die Daten da sind)
#   COT: alle 6 Stunden (freitags ab 21:30 Uhr alle 30 Minuten, bis der neue Bericht da ist)
#   Myfxbook: alle 25 Minuten (kostenloses Konto: höchstens 100 Abrufe am Tag)
REFRESH_MINUTES = {"fred": 55, "cot": 360, "myfxbook": 25}
MIN_RUN_GAP_MINUTES = 8   # startet ein Lauf weniger als 8 Minuten nach dem letzten, wird er übersprungen


# Drei Sichtweisen auf die US-Makrodaten
VARIANTS = [
    ("combined", "Kombiniert"),   # beide Bewertungen zusammen (Standard)
    ("momentum", "Vormonate"),    # neuester Wert ggü. den Vormonaten
    ("surprise", "Prognosen"),    # Ist-Wert ggü. Analystenprognose
]
DEFAULT_VARIANT = "combined"

# ---------------------------------------------------------------------------
# US-Makrofaktoren
#
# Punkte werden zuerst aus USD-Sicht vergeben (+ = starke Wirtschaft,
# steigende Inflation, steigende Zinsen = gut für den Dollar). Danach dreht
# jedes Asset die Vorzeichen je nach Kategorie (siehe ASSETS).
#
# Vormonate (momentum):
#   series:    FRED-Reihe oder "cal:..." (Ist-Werte aus dem Wirtschaftskalender)
#   transform: level | pct (ggü. Vormonat %) | diff | yoy (ggü. Vorjahr %) |
#              change_1m (Renditeänderung über ca. 21 Handelstage)
#   k:         neuester Wert vs. Schnitt der k Werte davor
#   level:     (hoch, tief) -> zusätzlich +1 / -1 für das Niveau
#   lag_days:  ungefähre Veröffentlichungsverzögerung (nur für die Rückrechnung)
# Prognosen (surprise):
#   cal:       Titel im Wirtschaftskalender (TradingView), Ist vs. Prognose
#   cal_unit:  "%", "k" (Tausend) oder "" (Indexpunkte)
#   cal_min_scale: kleinste typische Abweichung (verhindert Überreaktion)
# ---------------------------------------------------------------------------
MACRO_FACTORS = [
    dict(key="gdp", short="BIP", label="BIP-Wachstum (real, annualisiert)", kind="growth", freq="Q",
         series="A191RL1Q225SBEA", transform="level", k=2, window=20, lag_days=120, level=(2.5, 1.0),
         cal=[r"^GDP Growth Rate QoQ (Adv|2nd Est|Final|3rd Est)"], cal_unit="%", cal_min_scale=0.3),
    dict(key="industry", short="Industrie", label="Industrieproduktion", kind="growth", freq="M",
         series="INDPRO", transform="pct", k=3, window=36, lag_days=47,
         cal=[r"^Industrial Production MoM$"], cal_unit="%", cal_min_scale=0.2),
    dict(key="ism_mfg", short="ISM Ind.", label="Einkaufsmanager Industrie (ISM)", kind="growth", freq="M",
         series="cal:ism_mfg", transform="level", k=3, window=36, lag_days=32, level=(52.0, 48.0),
         cal=[r"^ISM Manufacturing PMI$"], cal_unit="", cal_min_scale=0.8),
    dict(key="ism_svc", short="ISM Dienstl.", label="Einkaufsmanager Dienstleistung (ISM)", kind="growth",
         freq="M", series="cal:ism_svc", transform="level", k=3, window=36, lag_days=34, level=(52.0, 48.0),
         cal=[r"^ISM (Services|Non-Manufacturing) PMI$"], cal_unit="", cal_min_scale=0.8),
    dict(key="consumer", short="Konsum", label="Einzelhandelsumsatz", kind="growth", freq="M",
         series="RSAFS", transform="pct", k=3, window=36, lag_days=46,
         cal=[r"^Retail Sales MoM$"], cal_unit="%", cal_min_scale=0.25),
    dict(key="sentiment", short="Stimmung", label="Verbraucherstimmung (Uni Michigan)", kind="growth",
         freq="M", series="cal:umich", fallback_series="UMCSENT", transform="level", k=3, window=36,
         lag_days=30, cal=[r"^Michigan Consumer Sentiment (Prel|Final)$"], cal_unit="", cal_min_scale=1.0),
    dict(key="jobs", short="Jobs", label="Neue Stellen (NFP)", kind="labor", freq="M",
         series="PAYEMS", transform="diff", k=3, window=36, lag_days=37,
         cal=[r"^Non Farm Payrolls$"], cal_unit="k", cal_min_scale=30.0),
    dict(key="unemployment", short="Arbeitslos.", label="Arbeitslosenquote", kind="labor", freq="M",
         series="UNRATE", transform="level", k=3, window=36, lag_days=37, invert=True,
         cal=[r"^Unemployment Rate$"], cal_unit="%", cal_min_scale=0.08),
    dict(key="inflation", short="Inflation", label="Inflation (Verbraucherpreise CPI)", kind="inflation",
         freq="M", series="CPIAUCSL", transform="yoy", k=3, window=36, lag_days=45, level=(3.0, 2.0),
         cal=[r"^Inflation Rate YoY$", r"^Inflation Rate MoM$"], cal_unit="%", cal_min_scale=0.08),
    dict(key="rates", short="Zinsen", label="Zinserwartung (2-jährige US-Rendite)", kind="rates", freq="D",
         series="DGS2", transform="change_1m", lag_days=1, thresholds=(0.08, 0.25)),
    dict(key="realrates", short="Realzins", label="Realzins (10-jährige TIPS-Rendite)", kind="rates",
         freq="D", series="DFII10", transform="change_1m", lag_days=1, thresholds=(0.08, 0.25)),
]

# Ist-Wert-Reihen aus dem Kalender (Titel in Prioritätsreihenfolge je Monat)
CALENDAR_SERIES = {
    "cal:ism_mfg": [r"^ISM Manufacturing PMI$"],
    "cal:ism_svc": [r"^ISM (Services|Non-Manufacturing) PMI$"],
    "cal:umich": [r"^Michigan Consumer Sentiment Final$", r"^Michigan Consumer Sentiment Prel$"],
}

# Zusätzliche FRED-Reihen nur für den Prüflauf (Quervergleich der Kurse)
VALIDATION_SERIES = {"SPX500": "SP500", "NAS100": "NASDAQ100"}

# Schwellen für Momentum- und Überraschungs-z-Werte
Z_STRONG = 1.0   # |z| >= 1.0 -> 2 Punkte
Z_MILD = 0.35    # |z| >= 0.35 -> 1 Punkt

# ---------------------------------------------------------------------------
# Wie reagiert ein Asset auf die US-Daten? (+1 gleichgerichtet, -1 invers)
# ---------------------------------------------------------------------------
SIGN_USD = {"growth": 1, "labor": 1, "inflation": 1, "rates": 1}
SIGN_METALS = {"growth": -1, "labor": -1, "inflation": -1, "rates": -1}
SIGN_EQUITY = {"growth": 1, "labor": 1, "inflation": -1, "rates": -1}

# ---------------------------------------------------------------------------
# Märkte
# prices:   Kursquellen in Reihenfolge: spot (USD-Spot: CNBC-Verlauf + Swissquote live),
#           yahoo, cnbc, fred
# quote:    (Einheit, Art) für die Anzeige des Kurses
# tv:       TradingView-Symbole für die Gegenprobe im Prüflauf
# cot:      CFTC-Kontraktcode (Legacy-Report)
# myfxbook: mögliche Symbolnamen im Myfxbook Community Outlook
# ---------------------------------------------------------------------------
ASSETS = [
    dict(id="XAUUSD", name="Gold", ticker="XAU/USD", macro_sign=SIGN_METALS,
         cot="088691", cot_name="Gold (COMEX)", myfxbook=["XAUUSD", "GOLD"],
         prices=[("spot", "XAU"), ("yahoo", "GC=F")], quote=("USD", "Spot"),
         tv=["OANDA:XAUUSD", "FX_IDC:XAUUSD"], decimals=2),
    dict(id="XAGUSD", name="Silber", ticker="XAG/USD", macro_sign=SIGN_METALS,
         cot="084691", cot_name="Silber (COMEX)", myfxbook=["XAGUSD", "SILVER"],
         prices=[("spot", "XAG"), ("yahoo", "SI=F")], quote=("USD", "Spot"),
         tv=["OANDA:XAGUSD", "FX_IDC:XAGUSD", "TVC:SILVER", "FOREXCOM:XAGUSD"], decimals=3),
    dict(id="DXY", name="Dollar-Index", ticker="DXY", macro_sign=SIGN_USD,
         cot="098662", cot_name="US Dollar Index (ICE)", myfxbook="DXY_BASKET",
         prices=[("yahoo", "DX-Y.NYB"), ("cnbc", ".DXY")], quote=("", ""),
         tv=["TVC:DXY"], decimals=3),
    dict(id="SPX500", name="S&P 500", ticker="SPX", macro_sign=SIGN_EQUITY,
         cot="13874A", cot_name="E-mini S&P 500 (CME)",
         myfxbook=["US500", "SPX500", "SP500", "US500CASH", "USA500", "SPX"],
         prices=[("yahoo", "^GSPC"), ("cnbc", ".SPX"), ("fred", "SP500")], quote=("USD", "Kassa"),
         tv=["SP:SPX"], decimals=2),
    dict(id="NAS100", name="Nasdaq 100", ticker="NDX", macro_sign=SIGN_EQUITY,
         cot="209742", cot_name="E-mini Nasdaq-100 (CME)",
         myfxbook=["NAS100", "US100", "USTEC", "NDX100", "USTECH100", "NDX"],
         prices=[("yahoo", "^NDX"), ("cnbc", ".NDX"), ("fred", "NASDAQ100")], quote=("USD", "Kassa"),
         tv=["NASDAQ:NDX"], decimals=2),
]

# Dollar-Index aus Währungspaaren: Gewicht im DXY, +1 wenn USD Basiswährung
DXY_BASKET = {"EURUSD": (0.576, -1), "USDJPY": (0.136, 1), "GBPUSD": (0.119, -1),
              "USDCAD": (0.091, 1), "USDSEK": (0.042, 1), "USDCHF": (0.036, 1)}

# ---------------------------------------------------------------------------
# Markt-Faktoren
# ---------------------------------------------------------------------------
COT_LOOKBACK_WEEKS = 52     # COT-Index = Lage der Netto-Position in der 52-Wochen-Spanne
COT_INDEX_HIGH = 65         # >= 65 -> +1
COT_INDEX_LOW = 35          # <= 35 -> -1
COT_MOMENTUM = 0.02         # Netto-Veränderung in 2 Wochen >= 2 % des Open Interest -> +/-1
COT_RELEASE_LAG_DAYS = 2    # Stichtag bis Veröffentlichung: Dienstag -> Freitag, ab der Umstellung auf
                            # zweimal pro Woche Montag -> Mittwoch und Mittwoch -> Freitag. Die Rückrechnung
                            # läuft freitags, dort sind die Dienstagsdaten mit 2 wie mit 3 Tagen enthalten.

# Retail-Sentiment (kontra): viele Privattrader long = bärisch
CROWD_LONG_STRONG = 75      # >= 75 % long -> -2   (<= 25 % -> +2)
CROWD_LONG_MILD = 60        # >= 60 % long -> -1   (<= 40 % -> +1)
CROWD_COT_STRONG = 85       # Kleinspekulanten-Index >= 85 -> -2 (<= 15 -> +2)
CROWD_COT_MILD = 65         # >= 65 -> -1 (<= 35 -> +1)

SEASON_YEARS = 15           # Saisonalität: letzte 15 Jahre
SEASON_HORIZON_DAYS = 30    # Blick auf die nächsten 30 Tage

TREND_FAST = 50             # SMA 50
TREND_SLOW = 200            # SMA 200
TREND_SLOPE_DAYS = 10       # Steigung der SMA 50 über 10 Handelstage

MARKET_FACTORS = ["cot", "crowd", "season", "trend"]
FACTOR_ORDER = MARKET_FACTORS + [f["key"] for f in MACRO_FACTORS]

# Rückrechnung der Historie (wöchentlich)
BACKFILL_WEEKS = 156        # 3 Jahre
BACKFILL_VERSION = 6        # erhöhen, wenn sich die Rechenlogik ändert -> Verlauf wird neu berechnet
