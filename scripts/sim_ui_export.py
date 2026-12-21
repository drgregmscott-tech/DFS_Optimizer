"""
Adapter between the sims selection CLI outputs (step 1 + step 2) and the front end's request-scoped result files.

Reads step-2 `sim_lineups_<tag>.csv`, `sim_selection_meta_<tag>.json`, `sim_player_readout_<tag>.csv` (and,
optionally, step-1 `sim_candidates_meta_*.json`) from a scratch directory outside the repo, and writes to
`dest_dir` (output/ui_requests in the workflow):
    {request_id}.csv          lineups in the same columns as lineups_multi_*_shared.csv, plus sim columns
    {request_id}.meta.json    step-2 meta + step-1 summary + waived_checks + caveat
    {request_id}.readout.csv  player readout
or, when step 2 failed or wrote no lineups, only {request_id}.error.txt with the fail reasons (+ optional
tail from --error-log so crashes surface their real traceback/message to the UI).

The .csv is written last: the Worker poll treats its presence as "complete".
"""
import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

CAVEAT = "Unproven against real contests"
SALARY_CAP = 50000
REQUIRED_COLS = [
    "lineup_id", "roster_slot", "player_id", "player_name", "position", "team", "salary",
    "projection", "value", "opponent", "site_player_id",
]
STEP1_KEYS = [
    "slate_id", "n_draws", "seed", "n_unique_candidates", "n_infeasible_draws", "n_eligible_teams",
    "stack_search", "stack_search_effective", "status", "fail_reasons", "timings_s", "git_head",
]
EMPTY_READOUT_COLS = ["player_id", "player_name", "position", "team"]


def _waived():
    import sim_select
    return list(sim_select.WAIVED_CHECKS)


def _read_log_tail(error_log: str | None, max_lines: int = 25) -> str:
    if not error_log:
        return ""
    p = Path(error_log)
    if not p.exists():
        return ""
    try:
        lines = [ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if not lines:
            return ""
        return "\n\nLast lines of run log:\n" + "\n".join(lines[-max_lines:])
    except OSError:
        return ""


def _error(dest, request_id, lines, error_log: str | None = None):
    dest.mkdir(parents=True, exist_ok=True)
    p = dest / f"{request_id}.error.txt"
    body = "Sim build failed. Reasons:\n\n" + "\n".join(f"- {x}" for x in lines)
    body += _read_log_tail(error_log)
    p.write_text(body.rstrip() + "\n", encoding="utf-8")
    return {"error": p}


def export(out_dir, tag, request_id, dest_dir, s1_dir=None, error_log=None):
    out, dest = Path(out_dir), Path(dest_dir)
    meta_p = out / f"sim_selection_meta_{tag}.json"
    lin_p = out / f"sim_lineups_{tag}.csv"
    if not meta_p.exists():
        return _error(dest, request_id, [f"step 2 wrote no meta ({meta_p.name})"], error_log=error_log)
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    if meta.get("status") == "fail" or not lin_p.exists():
        return _error(
            dest, request_id,
            meta.get("fail_reasons") or ["step 2 produced no lineups"],
            error_log=error_log,
        )

    lin = pd.read_csv(lin_p, dtype={"player_id": str, "site_player_id": str})
    if "projection" not in lin.columns:
        lin["projection"] = lin["final_projection"]
    lin["value"] = (lin["projection"] / (lin["salary"] / 1000.0)).round(2)
    is_sd = meta.get("format") == "showdown"
    roster_size = int(meta.get("roster_size") or 9)
    req_cols = REQUIRED_COLS + (["roster_role"] if is_sd else [])
    if is_sd and "slate_format" in lin.columns:
        lin = lin.drop(columns=["slate_format"])
    missing = [c for c in req_cols if c not in lin.columns]
    if missing:
        return _error(dest, request_id, [f"lineups file missing columns {missing}"], error_log=error_log)
    n_pick = lin["lineup_id"].nunique()
    bad = []
    if len(lin) != n_pick * roster_size:
        bad.append(f"expected {n_pick * roster_size} rows, found {len(lin)}")
    sal = lin.groupby("lineup_id")["salary"].sum()
    salary_cap = int(meta.get("salary_cap") or (60000 if str(meta.get("site", "")).lower() == "fd" else SALARY_CAP))
    if (sal > salary_cap).any():
        bad.append(f"{int((sal > salary_cap).sum())} lineups over the ${salary_cap:,} cap")
    if bad:
        return _error(dest, request_id, bad, error_log=error_log)
    if is_sd:
        first = lin.groupby("lineup_id", sort=False)["roster_role"].first()
        if not (first == "CPT").all():
            return _error(dest, request_id, ["a Showdown lineup does not start with its CPT row"], error_log=error_log)
        if not (lin.groupby("lineup_id")["roster_role"].apply(lambda r: (r == "CPT").sum() == 1)).all():
            return _error(dest, request_id, ["a Showdown lineup does not have exactly one CPT row"], error_log=error_log)
    lin = lin[req_cols + [c for c in lin.columns if c not in req_cols]]

    ui_meta = dict(meta)
    ui_meta["waived_checks"] = list(meta["waived_checks"]) if (is_sd and meta.get("waived_checks")) else _waived()
    ui_meta["caveat"] = CAVEAT
    ui_meta["request_id"] = request_id
    ui_meta["n_lineups"] = int(n_pick)
    if s1_dir:
        for f in sorted(Path(s1_dir).glob("sim_candidates_meta_*.json")):
            m1 = json.loads(f.read_text(encoding="utf-8"))
            ui_meta["step1_summary"] = {k: m1.get(k) for k in STEP1_KEYS}
            break

    dest.mkdir(parents=True, exist_ok=True)
    paths = {
        "meta": dest / f"{request_id}.meta.json",
        "readout": dest / f"{request_id}.readout.csv",
        "csv": dest / f"{request_id}.csv",
    }
    paths["meta"].write_text(json.dumps(ui_meta, indent=2, default=str), encoding="utf-8")
    ro_p = out / f"sim_player_readout_{tag}.csv"
    if ro_p.exists() and ro_p.stat().st_size > 0:
        ro_df = pd.read_csv(ro_p)
    else:
        ro_df = pd.DataFrame(columns=EMPTY_READOUT_COLS)
    ro_df.to_csv(paths["readout"], index=False)
    lin.to_csv(paths["csv"], index=False)  # last: poll keys on this file
    return paths


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--s2-dir", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--request-id", required=True)
    ap.add_argument("--dest-dir", required=True)
    ap.add_argument("--s1-dir", default=None)
    ap.add_argument("--error-log", default=None, help="Optional run log path whose tail is attached on failure.")
    a = ap.parse_args(argv)
    paths = export(a.s2_dir, a.tag, a.request_id, a.dest_dir, a.s1_dir, error_log=a.error_log)
    print("wrote:", ", ".join(p.name for p in paths.values()))
    return 2 if "error" in paths else 0


if __name__ == "__main__":
    sys.exit(main())