"""
Baut die Dashboard-Seite (docs/index.html) aus latest.json + Historie.
Statische HTML-Tabellen funktionieren ohne JavaScript; die Diagramme und
Tooltips zeichnet ein kleines Skript im Browser.
"""
from __future__ import annotations

import html
import json
import math

import pandas as pd

from . import config

ESC = html.escape
COL_NAMES = {"XAUUSD": "Gold", "XAGUSD": "Silber", "DXY": "DXY", "SPX500": "S&P", "NAS100": "Nasdaq"}
LABEL_CLASS = {"Very bullish": "p2", "Bullish": "p1", "Neutral": "z", "Bearish": "n1", "Very bearish": "n2",
               "Keine Daten": "z"}
GROUP_MARKET = {"cot", "season", "trend"}


def _num(v: int) -> str:
    return f"+{v}" if v > 0 else ("−" + str(abs(v)) if v < 0 else "0")


def _score_class(v: int) -> str:
    return {2: "p2", 1: "p1", 0: "z", -1: "n1", -2: "n2"}.get(int(v), "z")


def _fmt_price(v: float, dec: int) -> str:
    s = f"{v:,.{dec}f}"
    return s.replace(",", " ").replace(".", ",").replace(" ", ".")


def _date_de(iso: str) -> str:
    try:
        return pd.Timestamp(iso).strftime("%d.%m.%Y")
    except Exception:  # noqa: BLE001
        return iso


def _direction_note(asset_id: str, kind: str) -> str:
    sign = next(a for a in config.ASSETS if a["id"] == asset_id)["macro_sign"][kind]
    return "zählt gleichgerichtet" if sign > 0 else "zählt umgekehrt"


# ---------------------------------------------------------------------------
# Bausteine
# ---------------------------------------------------------------------------
def _status_banner(latest: dict) -> str:
    bad = [s for s in latest["sources"] if not s["ok"]]
    stale = [s for s in latest["sources"] if s["ok"] and s["stale"]]
    if not bad and not stale:
        return ""
    parts = []
    if bad:
        parts.append(f"{len(bad)} Quelle(n) nicht erreichbar, betroffene Faktoren fehlen")
    if stale:
        parts.append(f"{len(stale)} Quelle(n) aus dem Zwischenspeicher")
    return (f'<p class="banner" role="status"><span class="st warn" aria-hidden="true">!</span>'
            f'<span><strong>Hinweis:</strong> {ESC("; ".join(parts))}. '
            f'Details unten bei „Datenquellen“.</span></p>')


def _heat_table(latest: dict) -> str:
    assets = latest["assets"]
    head = "".join(f'<th scope="col">{ESC(COL_NAMES.get(a["id"], a["name"]))}</th>' for a in assets)
    rows = ['<tr class="total"><th scope="row">Summe</th>' + "".join(
        f'<td><span class="tot {LABEL_CLASS[a["label"]]}">{_num(a["total"])}</span></td>'
        for a in assets) + "</tr>"]
    first = assets[0]["factors"]
    for i, f0 in enumerate(first):
        if f0["key"] == "cot":
            rows.append(f'<tr class="group"><th colspan="{len(assets) + 1}">Markt</th></tr>')
        if f0["key"] == "gdp":
            rows.append(f'<tr class="group"><th colspan="{len(assets) + 1}">US-Makrodaten</th></tr>')
        cells = []
        for a in assets:
            f = a["factors"][i]
            if not f["available"]:
                cells.append(f'<td><span class="cell na" tabindex="0" data-t="{ESC(f["label"])}" '
                             f'data-v="Keine Daten" data-d="{ESC(f["detail"])}" '
                             f'aria-label="{ESC(f["short"])} {ESC(a["name"])}: keine Daten">–</span></td>')
                continue
            extra = ""
            if f["usd_score"] is not None:
                extra = (f'US-Sicht {_num(f["usd_score"])}, für {a["name"]} '
                         f'{_direction_note(a["id"], f["kind"])}')
            per = f["period"]
            cells.append(
                f'<td><span class="cell {_score_class(f["score"])}" tabindex="0" '
                f'data-t="{ESC(a["name"])} · {ESC(f["label"])}" data-v="{ESC(f["value"])}" '
                f'data-d="{ESC(f["detail"])}" data-p="{ESC(per)}" data-x="{ESC(extra)}" '
                f'data-s="{_num(f["score"])}" '
                f'aria-label="{ESC(f["short"])} {ESC(a["name"])}: {_num(f["score"])} Punkte">'
                f'{_num(f["score"])}</span></td>')
        rows.append(f'<tr><th scope="row">{ESC(f0["short"])}</th>{"".join(cells)}</tr>')
    return (f'<div class="tablewrap"><table class="heat"><thead><tr><th></th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def _scale_legend() -> str:
    items = [("n2", "−2"), ("n1", "−1"), ("z", "0"), ("p1", "+1"), ("p2", "+2")]
    sw = "".join(f'<span class="lg"><span class="sw {c}"></span>{t}</span>' for c, t in items)
    return (f'<div class="legend" aria-label="Farbskala"><span class="lg-cap">Punkte:</span>{sw}'
            f'<span class="lg-cap">bearish ← → bullish</span></div>')


def _bias_legend() -> str:
    v, m = config.VERY_THRESHOLD, config.MILD_THRESHOLD
    items = [("n2", f"Very bearish ≤ −{v}"), ("n1", f"Bearish −{v - 1} bis −{m}"),
             ("z", f"Neutral −{m - 1} bis +{m - 1}"), ("p1", f"Bullish +{m} bis +{v - 1}"),
             ("p2", f"Very bullish ≥ +{v}")]
    sw = "".join(f'<span class="lg"><span class="sw bar-{c}"></span>{ESC(t)}</span>' for c, t in items)
    return f'<div class="legend">{sw}</div>'


def _asset_card(a: dict, hist: pd.DataFrame) -> str:
    cfg = next(x for x in config.ASSETS if x["id"] == a["id"])
    price = ""
    if a.get("price"):
        price = (f' · Kurs {_fmt_price(a["price"]["last"], cfg.get("decimals", 2))} '
                 f'({_date_de(a["price"]["date"])})')
    h = hist[hist["asset"] == a["id"]]
    bf = h[h["kind"] == "rückgerechnet"]
    cap = "Verlauf der Summe."
    if len(bf):
        cap = (f"Verlauf der Summe: bis {_date_de(bf['date'].max())} wöchentlich rückwirkend "
               f"berechnet (Näherung), danach täglich.")
    items = []
    for f in a["factors"]:
        if f["available"]:
            chip = f'<span class="chip {_score_class(f["score"])}">{_num(f["score"])}</span>'
            sub = " · ".join(x for x in [f["detail"], f["period"]] if x)
            if f["usd_score"] is not None:
                sub += f' · US-Sicht {_num(f["usd_score"])}, {_direction_note(a["id"], f["kind"])}'
            items.append(f'<li>{chip}<div><strong>{ESC(f["label"])}</strong>'
                         f'<span class="val">{ESC(f["value"])}</span>'
                         f'<span class="muted">{ESC(sub)}</span></div></li>')
        else:
            items.append(f'<li><span class="chip na">–</span><div><strong>{ESC(f["label"])}</strong>'
                         f'<span class="muted">{ESC(f["detail"] or "Keine Daten")}</span></div></li>')
    return f"""
<article class="card asset" id="a-{ESC(a['id'])}">
  <div class="asset-head">
    <div><h3>{ESC(a['name'])}</h3><p class="muted">{ESC(a['ticker'])}{ESC(price)}</p></div>
    <div class="score"><span class="big">{_num(a['total'])}</span>
      <span class="pill {LABEL_CLASS[a['label']]}">{ESC(a['label'])}</span></div>
  </div>
  <div class="hist" id="hist-{ESC(a['id'])}" data-asset="{ESC(a['id'])}" tabindex="0" role="img"
       aria-label="Verlauf der Summe für {ESC(a['name'])}, aktuell {_num(a['total'])}"></div>
  <p class="caption">{ESC(cap)}</p>
  <details><summary>Alle {len(a['factors'])} Faktoren im Detail</summary>
    <ul class="factors">{''.join(items)}</ul>
  </details>
</article>"""


def _macro_table(latest: dict) -> str:
    items = []
    for m in latest["macro"]:
        if m["available"]:
            items.append(f'<li><span class="chip {_score_class(m["usd_score"])}">{_num(m["usd_score"])}</span>'
                         f'<div><strong>{ESC(m["label"])}</strong>'
                         f'<span class="val">{ESC(m["value"])} <span class="muted">· {ESC(m["period"])}</span></span>'
                         f'<span class="muted">{ESC(m["detail"])}</span></div></li>')
        else:
            items.append(f'<li><span class="chip na">–</span><div><strong>{ESC(m["label"])}</strong>'
                         f'<span class="muted">{ESC(m["detail"] or "Keine Daten")}</span></div></li>')
    return f'<ul class="factors">{"".join(items)}</ul>'


def _sources(latest: dict) -> str:
    out = []
    for s in latest["sources"]:
        if s["ok"] and not s["stale"]:
            st, lab = '<span class="st good" aria-hidden="true">✓</span>', "OK"
        elif s["ok"]:
            st, lab = '<span class="st warn" aria-hidden="true">!</span>', "Zwischenspeicher"
        else:
            st, lab = '<span class="st crit" aria-hidden="true">×</span>', "Fehler"
        info = f'{s["source"]} · bis {_date_de(s["last"])}' if s["last"] else ""
        err = f'<span class="muted err">{ESC(s["error"][:160])}</span>' if s["error"] and not (s["ok"] and not s["stale"]) else ""
        out.append(f'<li>{st}<div><strong>{ESC(s["name"])}</strong> <span class="muted">{lab}'
                   f'{" · " + ESC(info) if info else ""}</span>{err}</div></li>')
    return f'<ul class="sources">{"".join(out)}</ul>'


def _method() -> str:
    v, m = config.VERY_THRESHOLD, config.MILD_THRESHOLD
    return f"""
<p>Jeder Faktor vergibt −2 bis +2 Punkte. Die Summe ergibt den Bias: ab +{v} <em>Very bullish</em>,
+{m} bis +{v - 1} <em>Bullish</em>, −{m - 1} bis +{m - 1} <em>Neutral</em>, −{m} bis −{v - 1} <em>Bearish</em>,
ab −{v} <em>Very bearish</em>.</p>
<h4>Markt-Faktoren</h4>
<ul>
<li><strong>COT:</strong> Netto-Position der großen Spekulanten (Non-Commercials) im wöchentlichen
CFTC-Bericht. +1, wenn sie im oberen Bereich ihrer 52-Wochen-Spanne liegt (COT-Index ≥ {config.COT_INDEX_HIGH}),
−1 im unteren (≤ {config.COT_INDEX_LOW}). Dazu ±1, wenn sie sich in 2 Wochen um mindestens
{config.COT_MOMENTUM * 100:.0f} % des Open Interest verändert hat. Daten vom Dienstag, veröffentlicht freitags.</li>
<li><strong>Saisonalität:</strong> Wie oft stieg der Kurs in den {config.SEASON_HORIZON_DAYS} Tagen ab heute in den
letzten {config.SEASON_YEARS} Jahren? In ≥ 70 % der Jahre (und im Schnitt positiv) +2, ab 58 % +1,
spiegelbildlich negativ.</li>
<li><strong>Trend:</strong> +1, wenn der Kurs über dem 200-Tage-Durchschnitt liegt, sonst −1. Nochmals +1, wenn der
50-Tage-Durchschnitt darüber liegt und steigt (−1, wenn er darunter liegt und fällt).</li>
</ul>
<h4>US-Makrodaten</h4>
<ul>
<li>Der neueste Wert wird mit dem Schnitt der 3 Werte davor verglichen (beim BIP: 2 Quartale) und durch die
übliche Schwankung geteilt. Ab {config.Z_MILD:.2f} Standardabweichungen ±1, ab {config.Z_STRONG:.1f} ±2.</li>
<li>BIP und Inflation bekommen zusätzlich ±1 für das Niveau (BIP ≥ 2,5 % bzw. ≤ 1 %, Inflation ≥ 3 % bzw. ≤ 2 %).</li>
<li>Zinsen und Realzins: Veränderung der Rendite in einem Monat. Ab 0,08 Prozentpunkten ±1, ab 0,25 ±2.</li>
<li>Die Arbeitslosenquote zählt umgekehrt (steigt sie, ist das schlecht für den Dollar).</li>
<li>Bewertet wird das Momentum der Daten, nicht die Abweichung von Analysten-Prognosen
(die gibt es nicht kostenlos).</li>
</ul>
<h4>Wirkung je Markt</h4>
<ul>
<li><strong>Dollar-Index:</strong> alle US-Daten gleichgerichtet.</li>
<li><strong>Gold und Silber:</strong> alle US-Daten umgekehrt. Starke Daten, hohe Inflation oder steigende Zinsen
stärken den Dollar und belasten die Metalle.</li>
<li><strong>S&amp;P 500 und Nasdaq:</strong> Wachstum und Arbeitsmarkt gleichgerichtet, Inflation und Zinsen umgekehrt.</li>
</ul>
<h4>Grenzen</h4>
<ul>
<li>Der Verlauf vor dem Start wurde rückwirkend mit geschätzten Veröffentlichungsterminen und ohne spätere
Datenrevisionen berechnet. Das ist eine Näherung.</li>
<li>Retail-Sentiment ist noch nicht enthalten.</li>
<li>Der Score ist ein Bias-Filter, kein Einstiegssignal, und keine Anlageberatung.</li>
</ul>"""


# ---------------------------------------------------------------------------
# Seite
# ---------------------------------------------------------------------------
def _chart_data(latest: dict, hist: pd.DataFrame) -> dict:
    series = {}
    absmax = 0
    for a in latest["assets"]:
        h = hist[hist["asset"] == a["id"]].sort_values("date")
        pts = [[str(r.date), int(r.total), str(r.label), str(r.kind)] for r in h.itertuples()
               if pd.notna(r.total)]
        series[a["id"]] = pts
        if pts:
            absmax = max(absmax, max(abs(p[1]) for p in pts))
    absmax = max(absmax, *(abs(a["total"]) for a in latest["assets"]))
    domain = max(config.VERY_THRESHOLD + 2, int(math.ceil(absmax + 1)))
    return {
        "assets": [{"id": a["id"], "name": a["name"], "total": a["total"], "label": a["label"],
                    "cls": LABEL_CLASS[a["label"]], "n": a["n_factors"]} for a in latest["assets"]],
        "history": series,
        "domain": domain,
        "very": config.VERY_THRESHOLD,
        "mild": config.MILD_THRESHOLD,
    }


def render(latest: dict, history: pd.DataFrame) -> str:
    hist = history.copy()
    hist["date"] = hist["date"].astype(str)
    data = _chart_data(latest, hist)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    body = f"""
<header class="top">
  <h1>EdgeFinder</h1>
  <p class="sub">Makro-Bias je Markt · Stand <strong>{ESC(latest['generated_label'])}</strong> · aktualisiert sich automatisch</p>
</header>
{_status_banner(latest)}
<section class="card">
  <h2>Übersicht</h2>
  <p class="note">Summe aller Faktoren je Markt, sortiert von bullish nach bearish.</p>
  <div id="overview" class="chart" role="img" aria-label="Balkendiagramm der Gesamtpunkte je Markt"></div>
  {_bias_legend()}
</section>
<section class="card">
  <h2>Faktoren</h2>
  <p class="note">Punkte je Faktor aus Sicht des jeweiligen Marktes. Tippe auf ein Feld für Details.</p>
  {_heat_table(latest)}
  {_scale_legend()}
</section>
<section class="grid">
  {''.join(_asset_card(a, hist) for a in latest['assets'])}
</section>
<section class="card">
  <h2>US-Makrodaten</h2>
  <p class="note">Rohdaten der Fed St. Louis (FRED). Punkte aus Dollar-Sicht, bevor sie je Markt gedreht werden.</p>
  {_macro_table(latest)}
</section>
<section class="card">
  <details class="method"><summary><h2>So wird gerechnet</h2></summary>{_method()}</details>
</section>
<section class="card">
  <details><summary><h2>Datenquellen</h2></summary>{_sources(latest)}</details>
</section>
<footer>
  <p>Daten: FRED (Federal Reserve Bank of St. Louis), CFTC Commitments of Traders, Kurse über
  Yahoo Finance bzw. Stooq. Keine Anlageberatung, nur ein Analyse-Werkzeug.</p>
  <p><a href="data/latest.json">latest.json</a> · <a href="data/history.csv">history.csv</a></p>
</footer>
<div id="tip" class="tip" role="tooltip" hidden></div>
<script id="ef-data" type="application/json">{payload}</script>"""
    return (TEMPLATE.replace("%%CSS%%", CSS).replace("%%BODY%%", body).replace("%%JS%%", JS))


TEMPLATE = """<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EdgeFinder – Makro-Bias</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' height='16' rx='3' fill='%23257de0'/%3E%3Cpath d='M3 11l3-3 3 2 4-5' stroke='white' stroke-width='1.6' fill='none'/%3E%3C/svg%3E">
<style>%%CSS%%</style>
</head>
<body>
<main class="wrap">%%BODY%%</main>
<script>%%JS%%</script>
</body>
</html>"""

CSS = r"""
:root{
  color-scheme: light;
  --page:#f9f9f9; --surface:#ffffff; --ink:#191919; --ink2:#666666; --grid:#e7e7e7; --axis:#c2c2c2;
  --border:rgba(11,11,11,.10);
  --p2:#257de0; --p1:#84b9f3; --z:#efefef; --n1:#f29b9b; --n2:#ec4647; --zbar:#a3a3a3;
  --t-p2:#0b0b0b; --t-p1:#0b0b0b; --t-z:#191919; --t-n1:#0b0b0b; --t-n2:#0b0b0b;
  --good:#0aac23; --warn:#fbb315; --crit:#dc3c3d;
}
@media (prefers-color-scheme: dark){
  :root{
    color-scheme: dark;
    --page:#0b0b0b; --surface:#191919; --ink:#efefef; --ink2:#9c9c9c; --grid:#303030; --axis:#474747;
    --border:rgba(255,255,255,.10);
    --p2:#338ced; --p1:#1757ac; --z:#383838; --n1:#9a3536; --n2:#eb6263; --zbar:#6e6e6e;
    --t-p2:#0b0b0b; --t-p1:#ffffff; --t-z:#ffffff; --t-n1:#ffffff; --t-n2:#0b0b0b;
  }
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:16px 12px 40px}
h1{font-size:24px;margin:0;font-weight:650;letter-spacing:-.01em}
h2{font-size:17px;margin:0 0 4px;font-weight:600}
h3{font-size:17px;margin:0;font-weight:600}
h4{font-size:14px;margin:16px 0 4px}
a{color:var(--p2)}
.muted,.sub,.note,.caption{color:var(--ink2)}
.sub{margin:2px 0 0;font-size:13px}
.note{margin:0 0 12px;font-size:13px}
.caption{font-size:12px;margin:4px 0 8px}
.top{margin:4px 4px 14px}
.sub strong{color:var(--ink);font-weight:600}
.card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:16px 14px;margin:0 0 14px}
.grid{display:grid;grid-template-columns:1fr;gap:0 14px}
@media (min-width:900px){.grid{grid-template-columns:1fr 1fr}.wrap{padding:24px 20px 48px}}
.banner{display:flex;gap:10px;align-items:flex-start;background:var(--surface);border:1px solid var(--border);
  border-radius:12px;padding:10px 12px;margin:0 0 14px;font-size:13px}
.chart{width:100%;position:relative}
.chart svg,.hist svg{display:block;width:100%;overflow:visible}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:12px;color:var(--ink2);margin-top:10px;align-items:center}
.lg{display:inline-flex;align-items:center;gap:6px}
.lg-cap{color:var(--ink2)}
.sw{width:14px;height:14px;border-radius:3px;display:inline-block}
.sw.p2,.bar-p2{background:var(--p2)}.sw.p1,.bar-p1{background:var(--p1)}.sw.z{background:var(--z)}
.bar-z{background:var(--zbar)}.sw.n1,.bar-n1{background:var(--n1)}.sw.n2,.bar-n2{background:var(--n2)}
.tablewrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{border-collapse:separate;border-spacing:2px;width:100%;font-variant-numeric:tabular-nums}
.heat th{font-size:12px;font-weight:500;color:var(--ink2);text-align:left;padding:2px 4px;white-space:nowrap}
.heat thead th{text-align:center;color:var(--ink);font-weight:600}
.heat td{padding:0;text-align:center}
.heat tr.group th{padding:10px 4px 2px;font-size:11px;text-transform:none;color:var(--ink2);font-weight:600;border-bottom:1px solid var(--grid)}
.cell,.tot{display:block;min-width:44px;height:30px;line-height:30px;border-radius:4px;font-weight:600;font-size:13px;cursor:default;outline:none}
.cell:focus-visible,.cell:hover{box-shadow:0 0 0 2px var(--surface),0 0 0 3px var(--ink)}
.tot{background:transparent;color:var(--ink);font-size:15px;font-weight:700}
.p2{background:var(--p2);color:var(--t-p2)}.p1{background:var(--p1);color:var(--t-p1)}
.z{background:var(--z);color:var(--t-z)}.n1{background:var(--n1);color:var(--t-n1)}.n2{background:var(--n2);color:var(--t-n2)}
.na{background:transparent;color:var(--ink2);box-shadow:inset 0 0 0 1px var(--grid)}
.tot.p2,.tot.p1,.tot.z,.tot.n1,.tot.n2{background:transparent;color:var(--ink)}
.asset-head{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.asset-head p{margin:2px 0 0;font-size:12px}
.score{display:flex;align-items:center;gap:8px}
.big{font-size:28px;font-weight:650;line-height:1}
.pill{font-size:12px;font-weight:600;border-radius:999px;padding:3px 9px;white-space:nowrap}
.hist{margin-top:12px;outline:none;border-radius:6px}
.hist:focus-visible{box-shadow:0 0 0 2px var(--p2)}
details summary{cursor:pointer;font-size:13px;color:var(--ink2);list-style:none}
details summary::-webkit-details-marker{display:none}
details summary::before{content:"▸ ";color:var(--ink2)}
details[open] summary::before{content:"▾ "}
details summary h2{display:inline;font-size:17px;color:var(--ink)}
.factors,.sources{list-style:none;margin:10px 0 0;padding:0}
.factors li,.sources li{display:flex;gap:10px;align-items:flex-start;padding:8px 0;border-top:1px solid var(--grid);font-size:13px}
.factors li div,.sources li div{display:flex;flex-direction:column;gap:1px;min-width:0}
.factors .val{font-weight:500}
.chip{flex:none;min-width:34px;height:24px;line-height:24px;text-align:center;border-radius:4px;font-weight:650;font-size:12px}
.macro th,.macro td{font-size:13px;text-align:left;padding:6px 6px;border-bottom:1px solid var(--grid);vertical-align:top}
.macro thead th{font-size:12px;color:var(--ink2);font-weight:500}
.macro tbody th{font-weight:500}
.macro .r{text-align:right}
.macro td.muted{font-size:12px}
.st{flex:none;width:20px;height:20px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;color:#0b0b0b}
.st.good{background:var(--good);color:#fff}.st.warn{background:var(--warn)}.st.crit{background:var(--crit);color:#fff}
.err{font-size:11px;word-break:break-word}
.method p,.method li{font-size:13px}
.method ul{padding-left:18px;margin:4px 0}
footer{font-size:12px;color:var(--ink2);padding:4px 6px}
footer p{margin:4px 0}
.tip{position:absolute;z-index:10;max-width:280px;background:var(--surface);color:var(--ink);border:1px solid var(--border);
  border-radius:8px;padding:8px 10px;font-size:12px;line-height:1.4;box-shadow:0 4px 16px rgba(0,0,0,.14);pointer-events:none}
.tip .tv{font-size:14px;font-weight:650}
.tip .tl{color:var(--ink2)}
.tip .key{display:inline-block;width:12px;height:2px;vertical-align:middle;margin-right:6px}
svg text{font-family:system-ui,-apple-system,"Segoe UI",sans-serif}
.ax{fill:var(--ink2);font-size:11px}
.lbl{fill:var(--ink);font-size:13px}
.lbl-b{fill:var(--ink);font-size:13px;font-weight:650}
.gridl{stroke:var(--grid);stroke-width:1}
.base{stroke:var(--axis);stroke-width:1}
.fill-p2{fill:var(--p2)}.fill-p1{fill:var(--p1)}.fill-z{fill:var(--zbar)}.fill-n1{fill:var(--n1)}.fill-n2{fill:var(--n2)}
.area-pos{fill:var(--p2);opacity:.12}.area-neg{fill:var(--n2);opacity:.12}
.line-pos{stroke:var(--p2)}.line-neg{stroke:var(--n2)}
.ln{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.dot{stroke:var(--surface);stroke-width:2}
.cross{stroke:var(--ink2);stroke-width:1}
.hit{fill:transparent}
.barrow:hover rect.bar,.barrow:focus rect.bar{filter:brightness(1.08)}
"""

JS = r"""
(function(){
  'use strict';
  var D = JSON.parse(document.getElementById('ef-data').textContent);
  var NS = 'http://www.w3.org/2000/svg';
  var tip = document.getElementById('tip');

  function s(tag, attrs, parent){
    var e = document.createElementNS(NS, tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function txt(parent, x, y, str, cls, anchor){
    var t = s('text', {x:x, y:y, 'class':cls||'ax', 'text-anchor':anchor||'start'}, parent);
    t.textContent = str; return t;
  }
  function num(v){ return v > 0 ? '+' + v : (v < 0 ? '−' + Math.abs(v) : '0'); }
  function cls(v){
    if (v >= D.very) return 'p2'; if (v >= D.mild) return 'p1';
    if (v > -D.mild) return 'z'; if (v > -D.very) return 'n1'; return 'n2';
  }
  function dateDe(iso){ var p = iso.split('-'); return p[2] + '.' + p[1] + '.' + p[0]; }

  // ---------- Tooltip ----------
  function showTip(rows, x, y){
    tip.textContent = '';
    rows.forEach(function(r){
      var d = document.createElement('div');
      if (r.cls) d.className = r.cls;
      if (r.key){ var k = document.createElement('span'); k.className = 'key';
        k.style.background = getComputedStyle(document.documentElement).getPropertyValue(r.key); d.appendChild(k); }
      d.appendChild(document.createTextNode(r.text));
      tip.appendChild(d);
    });
    tip.hidden = false;
    var w = tip.offsetWidth, h = tip.offsetHeight;
    var vw = document.documentElement.clientWidth;
    var left = Math.min(Math.max(8, x - w / 2), vw - w - 8);
    var top = y - h - 12;
    if (top < window.scrollY + 4) top = y + 16;
    tip.style.left = left + 'px'; tip.style.top = top + 'px';
  }
  function hideTip(){ tip.hidden = true; }
  document.addEventListener('pointerdown', function(e){
    if (!e.target.closest('.cell,.hist,.chart')) hideTip();
  });

  // ---------- Heatmap-Zellen ----------
  function cellTip(el){
    var r = el.getBoundingClientRect();
    var rows = [{text: el.dataset.s ? el.dataset.s + ' Punkte' : (el.dataset.v || ''), cls: 'tv'},
                {text: el.dataset.t || ''}];
    if (el.dataset.s && el.dataset.v) rows.push({text: el.dataset.v});
    if (el.dataset.d) rows.push({text: el.dataset.d, cls: 'tl'});
    if (el.dataset.x) rows.push({text: el.dataset.x, cls: 'tl'});
    if (el.dataset.p) rows.push({text: el.dataset.p, cls: 'tl'});
    showTip(rows, r.left + r.width / 2 + window.scrollX, r.top + window.scrollY);
  }
  Array.prototype.forEach.call(document.querySelectorAll('.cell'), function(el){
    el.addEventListener('pointerenter', function(){ cellTip(el); });
    el.addEventListener('pointerleave', function(e){ if (e.pointerType === 'mouse') hideTip(); });
    el.addEventListener('click', function(){ cellTip(el); });
    el.addEventListener('focus', function(){ cellTip(el); });
    el.addEventListener('blur', hideTip);
  });

  // ---------- Übersicht: divergierende Balken ----------
  function drawOverview(){
    var host = document.getElementById('overview');
    if (!host) return;
    host.textContent = '';
    var W = host.clientWidth || 340;
    var rows = D.assets.slice().sort(function(a, b){ return b.total - a.total; });
    var nameW = W < 420 ? 96 : 130, rowH = 42, top = 6, axisH = 22, pad = 30;
    var plotL = nameW + pad, plotR = W - pad, plotW = Math.max(60, plotR - plotL);
    var H = top + rows.length * rowH + axisH;
    var dom = D.domain;
    var x = function(v){ return plotL + (v + dom) / (2 * dom) * plotW; };
    var svg = s('svg', {viewBox: '0 0 ' + W + ' ' + H, height: H}, host);
    [-D.very, -D.mild, D.mild, D.very].forEach(function(t){
      s('line', {x1:x(t), x2:x(t), y1:top - 2, y2:top + rows.length * rowH, 'class':'gridl'}, svg);
    });
    s('line', {x1:x(0), x2:x(0), y1:top - 4, y2:top + rows.length * rowH + 2, 'class':'base'}, svg);
    (plotW < 240 ? [-D.very, 0, D.very] : [-D.very, -D.mild, 0, D.mild, D.very]).forEach(function(t){
      txt(svg, x(t), top + rows.length * rowH + 15, num(t), 'ax', 'middle');
    });
    rows.forEach(function(a, i){
      var cy = top + i * rowH + rowH / 2, bh = 16;
      var g = s('g', {'class':'barrow', tabindex:0, role:'img',
                      'aria-label': a.name + ': ' + num(a.total) + ', ' + a.label}, svg);
      txt(g, 0, cy - 2, a.name, 'lbl', 'start');
      txt(g, 0, cy + 13, a.label, 'ax', 'start');
      var x0 = x(0), x1 = x(a.total), w = Math.abs(x1 - x0);
      if (w > 0.5){
        var r = Math.min(4, w), left = Math.min(x0, x1), y0 = cy - bh / 2;
        var d;
        if (a.total > 0){
          d = 'M' + left + ',' + y0 + 'H' + (left + w - r) + 'Q' + (left + w) + ',' + y0 + ' ' + (left + w) + ',' + (y0 + r) +
              'V' + (y0 + bh - r) + 'Q' + (left + w) + ',' + (y0 + bh) + ' ' + (left + w - r) + ',' + (y0 + bh) + 'H' + left + 'Z';
        } else {
          d = 'M' + (left + w) + ',' + y0 + 'H' + (left + r) + 'Q' + left + ',' + y0 + ' ' + left + ',' + (y0 + r) +
              'V' + (y0 + bh - r) + 'Q' + left + ',' + (y0 + bh) + ' ' + (left + r) + ',' + (y0 + bh) + 'H' + (left + w) + 'Z';
        }
        s('path', {d:d, 'class':'bar fill-' + a.cls}, g);
      }
      var vx = a.total >= 0 ? Math.max(x1, x0) + 6 : Math.min(x1, x0) - 6;
      txt(g, vx, cy + 4, num(a.total), 'lbl-b', a.total >= 0 ? 'start' : 'end');
      s('rect', {x:0, y:cy - rowH / 2, width:W, height:rowH, 'class':'hit'}, g);
      function show(){
        var b = host.getBoundingClientRect();
        showTip([{text: num(a.total) + ' Punkte', cls:'tv'}, {text: a.name + ' · ' + a.label},
                 {text: a.n + ' von 12 Faktoren mit Daten', cls:'tl'}],
                b.left + x1 + window.scrollX, b.top + cy - 8 + window.scrollY);
      }
      g.addEventListener('pointerenter', show); g.addEventListener('focus', show);
      g.addEventListener('click', show);
      g.addEventListener('pointerleave', function(e){ if (e.pointerType === 'mouse') hideTip(); });
      g.addEventListener('blur', hideTip);
    });
  }

  // ---------- Verlauf je Markt ----------
  function drawHistory(host){
    var id = host.dataset.asset, pts = D.history[id] || [];
    host.textContent = '';
    if (pts.length < 2){ var p = document.createElement('p'); p.className = 'caption';
      p.textContent = 'Noch zu wenig Verlauf für ein Diagramm.'; host.appendChild(p); return; }
    var W = host.clientWidth || 320, H = 150, mL = 30, mR = 34, mT = 8, mB = 22;
    var pw = W - mL - mR, ph = H - mT - mB, dom = D.domain;
    var t0 = Date.parse(pts[0][0]), t1 = Date.parse(pts[pts.length - 1][0]);
    var X = function(t){ return mL + (t - t0) / Math.max(1, t1 - t0) * pw; };
    var Y = function(v){ return mT + (dom - v) / (2 * dom) * ph; };
    var svg = s('svg', {viewBox:'0 0 ' + W + ' ' + H, height:H}, host);
    var uid = 'c' + id;
    var defs = s('defs', {}, svg);
    var cp = s('clipPath', {id: uid + 'p'}, defs); s('rect', {x:0, y:0, width:W, height:Y(0)}, cp);
    var cn = s('clipPath', {id: uid + 'n'}, defs); s('rect', {x:0, y:Y(0), width:W, height:H}, cn);
    [-D.very, -D.mild, D.mild, D.very].forEach(function(t){
      s('line', {x1:mL, x2:mL + pw, y1:Y(t), y2:Y(t), 'class':'gridl'}, svg);
    });
    [-D.very, -D.mild, 0, D.mild, D.very].forEach(function(t){
      txt(svg, mL - 6, Y(t) + 4, num(t), 'ax', 'end');
    });
    var y0 = new Date(t0).getFullYear(), y1 = new Date(t1).getFullYear();
    for (var yr = y0 + 1; yr <= y1; yr++){
      var tx = X(Date.UTC(yr, 0, 1));
      if (tx > mL + 14 && tx < mL + pw - 8) txt(svg, tx, H - 6, String(yr), 'ax', 'middle');
    }
    var line = '', area = 'M' + X(t0) + ',' + Y(0);
    pts.forEach(function(p, i){
      var px = X(Date.parse(p[0])), py = Y(p[1]);
      line += (i ? 'L' : 'M') + px.toFixed(1) + ',' + py.toFixed(1);
      area += 'L' + px.toFixed(1) + ',' + py.toFixed(1);
    });
    area += 'L' + X(t1) + ',' + Y(0) + 'Z';
    s('path', {d:area, 'class':'area-pos', 'clip-path':'url(#' + uid + 'p)'}, svg);
    s('path', {d:area, 'class':'area-neg', 'clip-path':'url(#' + uid + 'n)'}, svg);
    s('line', {x1:mL, x2:mL + pw, y1:Y(0), y2:Y(0), 'class':'base'}, svg);
    s('path', {d:line, 'class':'ln line-pos', 'clip-path':'url(#' + uid + 'p)'}, svg);
    s('path', {d:line, 'class':'ln line-neg', 'clip-path':'url(#' + uid + 'n)'}, svg);
    var last = pts[pts.length - 1];
    var lc = last[1] >= 0 ? 'fill-p2' : 'fill-n2';
    s('circle', {cx:X(t1), cy:Y(last[1]), r:4, 'class':'dot ' + lc}, svg);
    txt(svg, X(t1) + 8, Y(last[1]) + 4, num(last[1]), 'lbl-b', 'start');
    var cross = s('line', {x1:0, x2:0, y1:mT, y2:mT + ph, 'class':'cross', visibility:'hidden'}, svg);
    var fdot = s('circle', {cx:0, cy:0, r:4, 'class':'dot', visibility:'hidden'}, svg);
    var hit = s('rect', {x:mL, y:0, width:pw + 6, height:H, 'class':'hit'}, svg);
    var times = pts.map(function(p){ return Date.parse(p[0]); });
    var cur = pts.length - 1;
    function at(i){
      cur = Math.max(0, Math.min(pts.length - 1, i));
      var p = pts[cur], px = X(times[cur]), py = Y(p[1]);
      cross.setAttribute('x1', px); cross.setAttribute('x2', px); cross.setAttribute('visibility', 'visible');
      fdot.setAttribute('cx', px); fdot.setAttribute('cy', py); fdot.setAttribute('visibility', 'visible');
      fdot.setAttribute('class', 'dot ' + (p[1] >= 0 ? 'fill-p2' : 'fill-n2'));
      var b = host.getBoundingClientRect();
      showTip([{text: num(p[1]) + ' Punkte', cls:'tv'}, {text: p[2] + ' · ' + dateDe(p[0])},
               {text: p[3] === 'live' ? 'live berechnet' : 'rückwirkend berechnet', cls:'tl'}],
              b.left + px + window.scrollX, b.top + py + window.scrollY);
    }
    function nearest(clientX){
      var b = svg.getBoundingClientRect();
      var t = t0 + (clientX - b.left - mL) / pw * (t1 - t0);
      var lo = 0, hi = times.length - 1;
      while (hi - lo > 1){ var mid = (lo + hi) >> 1; if (times[mid] < t) lo = mid; else hi = mid; }
      return (t - times[lo] < times[hi] - t) ? lo : hi;
    }
    function off(){ cross.setAttribute('visibility', 'hidden'); fdot.setAttribute('visibility', 'hidden'); hideTip(); }
    hit.addEventListener('pointermove', function(e){ at(nearest(e.clientX)); });
    hit.addEventListener('pointerdown', function(e){ at(nearest(e.clientX)); });
    hit.addEventListener('pointerleave', function(e){ if (e.pointerType === 'mouse') off(); });
    host.onkeydown = function(e){
      if (e.key === 'ArrowLeft'){ at(cur - 1); e.preventDefault(); }
      if (e.key === 'ArrowRight'){ at(cur + 1); e.preventDefault(); }
      if (e.key === 'Escape') off();
    };
    host.onfocus = function(){ at(cur); };
    host.onblur = off;
  }

  function drawAll(){
    drawOverview();
    Array.prototype.forEach.call(document.querySelectorAll('.hist'), drawHistory);
  }
  drawAll();
  var rt, lastW = document.documentElement.clientWidth;
  window.addEventListener('resize', function(){
    clearTimeout(rt);
    rt = setTimeout(function(){
      var w = document.documentElement.clientWidth;
      if (w !== lastW){ lastW = w; hideTip(); drawAll(); }
    }, 150);
  });
})();
"""
