"""
props_auto.py
==============

Automatic per-slate props pull, meant to run inside refresh_data.yml's
shared_pull job (and runnable by hand). Every DK and FD slate in
data/current_slate.json whose lock is within --lead-minutes (and not already
locked) gets a FRESH props snapshot:

  - PropLine (primary, free): one bulk request covers all due slates; a snapshot
    younger than --fresh-minutes is left alone.
  - The Odds API (fallback): only when PropLine is unconfigured, fails or has no
    rows for a slate. Snapshots younger than --odds-api-fresh-minutes are left
    alone, each game is bought once, and the credit guards apply.

Each slate only gets games inside its own window (props_ingest.
filter_events_for_slate), so DK and FD copies of a slate share one pull.

    python scripts/props_auto.py                 # real run, uses now()
    python scripts/props_auto.py --dry-run       # print what would be pulled
    python scripts/props_auto.py --now 2026-09-21T23:00:00Z --dry-run

Every real run records what happened per slate in data/props/props_status.json
(the app shows it). Any failure still exits 0: props are an enhancement and must
never fail the refresh (the build uses the last snapshot if <72h old, else
engine only).
"""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import props_ingest as pi  # noqa: E402

DEFAULT_LEAD_MIN = 100
DEFAULT_FRESH_MIN = 90
DEFAULT_ODDS_API_FRESH_MIN = 360
DEFAULT_REUSE_HOURS = 8
LOCK_BUFFER = timedelta(minutes=5)
STATUS_KEEP = timedelta(days=10)
TS = "%Y-%m-%dT%H:%M:%SZ"


def status_path():
    return pi.PROPS_DIR / "props_status.json"


def read_status() -> dict:
    try:
        d = json.loads(status_path().read_text(encoding="utf-8"))
        return d if isinstance(d.get("slates"), dict) else {"slates": {}}
    except (OSError, ValueError, AttributeError):
        return {"slates": {}}


def snapshot_info(slate_id: str) -> dict:
    """Counts for the committed snapshot of a slate, or {} if there is none."""
    path = pi.PROPS_DIR / f"props_{slate_id}.csv"
    if not path.exists():
        return {}
    try:
        df = pd.read_csv(path)
        pulled = datetime.strptime(str(df["pulled_at"].iloc[0]), "%Y%m%dT%H%M%SZ")
        return {"pulled_at_utc": pulled.strftime(TS), "n_games": int(df["event_id"].nunique()),
                "n_players": int(df["player"].nunique()), "n_books": int(df["book"].nunique()),
                "books": sorted(df["book"].astype(str).unique().tolist())}
    except Exception:  # noqa: BLE001
        return {}


def snapshot_age_minutes(slate_id: str, now: datetime):
    info = snapshot_info(slate_id)
    if not info:
        return None
    return (now - pi.parse_utc(info["pulled_at_utc"])).total_seconds() / 60.0


def reusable_snapshot(slate_id: str, event_ids: set, now: datetime, reuse_hours: float):
    """If ANOTHER slate's snapshot (pulled within `reuse_hours`) already contains
    every one of this slate's games, return (donor_slate_id, its props rows).
    Odds API fallback only: saves buying the same lines twice."""
    best = None
    for path in pi.PROPS_DIR.glob("props_*.csv"):
        other = path.stem[len("props_"):]
        if other == slate_id:
            continue
        age = snapshot_age_minutes(other, now)
        if age is None or age > reuse_hours * 60:
            continue
        try:
            df = pd.read_csv(path)
        except Exception:  # noqa: BLE001
            continue
        df["event_id"] = df["event_id"].astype(str)
        if event_ids <= set(df["event_id"]) and (best is None or age < best[0]):
            best = (age, other, df)
    return None if best is None else (best[1], best[2])


class Run:
    """One props_auto pass: what is due, and the outcome per slate."""

    def __init__(self, args, now):
        self.args, self.now = args, now
        self.status = read_status()
        self.provider_used = None
        self.quota = None
        self.recorded = set()

    def record(self, sid: str, status: str, reason: str = "", provider: str = None, **extra):
        old = self.status["slates"].get(sid, {})
        entry = {"status": status, "reason": reason, "provider": provider or old.get("provider"),
                 "est_cost": 0, "quota_remaining": self.quota, "updated_at_utc": self.now.strftime(TS)}
        entry.update(snapshot_info(sid))
        entry.update(extra)
        self.status["slates"][sid] = entry
        self.recorded.add(sid)
        print(f"  {sid}: {status}" + (f" -- {reason}" if reason else ""))
        if status in ("skipped_budget", "error"):
            print(f"::warning::props {sid}: {status}: {reason}")

    def write(self):
        cutoff = self.now - STATUS_KEEP
        keep = {}
        for sid, e in self.status["slates"].items():
            try:
                if pi.parse_utc(e["updated_at_utc"]) >= cutoff:
                    keep[sid] = e
            except (KeyError, ValueError, TypeError):
                continue
        out = {"updated_at_utc": self.now.strftime(TS),
               "provider_used": self.provider_used or self.status.get("provider_used"),
               "quota_remaining": self.quota, "slates": keep}
        pi.PROPS_DIR.mkdir(parents=True, exist_ok=True)
        status_path().write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")

    def due_slates(self, slates: list) -> list:
        due = []
        for s in slates:
            sid, site = s.get("slate_id"), s.get("site")
            try:
                lock = pi.parse_utc(s["lock_time_utc"])
            except (KeyError, ValueError, AttributeError):
                continue
            if site not in ("dk", "fd") or self.now >= lock + LOCK_BUFFER:
                continue                      # locked slates keep their last recorded status
            mins = (lock - self.now).total_seconds() / 60.0
            if mins > self.args.lead_minutes:
                if self.status["slates"].get(sid, {}).get("status") not in ("ok", "fresh", "reused"):
                    self.record(sid, "skipped_not_due",
                                f"lock in {mins / 60:.0f}h; pulls start {self.args.lead_minutes / 60:.0f}h out")
                continue
            due.append(s)
        return due

    def is_fresh(self, sid: str, fresh_min: int) -> bool:
        age = snapshot_age_minutes(sid, self.now)
        if age is None or age >= fresh_min:
            return False
        self.record(sid, "fresh", f"snapshot is {age:.0f} min old")
        return True

    def propline(self, key: str, targets: dict) -> dict:
        """targets: {slate_id: (slate, teams)}. Returns the ones still needing data
        as {slate_id: why}."""
        try:
            listed, self.quota = pi.fetch_propline(key)
        except Exception as exc:  # noqa: BLE001
            return {sid: f"PropLine failed ({type(exc).__name__}: {str(exc)[:200]})" for sid in targets}
        stamp = pi.now_stamp()
        by_id = {str(e["id"]): e for e in listed}
        frames, missing = {}, {}
        for sid, (s, teams) in targets.items():
            try:
                evs = pi.filter_events_for_slate(listed, teams, s["site"], s["lock_time_utc"],
                                                 s.get("format", "classic"))
                for e in evs:
                    if e["event_id"] not in frames:
                        frames[e["event_id"]] = pi.normalize_propline(by_id[e["event_id"]], stamp)
                parts = [frames[e["event_id"]] for e in evs if len(frames[e["event_id"]])]
                if not parts:
                    missing[sid] = f"PropLine had no usable rows ({len(evs)} game(s) matched)"
                    continue
                pi.write_snapshot(sid, pd.concat(parts, ignore_index=True), evs)
                self.provider_used = "propline"
                bare = len(evs) - len(parts)
                print(f"  {sid}: {len(evs)} game(s) matched")
                self.record(sid, "ok", f"{bare} game(s) with no lines yet" if bare else "", "propline")
            except Exception as exc:  # noqa: BLE001
                missing[sid] = f"PropLine processing failed ({type(exc).__name__}: {exc})"
        return missing

    def odds_api(self, targets: dict, why: dict) -> None:
        def fail(status, reason, sids, **extra):
            for sid in sids:
                self.record(sid, status, f"{why[sid]}; {reason}" if why.get(sid) else reason, "odds_api", **extra)

        todo = {}
        for sid, pair in targets.items():
            age = snapshot_age_minutes(sid, self.now)
            if age is not None and age < self.args.odds_api_fresh_minutes:
                prefix = f"{why[sid]}; " if why.get(sid) else ""
                self.record(sid, "fresh", f"{prefix}keeping {age:.0f} min old snapshot")
            else:
                todo[sid] = pair
        if not todo:
            return
        try:
            key = pi.load_key()
            listed, remaining = pi.list_events(key)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 -- never echo a URL: it carries the key
            detail = str(exc) if isinstance(exc, SystemExit) else type(exc).__name__
            fail("error", f"Odds API failed ({detail})", todo)
            return
        self.quota = remaining
        slate_events, by_id = {}, {}
        for sid, (s, teams) in todo.items():
            evs = pi.filter_events_for_slate(listed, teams, s["site"], s["lock_time_utc"],
                                             s.get("format", "classic"))
            print(f"  {sid}: {len(evs)} game(s) matched")
            if not evs:
                fail("error", "no listed games match this slate's teams and window", [sid])
                continue
            ids = {e["event_id"] for e in evs}
            hit = reusable_snapshot(sid, ids, self.now, self.args.reuse_hours) if self.args.reuse_hours > 0 else None
            if hit:
                donor, df = hit
                pi.write_snapshot(sid, df[df["event_id"].isin(ids)], evs)
                self.record(sid, "reused", f"copied from {donor}", "odds_api")
                continue
            slate_events[sid] = evs
            by_id.update({e["event_id"]: e for e in evs})
        if not slate_events:
            return
        est = len(by_id) * len(pi.MARKETS)
        print(f"Odds API: {len(by_id)} game(s) -> est. {est} credits; account remaining: {remaining}")
        if est > self.args.max_credits:
            fail("skipped_budget", f"estimate {est} credits exceeds cap {self.args.max_credits}",
                 slate_events, est_cost=est)
            return
        if remaining is not None and remaining < est + pi.RESERVE_CREDITS:
            fail("skipped_budget", f"{remaining:.0f} credits left, need {est}+{pi.RESERVE_CREDITS} reserve",
                 slate_events, est_cost=est)
            return

        pi.RAW_DIR.mkdir(parents=True, exist_ok=True)
        stamp = pi.now_stamp()
        frames = {}
        for eid, ev in by_id.items():
            try:
                data, rem, last = pi.fetch_event(key, eid)
            except Exception as exc:  # noqa: BLE001
                print(f"  pull failed for {ev['away']} @ {ev['home']} ({type(exc).__name__})")
                continue
            self.quota = float(rem) if rem else self.quota
            (pi.RAW_DIR / f"{stamp}_{eid}.json").write_text(json.dumps(data), encoding="utf-8")
            frames[eid] = pi.normalize(data, stamp)
            print(f"  pulled {ev['away']} @ {ev['home']}: cost {last}, remaining {rem}")
        for sid, evs in slate_events.items():
            parts = [frames[e["event_id"]] for e in evs if e["event_id"] in frames and len(frames[e["event_id"]])]
            if not parts:
                fail("error", "no props rows returned", [sid], est_cost=est)
                continue
            pi.write_snapshot(sid, pd.concat(parts, ignore_index=True), evs)
            self.provider_used = "odds_api"
            self.record(sid, "ok", why.get(sid, ""), "odds_api", est_cost=len(evs) * len(pi.MARKETS))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lead-minutes", type=int, default=DEFAULT_LEAD_MIN)
    ap.add_argument("--fresh-minutes", type=int, default=DEFAULT_FRESH_MIN)
    ap.add_argument("--odds-api-fresh-minutes", type=int, default=DEFAULT_ODDS_API_FRESH_MIN)
    ap.add_argument("--max-credits", type=int, default=120)
    ap.add_argument("--reuse-hours", type=float, default=DEFAULT_REUSE_HOURS,
                    help="Odds API fallback: reuse another slate's snapshot pulled within this many hours if it "
                         "already covers all of this slate's games (default 8; 0 disables reuse)")
    ap.add_argument("--provider", choices=("auto", "propline", "odds_api"), default="auto")
    ap.add_argument("--now", default=None, help="override the clock (ISO, for testing)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    now = pi.parse_utc(args.now) if args.now else datetime.now(timezone.utc)
    print(f"props_auto at {now.isoformat()} (lead {args.lead_minutes} min, fresh {args.fresh_minutes} min, "
          f"odds-api fresh {args.odds_api_fresh_minutes} min)")
    run = Run(args, now)
    if args.dry_run:
        run.record = lambda sid, status, reason="", *a, **k: print(f"  {sid}: {status} {reason}")
    due = []
    try:
        cfg = json.loads((pi.DATA_DIR / "current_slate.json").read_text(encoding="utf-8-sig"))
        due = run.due_slates(cfg.get("slates", []))
        pl_key = pi.load_propline_key() if args.provider != "odds_api" else None
        fresh_min = args.fresh_minutes if pl_key else args.odds_api_fresh_minutes
        targets = {}
        for s in due:
            sid = s["slate_id"]
            if run.is_fresh(sid, fresh_min):
                continue
            try:
                targets[sid] = (s, pi.slate_teams(s["site"], sid))
            except (Exception, SystemExit) as exc:  # noqa: BLE001
                run.record(sid, "error", str(exc))
        if args.dry_run:
            print(f"Dry run: would pull {sorted(targets)} via "
                  f"{'PropLine' if pl_key else 'The Odds API'}; nothing pulled or written.")
            return
        if targets:
            why = {}
            if pl_key:
                why = run.propline(pl_key, targets)
                targets = {sid: targets[sid] for sid in why}
            elif args.provider != "odds_api":
                why = {sid: "no PROPLINE_API_KEY" for sid in targets}
            if args.provider == "propline":
                for sid in targets:
                    run.record(sid, "error", why.get(sid, "no PROPLINE_API_KEY"), "propline")
            elif targets:
                run.odds_api(targets, why)
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        print(f"::warning::props pull failed ({type(exc).__name__}); builds fall back to the last snapshot or engine only.")
        for s in due:
            if s["slate_id"] not in run.recorded:
                run.record(s["slate_id"], "error", f"props pull crashed ({type(exc).__name__})")
    if not args.dry_run:
        run.write()


if __name__ == "__main__":
    main()
