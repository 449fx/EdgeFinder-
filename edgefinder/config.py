"""
EdgeFinder – Konfiguration.

Hier kannst du Märkte, Faktoren und Schwellenwerte anpassen.
Jeder Faktor vergibt -2 bis +2 Punkte. Die Summe ergibt den Bias.
"""

# ---------------------------------------------------------------------------
# Bias-Stufen (Gesamtsumme aller Faktoren)
# ---------------------------------------------------------------------------
VERY_THRESHOLD = 8   # ab +8 "Very bullish", ab -8 "Very bearish"
MILD_THRESHOLD = 3   # ab +3 "Bullish", ab -3 "Bearish", dazwischen "Neutral"


def bias_label(total: float) -> str:
    if total >= VERY_THRESHOLD:
        return "Very bullish"
    if total >= MILD_THRESHOLD:
        return "Bullish"
    if total > -MILD_THRESHOLD:
        return "Neutral"
    if total > -VERY_THRESHOLD:
        return "Bearish"
    return "Very bearish"


# ---------------------------------------------------------------------------
# US-Makrofaktoren (Quelle: FRED, Federal Reserve Bank of St. Louis)
#
# Punkte werden zuerst aus USD-Sicht vergeben (+ = starke Wirtschaft,
# steigende Inflation, steigende Zinsen = gut für den Dollar).
# Danach dreht jedes Asset die Vorzeichen je nach Kategorie (siehe ASSETS).
#
# transform: level = Wert selbst, pct = Veränderung ggü. Vorperiode in %,
#            diff = Veränderung absolut, yoy = Veränderung ggü. Vorjahr in %,
#            change_1m = Veränderung der Rendite über ca. 1 Monat (21 Handelstage)
# k:         Vergleich des neuesten Werts mit dem Schnitt der k Werte davor
# lag_days:  ungefähre Veröffentlichungsverzögerung (nur für die Rückrechnung)
# ---------------------------------------------------------------------------
MACRO_FACTORS = [
    dict(key="gdp", short="BIP", label="BIP-Wachstum (real, annualisiert)",
         series="A191RL1Q225SBEA", kind="growth", transform="level", freq="Q",
         k=2, window=20, lag_days=120, level=(2.5, 1.0)),
    dict(key="industry", short="Industrie", label="Industrieproduktion",
         series="INDPRO", kind="growth", transform="pct", freq="M",
         k=3, window=36, lag_days=47),
    dict(key="retail", short="Konsum", label="Einzelhandelsumsatz",
         series="RSAFS", kind="growth", transform="pct", freq="M",
         k=3, window=36, lag_days=46),
    dict(key="sentiment", short="Stimmung", label="Verbraucherstimmung (Uni Michigan)",
         series="UMCSENT", kind="growth", transform="level", freq="M",
         k=3, window=36, lag_days=30),
    dict(key="jobs", short="Jobs", label="Neue Stellen (NFP)",
         series="PAYEMS", kind="labor", transform="diff", freq="M",
         k=3, window=36, lag_days=37),
    dict(key="unemployment", short="Arbeitslos.", label="Arbeitslosenquote",
         series="UNRATE", kind="labor", transform="level", freq="M",
         k=3, window=36, lag_days=37, invert=True),
    dict(key="inflation", short="Inflation", label="Inflation (CPI ggü. Vorjahr)",
         series="CPIAUCSL", kind="inflation", transform="yoy", freq="M",
         k=3, window=36, lag_days=45, level=(3.0, 2.0)),
    dict(key="rates", short="Zinsen", label="Zinserwartung (2-jährige US-Rendite)",
         series="DGS2", kind="rates", transform="change_1m", freq="D",
         lag_days=1, thresholds=(0.08, 0.25)),
    dict(key="realrates", short="Realzins", label="Realzins (10-jährige TIPS-Rendite)",
         series="DFII10", kind="rates", transform="change_1m", freq="D",
         lag_days=1, thresholds=(0.08, 0.25)),
]

# Schwellen für den Momentum-z-Wert der Monats-/Quartalsdaten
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
# prices: Kursquellen in Reihenfolge (yahoo, stooq, fred)
# cot:    CFTC-Kontraktcode (Legacy-Report, Non-Commercials)
# ---------------------------------------------------------------------------
ASSETS = [
    dict(id="XAUUSD", name="Gold", ticker="XAU/USD", macro_sign=SIGN_METALS,
         cot="088691", cot_name="Gold (COMEX)",
         prices=[("yahoo", "GC=F"), ("stooq", "xauusd")], decimals=1),
    dict(id="XAGUSD", name="Silber", ticker="XAG/USD", macro_sign=SIGN_METALS,
         cot="084691", cot_name="Silber (COMEX)",
         prices=[("yahoo", "SI=F"), ("stooq", "xagusd")], decimals=2),
    dict(id="DXY", name="Dollar-Index", ticker="DXY", macro_sign=SIGN_USD,
         cot="098662", cot_name="US Dollar Index (ICE)",
         prices=[("yahoo", "DX-Y.NYB"), ("stooq", "dx.f"), ("fred", "DTWEXBGS")], decimals=2),
    dict(id="SPX500", name="S&P 500", ticker="SPX", macro_sign=SIGN_EQUITY,
         cot="13874A", cot_name="E-mini S&P 500 (CME)",
         prices=[("yahoo", "^GSPC"), ("stooq", "^spx"), ("fred", "SP500")], decimals=0),
    dict(id="NAS100", name="Nasdaq 100", ticker="NDX", macro_sign=SIGN_EQUITY,
         cot="209742", cot_name="E-mini Nasdaq-100 (CME)",
         prices=[("yahoo", "^NDX"), ("stooq", "^ndx"), ("fred", "NASDAQ100")], decimals=0),
]

# ---------------------------------------------------------------------------
# Markt-Faktoren
# ---------------------------------------------------------------------------
COT_LOOKBACK_WEEKS = 52     # COT-Index = Lage der Netto-Position in der 52-Wochen-Spanne
COT_INDEX_HIGH = 65         # >= 65 -> +1
COT_INDEX_LOW = 35          # <= 35 -> -1
COT_MOMENTUM = 0.02         # Netto-Veränderung in 2 Wochen >= 2 % des Open Interest -> +/-1
COT_RELEASE_LAG_DAYS = 3    # Daten vom Dienstag, veröffentlicht Freitag

SEASON_YEARS = 15           # Saisonalität: letzte 15 Jahre
SEASON_HORIZON_DAYS = 30    # Blick auf die nächsten 30 Tage

TREND_FAST = 50             # SMA 50
TREND_SLOW = 200            # SMA 200
TREND_SLOPE_DAYS = 10       # Steigung der SMA 50 über 10 Handelstage

# Reihenfolge der Faktoren in der Anzeige
FACTOR_ORDER = ["cot", "season", "trend", "gdp", "industry", "retail", "sentiment",
                "jobs", "unemployment", "inflation", "rates", "realrates"]

# Rückrechnung der Historie (wöchentlich)
BACKFILL_WEEKS = 156        # 3 Jahre
BACKFILL_VERSION = 2        # erhöhen, wenn sich die Rechenlogik ändert -> Verlauf wird neu berechnet
