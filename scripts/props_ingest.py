"""
props_ingest.py
================

Pulls NFL player-prop lines for the games on ONE slate and writes them where
the projection build looks for them.

PROVIDERS (--provider auto|propline|odds_api, default auto)
  PropLine (PROPLINE_API_KEY; 1,000 requests/day free) is primary: ONE bulk
  request returns every game's props. Only real sportsbooks (PROPLINE_BOOKS) and
  main lines are kept -- pick'em apps, exchanges, "40+ yards" milestone ladders
  and cloned feeds would distort the devig and the book count.
  The Odds API is the automatic fallback (no PropLine key, an error, or zero
  usable rows); its credit guards below apply only to it.

SLATE WINDOW. A game must have both teams on the slate AND kick off inside the
slate's window around lock_time_utc, so next week's meeting of two slate teams
can never be pulled in.

    python scripts/props_ingest.py --site dk --slate-id dk_showdown_wk2_NYG_LAR_21Sep2026
    python scripts/props_ingest.py --site dk --slate-id dk_classic_wk3_main_27Sep2026         --also-slate-id dk_classic_wk3_early_27Sep2026 --also-slate-id dk_classic_wk3_afternoon_27Sep2026

Reads the slate's already-ingested salary file (data/salaries_{site}_{slate_id}.csv)
to learn which teams/games are on it, so only those events are pulled.

Outputs
  data/props/raw/{utc_timestamp}_{event_id}.json   one raw response per event (kept, timestamped)
  data/props/props_{slate_id}.csv                  normalized long table the build reads
  data/props/events_{slate_id}.csv                 event_id -> home/away abbreviations, start time

ODDS API COST. The Odds API bills 1 credit per market per event per region. With the 6
markets below and 1 region a 16-game week is ~96 credits, one 2-team showdown
5-6 credits. The /events listing is free. `--max-credits` (default 120) aborts
BEFORE spending if the estimate is over budget, and the run refuses to start if
the account's remaining quota (read from a free call's headers) is below the
estimate plus RESERVE_CREDITS.

KEY. Uses ODDS_API_KEY_PROPS (env var or config/api_keys.env) so props can run
on their own account/quota; falls back to ODDS_API_KEY.

Failure policy: a failed pull leaves any existing props file untouched and
exits non-zero; the projection build treats "no props file" as "engine only".
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_salaries import normalize_team  # noqa: E402
from vegas_odds import TEAM_NAME_MAP  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
PROPS_DIR = DATA_DIR / "props"
RAW_DIR = PROPS_DIR / "raw"
API_HOST = "https://api.the-odds-api.com"
SPORT_KEY = "americanfootball_nfl"
REGIONS = "us"
ODDS_FORMAT = "american"
MARKETS = ["player_reception_yds", "player_receptions", "player_rush_yds",
           "player_pass_yds", "player_pass_tds", "player_anytime_td"]
RESERVE_CREDITS = 25

PROPLINE_URL = "https://api.prop-line.com/v1/sports/football_nfl/odds"
# Real two-sided sportsbooks, one vote per pricing source. Deliberately absent:
# pick'em (prizepicks, pick6, underdog, sleeper, dabble, parlayplay, fliff),
# exchanges/prediction markets (kalshi, polymarket_us, novig, prophetx), and
# feeds that mirror another book here (ballybet/betparx = betrivers' Kambi feed,
# courtside = draftkings, lowvig = betonlineag).
PROPLINE_BOOKS = {"draftkings", "fanduel", "betmgm", "caesars", "fanatics", "espnbet", "thescorebet",
                  "betrivers", "pinnacle", "bovada", "hardrock", "betonlineag", "betway"}
_TEAM_SUFFIX = re.compile(r"\s*\([A-Z]{2,3}\)\s*$")


def _find_key(names):
    for name in names:
        if os.environ.get(name, "").strip():
            return os.environ[name].strip()
    path = REPO_ROOT / "config" / "api_keys.env"
    found = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                found[k.strip().lstrip("\ufeff")] = v.strip().strip('"').strip("'")
    for name in names:
        if found.get(name):
            return found[name]
    return None


def load_key() -> str:
    key = _find_key(("ODDS_API_KEY_PROPS", "ODDS_API_KEY"))
    if not key:
        raise SystemExit("No ODDS_API_KEY_PROPS / ODDS_API_KEY found (env or config/api_keys.env).")
    return key


def load_propline_key():
    return _find_key(("PROPLINE_API_KEY",))


def slate_teams(site: str, slate_id: str) -> set:
    path = DATA_DIR / f"salaries_{site}_{slate_id}.csv"
    if not path.exists():
        raise SystemExit(f"{path} not found -- ingest the slate's salary file first (ingest_salaries.py).")
    df = pd.read_csv(path)
    col = "normalized_team" if "normalized_team" in df.columns else "TeamAbbrev"
    return {normalize_team(t, site) for t in df[col].dropna().unique()}


def abbr(full_name: str, site: str = "dk"):
    a = TEAM_NAME_MAP.get(full_name)
    return normalize_team(a, site) if a else None


def parse_utc(s: str) -> datetime:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def slate_config(slate_id: str) -> dict:
    """This slate's entry in data/current_slate.json, or {}."""
    try:
        cfg = json.loads((DATA_DIR / "current_slate.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return next((s for s in cfg.get("slates", []) if s.get("slate_id") == slate_id), {})


def filter_events_for_slate(events: list, teams: set, site: str, lock_time_utc: str = None,
                            slate_format: str = "classic", now: datetime = None) -> list:
    """Events that belong to ONE slate: both teams on it AND kickoff inside the
    slate window (without the window, next week's meeting of two slate teams
    matches too). Duplicate matchups keep the earliest kickoff. Accepts the
    event JSON of either provider."""
    if lock_time_utc:
        lock = parse_utc(lock_time_utc)
        first = lock - timedelta(minutes=30)
        last = lock + timedelta(hours=2 if slate_format == "showdown" else 8)
    else:
        now = now or datetime.now(timezone.utc)
        first, last = now - timedelta(hours=1), now + timedelta(hours=18)
    chosen = {}
    for e in sorted(events, key=lambda x: str(x.get("commence_time"))):
        h, a = abbr(e.get("home_team"), site), abbr(e.get("away_team"), site)
        if h not in teams or a not in teams or (h, a) in chosen:
            continue
        if not first <= parse_utc(e["commence_time"]) <= last:
            continue
        chosen[(h, a)] = {"event_id": str(e["id"]), "home_abbr": h, "away_abbr": a, "home": e["home_team"],
                          "away": e["away_team"], "commence_time": e["commence_time"]}
    return list(chosen.values())


def list_events(key: str):
    r = requests.get(f"{API_HOST}/v4/sports/{SPORT_KEY}/events", params={"apiKey": key}, timeout=20)
    r.raise_for_status()
    remaining = r.headers.get("x-requests-remaining")
    return r.json(), (float(remaining) if remaining not in (None, "?") else None)


def fetch_event(key: str, event_id: str) -> tuple:
    r = requests.get(f"{API_HOST}/v4/sports/{SPORT_KEY}/events/{event_id}/odds",
                     params={"apiKey": key, "regions": REGIONS, "markets": ",".join(MARKETS),
                             "oddsFormat": ODDS_FORMAT}, timeout=30)
    r.raise_for_status()
    return r.json(), r.headers.get("x-requests-remaining"), r.headers.get("x-requests-last")


def normalize(event_json: dict, pulled_at: str) -> pd.DataFrame:
    rows = []
    for b in event_json.get("bookmakers", []):
        for m in b.get("markets", []):
            for o in m.get("outcomes", []):
                rows.append({
                    "event_id": str(event_json["id"]), "home": event_json["home_team"],
                    "away": event_json["away_team"], "commence_time": event_json["commence_time"],
                    "player": o.get("description"), "market": m["key"], "line": o.get("point"),
                    "side": o.get("name"), "price": o.get("price"), "book": b["key"],
                    "pulled_at": pulled_at})
    return pd.DataFrame(rows)


def fetch_propline(key: str) -> tuple:
    """One bulk request: (every upcoming event with its props, requests left today)."""
    r = requests.get(PROPLINE_URL, headers={"X-API-Key": key, "Accept-Encoding": "gzip"},
                     params={"markets": ",".join(MARKETS)}, timeout=120)
    if r.status_code != 200:
        raise RuntimeError(f"PropLine HTTP {r.status_code}: {r.text[:200]}")
    remaining = r.headers.get("x-daily-remaining")
    return r.json(), (float(remaining) if remaining and remaining.isdigit() else None)


def normalize_propline(event_json: dict, pulled_at: str) -> pd.DataFrame:
    """Same long table as normalize(), American odds, sportsbook main lines only.
    Anytime TD arrives as 'Yes', 'Over 0.5' or the player's name depending on the
    book; all become 'Yes' and the No/Under side is dropped."""
    rows = []
    for b in event_json.get("bookmakers") or []:
        if b.get("key") not in PROPLINE_BOOKS:
            continue
        for m in b.get("markets") or []:
            if m.get("key") not in MARKETS or m.get("suspended_at") or m.get("period"):
                continue
            if m.get("line_type") not in (None, "main"):
                continue                      # milestone ladders and alternate lines
            for o in m.get("outcomes") or []:
                side, line, price = str(o.get("name") or ""), o.get("point"), o.get("price")
                player = _TEAM_SUFFIX.sub("", str(o.get("description") or ""))
                if not player or price is None or abs(float(price)) < 100:
                    continue                  # American odds are never inside (-100, 100)
                if m["key"] == "player_anytime_td":
                    who = _TEAM_SUFFIX.sub("", side).strip().lower()
                    if who not in ("yes", "over", player.strip().lower()) or line not in (None, 0.5):
                        continue
                    side, line = "Yes", None
                elif side not in ("Over", "Under") or line is None:
                    continue
                rows.append({
                    "event_id": str(event_json["id"]), "home": event_json["home_team"],
                    "away": event_json["away_team"], "commence_time": event_json["commence_time"],
                    "player": player, "market": m["key"], "line": line, "side": side,
                    "price": price, "book": b["key"], "pulled_at": pulled_at})
    return pd.DataFrame(rows)


def write_snapshot(slate_id: str, props: pd.DataFrame, events: list) -> None:
    PROPS_DIR.mkdir(parents=True, exist_ok=True)
    props.to_csv(PROPS_DIR / f"props_{slate_id}.csv", index=False)
    pd.DataFrame(events).to_csv(PROPS_DIR / f"events_{slate_id}.csv", index=False)


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def pull_propline_slate(key: str, teams: set, args, cfg: dict) -> tuple:
    listed, remaining = fetch_propline(key)
    chosen = filter_events_for_slate(listed, teams, args.site, cfg.get("lock_time_utc"),
                                     cfg.get("format", "classic"))
    ids = {e["event_id"] for e in chosen}
    stamp = now_stamp()
    frames = [normalize_propline(e, stamp) for e in listed if str(e["id"]) in ids]
    frames = [f for f in frames if len(f)]
    print(f"PropLine: {len(chosen)} event(s) for {args.slate_id}; requests left today: {remaining}")
    return (pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()), chosen


def pull_odds_api_slate(teams: set, args, cfg: dict) -> tuple:
    key = load_key()
    listed, remaining = list_events(key)
    chosen = filter_events_for_slate(listed, teams, args.site, cfg.get("lock_time_utc"),
                                     cfg.get("format", "classic"))
    if not chosen:
        raise SystemExit(f"No listed Odds API events match the slate's teams {sorted(teams)} in its window.")
    est = len(chosen) * len(MARKETS)
    print(f"Slate {args.slate_id}: {len(chosen)} event(s), est. cost {est} credits; account remaining: {remaining}")
    if est > args.max_credits:
        raise SystemExit(f"Estimated cost {est} exceeds --max-credits {args.max_credits}. Aborting before spending.")
    if remaining is not None and remaining < est + RESERVE_CREDITS:
        raise SystemExit(f"Account has {remaining} credits left; need {est} + {RESERVE_CREDITS} reserve. Aborting.")

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now_stamp()
    frames = []
    for ev in chosen:
        data, rem, last = fetch_event(key, ev["event_id"])
        (RAW_DIR / f"{stamp}_{ev['event_id']}.json").write_text(json.dumps(data), encoding="utf-8")
        frames.append(normalize(data, stamp))
        print(f"  {ev['away']} @ {ev['home']}: cost {last}, remaining {rem}")
    return pd.concat(frames, ignore_index=True), chosen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default="dk")
    ap.add_argument("--slate-id", required=True)
    ap.add_argument("--provider", choices=("auto", "propline", "odds_api"), default="auto")
    ap.add_argument("--max-credits", type=int, default=120)
    ap.add_argument("--also-slate-id", action="append", default=[],
                    help="Copy this pull's snapshot to another slate id (repeatable). Use for classic "
                         "slates that share games, e.g. pull once for the main slate and pass "
                         "--also-slate-id for the early/afternoon slates so the same games are not bought twice. "
                         "Each slate still only matches the players in its own pool.")
    args = ap.parse_args()

    teams = slate_teams(args.site, args.slate_id)
    cfg = slate_config(args.slate_id)
    props, chosen = pd.DataFrame(), []
    if args.provider in ("auto", "propline"):
        key = load_propline_key()
        try:
            if not key:
                raise RuntimeError("no PROPLINE_API_KEY (env or config/api_keys.env)")
            props, chosen = pull_propline_slate(key, teams, args, cfg)
            if props.empty:
                raise RuntimeError("PropLine returned no usable prop rows")
        except Exception as exc:  # noqa: BLE001
            if args.provider == "propline":
                raise SystemExit(f"PropLine pull failed: {exc}")
            print(f"PropLine unavailable ({exc}); falling back to The Odds API.")
    if props.empty:
        props, chosen = pull_odds_api_slate(teams, args, cfg)
    if props.empty:
        raise SystemExit("Pull returned no props rows; leaving any existing props file untouched.")
    write_snapshot(args.slate_id, props, chosen)
    for other in args.also_slate_id:
        write_snapshot(other, props, chosen)
        print(f"  also wrote snapshot for slate {other}")
    print(f"Wrote {len(props)} rows for {props['player'].nunique()} players "
          f"across {props['book'].nunique()} books -> data/props/props_{args.slate_id}.csv")


if __name__ == "__main__":
    main()
