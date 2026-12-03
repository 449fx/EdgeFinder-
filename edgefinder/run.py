"""
Einstiegspunkt: Daten holen -> Scores berechnen -> Historie fortschreiben -> Seite bauen.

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

from . import config, factors, fetch, render

DOCS = Path("docs")
DATA_OUT = DOCS / "data"
HISTORY_CSV = DATA_OUT / "history.csv"
VERSION_FILE = DATA_OUT / "backfill_version.txt"
BACKFILL_KIND = "rückgerechnet"


def _backfill_version() -> int:
    try:
        return int(VERSION_FILE.read_text().strip())
    except Exception:  # noqa: BLE001
        return 0


def _load_history() -> pd.DataFrame:
    if HISTORY_CSV.exists():
        try:
            return pd.read_csv(HISTORY_CSV, dtype={"date": str, "asset": str, "kind": str})
        except Exception:  # noqa: BLE001
            pass
    return pd.DataFrame(columns=["date", "asset", "total", "label", "n", "kind", *config.FACTOR_ORDER])


def build(data: fetch.DataBundle, now: pd.Timestamp, force_backfill: bool = False) -> dict:
    today = now.tz_localize(None).normalize()
    assets, macro = factors.snapshot(data, as_of=None)

    hist = _load_history()
    has_backfill = ((not hist.empty) and (hist["kind"] == BACKFILL_KIND).any()
                    and _backfill_version() == config.BACKFILL_VERSION)
    sources_ok = all(s.ok and not s.stale for s in data.status)
    backfilled = False
    if force_backfill or (not has_backfill and sources_ok):
        print("Berechne Historie rückwirkend ...", flush=True)
        bf = factors.backfill(data, today)
        hist = pd.concat([bf, hist[hist["kind"] != BACKFILL_KIND]], ignore_index=True)
        backfilled = True
    elif not has_backfill:
        print("Rückrechnung übersprungen (nicht alle Quellen verfügbar).", flush=True)

    day = today.strftime("%Y-%m-%d")
    ids = [a["id"] for a in assets]
    hist = hist[~((hist["date"] == day) & (hist["asset"].isin(ids)))]
    live = pd.DataFrame(factors.history_rows(assets, today, "live"))
    hist = pd.concat([hist, live], ignore_index=True)
    hist = hist.sort_values(["date", "asset"]).reset_index(drop=True)

    latest = {
        "generated_at": now.isoformat(timespec="minutes"),
        "generated_label": now.strftime("%d.%m.%Y, %H:%M Uhr"),
        "thresholds": {"very": config.VERY_THRESHOLD, "mild": config.MILD_THRESHOLD},
        "bias": {a["id"]: {"total": a["total"], "label": a["label"]} for a in assets},
        "assets": [{**{k: v for k, v in a.items() if k != "factors"},
                    "price_source": data.price_source.get(a["id"], ""),
                    "factors": [f.to_dict() for f in a["factors"]]} for a in assets],
        "macro": [m.to_dict() for m in macro],
        "sources": [asdict(s) for s in data.status],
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
    (DOCS / "index.html").write_text(render.render(result["latest"], result["history"]),
                                     encoding="utf-8")


def main() -> int:
    now = pd.Timestamp.now(tz=ZoneInfo("Europe/Berlin"))
    force = os.environ.get("BACKFILL", "").strip().lower() in ("1", "true", "yes", "ja")
    print(f"EdgeFinder-Lauf {now:%d.%m.%Y %H:%M}", flush=True)
    data = fetch.fetch_all()
    for s in data.status:
        flag = "OK " if s.ok and not s.stale else ("ALT" if s.ok else "FEHLER")
        print(f"  [{flag}] {s.name}: {s.source} {s.rows} Zeilen bis {s.last} {s.error}", flush=True)
    result = build(data, now, force_backfill=force)
    write_outputs(result)
    for a in result["latest"]["assets"]:
        print(f"  {a['name']:<14} {a['total']:+d}  {a['label']}  ({a['n_factors']} Faktoren)")
    if not any(s.ok for s in data.status):
        print("Keine einzige Quelle erreichbar.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
