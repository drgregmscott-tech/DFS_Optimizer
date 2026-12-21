"""
vegas_odds.py
=============

Session 2.3 -- Vegas Integration.
Phase 1 Audit Fix (2026-12-21): Added commence_time window filtering anchored
to active slates in data/current_slate.json ([min_lock - 6h, max_lock + 12h])
so next-week games posted early by sportsbooks never pollute this week's
vegas_implied_totals_{slate_id}.csv or DST league_avg calculations.
"""

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = REPO_ROOT / "config"
DATA_DIR = REPO_ROOT / "data"
OUTPUT_DIR = REPO_ROOT / "output"

API_HOST = "https://api.the-odds-api.com"
SPORT_KEY = "americanfootball_nfl"
REGIONS = "us"
MARKETS = "spreads,totals"
ODDS_FORMAT = "american"

LOCK_BUFFER_MIN = 5
DEFAULT_HOURS_BEFORE = 6.0
DEFAULT_HOURS_AFTER = 12.0
FALLBACK_DAYS_AHEAD = 6.0

TEAM_NAME_MAP = {
    "Arizona Cardinals": "ARI",
    "Atlanta Falcons": "ATL",
    "Baltimore Ravens": "BAL",
    "Buffalo Bills": "BUF",
    "Carolina Panthers": "CAR",
    "Chicago Bears": "CHI",
    "Cincinnati Bengals": "CIN",
    "Cleveland Browns": "CLE",
    "Dallas Cowboys": "DAL",
    "Denver Broncos": "DEN",
    "Detroit Lions": "DET",
    "Green Bay Packers": "GB",
    "Houston Texans": "HOU",
    "Indianapolis Colts": "IND",
    "Jacksonville Jaguars": "JAX",
    "Kansas City Chiefs": "KC",
    "Las Vegas Raiders": "LV",
    "Los Angeles Chargers": "LAC",
    "Los Angeles Rams": "LA",
    "Miami Dolphins": "MIA",
    "Minnesota Vikings": "MIN",
    "New England Patriots": "NE",
    "New Orleans Saints": "NO",
    "New York Giants": "NYG",
    "New York Jets": "NYJ",
    "Philadelphia Eagles": "PHI",
    "Pittsburgh Steelers": "PIT",
    "San Francisco 49ers": "SF",
    "Seattle Seahawks": "SEA",
    "Tampa Bay Buccaneers": "TB",
    "Tennessee Titans": "TEN",
    "Washington Commanders": "WAS",
}


def parse_utc(s: str) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def resolve_commence_window(
    slate_id: str,
    hours_before: float = DEFAULT_HOURS_BEFORE,
    hours_after: float = DEFAULT_HOURS_AFTER,
    now: datetime | None = None,
) -> tuple[datetime, datetime, str]:
    """Derive [start, end] UTC window covering all currently active slates
    in data/current_slate.json (since shared_pull pulls Vegas once for all
    active slates). Falls back to the named slate_id if already locked, or
    [now - hours_before, now + 6d] if current_slate.json is unavailable."""
    now = now or datetime.now(timezone.utc)
    buffer = timedelta(minutes=LOCK_BUFFER_MIN)
    active_locks: list[datetime] = []
    named_lock: datetime | None = None

    cfg_path = DATA_DIR / "current_slate.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            for s in cfg.get("slates", []):
                dt = parse_utc(s.get("lock_time_utc", ""))
                if dt is None:
                    continue
                if s.get("slate_id") == slate_id:
                    named_lock = dt
                if now < dt + buffer:
                    active_locks.append(dt)
        except (OSError, json.JSONDecodeError):
            pass

    if active_locks:
        lo = min(active_locks) - timedelta(hours=hours_before)
        hi = max(active_locks) + timedelta(hours=hours_after)
        return lo, hi, f"{len(active_locks)} active slate(s)"
    if named_lock is not None:
        lo = named_lock - timedelta(hours=hours_before)
        hi = named_lock + timedelta(hours=hours_after)
        return lo, hi, f"named slate {slate_id}"
    return (
        now - timedelta(hours=hours_before),
        now + timedelta(days=FALLBACK_DAYS_AHEAD),
        f"fallback +{FALLBACK_DAYS_AHEAD:g}d window",
    )


def filter_games_by_window(
    games: list[dict],
    window_start: datetime,
    window_end: datetime,
    source_desc: str,
) -> list[dict]:
    kept = []
    dropped = []
    for g in games:
        ct = parse_utc(g.get("commence_time", ""))
        if ct is None or (window_start <= ct <= window_end):
            kept.append((ct or datetime.max.replace(tzinfo=timezone.utc), g))
        else:
            dropped.append(f"{g.get('away_team')}@{g.get('home_team')} ({g.get('commence_time')})")

    kept.sort(key=lambda pair: pair[0])
    filtered = [g for _, g in kept]

    if dropped:
        print(
            f"Commence-time filter [{window_start.strftime('%Y-%m-%d %H:%MZ')} .. "
            f"{window_end.strftime('%Y-%m-%d %H:%MZ')}] ({source_desc}): "
            f"kept {len(filtered)}/{len(games)} games (dropped {len(dropped)} out-of-window)."
        )
    else:
        print(
            f"Commence-time filter ({source_desc}): all {len(filtered)} game(s) inside window."
        )

    if not filtered and games:
        print(
            "WARNING: commence-time filter dropped all returned games (stale/manual slate?) "
            "-- falling back to unfiltered Odds API response.",
            file=sys.stderr,
        )
        return sorted(
            games,
            key=lambda g: parse_utc(g.get("commence_time", "")) or datetime.max.replace(tzinfo=timezone.utc),
        )
    return filtered


def load_api_key() -> str:
    env_path = CONFIG_DIR / "api_keys.env"
    if not env_path.exists():
        raise FileNotFoundError(
            f"{env_path} not found. Sign up for a free key at "
            f"https://the-odds-api.com (Starter plan), then add a line "
            f"'ODDS_API_KEY=your_key_here' to {env_path}."
        )
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() == "ODDS_API_KEY":
            value = value.strip().strip('"').strip("'")
            if value:
                return value
    raise ValueError(
        f"ODDS_API_KEY not found in {env_path}. Add a line: ODDS_API_KEY=your_key_here"
    )


def fetch_nfl_odds(api_key: str) -> list[dict]:
    url = f"{API_HOST}/v4/sports/{SPORT_KEY}/odds"
    params = {
        "apiKey": api_key,
        "regions": REGIONS,
        "markets": MARKETS,
        "oddsFormat": ODDS_FORMAT,
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()

    remaining = resp.headers.get("x-requests-remaining", "?")
    used = resp.headers.get("x-requests-used", "?")
    last_cost = resp.headers.get("x-requests-last", "?")
    print(
        f"Odds API quota -- used this cycle: {used}, remaining: {remaining}, "
        f"this call cost: {last_cost}"
    )

    return resp.json()


def consensus_lines(game: dict) -> dict | None:
    home_team = game["home_team"]
    away_team = game["away_team"]

    home_spreads, away_spreads, totals = [], [], []

    for book in game.get("bookmakers", []):
        for market in book.get("markets", []):
            if market["key"] == "spreads":
                for outcome in market["outcomes"]:
                    if outcome["name"] == home_team:
                        home_spreads.append(outcome["point"])
                    elif outcome["name"] == away_team:
                        away_spreads.append(outcome["point"])
            elif market["key"] == "totals":
                if market["outcomes"]:
                    totals.append(market["outcomes"][0]["point"])

    if not home_spreads or not away_spreads or not totals:
        return None

    return {
        "home_team": home_team,
        "away_team": away_team,
        "home_spread": sum(home_spreads) / len(home_spreads),
        "away_spread": sum(away_spreads) / len(away_spreads),
        "total": sum(totals) / len(totals),
        "n_books": len(totals),
    }


def build_implied_totals(games_json: list[dict]) -> list[dict]:
    rows = []
    skipped = []
    mismatches = []

    for game in games_json:
        lines = consensus_lines(game)
        if lines is None:
            skipped.append(f"{game['away_team']} @ {game['home_team']}")
            continue

        commence_time = game.get("commence_time", "")
        game_rows = []
        for team_key, spread_key, opp_key in (
            ("home_team", "home_spread", "away_team"),
            ("away_team", "away_spread", "home_team"),
        ):
            full_name = lines[team_key]
            abbrev = TEAM_NAME_MAP.get(full_name)
            if abbrev is None:
                raise KeyError(
                    f"Unmapped team name from Odds API: '{full_name}'. "
                    f"Add it to TEAM_NAME_MAP in this file."
                )
            opp_abbrev = TEAM_NAME_MAP.get(lines[opp_key])
            team_spread = lines[spread_key]
            implied = (lines["total"] / 2) - (team_spread / 2)
            game_rows.append({
                "team": abbrev,
                "opponent": opp_abbrev,
                "commence_time": commence_time,
                "spread": round(team_spread, 2),
                "over_under": round(lines["total"], 2),
                "implied_total": round(implied, 2),
            })

        pair_sum = game_rows[0]["implied_total"] + game_rows[1]["implied_total"]
        expected = lines["total"]
        if abs(pair_sum - expected) > 0.02:
            mismatches.append(
                f"{game['away_team']} @ {game['home_team']}: sum={pair_sum}, expected={expected}"
            )

        rows.extend(game_rows)

    if skipped:
        print(
            f"Skipped {len(skipped)} game(s) with no posted spread/total yet: "
            f"{', '.join(skipped)}"
        )

    if mismatches:
        print(f"WARNING: {len(mismatches)} game(s) failed the implied-total sum check:")
        for m in mismatches:
            print(f"  {m}")
    else:
        print("Sum-to-total check passed for all games.")

    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--slate-id",
        required=True,
        help="Slate identifier for output filename (and window anchor if not active).",
    )
    parser.add_argument(
        "--window-hours-before",
        type=float,
        default=DEFAULT_HOURS_BEFORE,
        help=f"Hours before earliest active lock to include games (default {DEFAULT_HOURS_BEFORE}).",
    )
    parser.add_argument(
        "--window-hours-after",
        type=float,
        default=DEFAULT_HOURS_AFTER,
        help=f"Hours after latest active lock to include games (default {DEFAULT_HOURS_AFTER}).",
    )
    parser.add_argument(
        "--no-window-filter",
        action="store_true",
        help="Disable commence_time window filtering (keep all Odds API games).",
    )
    args = parser.parse_args()

    try:
        api_key = load_api_key()
    except (FileNotFoundError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    games = fetch_nfl_odds(api_key)
    if not games:
        print("No games returned (off-season, or no games in the current window). Nothing to write.")
        sys.exit(0)

    if not args.no_window_filter:
        w_start, w_end, src = resolve_commence_window(
            args.slate_id,
            hours_before=args.window_hours_before,
            hours_after=args.window_hours_after,
        )
        games = filter_games_by_window(games, w_start, w_end, src)

    rows = build_implied_totals(games)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"vegas_implied_totals_{args.slate_id}.csv"

    with out_path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["team", "opponent", "commence_time", "spread", "over_under", "implied_total"],
        )
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} team rows ({len(rows)//2} games) to {out_path}")