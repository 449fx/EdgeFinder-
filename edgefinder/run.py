"""
Einstiegspunkt: Daten holen -> Scores berechnen -> Prüflauf -> Historie -> Seite bauen.

Aufruf:  python -m edgefinder.run
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from . import config, factors, fetch, render, validate

DOCS = Path("docs")
DATA_OUT = DOCS / "data"
HISTORY_CSV = DATA_OUT / "history.csv"
VERSION_FILE = DATA_OUT / "backfill_version.txt"
BACKFILL_KIND = "rückgerechnet"
BERLIN = ZoneInfo("Europe/Berlin")
HIST_COLUMNS = ["date", "asset", "variant", "total", "label", "n", "kind", *config.FACTOR_ORDER]


def _backfill_version() -> int:
    try:
        return int(VERSION_FILE.read_text().strip())
    except Exception:  # noqa: BLE001
        return 0


def _load_history() -> pd.DataFrame:
    if HISTORY_CSV.exists():
        try:
            h = pd.read_csv(HISTORY_CSV, dtype={"date": str, "asset": str, "kind": str, "variant": str})
            if "variant" in h.columns:
                return h
        except Exception:  # noqa: BLE001
            pass
    return pd.DataFrame(columns=HIST_COLUMNS)


def _asset_json(a: dict, data) -> dict:
    return {**{k: v for k, v in a.items() if k != "factors"},
            "price_source": data.price_source.get(a["id"], ""),
            "factors": [f.to_dict() for f in a["factors"]]}


def _upcoming(data, now: pd.Timestamp) -> list[dict]:
    """Nächste Termine (7 Tage) der beobachteten Indikatoren mit Prognose."""
    cal = data.calendar
    if cal is None or cal.empty:
        return []
    import re
    start = now.tz_convert("UTC").tz_localize(None) - pd.Timedelta(hours=1)
    end = start + pd.Timedelta(days=8)
    out = []
    for f in config.MACRO_FACTORS:
        for pat in f.get("cal", []):
            rx = re.compile(pat)
            ev = cal[(cal["date"] >= start) & (cal["date"] <= end) & cal["actual"].isna()]
            ev = ev[ev["title"].astype(str).map(lambda t: bool(rx.search(t)))]
            for _, e in ev.iterrows():
                when = pd.Timestamp(e["date"]).tz_localize("UTC").tz_convert(BERLIN)
                div = 1000.0 if f.get("cal_unit") == "k" else 1.0
                out.append({"key": f["key"], "label": f["label"], "title": e["title"],
                            "when": when.isoformat(timespec="minutes"),
                            "when_label": when.strftime("%a %d.%m. %H:%M").replace("Mon", "Mo")
                            .replace("Tue", "Di").replace("Wed", "Mi").replace("Thu", "Do")
                            .replace("Fri", "Fr").replace("Sat", "Sa").replace("Sun", "So"),
                            "forecast": factors._val(f, e["forecast"] / div) if pd.notna(e["forecast"]) else "–",
                            "previous": factors._val(f, e["previous"] / div) if pd.notna(e["previous"]) else "–"})
    out.sort(key=lambda x: x["when"])
    return out


def build(data: fetch.DataBundle, now: pd.Timestamp, force_backfill: bool = False) -> dict:
    today = now.tz_localize(None).normalize()
    snap = factors.snapshot(data, as_of=None)

    hist = _load_history()
    has_backfill = ((not hist.empty) and (hist["kind"] == BACKFILL_KIND).any()
                    and _backfill_version() == config.BACKFILL_VERSION)
    sources_ok = all(s.ok and not s.stale for s in data.status)
    backfilled = False
    if force_backfill or (not has_backfill and sources_ok):
        print("Berechne Historie rückwirkend ...", flush=True)
        bf = factors.backfill(data, today)
        keep = hist[hist["kind"] != BACKFILL_KIND]
        if _backfill_version() != config.BACKFILL_VERSION:
            keep = keep.iloc[0:0]   # alte Logik: auch alte Live-Punkte verwerfen
        hist = pd.concat([bf, keep], ignore_index=True)
        backfilled = True
    elif not has_backfill:
        print("Rückrechnung übersprungen (nicht alle Quellen verfügbar).", flush=True)

    day = today.strftime("%Y-%m-%d")
    hist = hist[~(hist["date"] == day)]
    live = pd.DataFrame(factors.history_rows(snap, today, "live"))
    hist = pd.concat([hist, live], ignore_index=True)
    hist = hist.reindex(columns=HIST_COLUMNS).sort_values(["date", "asset", "variant"]).reset_index(drop=True)

    checks, hist = validate.run_checks(data, snap, hist, now)
    for c in checks:
        print(f"  Prüfung [{c.status:<5}] {c.name}: {c.message}", flush=True)

    dv = config.DEFAULT_VARIANT
    latest = {
        "generated_at": now.isoformat(timespec="minutes"),
        "generated_label": now.strftime("%d.%m.%Y, %H:%M Uhr"),
        "thresholds": {"very": config.VERY_THRESHOLD, "mild": config.MILD_THRESHOLD},
        "default_variant": dv,
        "variants_meta": [{"id": v, "label": lab} for v, lab in config.VARIANTS],
        "bias": {a["id"]: {"total": a["total"], "label": a["label"]} for a in snap["assets"][dv]},
        "variants": {v: {"assets": [_asset_json(a, data) for a in snap["assets"][v]],
                         "macro": [m.to_dict() for m in snap["macro"][v]]} for v, _ in config.VARIANTS},
        "upcoming": _upcoming(data, now),
        "crowd": {"configured": fetch.myfxbook_configured(), "time": data.crowd_time},
        "sources": [asdict(s) for s in data.status],
        "checks": [c.to_dict() for c in checks],
        "check_summary": validate.summary(checks),
    }
    return {"latest": latest, "history": hist, "backfilled": backfilled}


def write_outputs(result: dict) -> None:
    DATA_OUT.mkdir(parents=True, exist_ok=True)
    (DOCS / ".nojekyll").write_text("")
    result["history"].to_csv(HISTORY_CSV, index=False)
    if result.get("backfilled"):
        VERSION_FILE.write_text(str(config.BACKFILL_VERSION))
    (DATA_OUT / "latest.json").write_text(
        json.dumps(result["latest"], ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA_OUT / "version.json").write_text(   # kleine Datei: die offene Seite fragt damit nach Updates
        json.dumps({"generated_at": result["latest"]["generated_at"]}), encoding="utf-8")
    (DOCS / "index.html").write_text(render.render(result["latest"], result["history"]),
                                     encoding="utf-8")
    render.write_app_files(DOCS)


def minutes_since_last_run(now: pd.Timestamp) -> float | None:
    """Minuten seit der letzten Berechnung (docs/data/version.json)."""
    try:
        last = pd.Timestamp(json.loads((DATA_OUT / "version.json").read_text())["generated_at"])
        return (now - last).total_seconds() / 60
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    now = pd.Timestamp.now(tz=BERLIN)
    force = os.environ.get("BACKFILL", "").strip().lower() in ("1", "true", "yes", "ja")
    print(f"EdgeFinder-Lauf {now:%d.%m.%Y %H:%M}", flush=True)
    age = minutes_since_last_run(now)
    if not force and not fetch.force_refresh() and age is not None and 0 <= age < config.MIN_RUN_GAP_MINUTES:
        # Zwei Zeitgeber (GitHub und ggf. externer Takt) können kurz hintereinander starten.
        print(f"Letzte Berechnung vor {age:.0f} Minuten, dieser Lauf wird übersprungen.", flush=True)
        return 0
    data = fetch.fetch_all()
    for s in data.status:
        flag = "OK " if s.ok and not s.stale else ("ALT" if s.ok else "FEHLER")
        print(f"  [{flag}] {s.name}: {s.source} {s.rows} Zeilen bis {s.last} {s.error}", flush=True)
    result = build(data, now, force_backfill=force)
    write_outputs(result)
    for a in result["latest"]["variants"][config.DEFAULT_VARIANT]["assets"]:
        print(f"  {a['name']:<14} {a['total']:+d}  {a['label']}  ({a['n_factors']} Faktoren)")
    if not any(s.ok for s in data.status):
        print("Keine einzige Quelle erreichbar.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
