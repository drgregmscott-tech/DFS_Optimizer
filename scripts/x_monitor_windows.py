"""
x_monitor_windows.py
=====================

Derives this week's X/Twitter injury-monitor lock windows from
data/current_slate.json, so the X injury monitor (see
X_INJURY_FEED_RUNBOOK.md) never has a week's dates/lock-times hand-typed
into a /loop prompt.

A "window" is [lock_time_utc - lead_minutes, lock_time_utc] for each
DISTINCT lock_time_utc still in the future across every slate in the
list (already-locked slates are dropped).

    python scripts/x_monitor_windows.py
    python scripts/x_monitor_windows.py --now 2026-10-04T16:45:00Z
    python scripts/x_monitor_windows.py --lead-minutes 105
"""

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_LEAD_MIN = 105


def parse_utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def compute_window(now: datetime, lead_minutes: int = DEFAULT_LEAD_MIN) -> dict:
    """Factorized window computation used by espn_diff_probe.py and CLI.
    `now` must be timezone-aware UTC."""
    lead = timedelta(minutes=lead_minutes)

    out = {
        "now_utc": now.isoformat(),
        "status": "done",
        "active_window": None,
        "active_windows": [],
        "next_window_starts_utc": None,
        "seconds_until_next_event": None,
        "remaining_windows_today": 0,
    }

    try:
        cfg = json.load(open(DATA_DIR / "current_slate.json", encoding="utf-8"))
        slates = cfg.get("slates", [])
    except (OSError, json.JSONDecodeError):
        slates = []

    by_lock: dict[datetime, list[str]] = {}
    for s in slates:
        try:
            lock = parse_utc(s["lock_time_utc"])
        except (KeyError, ValueError, AttributeError):
            continue
        if lock <= now:
            continue
        by_lock.setdefault(lock, []).append(s["slate_id"])

    if not by_lock:
        return out

    locks_sorted = sorted(by_lock)
    out["remaining_windows_today"] = len(locks_sorted)

    active_locks = [lock for lock in locks_sorted if now >= lock - lead]

    if active_locks:
        active_windows = [
            {
                "lock_time_utc": lock.isoformat(),
                "slate_ids": by_lock[lock],
                "minutes_to_lock": round((lock - now).total_seconds() / 60.0, 1),
            }
            for lock in active_locks
        ]
        # Preserve backward-compatible `active_window` anchored to the nearest
        # lock, while including all concurrently active slate_ids.
        all_active_sids = []
        for w in active_windows:
            for sid in w["slate_ids"]:
                if sid not in all_active_sids:
                    all_active_sids.append(sid)

        nearest = active_locks[0]
        out["status"] = "in_window"
        out["active_windows"] = active_windows
        out["active_window"] = {
            "lock_time_utc": nearest.isoformat(),
            "slate_ids": all_active_sids,
            "minutes_to_lock": round((nearest - now).total_seconds() / 60.0, 1),
        }
        out["seconds_until_next_event"] = max(0, int((nearest - now).total_seconds()))
    else:
        nxt = locks_sorted[0]
        out["status"] = "waiting"
        out["next_window_starts_utc"] = (nxt - lead).isoformat()
        out["seconds_until_next_event"] = int((nxt - lead - now).total_seconds())

    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--lead-minutes",
        type=int,
        default=DEFAULT_LEAD_MIN,
        help=f"how long before a lock the monitor should start polling (default {DEFAULT_LEAD_MIN})",
    )
    ap.add_argument("--now", default=None, help="override the clock (ISO UTC, for testing)")
    args = ap.parse_args()

    now = parse_utc(args.now) if args.now else datetime.now(timezone.utc)
    print(json.dumps(compute_window(now, args.lead_minutes), indent=2))


if __name__ == "__main__":
    main()