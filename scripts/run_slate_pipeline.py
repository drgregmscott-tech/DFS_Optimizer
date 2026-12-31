#!/usr/bin/env python3
"""
End-to-end NFL DFS multi-slate pipeline orchestrator.

Adapted from NHL_DFS_Optimizer's scripts/run_slate_pipeline.py for NFL's
Tuesday-Saturday multi-slate weekly rollout. Designed to run identically both
locally and inside GitHub Actions (.github/workflows/build_slate.yml).

Shared steps run ONCE per invocation (or once per distinct (season, week) /
(site, stats_season, stats_week) group):
  1. ingest_historical.py --season <seasons...>      (skipped with --skip-stats)
  2. [Per-slate] ingest_salaries.py                  (warn-don't-stop on unmatched)
                 + derive lock_time_utc from DK Game Info / schedules parquet
  3. Upsert batch slates into data/current_slate.json (preserves unaffected slates)
  4. vegas_odds.py --slate-id <anchor>               (reused if fresh within window)
  5. weather.py / status_check.py pull / espn_comment_feed.py pull
  6. projections_baseline.py / projections_matchup.py [/ projections_matchup_showdown.py]
  7. props_auto.py                                   (non-fatal)
  8. [Per-slate] ingest_public_ownership.py (DK classic)
                 ingest_public_projections.py
                 archive_ecr.py
                 build_projections_statline.py
                 status_check.py apply
                 Archive pre-lock projections -> data/final_projections_archive/
                 cheat_sheet.py / cheat_sheet_showdown.py
                 field_blueprint.py / field_blueprint_showdown.py
  9. Write Markdown summary to --summary-md (e.g. $GITHUB_STEP_SUMMARY)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
RAW_SALARY_DIR = REPO_ROOT / "data" / "raw_salaries"
CURRENT_SLATE_PATH = REPO_ROOT / "data" / "current_slate.json"
VEGAS_STATUS_PATH = REPO_ROOT / "output" / "vegas_status.json"
PROPS_STATUS_PATH = REPO_ROOT / "data" / "props" / "props_status.json"
OUTPUT_DIR = REPO_ROOT / "output"
LOG_DIR = REPO_ROOT / "logs"

RAW_CSV_RE = re.compile(r"^(dk|fd)_(classic|showdown)_([A-Za-z0-9_-]+)\.csv$", re.IGNORECASE)
WEEK_RE = re.compile(r"(?:^|_)wk(\d{1,2})(?:_|$)", re.IGNORECASE)
DMY_RE = re.compile(r"(\d{2})(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(20\d{2})", re.IGNORECASE)
ISO_DATE_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")
DK_GAMEINFO_DT_RE = re.compile(r"(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2})\s*(AM|PM)\s*ET", re.IGNORECASE)
MATCHUP_RE = re.compile(r"\b([A-Z]{2,3})@([A-Z]{2,3})\b")

MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

TEAM_NORM_MAP = {
    "LAR": "LA",
    "JAC": "JAX",
    "WSH": "WAS",
    "LVR": "LV",
    "OAK": "LV",
    "SD": "LAC",
    "STL": "LA",
    "NOS": "NO",
    "NOR": "NO",
    "GNB": "GB",
    "SFO": "SF",
    "TAM": "TB",
    "NWE": "NE",
    "KAN": "KC",
}

IN_CI = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"


@dataclass
class SlateSpec:
    slate_id: str
    site: str
    format: str
    raw_path: str  # repo-relative POSIX path
    season: int
    week: int
    stats_season: int
    stats_week: int
    lock_time_utc: str = ""
    embedded_date: Optional[str] = None  # YYYY-MM-DD if parsed from filename


def emit_warning(msg: str, warnings: List[str]) -> None:
    warnings.append(msg)
    if IN_CI:
        print(f"::warning::{msg}", flush=True)
    else:
        print(f"[WARNING] {msg}", flush=True)


def run_cmd(cmd: List[str], label: str, dry_run: bool = False) -> Tuple[int, float, str]:
    """Run a command inside REPO_ROOT, streaming output and capturing combined text."""
    printable = " ".join(cmd)
    print(f"\n==> [{label}] {printable}", flush=True)
    if dry_run:
        return 0, 0.0, ""
    start = time.time()
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = time.time() - start
    output = proc.stdout or ""
    if output:
        print(output, end="" if output.endswith("\n") else "\n", flush=True)
    print(f"    [{label}] exit={proc.returncode} ({elapsed:.1f}s)", flush=True)
    return proc.returncode, start, output


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> datetime:
    """Return midnight naive datetime of the nth weekday (0=Mon..6=Sun) in (year, month)."""
    first = datetime(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    day = 1 + offset + 7 * (n - 1)
    return datetime(year, month, day)


def us_eastern_to_utc(dt_naive: datetime) -> datetime:
    """Convert a naive US Eastern wall-clock datetime to timezone-aware UTC.

    Pure-Python DST rule (no tzdata / zoneinfo dependency on Windows):
      - EDT (UTC-4): from 2nd Sunday in March 02:00 local
                     to   1st Sunday in November 02:00 local
      - EST (UTC-5): otherwise
    """
    year = dt_naive.year
    dst_start = _nth_weekday_of_month(year, 3, 6, 2).replace(hour=2, minute=0, second=0)
    dst_end = _nth_weekday_of_month(year, 11, 6, 1).replace(hour=2, minute=0, second=0)
    is_dst = dst_start <= dt_naive < dst_end
    offset_hours = 4 if is_dst else 5
    return (dt_naive + timedelta(hours=offset_hours)).replace(tzinfo=timezone.utc)


def _norm_team(abbrev: str) -> str:
    t = str(abbrev or "").strip().upper()
    return TEAM_NORM_MAP.get(t, t)


def _default_nfl_season() -> int:
    """Fallback NFL season year from latest schedules_*.parquet or current UTC date."""
    candidates = sorted(
        REPO_ROOT.glob("data/schedules_*.parquet"),
        key=lambda p: p.name,
        reverse=True,
    )
    for p in candidates:
        m = re.search(r"schedules_(\d{4})\.parquet$", p.name)
        if m:
            return int(m.group(1))
    now = datetime.now(timezone.utc)
    return now.year - 1 if now.month in (1, 2) else now.year


def _season_from_date(dt: datetime) -> int:
    """NFL season year for a calendar date (Jan-Feb belong to the prior season)."""
    return dt.year - 1 if dt.month in (1, 2) else dt.year


def _read_existing_slate_map(current_slate_path: Path = CURRENT_SLATE_PATH) -> Dict[str, dict]:
    if not current_slate_path.exists():
        return {}
    try:
        cfg = json.loads(current_slate_path.read_text(encoding="utf-8-sig"))
        return {s["slate_id"]: s for s in cfg.get("slates", []) if isinstance(s, dict) and s.get("slate_id")}
    except Exception:
        return {}


def parse_raw_salary_path(path_str: str) -> Optional[dict]:
    """Parse a top-level raw salary CSV path.

    Accepts bare filenames (e.g. 'dk_classic_wk17_main_03Jan2027.csv') or
    repo-relative paths directly inside 'data/raw_salaries/'. Explicitly rejects
    nested archive paths such as 'data/raw_salaries/26_27_Season_Salary_Archives/Week_1/...'.
    """
    norm = str(path_str).replace("\\", "/").strip()
    if not norm:
        return None

    # Allow bare filename OR direct child of data/raw_salaries/
    if "/" in norm:
        parent = norm.rsplit("/", 1)[0].rstrip("/")
        # Also allow absolute paths ending in /data/raw_salaries
        if parent.startswith("./"):
            parent = parent[2:]
        if parent != "data/raw_salaries" and not parent.endswith("/data/raw_salaries"):
            return None
        name = norm.rsplit("/", 1)[1]
    else:
        name = norm

    m = RAW_CSV_RE.match(name)
    if not m:
        return None

    site = m.group(1).lower()
    fmt = m.group(2).lower()
    slate_id = name[:-4]  # preserve exact stem casing

    wm = WEEK_RE.search(slate_id)
    week = int(wm.group(1)) if wm else None

    embedded_date: Optional[str] = None
    season: Optional[int] = None
    dm = DMY_RE.search(slate_id)
    if dm:
        day = int(dm.group(1))
        month = MONTH_MAP[dm.group(2).lower()]
        year = int(dm.group(3))
        try:
            dt = datetime(year, month, day)
            embedded_date = dt.strftime("%Y-%m-%d")
            season = _season_from_date(dt)
        except ValueError:
            pass
    else:
        im = ISO_DATE_RE.search(slate_id)
        if im:
            try:
                dt = datetime(int(im.group(1)), int(im.group(2)), int(im.group(3)))
                embedded_date = dt.strftime("%Y-%m-%d")
                season = _season_from_date(dt)
            except ValueError:
                pass

    return {
        "site": site,
        "format": fmt,
        "slate_id": slate_id,
        "filename": name,
        "raw_path": f"data/raw_salaries/{name}",
        "week": week,
        "season": season,
        "embedded_date": embedded_date,
    }


def _stats_season_week(slate_id: str, season: int, week: int) -> Tuple[int, int]:
    """NFL lookback convention: Week 1 / preseason / madden use prior season week 23."""
    sid_low = slate_id.lower()
    if week == 1 or "preseason" in sid_low or "madden" in sid_low:
        return season - 1, 23
    return season, week


def _slate_sort_key(spec: SlateSpec) -> Tuple:
    sid_low = spec.slate_id.lower()
    fmt_rank = 0 if spec.format == "classic" else 1
    if spec.format == "classic":
        if "_main_" in sid_low:
            kind_rank = 0
        elif "_early_" in sid_low:
            kind_rank = 1
        elif "_afternoon_" in sid_low:
            kind_rank = 2
        else:
            kind_rank = 3
    else:
        kind_rank = 0
    site_rank = 0 if spec.site == "dk" else 1
    return (spec.season, spec.week, fmt_rank, kind_rank, site_rank, spec.slate_id)


def _make_spec(
    parsed: dict,
    existing_map: Dict[str, dict],
    season_override: Optional[int],
    week_override: Optional[int],
    default_season: int,
) -> SlateSpec:
    sid = parsed["slate_id"]
    existing = existing_map.get(sid, {})
    season = season_override or parsed["season"] or existing.get("season") or default_season
    week = week_override if week_override is not None else (parsed["week"] if parsed["week"] is not None else existing.get("week"))
    if week is None:
        raise ValueError(
            f"Could not determine NFL week for '{sid}'. Include wk<N> in the filename or pass --week."
        )
    season = int(season)
    week = int(week)
    stats_season, stats_week = _stats_season_week(sid, season, week)
    return SlateSpec(
        slate_id=sid,
        site=parsed["site"],
        format=parsed["format"],
        raw_path=parsed["raw_path"],
        season=season,
        week=week,
        stats_season=stats_season,
        stats_week=stats_week,
        lock_time_utc=str(existing.get("lock_time_utc") or ""),
        embedded_date=parsed["embedded_date"],
    )


def resolve_targets(
    changed_files: List[str],
    week_arg: Optional[int] = None,
    season_arg: Optional[int] = None,
    slates_arg: Optional[str] = None,
    raw_dir: Path = RAW_SALARY_DIR,
    current_slate_path: Path = CURRENT_SLATE_PATH,
) -> List[SlateSpec]:
    """Resolve ordered list of SlateSpec objects to build."""
    existing_map = _read_existing_slate_map(current_slate_path)
    default_season = season_arg or _default_nfl_season()

    # Priority 1: explicit --slates
    if slates_arg:
        specs: List[SlateSpec] = []
        seen = set()
        for token in slates_arg.split(","):
            t = token.strip()
            if not t:
                continue
            fname = t if t.lower().endswith(".csv") else f"{t}.csv"
            parsed = parse_raw_salary_path(fname)
            if not parsed:
                raise ValueError(f"Invalid slate identifier in --slates: '{t}'")
            disk_path = raw_dir / parsed["filename"]
            if not disk_path.exists():
                raise FileNotFoundError(f"Raw salary CSV missing for '{t}': {disk_path}")
            if parsed["slate_id"] not in seen:
                seen.add(parsed["slate_id"])
                specs.append(_make_spec(parsed, existing_map, season_arg, week_arg, default_season))
        if not specs:
            raise ValueError("--slates was provided but contained no valid slate IDs.")
        return sorted(specs, key=_slate_sort_key)

    # Priority 2: --changed-files (CI push trigger)
    if changed_files:
        specs = []
        seen = set()
        for raw_p in changed_files:
            parsed = parse_raw_salary_path(raw_p)
            if not parsed:
                continue
            if parsed["slate_id"] in seen:
                continue
            disk_path = raw_dir / parsed["filename"]
            if not disk_path.exists():
                continue
            seen.add(parsed["slate_id"])
            specs.append(_make_spec(parsed, existing_map, season_arg, week_arg, default_season))
        if not specs:
            raise FileNotFoundError(
                f"No matching top-level raw salary CSVs found for --changed-files: {changed_files}"
            )
        return sorted(specs, key=_slate_sort_key)

    # Scan top-level raw_dir only (never nested archive directories)
    all_specs: List[SlateSpec] = []
    if raw_dir.exists():
        for p in raw_dir.iterdir():
            if not p.is_file():
                continue
            parsed = parse_raw_salary_path(p.name)
            if not parsed:
                continue
            try:
                all_specs.append(_make_spec(parsed, existing_map, season_arg, None, default_season))
            except ValueError:
                continue

    if not all_specs:
        raise FileNotFoundError(
            f"No top-level raw salary CSVs matching {{dk|fd}}_{{classic|showdown}}_*.csv found in {raw_dir}"
        )

    # Priority 3: --week filter
    if week_arg is not None:
        filtered = [s for s in all_specs if s.week == int(week_arg)]
        if season_arg is not None:
            filtered = [s for s in filtered if s.season == int(season_arg)]
        if not filtered:
            raise FileNotFoundError(f"No raw salary CSVs found in {raw_dir} for week {week_arg}")
        return sorted(filtered, key=_slate_sort_key)

    # Priority 4: default to all top-level CSVs from the latest (season, week)
    latest_sw = max((s.season, s.week) for s in all_specs)
    latest = [s for s in all_specs if (s.season, s.week) == latest_sw]
    return sorted(latest, key=_slate_sort_key)


def _read_raw_csv_header_and_rows(raw_path: Path, max_rows: int = 1000) -> Tuple[List[str], List[Dict[str, str]]]:
    """Read a raw DK/FD salary CSV, skipping optional DK instruction banner lines."""
    text = raw_path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.splitlines()
    header_idx = 0
    for i, line in enumerate(lines[:15]):
        low = line.lower()
        if "salary" in low and "position" in low and ("teamabbrev" in low or ",team," in low or "nickname" in low):
            header_idx = i
            break
    reader = csv.DictReader(lines[header_idx:])
    headers = [h.strip() for h in (reader.fieldnames or []) if h is not None]
    rows: List[Dict[str, str]] = []
    for idx, row in enumerate(reader):
        if idx >= max_rows:
            break
        rows.append(row)
    return headers, rows


def derive_lock_time_utc(
    raw_path: Path,
    site: str,
    season: int,
    week: int,
    format_: str = "classic",
    embedded_date: Optional[str] = None,
    existing_lock: Optional[str] = None,
    schedules_path: Optional[Path] = None,
) -> Tuple[str, str]:
    """Derive earliest kickoff lock time in UTC ISO format (YYYY-MM-DDTHH:MM:SSZ).

    Returns (lock_time_utc, source_description).
    """
    headers, rows = ([], [])
    if raw_path.exists():
        try:
            headers, rows = _read_raw_csv_header_and_rows(raw_path)
        except Exception:
            pass

    headers_low = {h.lower(): h for h in headers}

    # 1. Primary (DK): parse Game Info column directly (e.g. 'BAL@CIN 12/31/2026 08:15PM ET')
    if "game info" in headers_low and rows:
        gi_col = headers_low["game info"]
        kickoffs_utc: List[datetime] = []
        for r in rows:
            gi = str(r.get(gi_col) or "")
            m = DK_GAMEINFO_DT_RE.search(gi)
            if not m:
                continue
            date_part, time_part, ampm = m.group(1), m.group(2), m.group(3).upper()
            try:
                dt_naive = datetime.strptime(f"{date_part} {time_part} {ampm}", "%m/%d/%Y %I:%M %p")
                kickoffs_utc.append(us_eastern_to_utc(dt_naive))
            except ValueError:
                continue
        if kickoffs_utc:
            earliest = min(kickoffs_utc)
            return earliest.strftime("%Y-%m-%dT%H:%M:%SZ"), "DK Game Info"

    # 2. Secondary (FD or fallback): match games/teams against schedules_{season}.parquet
    sched_file = schedules_path or (REPO_ROOT / "data" / f"schedules_{season}.parquet")
    if sched_file.exists() and rows:
        game_pairs = set()
        teams = set()
        game_col = headers_low.get("game") or headers_low.get("game info")
        team_col = headers_low.get("team") or headers_low.get("teamabbrev")
        for r in rows:
            if game_col:
                gm = MATCHUP_RE.search(str(r.get(game_col) or "").upper())
                if gm:
                    game_pairs.add((_norm_team(gm.group(1)), _norm_team(gm.group(2))))
            if team_col:
                tv = _norm_team(r.get(team_col) or "")
                if tv:
                    teams.add(tv)
        try:
            sched = pd.read_parquet(sched_file)
            wk_df = sched[sched["week"] == int(week)]
            matched_dt: List[datetime] = []
            for _, sr in wk_df.iterrows():
                away = _norm_team(sr.get("away_team", ""))
                home = _norm_team(sr.get("home_team", ""))
                if game_pairs:
                    hit = (away, home) in game_pairs or (home, away) in game_pairs
                else:
                    hit = away in teams and home in teams
                if not hit:
                    continue
                gd = str(sr.get("gameday") or "").strip()
                gt = str(sr.get("gametime") or "").strip()
                if not gd or not gt:
                    continue
                try:
                    dt_naive = datetime.strptime(f"{gd} {gt[:5]}", "%Y-%m-%d %H:%M")
                    matched_dt.append(us_eastern_to_utc(dt_naive))
                except ValueError:
                    continue
            if matched_dt:
                earliest = min(matched_dt)
                return earliest.strftime("%Y-%m-%dT%H:%M:%SZ"), f"schedules_{season}.parquet wk{week}"
        except Exception:
            pass

    # 3. Existing lock_time_utc from current_slate.json
    if existing_lock:
        return existing_lock, "existing current_slate.json"

    # 4. Fallback from embedded filename date
    if embedded_date:
        try:
            dt = datetime.strptime(embedded_date, "%Y-%m-%d")
            if format_ == "showdown":
                # Assume primetime 8:15 PM ET on embedded_date
                dt_utc = us_eastern_to_utc(dt.replace(hour=20, minute=15))
            else:
                # Assume Sunday 1:00 PM ET classic lock
                dt_utc = us_eastern_to_utc(dt.replace(hour=13, minute=0))
            return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "filename date fallback"
        except ValueError:
            pass

    raise RuntimeError(f"Could not derive lock_time_utc for {raw_path.name} (season={season}, week={week})")


def is_vegas_fresh(
    status_path: Path,
    anchor_csv: Path,
    season: int,
    week: int,
    fresh_minutes: int,
) -> Tuple[bool, str, Optional[Path]]:
    """Check if output/vegas_status.json + its CSV are fresh for (season, week)."""
    if not status_path.exists():
        return False, "vegas_status.json missing", None
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"failed to read vegas_status.json ({exc})", None
    if data.get("status") != "ok":
        return False, f"status={data.get('status')!r}", None
    if data.get("season") != season or data.get("week") != week:
        return False, f"status season/week={data.get('season')}/{data.get('week')} != {season}/{week}", None

    source_csv = anchor_csv
    if not source_csv.exists():
        rec_anchor = data.get("anchor_slate_id")
        if rec_anchor:
            alt = status_path.parent / f"vegas_implied_totals_{rec_anchor}.csv"
            if alt.exists():
                source_csv = alt
    if not source_csv.exists():
        return False, "vegas output CSV missing", None

    pulled_at = data.get("pulled_at_utc")
    if not pulled_at:
        return False, "missing pulled_at_utc", None
    try:
        ts = datetime.fromisoformat(str(pulled_at).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    except Exception as exc:
        return False, f"unparseable pulled_at_utc ({exc})", None

    age_min = (datetime.now(timezone.utc) - ts).total_seconds() / 60.0
    if age_min <= fresh_minutes:
        return True, f"pulled {age_min:.1f}m ago (<= {fresh_minutes}m threshold)", source_csv
    return False, f"pulled {age_min:.1f}m ago (> {fresh_minutes}m threshold)", None


def write_vegas_status(status_path: Path, anchor_slate_id: str, season: int, week: int, vegas_csv: Path) -> None:
    n_games = 0
    if vegas_csv.exists():
        try:
            df = pd.read_csv(vegas_csv)
            n_games = int(len(df) // 2)
        except Exception:
            pass
    payload = {
        "status": "ok",
        "pulled_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "anchor_slate_id": anchor_slate_id,
        "season": season,
        "week": week,
        "n_games": n_games,
    }
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def triage_unmatched_salaries(
    site: str,
    slate_id: str,
    unmatched_path: Path,
    warnings: List[str],
) -> Dict[str, object]:
    """Classify unmatched salary rows into actionable (PPG > 0, deduped) vs 0-PPG."""
    result: Dict[str, object] = {
        "total_unmatched": 0,
        "actionable": [],
        "zero_ppg": 0,
    }
    if not unmatched_path.exists():
        return result
    try:
        df = pd.read_csv(unmatched_path)
    except Exception as exc:
        emit_warning(f"[{slate_id}] Could not read {unmatched_path.name}: {exc}", warnings)
        return result

    result["total_unmatched"] = int(len(df))
    if df.empty:
        return result

    ppg_col = next(
        (c for c in ("AvgPointsPerGame", "FPPG", "avg_points_per_game", "fppg") if c in df.columns),
        None,
    )
    name_col = next((c for c in ("name", "Name", "Nickname") if c in df.columns), None)
    team_col = next((c for c in ("normalized_team", "TeamAbbrev", "Team", "team") if c in df.columns), None)

    actionable: List[Dict[str, object]] = []
    seen_actionable = set()
    zero_count = 0

    for _, row in df.iterrows():
        ppg_val = 0.0
        if ppg_col:
            try:
                v = pd.to_numeric(row.get(ppg_col), errors="coerce")
                ppg_val = 0.0 if pd.isna(v) else float(v)
            except Exception:
                ppg_val = 0.0
        name = str(row.get(name_col, "?")).strip() if name_col else "?"
        team = str(row.get(team_col, "?")).strip().upper() if team_col else "?"
        if ppg_val > 0.0:
            key = (name.lower(), team)
            if key not in seen_actionable:
                seen_actionable.add(key)
                actionable.append({"name": name, "team": team, "ppg": round(ppg_val, 2)})
        else:
            zero_count += 1

    result["actionable"] = actionable
    result["zero_ppg"] = zero_count

    if actionable:
        preview = ", ".join(f"{a['name']} ({a['team']}, {a['ppg']} ppg)" for a in actionable[:8])
        extra = f" (+{len(actionable) - 8} more)" if len(actionable) > 8 else ""
        emit_warning(
            f"[{site.upper()} {slate_id}] {len(actionable)} unmatched salaried player(s) with PPG > 0: "
            f"{preview}{extra}. Add to data/name_mapping.csv when convenient.",
            warnings,
        )
    return result


def load_salary_match_counts(salaries_path: Path) -> Tuple[int, int]:
    """Return (matched_count, total_count) from an ingested salaries CSV."""
    df = pd.read_csv(salaries_path)
    total = int(len(df))
    matched = int(df["player_id"].notna().sum()) if "player_id" in df.columns else total
    return matched, total


def find_latest_status_file(week: int) -> Optional[Path]:
    pattern = f"player_status_{week}_*.csv"
    candidates = sorted(
        OUTPUT_DIR.glob(pattern),
        key=lambda p: p.name,
        reverse=True,
    )
    return candidates[0] if candidates else None


def is_status_file_fresh_for_apply(status_path: Optional[Path]) -> bool:
    if status_path is None or not status_path.exists():
        return False
    try:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        from status_check import check_staleness
        check_staleness(status_path)
        return True
    except (Exception, SystemExit):
        return False


def upsert_current_slate_json(
    slates: List[SlateSpec],
    current_slate_path: Path = CURRENT_SLATE_PATH,
    dry_run: bool = False,
) -> Dict[str, object]:
    """Upsert built slates into data/current_slate.json without clobbering unaffected entries."""
    if current_slate_path.exists():
        cfg = json.loads(current_slate_path.read_text(encoding="utf-8-sig"))
    else:
        cfg = {
            "_comment": "Active NFL slates tracked for automated refresh and pipeline runs.",
            "slates": [],
        }

    existing_list = cfg.get("slates", [])
    if not isinstance(existing_list, list):
        existing_list = []

    idx_by_id = {
        entry.get("slate_id"): i
        for i, entry in enumerate(existing_list)
        if isinstance(entry, dict) and entry.get("slate_id")
    }

    for spec in slates:
        new_entry = {
            "slate_id": spec.slate_id,
            "site": spec.site,
            "format": spec.format,
            "season": spec.season,
            "week": spec.week,
            "lock_time_utc": spec.lock_time_utc,
        }
        if spec.slate_id in idx_by_id:
            existing_list[idx_by_id[spec.slate_id]] = new_entry
        else:
            idx_by_id[spec.slate_id] = len(existing_list)
            existing_list.append(new_entry)

    cfg["slates"] = existing_list
    if not dry_run:
        current_slate_path.parent.mkdir(parents=True, exist_ok=True)
        current_slate_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return cfg


def summarize_props_status(slates: List[SlateSpec]) -> str:
    if not PROPS_STATUS_PATH.exists():
        return "props_status.json missing"
    try:
        data = json.loads(PROPS_STATUS_PATH.read_text(encoding="utf-8"))
        entries = data.get("slates", {})
        parts = []
        for s in slates:
            e = entries.get(s.slate_id)
            if e:
                parts.append(f"{s.slate_id}={e.get('status')}")
        if not parts:
            return f"provider={data.get('provider_used') or 'unknown'} (no entry for batch slates)"
        return ", ".join(parts[:6]) + (f" (+{len(parts) - 6} more)" if len(parts) > 6 else "")
    except Exception as exc:
        return f"error reading props_status.json ({exc})"


def should_build_cheat_sheet(spec: SlateSpec) -> bool:
    sid_low = spec.slate_id.lower()
    if spec.format == "showdown":
        return True
    return "_main_" in sid_low or (spec.site == "dk" and "_early_" in sid_low)


def should_build_field_blueprint(spec: SlateSpec) -> bool:
    sid_low = spec.slate_id.lower()
    if spec.format == "showdown":
        return spec.site == "dk"
    return "_main_" in sid_low or (spec.site == "dk" and "_early_" in sid_low)


def write_summary_md(
    path: Path,
    slates: List[SlateSpec],
    slate_stats: Dict[str, Dict[str, object]],
    stats_note: str,
    vegas_notes: Dict[Tuple[int, int], str],
    weather_note: str,
    status_note: str,
    props_note: str,
    warnings: List[str],
) -> None:
    weeks = sorted({(s.season, s.week) for s in slates})
    wk_label = ", ".join(f"{sn} Wk {wk}" for sn, wk in weeks)
    vegas_summary = "; ".join(f"S{sn}W{wk}: {note}" for (sn, wk), note in sorted(vegas_notes.items()))

    lines = [
        f"## NFL Slate Pipeline — `{wk_label}` ({len(slates)} slate(s))",
        "",
        f"- **Stats Refresh:** {stats_note}",
        f"- **Vegas:** {vegas_summary or 'not run'}",
        f"- **Weather:** {weather_note}",
        f"- **Status Pull:** {status_note}",
        f"- **Props:** {props_note}",
        "",
        "### Slate Results",
        "",
        "| Slate ID | Site | Format | Lock (UTC) | Matched / Total | Actionable Unmatched (PPG>0) | 0-PPG | Projections | Cheat Sheet | Blueprint |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    all_actionable: List[Tuple[str, Dict[str, object]]] = []
    for s in slates:
        st = slate_stats.get(s.slate_id, {})
        act = st.get("actionable_unmatched", []) or []
        for a in act:
            all_actionable.append((s.slate_id, a))
        lines.append(
            f"| `{s.slate_id}` | {s.site.upper()} | {s.format} | `{s.lock_time_utc or 'unknown'}` "
            f"| {st.get('matched', '?')} / {st.get('total', '?')} "
            f"| {len(act)} | {st.get('zero_ppg_unmatched', 0)} "
            f"| `{st.get('final_proj_rows', '?')}` rows "
            f"| {st.get('cheat_sheet_status', 'skipped')} "
            f"| {st.get('blueprint_status', 'skipped')} |"
        )

    if all_actionable:
        lines += ["", "### Actionable Unmatched Players (PPG > 0)", ""]
        for sid, a in all_actionable[:40]:
            lines.append(f"- `{sid}`: **{a['name']}** ({a['team']}, {a['ppg']} ppg)")
        if len(all_actionable) > 40:
            lines.append(f"- *(+{len(all_actionable) - 40} more)*")

    if warnings:
        lines += ["", f"### Warnings ({len(warnings)})", ""]
        for w in warnings:
            lines.append(f"- ⚠️ {w}")
    else:
        lines += ["", "No warnings. Clean run!"]

    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if IN_CI and path.exists() else "w"
    with path.open(mode, encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Run full NFL DFS multi-slate pipeline.")
    ap.add_argument("--changed-files", nargs="*", default=[], help="Changed file paths from git diff (CI push trigger)")
    ap.add_argument("--slates", default=None, help="Comma-separated slate_ids or CSV filenames to build")
    ap.add_argument("--week", type=int, default=None, help="NFL week number to target")
    ap.add_argument("--season", type=int, default=None, help="NFL season year override (e.g. 2026)")
    ap.add_argument("--skip-stats", action="store_true", help="Skip ingest_historical.py")
    ap.add_argument("--force-vegas", action="store_true", help="Always re-pull Vegas odds even if fresh")
    ap.add_argument("--force-props", action="store_true", help="Always pull props ignoring freshness/lead window")
    ap.add_argument("--vegas-fresh-minutes", type=int, default=45, help="Reuse Vegas/props pulled within N min (default 45)")
    ap.add_argument("--no-field-blueprint", action="store_true", help="Skip field_blueprint*.py")
    ap.add_argument("--summary-md", default=None, help="Optional Markdown summary path (e.g. $GITHUB_STEP_SUMMARY)")
    ap.add_argument("--dry-run", action="store_true", help="Print resolved config and planned commands without running")
    args = ap.parse_args(argv)

    slates = resolve_targets(
        changed_files=args.changed_files,
        week_arg=args.week,
        season_arg=args.season,
        slates_arg=args.slates,
    )

    py = sys.executable
    warnings: List[str] = []
    slate_stats: Dict[str, Dict[str, object]] = {s.slate_id: {} for s in slates}
    stats_note = "skipped (--skip-stats)" if args.skip_stats else "pending"
    vegas_notes: Dict[Tuple[int, int], str] = {}
    weather_note = "not run"
    status_note = "not run"
    props_note = "not run"

    # Pre-derive lock_time_utc for display in dry-run (will also confirm after ingest)
    for spec in slates:
        raw_abs = REPO_ROOT / spec.raw_path
        lock_utc, lock_src = derive_lock_time_utc(
            raw_abs,
            site=spec.site,
            season=spec.season,
            week=spec.week,
            format_=spec.format,
            embedded_date=spec.embedded_date,
            existing_lock=spec.lock_time_utc or None,
        )
        spec.lock_time_utc = lock_utc
        slate_stats[spec.slate_id]["lock_source"] = lock_src

    print("=== NFL Slate Pipeline ===")
    print(f"  Batch size: {len(slates)} slate(s)")
    for s in slates:
        print(
            f"    - {s.slate_id} ({s.site.upper()} {s.format}, season={s.season} wk={s.week}, "
            f"stats={s.stats_season}/wk{s.stats_week}, lock={s.lock_time_utc} [{slate_stats[s.slate_id]['lock_source']}])"
        )
    print(f"  Dry run:    {args.dry_run}")

    # Step 1 (Shared — once): Refresh nflverse stats/rosters/schedules
    unique_seasons = sorted({s.season for s in slates} | {s.stats_season for s in slates})
    if not args.skip_stats:
        rc, _, _ = run_cmd(
            [py, "scripts/ingest_historical.py", "--season"] + [str(y) for y in unique_seasons],
            "ingest_historical",
            args.dry_run,
        )
        if rc != 0:
            raise RuntimeError(f"ingest_historical.py failed (exit {rc})")
        stats_note = f"refreshed seasons {', '.join(str(y) for y in unique_seasons)}"
    else:
        print("\n==> [ingest_historical] skipped (--skip-stats)")

    # Step 2 (Per-slate): Ingest salaries (warn-don't-stop on unmatched)
    for spec in slates:
        sal_path = REPO_ROOT / "data" / f"salaries_{spec.site}_{spec.slate_id}.csv"
        unmatched_path = LOG_DIR / f"unmatched_salaries_{spec.site}_{spec.slate_id}.csv"
        rc, started, _ = run_cmd(
            [
                py, "scripts/ingest_salaries.py",
                "--site", spec.site,
                "--format", spec.format,
                "--raw", spec.raw_path,
                "--season", str(spec.stats_season),
                "--slate-id", spec.slate_id,
            ],
            f"ingest_salaries_{spec.slate_id}",
            args.dry_run,
        )
        if not args.dry_run:
            if rc != 0:
                updated = sal_path.exists() and sal_path.stat().st_mtime >= (started - 2.0)
                if rc == 1 and updated:
                    print(f"    [ingest_salaries_{spec.slate_id}] continuing despite unmatched rows (warn-don't-stop mode).")
                else:
                    raise RuntimeError(f"ingest_salaries.py failed for {spec.slate_id} (exit {rc})")
            triage = triage_unmatched_salaries(spec.site, spec.slate_id, unmatched_path, warnings)
            matched, total = load_salary_match_counts(sal_path)
            slate_stats[spec.slate_id].update({
                "matched": matched,
                "total": total,
                "actionable_unmatched": triage["actionable"],
                "zero_ppg_unmatched": triage["zero_ppg"],
            })

    # Step 3 (Shared — once): Upsert built slates into data/current_slate.json BEFORE Vegas/props
    updated_cfg = upsert_current_slate_json(slates, CURRENT_SLATE_PATH, dry_run=args.dry_run)
    print(
        f"\n==> [current_slate.json] {'would upsert' if args.dry_run else 'upserted'} "
        f"{len(slates)} slate(s) (total tracked: {len(updated_cfg.get('slates', []))})"
    )

    # Group slates by (season, week) for shared weekly pulls
    sw_groups: Dict[Tuple[int, int], List[SlateSpec]] = {}
    for spec in slates:
        sw_groups.setdefault((spec.season, spec.week), []).append(spec)

    # Step 4 (Shared — once per (season, week)): Vegas odds with freshness reuse
    anchor_by_sw: Dict[Tuple[int, int], str] = {}
    for (sn, wk), group in sorted(sw_groups.items()):
        main_candidates = [s for s in group if s.format == "classic" and "_main_" in s.slate_id.lower()]
        anchor = main_candidates[0] if main_candidates else group[0]
        anchor_by_sw[(sn, wk)] = anchor.slate_id
        anchor_csv = OUTPUT_DIR / f"vegas_implied_totals_{anchor.slate_id}.csv"

        fresh, reason, src_csv = is_vegas_fresh(VEGAS_STATUS_PATH, anchor_csv, sn, wk, args.vegas_fresh_minutes)
        if fresh and not args.force_vegas:
            note = f"reused {src_csv.name if src_csv else anchor_csv.name} ({reason})"
            vegas_notes[(sn, wk)] = note
            print(f"\n==> [vegas_odds_{sn}_wk{wk}] SKIPPED — {note}")
            if not args.dry_run and src_csv is not None:
                for s in group:
                    dst = OUTPUT_DIR / f"vegas_implied_totals_{s.slate_id}.csv"
                    if dst.resolve() != src_csv.resolve():
                        shutil.copy2(src_csv, dst)
        else:
            rc, _, _ = run_cmd(
                [py, "scripts/vegas_odds.py", "--slate-id", anchor.slate_id],
                f"vegas_odds_{sn}_wk{wk}",
                args.dry_run,
            )
            if not args.dry_run:
                if rc != 0:
                    if anchor_csv.exists():
                        vegas_notes[(sn, wk)] = f"pull failed (exit {rc}); reused {anchor_csv.name}"
                        emit_warning(
                            f"vegas_odds.py exited {rc} for S{sn}W{wk}; reusing existing {anchor_csv.name}",
                            warnings,
                        )
                    else:
                        raise RuntimeError(
                            f"vegas_odds.py failed (exit {rc}) for {anchor.slate_id} and no existing CSV found"
                        )
                else:
                    vegas_notes[(sn, wk)] = f"refreshed via {anchor.slate_id}"
                    write_vegas_status(VEGAS_STATUS_PATH, anchor.slate_id, sn, wk, anchor_csv)
                    for s in group:
                        dst = OUTPUT_DIR / f"vegas_implied_totals_{s.slate_id}.csv"
                        if dst.resolve() != anchor_csv.resolve() and anchor_csv.exists():
                            shutil.copy2(anchor_csv, dst)
            else:
                vegas_notes[(sn, wk)] = f"would refresh via {anchor.slate_id}"

    # Step 5 (Shared — once per (season, week)): Weather, Status Pull, ESPN comment feed
    status_files_by_week: Dict[int, Optional[Path]] = {}
    weather_parts: List[str] = []
    status_parts: List[str] = []
    for (sn, wk) in sorted(sw_groups.keys()):
        rc, _, _ = run_cmd(
            [py, "scripts/weather.py", "--season", str(sn), "--week", str(wk)],
            f"weather_{sn}_wk{wk}",
            args.dry_run,
        )
        if rc != 0:
            emit_warning(f"weather.py failed (exit {rc}) for S{sn}W{wk}; continuing.", warnings)
            weather_parts.append(f"S{sn}W{wk}=warn({rc})")
        else:
            weather_parts.append(f"S{sn}W{wk}=ok")

        rc, _, _ = run_cmd(
            [py, "scripts/status_check.py", "pull", "--season", str(sn), "--week", str(wk)],
            f"status_pull_{sn}_wk{wk}",
            args.dry_run,
        )
        latest_st = find_latest_status_file(wk) if not args.dry_run else Path(f"output/player_status_{wk}_<stamp>.csv")
        status_files_by_week[wk] = latest_st
        if not args.dry_run:
            if rc != 0:
                if latest_st is not None:
                    emit_warning(
                        f"status_check.py pull exited {rc} for S{sn}W{wk}; falling back to {latest_st.name}",
                        warnings,
                    )
                    status_parts.append(f"wk{wk}=fallback({latest_st.name})")
                else:
                    raise RuntimeError(f"status_check.py pull failed (exit {rc}) and no status file exists for wk{wk}")
            else:
                status_parts.append(f"wk{wk}={latest_st.name if latest_st else 'none'}")
        else:
            status_parts.append(f"wk{wk}=dry-run")

        rc, _, _ = run_cmd(
            [py, "scripts/espn_comment_feed.py", "pull", "--season", str(sn), "--week", str(wk)],
            f"espn_comment_feed_{sn}_wk{wk}",
            args.dry_run,
        )
        if rc != 0:
            emit_warning(f"espn_comment_feed.py exited {rc} for S{sn}W{wk} (collection-only, continuing).", warnings)

    weather_note = ", ".join(weather_parts)
    status_note = ", ".join(status_parts)

    # Step 6 (Shared — once per unique (site, stats_season, stats_week)): Baseline & Matchup
    base_groups: Dict[Tuple[str, int, int], bool] = {}
    for spec in slates:
        key = (spec.site, spec.stats_season, spec.stats_week)
        base_groups[key] = base_groups.get(key, False) or (spec.format == "showdown")

    for (site, st_season, st_week), has_showdown in sorted(base_groups.items()):
        for script_name, label in (
            ("projections_baseline.py", f"baseline_{site}_s{st_season}w{st_week}"),
            ("projections_matchup.py", f"matchup_{site}_s{st_season}w{st_week}"),
        ):
            rc, _, _ = run_cmd(
                [py, f"scripts/{script_name}", "--site", site, "--season", str(st_season), "--week", str(st_week)],
                label,
                args.dry_run,
            )
            if rc != 0:
                raise RuntimeError(f"{script_name} failed for {site} s{st_season}w{st_week} (exit {rc})")
        if has_showdown:
            rc, _, _ = run_cmd(
                [py, "scripts/projections_matchup_showdown.py", "--site", site, "--season", str(st_season), "--week", str(st_week)],
                f"matchup_showdown_{site}_s{st_season}w{st_week}",
                args.dry_run,
            )
            if rc != 0:
                raise RuntimeError(
                    f"projections_matchup_showdown.py failed for {site} s{st_season}w{st_week} (exit {rc})"
                )

    # Step 7 (Shared — once per batch): Player Props
    if args.force_props:
        props_cmd = [
            py, "scripts/props_auto.py",
            "--lead-minutes", "10080",
            "--fresh-minutes", "0",
            "--odds-api-fresh-minutes", "0",
            "--max-credits", "150",
        ]
    else:
        props_cmd = [
            py, "scripts/props_auto.py",
            "--lead-minutes", "600",
            "--fresh-minutes", str(args.vegas_fresh_minutes),
            "--max-credits", "150",
        ]
    rc, _, _ = run_cmd(props_cmd, "props_auto", args.dry_run)
    if rc != 0:
        emit_warning(f"props_auto.py exited {rc}; continuing with existing snapshots or engine only.", warnings)
        props_note = f"failed (exit {rc}); continuing"
    elif args.dry_run:
        props_note = "dry-run"
    else:
        props_note = summarize_props_status(slates)

    # Step 8 (Per-slate): Public data -> projections -> status apply -> archive -> cheat sheet -> blueprint
    fresh_status_by_week: Dict[int, bool] = {
        wk: (is_status_file_fresh_for_apply(p) if not args.dry_run else True)
        for wk, p in status_files_by_week.items()
    }

    now_utc = datetime.now(timezone.utc)
    for spec in slates:
        sid = spec.slate_id
        anchor_sid = anchor_by_sw[(spec.season, spec.week)]
        status_file = status_files_by_week.get(spec.week)
        status_rel = f"output/{status_file.name}" if status_file else ""

        if spec.site == "dk" and spec.format == "classic":
            rc, _, _ = run_cmd(
                [py, "scripts/ingest_public_ownership.py", "--site", "dk", "--slate-id", sid],
                f"public_own_{sid}",
                args.dry_run,
            )
            if rc != 0:
                emit_warning(f"[{sid}] ingest_public_ownership.py failed (exit {rc}); continuing.", warnings)

        rc, _, _ = run_cmd(
            [py, "scripts/ingest_public_projections.py", "--site", spec.site, "--slate-id", sid],
            f"public_proj_{sid}",
            args.dry_run,
        )
        if rc != 0:
            emit_warning(f"[{sid}] ingest_public_projections.py failed (exit {rc}); continuing.", warnings)

        rc, _, _ = run_cmd(
            [py, "scripts/archive_ecr.py", "--slate-id", sid],
            f"archive_ecr_{sid}",
            args.dry_run,
        )
        if rc != 0:
            emit_warning(f"[{sid}] archive_ecr.py failed (exit {rc}); continuing.", warnings)

        build_cmd = [
            py, "scripts/build_projections_statline.py",
            "--site", spec.site,
            "--season", str(spec.stats_season),
            "--week", str(spec.stats_week),
            "--slate-id", sid,
            "--vegas-slate-id", anchor_sid,
            "--volume-prior",
            "--sigma-recalibration",
            "--dst-model", "distributional",
        ]
        if status_file and fresh_status_by_week.get(spec.week):
            build_cmd.append("--skip-ownership")

        rc, _, _ = run_cmd(build_cmd, f"build_projections_{sid}", args.dry_run)
        if rc != 0:
            raise RuntimeError(f"build_projections_statline.py failed for {sid} (exit {rc})")

        final_proj_path = OUTPUT_DIR / f"final_projections_{spec.site}_{sid}.csv"
        if status_file is not None:
            rc, started, apply_out = run_cmd(
                [
                    py, "scripts/status_check.py", "apply",
                    "--site", spec.site,
                    "--week", str(spec.week),
                    "--status-file", status_rel,
                    "--projections-file", f"output/final_projections_{spec.site}_{sid}.csv",
                ],
                f"status_apply_{sid}",
                args.dry_run,
            )
            if not args.dry_run and rc != 0:
                updated = final_proj_path.exists() and final_proj_path.stat().st_mtime >= (started - 2.0)
                if updated and "unrecognized" in apply_out.lower():
                    emit_warning(
                        f"[{sid}] status_check.py apply exited {rc} due to unrecognized injury code; continuing.",
                        warnings,
                    )
                else:
                    raise RuntimeError(f"status_check.py apply failed for {sid} (exit {rc})")

        # Archive pre-lock projections
        if not args.dry_run and final_proj_path.exists():
            locked = False
            if spec.lock_time_utc:
                try:
                    lock_dt = datetime.fromisoformat(spec.lock_time_utc.replace("Z", "+00:00"))
                    locked = now_utc >= lock_dt
                except ValueError:
                    locked = False
            if not locked:
                arch_dst = REPO_ROOT / "data" / "final_projections_archive" / f"{spec.site}_{sid}.csv"
                arch_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(final_proj_path, arch_dst)

        # Cheat sheet
        cs_status = "skipped"
        if should_build_cheat_sheet(spec):
            cs_script = "scripts/cheat_sheet_showdown.py" if spec.format == "showdown" else "scripts/cheat_sheet.py"
            rc, _, _ = run_cmd(
                [
                    py, cs_script,
                    "--site", spec.site,
                    "--season", str(spec.stats_season),
                    "--week", str(spec.stats_week),
                    "--slate-id", sid,
                ],
                f"cheat_sheet_{sid}",
                args.dry_run,
            )
            if rc != 0:
                emit_warning(f"[{sid}] {cs_script} failed (exit {rc}); continuing.", warnings)
                cs_status = f"warn({rc})"
            else:
                cs_status = "ok"

        # Field blueprint
        bp_status = "skipped"
        if not args.no_field_blueprint and should_build_field_blueprint(spec):
            bp_out = f"output/field_blueprint_{spec.site}_{sid}.json"
            if spec.format == "showdown":
                bp_cmd = [
                    py, "scripts/field_blueprint_showdown.py",
                    "--site", "dk",
                    "--slate-id", sid,
                    "--field-n", "6000",
                    "--n-sims", "4000",
                    "--alt-cash-cpts", "2",
                    "--workers", "4",
                    "--out-json", bp_out,
                ]
            else:
                bp_cmd = [
                    py, "scripts/field_blueprint.py",
                    "--site", spec.site,
                    "--slate-id", sid,
                    "--field-n", "8000",
                    "--n-sims", "4000",
                    "--alt-cash-qbs", "2",
                    "--workers", "4",
                    "--out-json", bp_out,
                ]
            rc, _, _ = run_cmd(bp_cmd, f"field_blueprint_{sid}", args.dry_run)
            if rc != 0:
                emit_warning(f"[{sid}] field blueprint failed (exit {rc}); continuing.", warnings)
                bp_status = f"warn({rc})"
            else:
                bp_status = "ok"

        if not args.dry_run:
            try:
                proj_rows = int(len(pd.read_csv(final_proj_path))) if final_proj_path.exists() else -1
            except Exception:
                proj_rows = -1
            slate_stats[sid].update({
                "final_proj_rows": proj_rows,
                "cheat_sheet_status": cs_status,
                "blueprint_status": bp_status,
            })

    if args.summary_md and not args.dry_run:
        write_summary_md(
            path=Path(args.summary_md),
            slates=slates,
            slate_stats=slate_stats,
            stats_note=stats_note,
            vegas_notes=vegas_notes,
            weather_note=weather_note,
            status_note=status_note,
            props_note=props_note,
            warnings=warnings,
        )

    print(f"\n=== Pipeline Complete ({len(slates)} slate(s), {len(warnings)} warning(s)) ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
