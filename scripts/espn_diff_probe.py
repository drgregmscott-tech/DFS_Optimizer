"""
espn_diff_probe.py
===================

Primary unattended pre-lock ESPN injury diff probe (WK4/WK5 postmortem;
Phase 1 audit fix 2026-12-21).

- No-ops outside active pre-lock windows (105m before lock through lock).
- Checks ALL concurrently active lock windows against GUARANTEED_FULL_BANDS
  (~75m and ~60m before lock -> `near_lock_refresh`).
- On non-anchor ticks, diffs only teams whose game has not yet kicked off,
  including newly-appearing non-active statuses (healthy -> OUT/DOUBTFUL/Q).
- Emits `should_commit=true|false` to GITHUB_OUTPUT (true only when a real
  status change was detected or a week's initial baseline was created) and
  cleans up redundant unchanged snapshots so git history stays lean.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "output"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from x_monitor_windows import compute_window  # noqa: E402

LOCK_BUFFER_MIN = 5
WINDOW_LEAD_MIN = 105
GUARANTEED_FULL_BANDS = [(70, 80), (55, 65)]
BENIGN_NEW_STATUSES = {"", "ACTIVE", "HEALTHY", "PROBABLE"}


def parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def active_season_week_pairs(now: datetime) -> list[tuple[int, int]]:
    try:
        cfg = json.load(open(DATA_DIR / "current_slate.json", encoding="utf-8"))
        slates = cfg.get("slates", [])
    except (OSError, json.JSONDecodeError):
        return []
    buffer = timedelta(minutes=LOCK_BUFFER_MIN)
    pairs = set()
    for s in slates:
        try:
            lock = parse_utc(s["lock_time_utc"])
        except (KeyError, ValueError, AttributeError):
            continue
        if now >= lock + buffer:
            continue
        pairs.add((s["season"], s["week"]))
    return sorted(pairs)


def latest_status_file(week: int, exclude: Path | None = None) -> Path | None:
    candidates = sorted(OUTPUT_DIR.glob(f"player_status_{week}_*.csv"))
    if exclude is not None:
        candidates = [c for c in candidates if c != exclude]
    return candidates[-1] if candidates else None


def status_map(path: Path) -> dict[str, str]:
    df = pd.read_csv(path, dtype=str).fillna("")
    return dict(zip(df["player_id"], df["status"]))


def team_map(path: Path) -> dict[str, str]:
    df = pd.read_csv(path, dtype=str).fillna("")
    return dict(zip(df["player_id"], df["team"]))


def not_yet_kicked_teams(season: int, week: int, now: datetime, notes: list[str]) -> set[str] | None:
    try:
        from inactives_pull import week_games, ID_TO_ESPN_ABBR  # noqa: PLC0415
        from ingest_salaries import normalize_team  # noqa: PLC0415

        games = week_games(season, week)
        teams = set()
        for g in games:
            try:
                kickoff = parse_utc(g["kickoff"])
            except (KeyError, ValueError, TypeError):
                continue
            if kickoff > now:
                for tid in g["team_ids"]:
                    abbr = ID_TO_ESPN_ABBR.get(str(tid), "")
                    if abbr:
                        teams.add(normalize_team(abbr, "dk"))
        return teams
    except Exception as e:  # noqa: BLE001
        notes.append(f"week {week}: could not pull scoreboard to filter in-game teams ({e}) -- not filtering")
        return None


def diff_statuses(
    before: dict[str, str],
    after: dict[str, str],
    after_teams: dict[str, str],
    eligible_teams: set[str] | None,
) -> list[dict]:
    changed = []
    for player_id, new_status in after.items():
        if eligible_teams is not None and after_teams.get(player_id) not in eligible_teams:
            continue
        old_status = before.get(player_id)
        if old_status is not None and old_status != new_status:
            changed.append({"player_id": player_id, "from": old_status, "to": new_status})
        elif old_status is None and new_status.strip().upper() not in BENIGN_NEW_STATUSES:
            changed.append({"player_id": player_id, "from": "UNLISTED", "to": new_status})
    return changed


def dispatch_refresh(event_type: str) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            [
                "gh",
                "api",
                "repos/{owner}/{repo}/dispatches".format(
                    owner=os.environ.get("GH_REPO_OWNER", "drgregmscott-tech"),
                    repo=os.environ.get("GH_REPO_NAME", "DFS_Optimizer"),
                ),
                "-f",
                f"event_type={event_type}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode == 0:
            return True, "dispatched"
        return False, (result.stderr or result.stdout or "unknown gh failure").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)


def _write_github_outputs(changed: bool, should_commit: bool, dispatch_reason: str | None) -> None:
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as f:
            f.write(f"changed={'true' if changed else 'false'}\n")
            f.write(f"should_commit={'true' if should_commit else 'false'}\n")
            f.write(f"dispatch_reason={dispatch_reason or 'none'}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--now", default=None, help="override the clock (ISO UTC, for testing)")
    ap.add_argument(
        "--dispatch-on-change",
        action="store_true",
        help="fire repository_dispatch when near an anchor or on a detected status change",
    )
    args = ap.parse_args()

    now = parse_utc(args.now) if args.now else datetime.now(timezone.utc)

    out = {
        "now_utc": now.isoformat(),
        "window": None,
        "season_week_pairs": [],
        "changed": False,
        "baseline_created": False,
        "should_commit": False,
        "changed_count": 0,
        "changes": [],
        "notes": [],
        "dispatch_reason": None,
        "dispatched": None,
    }

    window = compute_window(now, WINDOW_LEAD_MIN)
    out["window"] = window
    if window["status"] != "in_window":
        out["notes"].append(f"status={window['status']} -- outside any pre-lock window, skipping ESPN pull entirely")
        _write_github_outputs(False, False, None)
        print(json.dumps(out, indent=2))
        return

    pairs = active_season_week_pairs(now)
    out["season_week_pairs"] = [{"season": s, "week": w} for s, w in pairs]
    if not pairs:
        out["notes"].append("in_window per x_monitor_windows but no active slates in current_slate.json -- nothing to probe")
        _write_github_outputs(False, False, None)
        print(json.dumps(out, indent=2))
        return

    active_windows = window.get("active_windows") or (
        [window["active_window"]] if window.get("active_window") else []
    )
    guaranteed_full = any(
        lo <= w["minutes_to_lock"] <= hi
        for w in active_windows
        for lo, hi in GUARANTEED_FULL_BANDS
    )

    any_changed = False
    baseline_created = False

    for season, week in pairs:
        baseline_path = latest_status_file(week)
        baseline = status_map(baseline_path) if baseline_path else {}

        from status_check import run_pull  # noqa: PLC0415

        try:
            run_pull(season, week, teams_arg=None, weekly_stats_override=None)
        except (SystemExit, Exception) as e:  # noqa: BLE001
            out["notes"].append(f"week {week}: pull failed or raised ({e}) -- using last-known-good, no diff computed")
            continue

        new_path = latest_status_file(week, exclude=baseline_path)
        if new_path is None:
            out["notes"].append(f"week {week}: pull produced no new file")
            continue

        if baseline_path is None:
            baseline_created = True
            out["notes"].append(
                f"week {week}: no prior baseline -- first pull this week, establishing baseline, not flagging as change"
            )
            continue

        after = status_map(new_path)
        after_teams = team_map(new_path)
        eligible_teams = not_yet_kicked_teams(season, week, now, out["notes"])
        changes = diff_statuses(baseline, after, after_teams, eligible_teams)
        if changes:
            any_changed = True
            out["changes"].extend({**c, "season": season, "week": week} for c in changes)
        else:
            # Drop redundant identical snapshot so git/workspace stays clean
            try:
                new_path.unlink(missing_ok=True)
            except OSError:
                pass

    should_commit = any_changed or baseline_created
    out["changed"] = any_changed
    out["baseline_created"] = baseline_created
    out["should_commit"] = should_commit
    out["changed_count"] = len(out["changes"])

    if guaranteed_full:
        out["dispatch_reason"] = "guaranteed_full"
        event_type = "near_lock_refresh"
    elif any_changed:
        out["dispatch_reason"] = "detected_change"
        event_type = "scheduled_injury_refresh"
    else:
        event_type = None

    if event_type and args.dispatch_on_change:
        ok, detail = dispatch_refresh(event_type)
        out["dispatched"] = {"event_type": event_type, "ok": ok, "detail": detail}

    _write_github_outputs(any_changed, should_commit, out["dispatch_reason"])
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()