"""
nfl_actual_scoring.py
=====================

Exact site-specific actual fantasy-point calculator for NFL Classic and
Showdown slates (DraftKings and FanDuel), computed strictly from free
nflverse parquet files:

  - data/weekly_stats_{season}.parquet
  - data/team_stats_{season}.parquet
  - data/games.parquet (fallback: data/schedules_{season}.parquet)

Why this module lives separately from scoring_rules.py
------------------------------------------------------
1. `scoring_rules.py` is the single source of truth for both DK and FD
   offensive/bonus/DST/kicker scoring tables (including FanDuel's 2024+
   +3 yardage bonuses, moved into `scoring_rules.SCORING["fd"]["bonuses"]`
   on 2026-12-30).
2. Empirical validation against ALL 58 real 2026 DK & FD contest exports in
   `data/contest_results/` (Weeks 1-11, Classic + Showdown, Offense + K + DST)
   established the exact box-score mapping details needed here:

   - Offense (QB/RB/WR/TE + FB/CB/etc. mapped into offensive slots):
       * Never pre-filter `weekly_stats` by `position in ('QB','RB','WR','TE')`
         before joining on `player_id` — nflverse lists e.g. Travis Hunter as
         `CB` and fullbacks as `FB`, while DK/FD list them as `WR`/`RB`.
       * Use `fumbles_lost_total` (falling back to the 3-column sum only when
         absent/NaN) so punt/kick-return fumbles lost are penalized (-1 DK, -2 FD).
       * +3 yardage bonuses (300+ pass / 100+ rush / 100+ rec) for both DK and
         FD are scored directly by `scoring_rules.score_statline()`.
   - Kickers (Showdown):
       * FG 0-39 = 3, 40-49 = 4, 50+ = 5; PAT = 1; no missed FG/XP penalty.
       * Applied whenever `weekly_stats.position == 'K'` OR pool `position == 'K'`.
   - DST / D:
       * Exclude offensive fumble-recovery TDs from `team_stats.fumble_recovery_tds`
         by subtracting offensive-position players' `fumble_recovery_tds`.
       * `sacks = max(def_sacks, opp_sacks_suffered)` (includes team sacks).
       * `fumble_recovery`: DK uses `fumble_recovery_opp`; FD uses
         `max(fumble_recovery_opp, opp_fumbles_lost_total)`.
       * `blocked_kick = opp_fg_blocked + opp_pat_blocked + opp_pt_blocked`.
       * `points_allowed = max(0, opp_score - 6*opp_total_def_td
           - 2*opp_def_safeties - 2*opp_def_2pt_made
           - (6*opp_special_teams_tds if site == 'fd' else 0))`.
         (DK charges opponent ST return TDs against PA; FD excludes them.
         Both deduct 6, not 7, per opponent defensive TD so the PAT remains
         charged to special teams.)
   - Showdown roles:
       * CPT (DK) / MVP (FD) score exact 1.5x `flex_actual_fpts`. Both rows are
         preserved (never collapsed).

Validation Gate CLI:
    python scripts/nfl_actual_scoring.py --validate
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
OUTPUT_DIR = REPO_ROOT / "output"
ARCHIVE_DIR = DATA_DIR / "final_projections_archive"
CONTEST_RESULTS_DIR = DATA_DIR / "contest_results"
SCRIPTS_DIR = Path(__file__).resolve().parent

sys.path.insert(0, str(SCRIPTS_DIR))
import scoring_rules  # noqa: E402
from fit_dst_model import canonical_team, load_games, load_team_stats  # noqa: E402
from ingest_salaries import SITE_CONFIGS, normalize_name  # noqa: E402

OFFENSIVE_POSITIONS = {"QB", "RB", "WR", "TE", "FB", "OT", "OG", "G", "C", "OL", "T"}

# Confirmed 2026 contest-results filename mismatches -> canonical slate_id
SLATE_ID_ALIASES = {
    "dk_classic_wk11_main_22Nov2026": "dk_classic_wk11_main_17Nov2026",
    "fd_classic_wk11_main_22Nov2026": "fd_classic_wk11_main_17Nov2026",
    "dk_showdown_wk9_CHI_TB_08Nov2026": "dk_showdown_wk9_TB_CHI_08Nov2026",
    "dk_showdown_wkl11_MIN_SF_22Nov2026": "dk_showdown_wk11_MIN_SF_22Nov2026",
}

CONTEST_VARIANT_SUFFIXES = ("_mme", "_se3max")
CONTEST_FILE_RE = re.compile(
    r"^(dk|fd)_(classic|showdown)_wkl?(\d+)_(.+?)_(\d{2}[A-Za-z]{3}\d{4})(?:_(mme|se3max))?_full\.csv$"
)
FD_NAME_ID_RE = re.compile(r"\s*\(\d+-\d+\)\s*$")


# ---------------------------------------------------------------------------
# Data loading / caching
# ---------------------------------------------------------------------------

def load_season_tables(season: int) -> dict[str, pd.DataFrame]:
    """Load and cache weekly_stats, team_stats, and completed games for a season."""
    ws_path = DATA_DIR / f"weekly_stats_{season}.parquet"
    if not ws_path.exists():
        raise FileNotFoundError(
            f"{ws_path} not found. Run scripts/ingest_historical.py --season {season} first."
        )
    ws = pd.read_parquet(ws_path, engine="pyarrow")
    if "season_type" in ws.columns:
        ws = ws[ws["season_type"] == "REG"].copy()
    ws["player_id"] = ws["player_id"].astype(str).str.strip()
    ws["canon_team"] = canonical_team(ws["team"])

    ts = load_team_stats([season]).copy()
    if "season_type" in ts.columns:
        ts = ts[ts["season_type"] == "REG"].copy()
    if "team" in ts.columns:
        ts["team"] = canonical_team(ts["team"])
    if "opponent_team" in ts.columns:
        ts["opponent_team"] = canonical_team(ts["opponent_team"])

    try:
        games = load_games([season]).copy()
    except FileNotFoundError:
        sched_path = DATA_DIR / f"schedules_{season}.parquet"
        if not sched_path.exists():
            raise
        games = pd.read_parquet(sched_path, engine="pyarrow")
        games = games[games["season"] == season].copy()
        if "game_type" in games.columns:
            games = games[games["game_type"] == "REG"].copy()
        games["home_team"] = canonical_team(games["home_team"])
        games["away_team"] = canonical_team(games["away_team"])

    # Precompute offensive fumble recovery TDs per (week, team) so DST only gets defensive FR TDs
    off_mask = ws["position"].astype(str).str.upper().isin(OFFENSIVE_POSITIONS)
    fr_col = pd.to_numeric(ws.get("fumble_recovery_tds", 0), errors="coerce").fillna(0.0)
    off_fr_td = (
        ws.assign(_fr_td=fr_col)
        .loc[off_mask]
        .groupby(["week", "canon_team"], as_index=False)["_fr_td"]
        .sum()
        .rename(columns={"canon_team": "team", "_fr_td": "off_fr_td"})
    )

    return {
        "season": season,
        "weekly_stats": ws,
        "team_stats": ts,
        "games": games,
        "off_fr_td": off_fr_td,
    }


def _get_tables(season: int, stats_cache: dict[int, dict[str, pd.DataFrame]] | None) -> dict[str, pd.DataFrame]:
    if stats_cache is None:
        return load_season_tables(season)
    if season not in stats_cache:
        stats_cache[season] = load_season_tables(season)
    return stats_cache[season]


# ---------------------------------------------------------------------------
# Exact per-category box-score scoring
# ---------------------------------------------------------------------------

def compute_skill_and_kicker_scores(ws_df: pd.DataFrame, site: str) -> pd.DataFrame:
    """Compute exact offense & kicker actual FPTS for every row in `ws_df`.

    Returns DataFrame with columns:
      week, player_id, canon_team, ws_position, off_fpts, k_fpts
    """
    if ws_df.empty:
        return pd.DataFrame(columns=["week", "player_id", "canon_team", "ws_position", "off_fpts", "k_fpts"])

    sl = scoring_rules.statline_from_nflverse(ws_df)
    if "fumbles_lost_total" in ws_df.columns:
        fum_tot = pd.to_numeric(ws_df["fumbles_lost_total"], errors="coerce")
        sl["fumbles_lost"] = fum_tot.fillna(sl["fumbles_lost"])

    off_pts = scoring_rules.score_statline(sl, site).astype(float)

    def _num_col(name: str) -> np.ndarray:
        if name not in ws_df.columns:
            return np.zeros(len(ws_df), dtype=float)
        return pd.to_numeric(ws_df[name], errors="coerce").fillna(0.0).to_numpy(dtype=float)

    k_comp = pd.DataFrame({
        "made_0_39": _num_col("fg_made_0_19") + _num_col("fg_made_20_29") + _num_col("fg_made_30_39"),
        "made_40_49": _num_col("fg_made_40_49"),
        "made_50p": _num_col("fg_made_50_59") + _num_col("fg_made_60_"),
        "pat_made": _num_col("pat_made"),
    })
    k_pts = scoring_rules.score_kicker(k_comp, site).astype(float)

    return pd.DataFrame({
        "week": ws_df["week"].to_numpy(),
        "player_id": ws_df["player_id"].astype(str).str.strip().to_numpy(),
        "canon_team": ws_df["canon_team"].to_numpy() if "canon_team" in ws_df.columns else canonical_team(ws_df["team"]).to_numpy(),
        "ws_position": ws_df["position"].fillna("").astype(str).str.upper().to_numpy(),
        "off_fpts": off_pts,
        "k_fpts": k_pts,
    })


def compute_dst_scores(
    ts_df: pd.DataFrame,
    games_df: pd.DataFrame,
    off_fr_td_df: pd.DataFrame,
    site: str,
) -> pd.DataFrame:
    """Compute exact DST/D actual FPTS for every completed team-week.

    Returns DataFrame with columns: week, team, actual_fpts
    """
    sched_rows = []
    for g in games_df.itertuples():
        if pd.isna(g.home_score) or pd.isna(g.away_score):
            continue
        sched_rows.append({"week": g.week, "team": g.home_team, "opp_score": float(g.away_score)})
        sched_rows.append({"week": g.week, "team": g.away_team, "opp_score": float(g.home_score)})
    if not sched_rows or ts_df.empty:
        return pd.DataFrame(columns=["week", "team", "actual_fpts"])

    sched = pd.DataFrame(sched_rows)
    t2 = ts_df.merge(off_fr_td_df, on=["week", "team"], how="left")
    t2["off_fr_td"] = pd.to_numeric(t2["off_fr_td"], errors="coerce").fillna(0.0)
    raw_fr_td = pd.to_numeric(t2.get("fumble_recovery_tds", 0.0), errors="coerce").fillna(0.0)
    t2["def_fr_td"] = (raw_fr_td - t2["off_fr_td"]).clip(lower=0.0)
    t2["total_def_td"] = pd.to_numeric(t2.get("def_tds", 0.0), errors="coerce").fillna(0.0) + t2["def_fr_td"]

    opp_needed = [
        "fg_blocked", "pat_blocked", "pt_blocked", "total_def_td",
        "special_teams_tds", "def_safeties", "def_2pt_made",
        "sacks_suffered", "fumbles_lost_total",
    ]
    present_opp = [c for c in opp_needed if c in t2.columns]
    opp_frame = t2[["week", "team"] + present_opp].copy()
    opp_frame.columns = ["week", "opponent_team"] + ["o_" + c for c in present_opp]

    d = t2.merge(sched, on=["week", "team"], how="inner").merge(opp_frame, on=["week", "opponent_team"], how="left")
    if d.empty:
        return pd.DataFrame(columns=["week", "team", "actual_fpts"])

    def _dcol(name: str) -> np.ndarray:
        if name not in d.columns:
            return np.zeros(len(d), dtype=float)
        return pd.to_numeric(d[name], errors="coerce").fillna(0.0).to_numpy(dtype=float)

    pa_deduct = (
        6.0 * _dcol("o_total_def_td")
        + 2.0 * _dcol("o_def_safeties")
        + 2.0 * _dcol("o_def_2pt_made")
    )
    if site == "fd":
        # FD excludes opponent special-teams return TDs from DST PA; DK includes them
        pa_deduct = pa_deduct + 6.0 * _dcol("o_special_teams_tds")

    points_allowed = np.clip(_dcol("opp_score") - pa_deduct, 0.0, None)
    blocked_kick = _dcol("o_fg_blocked") + _dcol("o_pat_blocked") + _dcol("o_pt_blocked")
    sacks = np.maximum(_dcol("def_sacks"), _dcol("o_sacks_suffered"))
    frec_opp = _dcol("fumble_recovery_opp")
    frec = np.maximum(frec_opp, _dcol("o_fumbles_lost_total")) if site == "fd" else frec_opp

    comp = pd.DataFrame({
        "points_allowed": points_allowed,
        "sack": sacks,
        "interception": _dcol("def_interceptions"),
        "fumble_recovery": frec,
        "safety": _dcol("def_safeties"),
        "def_td": _dcol("total_def_td"),
        "st_td": _dcol("special_teams_tds"),
        "blocked_kick": blocked_kick,
        "two_pt_return": _dcol("def_2pt_made"),
    })
    pts = scoring_rules.score_dst(comp, site).astype(float)
    return pd.DataFrame({"week": d["week"].to_numpy(), "team": d["team"].to_numpy(), "actual_fpts": pts})


# ---------------------------------------------------------------------------
# Completeness guard & slate scoring
# ---------------------------------------------------------------------------

def _slate_teams(proj_df: pd.DataFrame) -> set[str]:
    if "team" not in proj_df.columns or proj_df.empty:
        return set()
    return {t for t in canonical_team(proj_df["team"]).dropna().astype(str).str.strip().unique() if t}


def check_slate_completeness(
    proj_df: pd.DataFrame,
    season: int,
    week: int,
    stats_cache: dict[int, dict[str, pd.DataFrame]] | None = None,
    min_team_coverage: float = 0.85,
) -> tuple[bool, float, int, int, str]:
    """Return (is_complete, coverage, matched_teams, total_teams, detail).

    Verifies that at least `min_team_coverage` of the slate's teams have
    completed final scores in `games`, rows in `weekly_stats`, and (if DST is
    present in the pool) rows in `team_stats` for `(season, week)`.
    """
    tables = _get_tables(season, stats_cache)
    teams = _slate_teams(proj_df)
    total = len(teams)
    if total == 0:
        return False, 0.0, 0, 0, "no teams found in projections"

    g_w = tables["games"]
    g_w = g_w[(g_w["week"] == week) & g_w["home_score"].notna() & g_w["away_score"].notna()]
    done_game_teams = set(g_w["home_team"]).union(set(g_w["away_team"]))

    ws_w = tables["weekly_stats"]
    ws_teams = set(ws_w.loc[ws_w["week"] == week, "canon_team"].dropna().unique())

    ts_w = tables["team_stats"]
    ts_teams = set(ts_w.loc[ts_w["week"] == week, "team"].dropna().unique())

    has_dst = False
    if "position" in proj_df.columns:
        pos_upper = proj_df["position"].fillna("").astype(str).str.upper()
        has_dst = pos_upper.isin({"DST", "D", "DEF"}).any()

    ready_teams = teams & done_game_teams & ws_teams
    if has_dst:
        ready_teams = ready_teams & ts_teams

    matched = len(ready_teams)
    cov = matched / total
    missing = sorted(teams - ready_teams)
    detail = f"{matched}/{total} teams ({cov:.0%})"
    if missing:
        detail += f" missing={missing[:6]}{'...' if len(missing) > 6 else ''}"
    return (cov >= min_team_coverage), cov, matched, total, detail


def score_slate_projections(
    proj_df: pd.DataFrame,
    season: int,
    week: int,
    site: str,
    stats_cache: dict[int, dict[str, pd.DataFrame]] | None = None,
) -> pd.DataFrame:
    """Attach `played`, `flex_actual_fpts`, and `actual_fpts` to `proj_df`.

    For Showdown slates, CPT (DK) / MVP (FD) rows receive exact 1.5x scaling
    of `flex_actual_fpts` and both CPT/MVP and FLEX rows are preserved.
    """
    tables = _get_tables(season, stats_cache)
    teams = _slate_teams(proj_df)

    df = proj_df.copy()
    df["player_id"] = df["player_id"].astype(str).str.strip()
    df["canon_team"] = canonical_team(df["team"])
    if "roster_role" in df.columns:
        df["roster_role"] = df["roster_role"].fillna("").astype(str).str.strip()
    else:
        df["roster_role"] = ""
    if "slate_format" not in df.columns:
        df["slate_format"] = "classic"
    else:
        df["slate_format"] = df["slate_format"].fillna("classic").astype(str).str.strip().str.lower()

    def_vals = SITE_CONFIGS[site]["defense_position_values"]
    pos_upper = df["position"].fillna("").astype(str).str.upper()
    is_dst = pos_upper.isin(def_vals)

    # Filter season stats strictly to (week, slate teams)
    ws_w = tables["weekly_stats"]
    ws_w = ws_w[(ws_w["week"] == week) & (ws_w["canon_team"].isin(teams))]
    sk_scores = compute_skill_and_kicker_scores(ws_w, site)
    # One row per player_id in a week (guard against any upstream dup)
    sk_scores = sk_scores.drop_duplicates(subset=["player_id"], keep="first")

    ts_w = tables["team_stats"]
    ts_w = ts_w[(ts_w["week"] == week) & (ts_w["team"].isin(teams))]
    g_w = tables["games"]
    g_w = g_w[g_w["week"] == week]
    off_fr_w = tables["off_fr_td"]
    off_fr_w = off_fr_w[off_fr_w["week"] == week]
    dst_scores = compute_dst_scores(ts_w, g_w, off_fr_w, site)
    dst_scores = dst_scores.drop_duplicates(subset=["team"], keep="first")

    # Join skill/kicker rows
    sk_part = df[~is_dst].copy()
    if not sk_part.empty:
        sk_part = sk_part.merge(
            sk_scores[["player_id", "ws_position", "off_fpts", "k_fpts"]],
            on="player_id",
            how="left",
        )
        sk_part["played"] = sk_part["off_fpts"].notna()
        is_k = (
            (sk_part["position"].fillna("").astype(str).str.upper() == "K")
            | (sk_part["ws_position"].fillna("") == "K")
        )
        sk_part["flex_actual_fpts"] = np.where(
            is_k,
            sk_part["k_fpts"].fillna(0.0),
            sk_part["off_fpts"].fillna(0.0),
        )
        sk_part = sk_part.drop(columns=["ws_position", "off_fpts", "k_fpts"])

    # Join DST rows
    dst_part = df[is_dst].copy()
    if not dst_part.empty:
        dst_part = dst_part.merge(
            dst_scores[["team", "actual_fpts"]].rename(columns={"team": "_dst_team", "actual_fpts": "_dst_fpts"}),
            left_on="canon_team",
            right_on="_dst_team",
            how="left",
        )
        dst_part["played"] = dst_part["_dst_fpts"].notna()
        dst_part["flex_actual_fpts"] = dst_part["_dst_fpts"].fillna(0.0)
        dst_part = dst_part.drop(columns=["_dst_team", "_dst_fpts"])

    parts = [p for p in (sk_part, dst_part) if not p.empty]
    out = pd.concat(parts, ignore_index=True) if parts else df.iloc[0:0].copy()

    # Apply Showdown 1.5x Captain/MVP multiplier
    if not out.empty:
        cap_role = SITE_CONFIGS[site]["showdown"]["captain_role_value"]
        is_cap = (out["slate_format"] == "showdown") & (out["roster_role"] == cap_role)
        out["actual_fpts"] = np.where(is_cap, out["flex_actual_fpts"] * 1.5, out["flex_actual_fpts"])
    return out


# ---------------------------------------------------------------------------
# Validation gate against ALL real contest exports
# ---------------------------------------------------------------------------

def _canonical_contest_sid(stem: str) -> str:
    for suffix in CONTEST_VARIANT_SUFFIXES:
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    return SLATE_ID_ALIASES.get(stem, stem)


def _find_projection_file(site: str, sid: str) -> Path | None:
    arch = ARCHIVE_DIR / f"{site}_{sid}.csv"
    if arch.exists():
        return arch
    out = OUTPUT_DIR / f"final_projections_{site}_{sid}.csv"
    if out.exists():
        return out
    return None


def validate_against_contest_results(season: int = 2026) -> int:
    """Validate calculator against every *_full.csv in data/contest_results/."""
    stats_cache: dict[int, dict[str, pd.DataFrame]] = {}
    stats_cache[season] = load_season_tables(season)

    cands: dict[str, tuple[int, Path, str, str, int]] = {}
    for f in sorted(CONTEST_RESULTS_DIR.rglob("*_full.csv")):
        m = CONTEST_FILE_RE.match(f.name)
        if not m:
            continue
        site, fmt, wk_s, label, dt_s, var = m.groups()
        if not dt_s.endswith(str(season)):
            continue
        raw_stem = f.name[: -len("_full.csv")]
        sid = _canonical_contest_sid(raw_stem)
        rank = {None: 0, "se3max": 1, "mme": 2}[var]
        if sid not in cands or rank < cands[sid][0]:
            cands[sid] = (rank, f, site, fmt, int(wk_s))

    all_diffs = []
    missing_proj = []
    for sid, (_, f, site, fmt, week) in sorted(cands.items()):
        proj_path = _find_projection_file(site, sid)
        if proj_path is None:
            missing_proj.append((f.name, sid))
            continue

        proj = pd.read_csv(proj_path, dtype={"player_id": str}, low_memory=False)
        scored = score_slate_projections(proj, season, week, site, stats_cache=stats_cache)
        scored["k"] = scored["player_name"].map(normalize_name)
        scored["role"] = scored["roster_role"].fillna("") if fmt == "showdown" else ""
        if fmt != "showdown":
            scored = scored.drop_duplicates(subset=["k"], keep="first")

        cr = pd.read_csv(f, encoding="utf-8-sig", low_memory=False)
        t = cr[["Player", "Roster Position", "FPTS"]].dropna(subset=["Player", "FPTS"]).copy()
        t["clean_name"] = t["Player"].astype(str).str.replace(FD_NAME_ID_RE, "", regex=True).str.strip()
        t["k"] = t["clean_name"].map(normalize_name)
        if fmt == "classic":
            g = t.groupby("k", as_index=False).agg(player=("clean_name", "first"), fpts=("FPTS", "first"))
            g["role"] = ""
        else:
            g = t.groupby(["k", "Roster Position"], as_index=False).agg(
                player=("clean_name", "first"), fpts=("FPTS", "first")
            ).rename(columns={"Roster Position": "role"})

        j = g.merge(
            scored[["k", "role", "player_id", "player_name", "position", "team", "actual_fpts"]],
            on=["k", "role"],
            how="inner",
        )
        j["diff"] = j["actual_fpts"] - j["fpts"]
        j["site"] = site
        j["fmt"] = fmt
        j["week"] = week
        j["sid"] = sid
        all_diffs.append(j)

    if not all_diffs:
        print(f"No contest exports matched for season {season}.")
        return 1

    res = pd.concat(all_diffs, ignore_index=True)
    print(f"Validated box-score scoring across {len(all_diffs)} real {season} contest slates ({len(res)} player-rows).")
    if missing_proj:
        print(f"Missing projection files ({len(missing_proj)}): {missing_proj}")

    def _cat(pos: str) -> str:
        p = str(pos).upper()
        if p in ("DST", "D", "DEF"):
            return "DST"
        if p == "K":
            return "K"
        return "OFF"

    res["cat"] = res["position"].map(_cat)
    gate_ok = True
    print()
    for (site, fmt, cat), grp in res.groupby(["site", "fmt", "cat"]):
        exact = float((grp["diff"].abs() <= 0.05).mean())
        mae = float(grp["diff"].abs().mean())
        bias = float(grp["diff"].mean())
        mx = float(grp["diff"].abs().max())
        print(
            f"  {site} {fmt:8s} {cat:3s}: n={len(grp):5d}, "
            f"exact(<=0.05)={exact * 100:6.2f}%, MAE={mae:.4f}, bias={bias:+.4f}, max_abs={mx:.2f}"
        )
        if cat in ("OFF", "K") and exact < 0.99:
            gate_ok = False

    bad = res[res["diff"].abs() > 0.05]
    print(f"\nRows with |diff| > 0.05: {len(bad)} / {len(res)}")
    if not bad.empty:
        print(bad[["site", "fmt", "week", "sid", "player_name", "position", "team", "role", "fpts", "actual_fpts", "diff"]].to_string(index=False))

    if not gate_ok:
        print("\nVALIDATION GATE FAILED: offense/kicker exact rate < 99%.", file=sys.stderr)
        return 1
    print("\nVALIDATION GATE PASSED.")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Exact DK/FD NFL box-score fantasy point calculator.")
    ap.add_argument("--validate", action="store_true", help="Cross-check against all contest exports in data/contest_results/.")
    ap.add_argument("--season", type=int, default=2026, help="NFL season year to validate (default: 2026).")
    args = ap.parse_args()
    if args.validate:
        raise SystemExit(validate_against_contest_results(season=args.season))
    ap.print_help()


if __name__ == "__main__":
    main()
