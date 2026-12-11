"""
cheat_sheet_sim.py -- per-player sim signal for cheat_sheet.py / cheat_sheet_showdown.py.

The sims pipeline (sim_select.py / sim_select_showdown.py, run on demand from the UI) writes a
per-player readout to output/ui_requests/{request_id}.readout.csv with a sibling .meta.json.
The closest thing it has to a per-player "optimal / top-finish rate" is
`top1_rate_when_rostered_pct`: the top-1% finish rate across all (candidate lineup x sim) pairs
whose lineup rosters the player. This module exposes it as `sim_optimal_pct`.

Selection: the most recent readout (by git commit time, falling back to file mtime) whose meta
has status "ok" and the same site + slate_id. Showdown readouts are per row (CPT/FLEX); the
cheat sheet is FLEX-row based, so the FLEX row is used.

Rates resting on fewer than SIM_MIN_CANDIDATES candidate lineups are set to NaN (noise guard);
callers fill NaN with their own model strength.

Disable with env DFS_CHEAT_SIM=0.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_REQUESTS_DIR = REPO_ROOT / "output" / "ui_requests"
SIM_RATE_COL = "top1_rate_when_rostered_pct"
SIM_MIN_CANDIDATES = 10


def _commit_time(path: Path) -> float:
    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%ct", "--", str(path)],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        if out:
            return float(out)
    except Exception:
        pass
    return path.stat().st_mtime


def find_latest_readout(site: str, slate_id: str):
    """Returns (readout_path, meta_dict) for the newest ok readout of this slate, or (None, None)."""
    if not UI_REQUESTS_DIR.is_dir():
        return None, None
    needle = f'"slate_id": "{slate_id}"'
    hits = []
    for meta_path in UI_REQUESTS_DIR.glob("*.meta.json"):
        try:
            txt = meta_path.read_text(encoding="utf-8")
            if needle not in txt:
                continue
            meta = json.loads(txt)
        except Exception:
            continue
        if meta.get("status") != "ok" or meta.get("site") != site or meta.get("slate_id") != slate_id:
            continue
        readout = meta_path.with_name(meta_path.name.replace(".meta.json", ".readout.csv"))
        if readout.exists():
            hits.append((readout, meta))
    if not hits:
        return None, None
    return max(hits, key=lambda h: _commit_time(h[0]))


def load_sim_optimal_pct(site: str, slate_id: str, showdown: bool = False) -> dict:
    """player_id -> sim_optimal_pct (NaN where too few candidates). Empty dict if unavailable/disabled."""
    if os.environ.get("DFS_CHEAT_SIM", "1") == "0":
        return {}
    path, meta = find_latest_readout(site, slate_id)
    if path is None:
        return {}
    try:
        ro = pd.read_csv(path, dtype={"player_id": str})
    except Exception as e:
        print(f"NOTE: could not read sim readout {path.name}: {e}", file=sys.stderr)
        return {}
    if SIM_RATE_COL not in ro.columns:
        return {}
    if showdown and "roster_role" in ro.columns:
        ro = ro[ro["roster_role"] == "FLEX"]
    rate = pd.to_numeric(ro[SIM_RATE_COL], errors="coerce")
    if "n_candidates_with" in ro.columns:
        n = pd.to_numeric(ro["n_candidates_with"], errors="coerce").fillna(0)
        rate = rate.where(n >= SIM_MIN_CANDIDATES)
    out = dict(zip(ro["player_id"], rate))
    print(
        f"NOTE: blending sim top-1% rate from request {meta.get('request_id')} "
        f"(contest={meta.get('contest')}, {int(rate.notna().sum())} players with >= {SIM_MIN_CANDIDATES} candidates).",
        file=sys.stderr,
    )
    return out
