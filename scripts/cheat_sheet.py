"""
cheat_sheet.py  (clean v7, 2026-12-11; v3 behavior preserved behind TIERED_LISTS=False / --no-tiers)
==================================================================================================

Weekly "top plays" cheat sheet for classic slates (DK/FD), tuned for Single Entry GPPs and
3x/5x/10x multipliers. Builds price-tiered lists per position (QB 6 / RB 15 / WR 20 / TE 10 /
DST 6; --no-tiers uses flat top 5/10/15/5/5 + Value Candidate rows) with plain-English rationales,
color-coded tag chips, within-tier 1-10 confidence grades, and slate-fitted pts-vs-price.

Design cleanup vs prior versions (eliminating double-counting & stale model layers):
  1. Non-redundant composite_score (per position pool):
       Skill: ceiling_value (statline_p90 / $1K, 1.25), value (final_projection / $1K, 1.00),
              ceiling (statline_p90, 0.50), leverage (z(ceiling_value) - 0.5*z(own), 0.30).
       DST:   value (1.00), ceiling_value (1.00), matchup (0.75), game_env (0.75), leverage (0.25).
     - statline_p10 (floor) removed: it largely mirrored projection/salary and anti-correlated
       with GPP/multiplier upside.
     - usage & skill game_env removed from composite_score: already baked into final_projection
       and represented once in Role Security / env_tier.
     - Zero-variance columns (e.g. neutralized skill matchup_factor == 1.0) are skipped instead
       of inflating weight_sum.
  2. Clean quality score Q (for ranking & confidence):
       Q = 0.80 * _strength (composite_score pct within startable) + 0.20 * role (_rs_q)
     - env weight 0: implied_total is already in final_projection, p90 and DST game_env.
     - Composite z-scores are anchored to the startable pool (zscore_ref) so sub-threshold
       bench players don't distort leverage/composite.
     - _rs_q excludes the step-up stability penalty (kept in display _rs for role tier/badges),
       so injury step-ups aren't docked in Q or cut from the main list (gate is _rs_q >= 45).
     - When a sims readout exists for the slate (output/ui_requests, see cheat_sheet_sim.py),
       _strength = 0.65 * model + 0.35 * per-position pct-rank of the sim top-1% rate.
       DFS_CHEAT_SIM=0 turns this off.
     - CONF_W_MATCHUP (0.05) and CONF_W_HISTORY (0.07) removed: display DVP hurt projection
       accuracy when tested, and penalizing projection > season_avg + 3 double-punished step-up
       and breakout plays.
     - DST _setup_score drops the duplicate opp_implied_total points (already in composite_score
       and env), keeping pass-rush/INT/game-script/injury/weather facts cleanly separated.
  3. Unified DK/FD grading:
     - Removed the 58-coefficient historical logistic regression (GRADE_FROM_HIT_PROB). Both DK
       and FD now grade `confidence` = `confidence_abs` (absolute Q scaled over CONF_Q_LO..HI
       = 0.30..0.93); the within-tier percentile override was removed. `pts_vs_price` stays active.
  4. Bonus & Role Security fixes:
     - Value Pick and Leverage Pick bonus pools are gated to startable players.
     - Step-up share adjustment uses max(share_score, 0.5) so featured players aren't downgraded.
     - `matchup_tier` in the CSV matches the v5 depth-tier split when available.

Usage:
    python3 scripts/cheat_sheet.py --site dk --season 2026 --week 8 --slate-id dk_classic_wk7_main_25Oct2026
    python3 scripts/cheat_sheet.py --site fd --season 2026 --week 8 --slate-id fd_classic_wk7_main_25Oct2026

Output:
    output/cheat_sheet_{site}_{slate_id}.csv
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from cheat_sheet_sim import load_sim_optimal_pct  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "output"
DATA_DIR = REPO_ROOT / "data"

DEFENSE_POSITION_LABELS = {"DST", "D", "DEF"}

# ---- List sizing & price tiers ----------------------------------------------
TOP_N_BY_POSITION = {"QB": 5, "RB": 10, "WR": 15, "TE": 5, "DST": 5}  # --no-tiers

TIERED_LISTS = True
LIST_SIZE = {"QB": 6, "RB": 15, "WR": 20, "TE": 10, "DST": 6}
PRICE_TIERS = {
    "dk": {"QB": (6800, 5800), "RB": (7000, 5800), "WR": (7000, 5500), "TE": (5500, 4000), "DST": (3300, None)},
    "fd": {"QB": (8400, 7600), "RB": (8100, 6800), "WR": (7900, 6700), "TE": (6700, 5300), "DST": (4500, None)},
}
TIER_ORDER = ("Premium", "Mid", "Value")
TIER_MIN = {
    "QB": {"Premium": 0, "Mid": 0, "Value": 1},
    "RB": {"Premium": 3, "Mid": 3, "Value": 3},
    "WR": {"Premium": 4, "Mid": 4, "Value": 4},
    "TE": {"Premium": 1, "Mid": 2, "Value": 2},
    "DST": {"Premium": 1, "Value": 2},
}
TIER_MAX = {
    "QB": {"Premium": 6, "Mid": 6, "Value": 6},
    "RB": {"Premium": 7, "Mid": 7, "Value": 6},
    "WR": {"Premium": 9, "Mid": 9, "Value": 8},
    "TE": {"Premium": 3, "Mid": 5, "Value": 5},
    "DST": {"Premium": 4, "Value": 5},
}
VALUE_TIER_PTSK_PCTILE = 0.75
DEPTH_TIER_POSITIONS = {"WR", "TE"}

# ---- Composite factor weights (non-redundant; tuned for SE GPP / multipliers)
SKILL_FACTOR_WEIGHTS = {
    "ceiling_value": 1.25,
    "value": 1.00,
    "ceiling": 0.50,
    "leverage": 0.30,
}
DST_FACTOR_WEIGHTS = {
    "value": 1.00,
    "ceiling_value": 1.00,
    "matchup": 0.75,
    "game_env": 0.75,
    "leverage": 0.25,
}
LEVERAGE_OWN_PENALTY = 0.50
GPP_LEVERAGE_CHIP_MAX_OWN = 12.0
GPP_LEVERAGE_CHIP_MIN_Z = 0.75

VALUE_CANDIDATE_POSITIONS = {"RB", "WR", "TE"}
VALUE_CANDIDATE_TOP_N = 5

# ---- Matchup & game environment tiers ---------------------------------------
MATCHUP_CUTS = [(1.15, "smash spot"), (1.05, "favorable"), (0.95, "neutral"), (0.85, "below average")]
DST_MATCHUP_CUTS = [(1.30, "smash spot"), (1.10, "favorable"), (0.90, "neutral"), (0.75, "below average")]

GAME_ENV_MARGIN = 2.0
GAME_ENV_STRONG = 5.0
ENV_NAMES_SKILL = ["elite", "plus", "middling", "low-scoring", "bottom-tier"]
ENV_NAMES_DST = ["elite", "plus", "middling", "tough", "brutal"]
SPREAD_PICKEM = 0.5
HISTORY_DIFF_MARGIN = 3.0

# ---- Role security & bust risk ----------------------------------------------
VOL_BARS = {"QB": (28.0, 36.0), "RB": (8.0, 18.0), "WR": (4.0, 8.5), "TE": (3.8, 7.8)}
SHARE_BARS = {"RB": (0.30, 0.75), "WR": (0.12, 0.26), "TE": (0.12, 0.24)}
SNAP_BARS = {"QB": (0.50, 0.95), "RB": (0.35, 0.75), "WR": (0.55, 0.85), "TE": (0.55, 0.85)}
W_VOL, W_SHARE, W_SNAP, W_STAB = 0.30, 0.20, 0.20, 0.30
RS_TIERS = [(85.0, "locked-in role"), (65.0, "solid role"), (45.0, "partial role")]
STEPUP_UNPROVEN_FRAC = 0.25
STEPUP_COUNT_FRAC = 0.10
STEPUP_USAGE_FROM_ENGINE = True
SOLE_TEAMMATE_MIN_PROJ = 5.0
STEPUP_UNPROVEN_T_SOLE = 0.15

W_RS_IN_RISK, W_CONS_IN_RISK = 0.65, 0.35
DUD_FRAC = 0.5
DUD_SHRINK_K = 4
DUD_RATE_FLOOR_CAP = 0.5
RISK_TIERS = [(30.0, "low bust risk"), (42.0, "moderate bust risk"), (55.0, "elevated bust risk")]
DEFAULT_POS_DUD_RATE = {"QB": 0.066, "RB": 0.206, "WR": 0.225, "TE": 0.277}

# ---- Quality / confidence / grading -----------------------------------------
STARTABLE_MIN_PROJ = {"QB": 12.0, "RB": 5.0, "WR": 5.0, "TE": 4.0, "DST": 0.0}
CONF_W_STRENGTH = 0.80
CONF_W_ROLE = 0.20
CONF_W_ENV = 0.00  # implied_total is already baked into final_projection, p90, and DST game_env
CONF_Q_LO, CONF_Q_HI = 0.30, 0.93
RS_MAIN_LIST_MIN = 45.0
SIM_STRENGTH_W = 0.35  # weight of sim top-1% rate pct-rank in _strength (0 = model only)
ENV_SCORE = {
    "elite": 1.0, "plus": 0.75, "middling": 0.5,
    "low-scoring": 0.25, "tough": 0.25, "bottom-tier": 0.0, "brutal": 0.0,
}

# ---- Risk badges ------------------------------------------------------------
SOLID_VALUE_MIN_RS = 65.0
DART_MAX_RS = 45.0
FRAGILE_CHALK_OWN = 15.0
FRAGILE_CHALK_RS = 65.0

# ---- DST setup --------------------------------------------------------------
DST_TYPICAL_MISS = 4.3
DST_SETUP_TIERS = [(3, "strong"), (1, "good"), (0, "neutral")]
SACK_HIGH_MULT, SACK_LOW_MULT = 1.12, 0.87
INT_HIGH_MULT, INT_LOW_MULT = 0.97, 0.77
DROPBACKS_HIGH = 38.4
LOW_TOTAL, HIGH_TOTAL = 41.0, 49.0
SPREAD_BIG = 6.0
OPP_OUT_MIN_PPG, OPP_OUT_MIN_GAMES = 10.0, 3


def canonical_position(pos: str) -> str:
    p = str(pos).strip().upper()
    return "DST" if p in DEFENSE_POSITION_LABELS else p


def _is_num(x) -> bool:
    try:
        return x is not None and not pd.isna(x)
    except (TypeError, ValueError):
        return False


def _num(row, col, default=np.nan):
    v = row.get(col, default) if hasattr(row, "get") else default
    return float(v) if _is_num(v) else default


def lin(x, lo, hi) -> float:
    if not _is_num(x):
        return 0.0
    return float(np.clip((x - lo) / (hi - lo), 0.0, 1.0))


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


# =============================================================================
# Loaders (degrade cleanly to empty + stderr NOTE, never crash)
# =============================================================================

def read_final_projections(site: str, slate_id: str) -> pd.DataFrame:
    """Unfiltered final_projections (includes zeroed/OUT rows)."""
    path = OUTPUT_DIR / f"final_projections_{site}_{slate_id}.csv"
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Run build_projections_statline.py --site "
            f"{site} --slate-id {slate_id} first."
        )
    df = pd.read_csv(path, dtype={"player_id": str})
    required = {
        "player_id", "player_name", "position", "team", "opponent", "salary",
        "final_projection", "estimated_ownership_pct", "statline_p10",
        "statline_p90", "matchup_factor", "implied_total",
        "proj_pass_att", "proj_rush_att", "proj_targets",
    }
    missing = required - set(df.columns)
    if missing:
        raise SystemExit(
            f"{path} is missing expected columns: {sorted(missing)}. "
            f"build_projections_statline.py's output schema may have "
            f"changed -- update this script's read_final_projections()."
        )
    df["position"] = df["position"].apply(canonical_position)
    return df


def load_final_projections(site: str, slate_id: str) -> pd.DataFrame:
    df = read_final_projections(site, slate_id)
    return df[df["final_projection"] > 0].copy()


def load_display_matchup_factors(site: str, season: int, week: int) -> dict:
    """Display-only defense-vs-position ratio. Missing file degrades to neutral (1.0)."""
    path = OUTPUT_DIR / f"matchup_factors_{site}_{season}_{week}.csv"
    if not path.exists():
        print(
            f"NOTE: {path} not found -- rationale matchup clause will read "
            f"neutral (1.0) for every skill-position player.",
            file=sys.stderr,
        )
        return {}
    mf = pd.read_csv(path)
    return {(r["team"], r["position"]): r["matchup_factor"] for _, r in mf.iterrows()}


def load_snap_recent(season: int, week: int) -> pd.DataFrame:
    path = DATA_DIR / f"snap_counts_{season}.parquet"
    cols = ["player_id", "week", "offense_snaps", "offense_pct"]
    try:
        s = pd.read_parquet(path)
        s = s[(s["week"] < week) & (s["offense_snaps"] > 0)]
        return s[cols].sort_values(["player_id", "week"]).reset_index(drop=True)
    except Exception as exc:  # noqa: BLE001
        print(
            f"NOTE: snap counts unavailable ({path.name}: {type(exc).__name__}) -- "
            f"usage bullets will read 'no snap data yet'.",
            file=sys.stderr,
        )
        return pd.DataFrame(columns=cols)


def load_game_log(season: int, week: int, snaps: pd.DataFrame) -> dict:
    """{player_id: (n_games, n_duds)} for weeks < `week`."""
    path = DATA_DIR / f"weekly_stats_{season}.parquet"
    try:
        ws = pd.read_parquet(path)
        if "season_type" in ws.columns:
            ws = ws[ws["season_type"] == "REG"]
        ws = ws[ws["week"] < week]
        if not snaps.empty:
            ws = ws[["player_id", "week", "fantasy_points_ppr"]]
            ws = snaps[["player_id", "week"]].merge(ws, on=["player_id", "week"], how="left")
            ws["fantasy_points_ppr"] = ws["fantasy_points_ppr"].fillna(0.0)
        else:
            vol = ws[["attempts", "carries", "targets"]].fillna(0).sum(axis=1)
            ws = ws[vol > 0]
        ws = ws.copy()
        ws["_pts"] = ws["fantasy_points_ppr"].astype(float)
        mean = ws.groupby("player_id")["_pts"].transform("mean")
        ws["_dud"] = (ws["_pts"] < DUD_FRAC * mean).astype(int)
        agg = ws.groupby("player_id").agg(n=("_pts", "count"), duds=("_dud", "sum"))
        return {pid: (int(r.n), int(r.duds)) for pid, r in agg.iterrows()}
    except Exception as exc:  # noqa: BLE001
        print(
            f"NOTE: weekly game log unavailable ({path.name}: {type(exc).__name__}) -- "
            f"dud-rate falls back to the position rate.",
            file=sys.stderr,
        )
        return {}


def load_rookie_ids(season: int) -> set:
    path = DATA_DIR / f"weekly_rosters_{season}.parquet"
    try:
        r = pd.read_parquet(path, columns=["gsis_id", "years_exp", "week"])
        last = r.sort_values("week").drop_duplicates("gsis_id", keep="last")
        return set(last.loc[last["years_exp"] == 0, "gsis_id"].dropna().astype(str))
    except Exception as exc:  # noqa: BLE001
        print(
            f"NOTE: rosters unavailable ({path.name}: {type(exc).__name__}) -- "
            f"rookie-QB clause skipped.",
            file=sys.stderr,
        )
        return set()


def load_weather(season: int, week: int) -> dict:
    path = DATA_DIR / f"weather_{season}_wk{week}.csv"
    try:
        w = pd.read_csv(path)
        return {r["team"]: r for _, r in w.drop_duplicates("team").iterrows()}
    except Exception as exc:  # noqa: BLE001
        print(
            f"NOTE: weather unavailable ({path.name}: {type(exc).__name__}) -- "
            f"weather clause skipped.",
            file=sys.stderr,
        )
        return {}


def load_dst_typical_miss() -> float:
    try:
        with open(DATA_DIR / "dst_recal_v2.json") as fh:
            d = json.load(fh)
        return float(d["heldout_loso_2021_25"]["v2"]["MAE"])
    except Exception:  # noqa: BLE001
        return DST_TYPICAL_MISS


def load_dst_features(season: int, week: int, dst_rows: pd.DataFrame, team_implied_total: dict,
                      team_ou: dict) -> dict:
    try:
        _here = str(Path(__file__).resolve().parent)
        if _here not in sys.path:
            sys.path.insert(0, _here)
        import dst_model
        veg = pd.DataFrame({
            "team": dst_rows["team"],
            "opponent": dst_rows["opponent"],
            "implied_total": dst_rows["team"].map(team_implied_total),
            "over_under": dst_rows["team"].map(team_ou),
        })
        model = dst_model.load_model()
        feat = dst_model.build_features(
            season, week, list(dst_rows["team"]), veg, model,
            games=pd.read_parquet(DATA_DIR / "games.parquet"),
            opponent_map=dict(zip(dst_rows["team"], dst_rows["opponent"])),
        ).set_index("team")
        return {
            "feat": feat,
            "lg_sack": model["league_means"]["sacks"] / model["league_means"]["dropbacks"],
            "lg_int": model["int_rate"]["league_int_rate"],
        }
    except Exception as exc:  # noqa: BLE001
        print(
            f"NOTE: dst_model features unavailable ({type(exc).__name__}: {exc}) -- "
            f"DST sack/INT/dropback clauses skipped.",
            file=sys.stderr,
        )
        return {}


def load_split_matchup_factors(site: str, season: int, week: int) -> dict:
    """{(team, tier): matchup_factor} for WR1 / WR2_3 / TE1 / TE2_3 / RB_rush / RB_rec."""
    try:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from projections_matchup_showdown import build_matchup_factors_showdown
        mf = build_matchup_factors_showdown(site, season, week)
    except Exception as exc:  # noqa: BLE001
        print(
            f"NOTE: depth-tier matchup split unavailable ({type(exc).__name__}: {exc}) -- WR/TE/RB "
            f"matchup text falls back to the aggregate factor.",
            file=sys.stderr,
        )
        return {}
    return {(r["team"], r["tier"]): r["matchup_factor"] for _, r in mf.iterrows()}


# =============================================================================
# Scoring (non-redundant, ceiling-per-dollar aware)
# =============================================================================

def zscore(series: pd.Series) -> pd.Series:
    std = series.std(ddof=0)
    if not std or np.isnan(std):
        return pd.Series(0.0, index=series.index)
    return (series - series.mean()) / std


def zscore_ref(series: pd.Series, ref_mask: pd.Series) -> pd.Series:
    ref = series[ref_mask].dropna()
    if len(ref) < 3:
        return zscore(series)
    std = ref.std(ddof=0)
    if not std or np.isnan(std):
        return pd.Series(0.0, index=series.index)
    return (series - ref.mean()) / std


def usage_value(row: pd.Series) -> float:
    pos = row["position"]
    if pos == "QB":
        return row["proj_pass_att"]
    if pos == "RB":
        return row["proj_rush_att"] + row["proj_targets"]
    if pos in ("WR", "TE"):
        return row["proj_targets"]
    return np.nan


def score_position_group(group: pd.DataFrame, team_implied_total: dict) -> pd.DataFrame:
    g = group.copy()
    pos = g["position"].iloc[0]
    sal_k = g["salary"].replace(0, np.nan) / 1000.0
    ref_mask = g["final_projection"] >= STARTABLE_MIN_PROJ.get(pos, 0.0)
    if ref_mask.sum() < 3:
        ref_mask = pd.Series(True, index=g.index)

    g["_value_raw"] = g["final_projection"] / sal_k
    g["_ceiling_raw"] = g["statline_p90"]
    g["_ceiling_value_raw"] = g["statline_p90"] / sal_k
    g["_matchup_raw"] = g["matchup_factor"]
    g["_game_env_raw"] = -g["opponent"].map(team_implied_total) if pos == "DST" else g["implied_total"]
    g["_usage_raw"] = g.apply(usage_value, axis=1)
    g["_leverage_raw"] = (
        zscore_ref(g["_ceiling_value_raw"], ref_mask)
        - LEVERAGE_OWN_PENALTY * zscore_ref(g["estimated_ownership_pct"], ref_mask)
    )
    g["_team_pos_rank"] = g.groupby("team")["_usage_raw"].rank(ascending=False, method="first")

    factor_cols = {
        "value": "_value_raw",
        "ceiling_value": "_ceiling_value_raw",
        "ceiling": "_ceiling_raw",
        "matchup": "_matchup_raw",
        "game_env": "_game_env_raw",
        "leverage": "_leverage_raw",
    }
    weights = DST_FACTOR_WEIGHTS if pos == "DST" else SKILL_FACTOR_WEIGHTS

    weight_sum = pd.Series(0.0, index=g.index)
    composite = pd.Series(0.0, index=g.index)
    for factor, w in weights.items():
        col = factor_cols[factor]
        if g.loc[ref_mask, col].isna().all():
            continue
        std = g.loc[ref_mask, col].std(ddof=0)
        if not std or np.isnan(std):
            continue  # skip flat/neutralized signals instead of diluting weight_sum
        z = zscore_ref(g[col], ref_mask)
        composite += w * z
        weight_sum += w
        g[f"_z_{factor}"] = z

    if "_z_value" not in g.columns:
        g["_z_value"] = zscore_ref(g["_value_raw"], ref_mask)
    if "_z_leverage" not in g.columns:
        g["_z_leverage"] = zscore_ref(g["_leverage_raw"], ref_mask)

    g["composite_score"] = np.where(weight_sum > 0, composite / weight_sum, 0.0)
    g["composite_z"] = zscore_ref(g["composite_score"], ref_mask)
    return g


# =============================================================================
# Tiers
# =============================================================================

def _tier_from_cuts(x: float, cuts: list, last: str) -> str:
    for cut, name in cuts:
        if x >= cut:
            return name
    return last


def _matchup_tier(mf: float, is_dst: bool = False) -> str:
    return _tier_from_cuts(mf, DST_MATCHUP_CUTS if is_dst else MATCHUP_CUTS, "tough")


def env_tier(row: pd.Series, avg_implied_total: float, team_implied_total: dict) -> str:
    if row["position"] == "DST":
        opp = team_implied_total.get(row["opponent"])
        d = (avg_implied_total - opp) if _is_num(opp) else 0.0
        names = ENV_NAMES_DST
    else:
        d = row["implied_total"] - avg_implied_total
        names = ENV_NAMES_SKILL
    if d >= GAME_ENV_STRONG:
        return names[0]
    if d >= GAME_ENV_MARGIN:
        return names[1]
    if d > -GAME_ENV_MARGIN:
        return names[2]
    if d > -GAME_ENV_STRONG:
        return names[3]
    return names[4]


# =============================================================================
# Role security + bust risk (skill positions)
# =============================================================================

def compute_role_security(scored: pd.DataFrame, df_pool: pd.DataFrame, snaps: pd.DataFrame,
                          game_log: dict) -> pd.DataFrame:
    s = scored.copy()
    if not snaps.empty:
        last3 = snaps.groupby("player_id").tail(3).groupby("player_id")["offense_pct"].agg(["mean", "count"])
        s["_snap3"] = s["player_id"].map(last3["mean"])
        s["_snap_n"] = s["player_id"].map(last3["count"])
    else:
        s["_snap3"] = np.nan
        s["_snap_n"] = np.nan

    team_tgt = df_pool.groupby("team")["proj_targets"].sum()
    team_rb_rush = df_pool[df_pool["position"] == "RB"].groupby("team")["proj_rush_att"].sum()
    tgt_den = s["team"].map(team_tgt).replace(0, np.nan)
    rush_den = s["team"].map(team_rb_rush).replace(0, np.nan)
    tgt_share = s["proj_targets"] / tgt_den
    rush_share = s["proj_rush_att"] / rush_den
    s["_share"] = np.where(s["position"] == "RB", rush_share, tgt_share)

    for col in ("wrw_delta_pts", "wrw_wr_delta_pts", "wrw_te_delta_pts"):
        if col not in s.columns:
            s[col] = np.nan
    s["_stepup_pts"] = s[["wrw_delta_pts", "wrw_wr_delta_pts", "wrw_te_delta_pts"]].fillna(0).clip(lower=0).sum(axis=1)
    s["_stepup_frac"] = s["_stepup_pts"] / s["final_projection"]

    startable = s[s["final_projection"] >= SOLE_TEAMMATE_MIN_PROJ].groupby(["team", "position"]).size()
    s["_n_mates"] = [
        max(int(startable.get((t, p), 0)) - (1 if fp >= SOLE_TEAMMATE_MIN_PROJ else 0), 0)
        for t, p, fp in zip(s["team"], s["position"], s["final_projection"])
    ]
    s["_sole"] = (s["_n_mates"] == 0) & (s["position"] == "RB")
    if "engine_projection" not in s.columns:
        s["engine_projection"] = np.nan

    s["_dud_n"] = s["player_id"].map(lambda p: game_log.get(p, (0, 0))[0])
    s["_dud_games"] = s["player_id"].map(lambda p: game_log.get(p, (0, 0))[1])

    pos_dud = dict(DEFAULT_POS_DUD_RATE)
    for p in ("QB", "RB", "WR", "TE"):
        q = s[(s["position"] == p) & (s["final_projection"] >= STARTABLE_MIN_PROJ[p]) & (s["_dud_n"] > 0)]
        if q["_dud_n"].sum() > 0:
            pos_dud[p] = float(q["_dud_games"].sum() / q["_dud_n"].sum())

    out = {k: [] for k in ("_rs", "_rs_q", "_risk", "_flags", "_dud_rate", "_usage_eff")}
    for _, r in s.iterrows():
        p = r["position"]
        if p == "DST":
            for k in out:
                out[k].append(np.nan if k != "_flags" else "")
            continue
        fp = r["final_projection"]
        stepup, frac = r["_stepup_pts"], r["_stepup_frac"]
        opp = r["_usage_raw"]
        opp_eff = opp * fp / max(fp - stepup, 1.0) if frac >= STEPUP_COUNT_FRAC else opp
        eng = r["engine_projection"]
        if STEPUP_USAGE_FROM_ENGINE and p == "RB" and frac >= STEPUP_COUNT_FRAC and _is_num(eng) and eng > 1.0 and fp > eng:
            opp_eff = max(opp_eff, opp * fp / eng)
        out["_usage_eff"].append(opp_eff)

        V = lin(opp_eff, *VOL_BARS[p])
        if p == "QB":
            S = 1.0 if r["_team_pos_rank"] == 1 else 0.0
        else:
            S = lin(r["_share"], *SHARE_BARS[p]) if _is_num(r["_share"]) else 0.0
            if frac >= STEPUP_COUNT_FRAC:
                S = max(S, 0.5)  # floor at neutral, never downgrade an already-featured share
        N = lin(r["_snap3"], *SNAP_BARS[p]) if _is_num(r["_snap3"]) else np.nan

        T_base, flags = 1.0, []
        gp = int(_num(r, "games_played", 0.0))
        if gp <= 2:
            T_base -= 0.40
            flags.append("no games yet this season" if gp == 0 else f"only {gp} {'game' if gp == 1 else 'games'} this season")
        elif gp <= 4:
            T_base -= 0.20
            flags.append(f"only {gp} games this season")
        pe = _num(r, "participation_effective")
        if _is_num(pe) and pe < 1:
            T_base -= 0.5 * (1 - pe)
            flags.append("missed recent time")
        ut = _num(r, "usage_trend_ratio")
        if _is_num(ut):
            if ut <= 0.80:
                T_base -= 0.25
                flags.append("usage trending down")
            elif ut <= 0.90:
                T_base -= 0.10
                flags.append("usage dipping")
            elif ut >= 1.15:
                flags.append("usage trending up")
        if str(r.get("injury_status", "")).upper() == "QUESTIONABLE":
            T_base -= 0.30
            flags.append("questionable")

        # Step-up penalty applies to the displayed role score (_rs: role tier, badges, risk) only;
        # _rs_q (feeds _q and the main-list gate) excludes it so injury step-ups aren't docked.
        T_q = float(np.clip(T_base, 0.0, 1.0))

        T_disp = T_base
        if frac >= STEPUP_UNPROVEN_FRAC:
            T_disp -= STEPUP_UNPROVEN_T_SOLE if (STEPUP_USAGE_FROM_ENGINE and r["_sole"]) else 0.35
        elif frac >= STEPUP_COUNT_FRAC:
            T_disp -= 0.15
        T = float(np.clip(T_disp, 0.0, 1.0))

        base_parts = [(W_VOL, V), (W_SHARE, S)] + ([(W_SNAP, N)] if _is_num(N) else [])
        parts_disp = base_parts + [(W_STAB, T)]
        parts_q = base_parts + [(W_STAB, T_q)]
        RS = 100.0 * sum(w * v for w, v in parts_disp) / sum(w for w, _ in parts_disp)
        RS_q = 100.0 * sum(w * v for w, v in parts_q) / sum(w for w, _ in parts_q)

        n, duds = r["_dud_n"], r["_dud_games"]
        dud_rate = (duds + DUD_SHRINK_K * pos_dud[p]) / (n + DUD_SHRINK_K)
        consistency = 100.0 * (1.0 - float(np.clip(dud_rate / DUD_RATE_FLOOR_CAP, 0, 1)))
        risk = 100.0 - (W_RS_IN_RISK * RS + W_CONS_IN_RISK * consistency)

        out["_rs"].append(RS)
        out["_rs_q"].append(RS_q)
        out["_risk"].append(risk)
        out["_flags"].append("; ".join(flags))
        out["_dud_rate"].append(dud_rate)

    for k, v in out.items():
        s[k] = v

    def role_tier(r):
        if r["position"] == "DST" or pd.isna(r["_rs"]):
            return ""
        if r["_rs"] < RS_TIERS[-1][0] and r["_stepup_frac"] >= STEPUP_UNPROVEN_FRAC:
            return "unproven new role"
        return _tier_from_cuts(r["_rs"], RS_TIERS, "fragile role")

    def risk_tier(r):
        if r["position"] == "DST" or pd.isna(r["_risk"]):
            return ""
        for cut, name in RISK_TIERS:
            if r["_risk"] < cut:
                return name
        return "high bust risk"

    s["_role_tier"] = s.apply(role_tier, axis=1)
    s["_risk_tier"] = s.apply(risk_tier, axis=1)
    return s


# =============================================================================
# DST upside setup (opp_implied_total kept in facts, not scored a 3rd time)
# =============================================================================

def compute_dst_setup(scored: pd.DataFrame, df_pool: pd.DataFrame, df_full: pd.DataFrame,
                      team_implied_total: dict, avg_implied_total: float, team_ou: dict,
                      dst_feat: dict, rookie_ids: set, weather: dict,
                      snaps: pd.DataFrame = None, week: int = 0) -> pd.DataFrame:
    s = scored.copy()
    for c in ("_setup_score", "_setup_rank"):
        s[c] = np.nan
    s["_setup_tier"] = ""
    s["_setup_facts"] = ""
    dst = s[s["position"] == "DST"]
    if dst.empty:
        return s

    feat = dst_feat.get("feat")
    lg_sack, lg_int = dst_feat.get("lg_sack"), dst_feat.get("lg_int")
    qbs = (
        df_pool[df_pool["position"] == "QB"]
        .sort_values("proj_pass_att", ascending=False)
        .drop_duplicates("team")
        .set_index("team")
    )
    outs = (
        df_full[(df_full.get("injury_status") == "OUT") & df_full["position"].isin(["RB", "WR", "TE"])]
        if "injury_status" in df_full.columns else df_full.iloc[0:0]
    )
    last_snap_wk = (
        snaps.groupby("player_id")["week"].max().to_dict()
        if snaps is not None and not snaps.empty else {}
    )

    scores, facts_out = {}, {}
    for idx, r in dst.iterrows():
        team, opp = r["team"], r["opponent"]
        pos_f, neg_f, sc = [], [], 0
        opp_it = team_implied_total.get(opp)
        own_it = team_implied_total.get(team)

        if _is_num(opp_it):
            d = round(opp_it - avg_implied_total, 1)
            if d <= -GAME_ENV_MARGIN:
                pos_f.append(f"{opp} implied only {opp_it:.1f}, {-d:.1f} below the slate average")
            elif d >= GAME_ENV_MARGIN:
                neg_f.append(f"{opp} implied {opp_it:.1f}, {d:.1f} above the slate average, works against")

        if _is_num(opp_it) and _is_num(own_it):
            fav = own_it - opp_it
            if fav >= SPREAD_BIG:
                sc += 1
                pos_f.append(f"favored by {fav:.1f}")
            elif fav <= -SPREAD_BIG:
                sc -= 1
                neg_f.append(f"underdog by {-fav:.1f}, works against")

        tot = team_ou.get(team)
        if _is_num(tot):
            if tot <= LOW_TOTAL:
                sc += 1
                pos_f.append(f"low game total {tot:.1f}")
            elif tot >= HIGH_TOTAL:
                sc -= 1
                neg_f.append(f"shootout-level game total {tot:.1f}, works against")

        if feat is not None and team in feat.index and lg_sack:
            f = feat.loc[team]
            sk = f.get("opp_sack_allowed_rate")
            if _is_num(sk):
                if sk >= SACK_HIGH_MULT * lg_sack:
                    sc += 1
                    pos_f.append(f"{opp} allows sacks on {sk:.1%} of dropbacks")
                elif sk <= SACK_LOW_MULT * lg_sack:
                    sc -= 1
                    neg_f.append(f"{opp} rarely sacked ({sk:.1%} of dropbacks, works against)")
            qi = f.get("qb_int_rate")
            if _is_num(qi) and lg_int and not str(f.get("qb_source", "")).startswith("league_mean"):
                if qi >= INT_HIGH_MULT * lg_int:
                    sc += 1
                    pos_f.append(f"{opp} QB throws interceptions on {qi:.1%} of attempts")
                elif qi <= INT_LOW_MULT * lg_int:
                    sc -= 1
                    neg_f.append(f"{opp} QB protects the ball ({qi:.1%} INT rate, works against)")
            db = f.get("opp_dropbacks")
            if _is_num(db) and db >= DROPBACKS_HIGH:
                pos_f.append(f"high dropback volume for {opp} ({db:.1f} per game)")

        if opp in qbs.index:
            q = qbs.loc[opp]
            gp = int(_num(q, "games_played", 0.0))
            gtxt = f"{gp} {'game' if gp == 1 else 'games'} this season"
            if str(q["player_id"]) in rookie_ids:
                sc += 1
                pos_f.append(f"rookie QB {q['player_name']} ({'no games yet this season' if gp == 0 else gtxt})")
                if gp <= 3:
                    sc += 1
            elif gp <= 3:
                sc += 1
                pos_f.append(
                    f"{opp} QB {q['player_name']} has "
                    + ("no games yet this season" if gp == 0 else f"only {gtxt}")
                )

        if "dk_avg_ppg" in outs.columns and "games_played" in outs.columns:
            ko = outs[
                (outs["team"] == opp)
                & (outs["dk_avg_ppg"] >= OPP_OUT_MIN_PPG)
                & (outs["games_played"] >= OPP_OUT_MIN_GAMES)
            ]
            if len(ko):
                ko = ko.sort_values("dk_avg_ppg", ascending=False)
                recent, stale = [], []
                for _, k in ko.iterrows():
                    lw = last_snap_wk.get(k["player_id"])
                    if lw is not None and lw >= week - 2:
                        recent.append(k["player_name"])
                    elif lw is not None:
                        stale.append((k["player_name"], int(lw)))
                if recent:
                    sc += 1
                    pos_f.append(f"{opp} missing {', '.join(recent[:2])}")
                elif stale:
                    nm, lw = stale[0]
                    pos_f.append(f"{opp} without {nm} since wk {lw}")

        w = weather.get(team)
        if w is not None and not bool(w.get("indoor", False)):
            wind, gust, rain, temp = (
                _num(w, "wind_mph"), _num(w, "gust_mph"), _num(w, "precip_mm_hr"), _num(w, "temp_f")
            )
            bits = []
            if _is_num(wind) and wind >= 15:
                bits.append(f"wind {wind:.0f} mph")
            if _is_num(gust) and gust >= 30:
                bits.append(f"gusts {gust:.0f} mph")
            if _is_num(rain) and rain >= 0.5:
                bits.append(f"rain {rain:.1f} mm/hr")
            if _is_num(temp) and temp <= 25:
                bits.append(f"{temp:.0f}F")
            if bits:
                sc += 1
                pos_f.append("weather: " + ", ".join(bits))

        scores[idx] = sc
        facts_out[idx] = "; ".join(pos_f + neg_f)

    sc_series = pd.Series(scores)
    for idx, sc in scores.items():
        s.at[idx, "_setup_score"] = sc
        s.at[idx, "_setup_rank"] = int((sc_series > sc).sum()) + 1
        s.at[idx, "_setup_tier"] = _tier_from_cuts(sc, DST_SETUP_TIERS, "poor")
        s.at[idx, "_setup_facts"] = facts_out[idx]
    s["_setup_n"] = len(scores)
    return s


# =============================================================================
# Quality / confidence
# =============================================================================

def compute_quality(scored: pd.DataFrame, site: str = None) -> pd.DataFrame:
    """Adds _startable, _strength, _q, confidence_abs, and unified confidence."""
    s = scored.copy()
    s["_startable"] = s.apply(lambda r: r["final_projection"] >= STARTABLE_MIN_PROJ[r["position"]], axis=1)
    s["_strength"] = 0.0
    for _, g in s[s["_startable"]].groupby("position"):
        s.loc[g.index, "_strength"] = (g["composite_score"].rank(method="average") - 0.5) / len(g)

    # Blend in the sims' per-player top-1% rate (cheat_sheet_sim.py) when a readout exists for this
    # slate. Ranked per position within the startable pool, same scope as _strength.
    if "sim_optimal_pct" in s.columns and s["sim_optimal_pct"].notna().any():
        st = s[s["_startable"]]
        sim_pct = st.groupby("position")["sim_optimal_pct"].rank(method="average", pct=True)
        s.loc[st.index, "_strength"] = (
            (1 - SIM_STRENGTH_W) * st["_strength"] + SIM_STRENGTH_W * sim_pct.fillna(st["_strength"])
        )

    env = s["_env_tier"].map(ENV_SCORE).fillna(0.5)
    role = np.where(
        s["position"] == "DST",
        np.clip((s["_setup_score"].fillna(0) + 2) / 6, 0, 1),
        s["_rs_q"].fillna(0) / 100.0,
    )
    s["_q"] = CONF_W_STRENGTH * s["_strength"] + CONF_W_ROLE * role + CONF_W_ENV * env

    conf_abs = 1 + 9 * ((s["_q"] - CONF_Q_LO) / (CONF_Q_HI - CONF_Q_LO)).clip(0, 1)
    s["confidence_abs"] = conf_abs.round().astype(int)
    s["confidence"] = s["confidence_abs"]
    return s


# =============================================================================
# Matchup splits, bullets & tag bar
# =============================================================================

def split_matchup(row: pd.Series, split: dict):
    pos, opp = row["position"], row["opponent"]
    if pos in DEPTH_TIER_POSITIONS:
        label = f"{pos}1" if _num(row, "_team_pos_rank") == 1 else f"{pos}2_3"
        if (opp, label) not in split:
            return None
        mf = round(float(split[(opp, label)]), 2)
        other_label = f"{pos}2_3" if label == f"{pos}1" else f"{pos}1"
        other_mf = np.nan
        if (opp, other_label) in split:
            try:
                other_mf = round(float(split[(opp, other_label)]), 2)
            except (TypeError, ValueError):
                other_mf = np.nan
        other_ok = other_mf == other_mf
        return {
            "label": label,
            "tier": _matchup_tier(mf),
            "factor": mf,
            "rush": np.nan,
            "rec": np.nan,
            "rush_tier": "",
            "rec_tier": "",
            "other_label": other_label if other_ok else "",
            "other_factor": other_mf,
            "other_tier": _matchup_tier(other_mf) if other_ok else "",
        }
    if pos == "RB":
        if (opp, "RB_rush") not in split or (opp, "RB_rec") not in split:
            return None
        rush = round(float(split[(opp, "RB_rush")]), 2)
        rec = round(float(split[(opp, "RB_rec")]), 2)
        ra, tg = _num(row, "proj_rush_att", 0.0), _num(row, "proj_targets", 0.0)
        blended = (ra * rush + tg * rec) / (ra + tg) if (ra + tg) > 0 else 1.0
        return {
            "label": "RB",
            "tier": _matchup_tier(blended),
            "factor": np.nan,
            "rush": rush,
            "rec": rec,
            "rush_tier": _matchup_tier(rush),
            "rec_tier": _matchup_tier(rec),
        }
    return None


def _split_of(row):
    sp = row.get("_split") if hasattr(row, "get") else None
    return sp if isinstance(sp, dict) else None


def matchup_bullet_split(row: pd.Series, split: dict) -> str:
    opp = row["opponent"]
    if row["position"] == "RB":
        return (
            f"Matchup: {opp} allows {split['rush']:.2f}x league-avg rushing pts ({split['rush_tier']}), "
            f"{split['rec']:.2f}x receiving pts ({split['rec_tier']}) to RBs"
        )
    disp = split["label"].replace("2_3", "2/3")
    note = "; small numbers, swings a lot" if split["label"] == "TE2_3" else ""
    gloss = "top target earner this slate" if split["label"].endswith("1") else f"other {row['position']}s this slate"
    other = ""
    if split.get("other_label") and split.get("other_factor") == split.get("other_factor"):
        o_note = "; small numbers, swings a lot" if split["other_label"] == "TE2_3" else ""
        other = (
            f"; teammates at {split['other_label'].replace('2_3', '2/3')}: "
            f"{split['other_factor']:.2f}x ({split['other_tier']}{o_note})"
        )
    return (
        f"Matchup ({disp} = {gloss}): {opp} allows {split['factor']:.2f}x league-avg "
        f"({split['tier']}{note}){other}"
    )


def matchup_chip(row: pd.Series, split) -> tuple:
    if split is None:
        mt = row["_m_tier"]
        return mt, f"{_cap(mt)} matchup ({float(row['_display_matchup']):.2f}x)"
    if row["position"] == "RB":
        return split["tier"], f"{_cap(split['tier'])} matchup (rush {split['rush']:.2f}x, rec {split['rec']:.2f}x)"
    disp = split["label"].replace("2_3", "2/3")
    return split["tier"], f"{_cap(split['tier'])} matchup, {disp} ({split['factor']:.2f}x)"


def matchup_bullet(row: pd.Series) -> str:
    mf = row["_display_matchup"]
    tier = row["_m_tier"]
    if row["position"] == "DST":
        return f"Matchup: {mf:.2f}x matchup factor ({tier})"
    return f"Matchup: {row['opponent']} allows {mf:.2f}x league-avg to {row['position']}s ({tier})"


def env_bullet(row: pd.Series, team_implied_total: dict) -> str:
    tier = row["_env_tier"]
    ou = _num(row, "over_under")
    total_txt = f" of a {ou:.1f} total" if _is_num(ou) else ""
    if row["position"] == "DST":
        opp_total = team_implied_total.get(row["opponent"])
        if not _is_num(opp_total):
            return f"Game environment: opponent {row['opponent']} implied total unavailable ({tier})"
        return f"Game environment: opponent {row['opponent']} implied {opp_total:.1f}{total_txt} ({tier})"
    team_total = row["implied_total"]
    spread_txt = ""
    opp_total = team_implied_total.get(row["opponent"])
    if _is_num(opp_total):
        diff = team_total - opp_total
        if diff >= SPREAD_PICKEM:
            spread_txt = f", favored by {diff:.1f}"
        elif diff <= -SPREAD_PICKEM:
            spread_txt = f", underdog by {-diff:.1f}"
        else:
            spread_txt = ", pick'em"
    return f"Game environment: {row['team']} implied {team_total:.1f}{total_txt}{spread_txt} ({tier})"


def history_bullet(row: pd.Series):
    pos = row["position"]
    avg_ppg = row.get("dk_avg_ppg")
    games_played = row.get("games_played")
    games_played = 0 if pd.isna(games_played) else int(games_played)
    if pos != "DST" and games_played <= 0:
        return "History: no games logged yet this season", False
    if pd.isna(avg_ppg):
        return "History: no games logged yet this season", False
    diff = row["final_projection"] - avg_ppg
    if diff >= HISTORY_DIFF_MARGIN:
        trend = "projection running above average"
    elif diff <= -HISTORY_DIFF_MARGIN:
        trend = "projection running below average"
    else:
        trend = "in line with average"
    if pos == "DST":
        return f"History: {avg_ppg:.1f} pts/game season avg ({trend})", True
    game_word = "game" if games_played == 1 else "games"
    return f"History: {avg_ppg:.1f} pts/game season avg, {games_played} {game_word} ({trend})", True


def usage_bullet(row: pd.Series) -> str:
    pos = row["position"]
    if pos == "QB":
        text = f"{row['proj_pass_att']:.1f} pass att + {row['proj_rush_att']:.1f} rush att projected"
    elif pos == "RB":
        touches = row["proj_rush_att"] + row["proj_targets"]
        share = (
            f", {row['_share']:.0%} of RB carries"
            if _is_num(row["_share"]) and row["_stepup_frac"] < STEPUP_COUNT_FRAC else ""
        )
        text = (
            f"{touches:.1f} touches projected ({row['proj_rush_att']:.1f} carries + "
            f"{row['proj_targets']:.1f} targets{share})"
        )
    else:
        share = (
            f" ({row['_share']:.0%} of team targets)"
            if _is_num(row["_share"]) and row["_stepup_frac"] < STEPUP_COUNT_FRAC else ""
        )
        text = f"{row['proj_targets']:.1f} targets projected{share}"
    if row["_stepup_frac"] >= STEPUP_COUNT_FRAC:
        text += f" + injury step-up worth {row['_stepup_pts']:.1f} pts"
        if STEPUP_USAGE_FROM_ENGINE and pos == "RB" and _is_num(row.get("_usage_eff")):
            text += (
                f"; inheriting vacated work puts him near {row['_usage_eff']:.0f} touches"
                + (", with no other startable RB on the team" if row.get("_sole") else "")
            )
    if _is_num(row["_snap3"]):
        n = int(row["_snap_n"])
        span = "last game" if n == 1 else f"last {n} games"
        snap = f"{row['_snap3']:.0%} of snaps {span}"
    else:
        snap = "no snap data yet"
    flags = f"; {row['_flags']}" if row["_flags"] else ""
    return f"Usage: {text}, {snap} ({row['_role_tier']}{flags})"


def range_bullet(row: pd.Series, dst_miss: float) -> str:
    if row["position"] == "DST":
        lo = max(0.0, row["final_projection"] - dst_miss)
        hi = row["final_projection"] + dst_miss
        return (
            f"Range: about {lo:.0f}–{hi:.0f} pts in a typical game (DST projections miss by "
            f"{dst_miss:.1f} pts on average, 2021-25); a defensive or return TD or a safety is "
            f"what pushes it higher, and those aren't modeled"
        )
    n, d = int(row["_dud_n"]), int(row["_dud_games"])
    if n > 0:
        dud = f"under half his average in {d} of {n} games"
    else:
        dud = "no games logged yet" if row.get("_log_ok", True) else "game log unavailable"
    ceil_x = row["statline_p90"] / (row["salary"] / 1000.0) if row["salary"] > 0 else 0.0
    return f"Range: {row['statline_p10']:.1f}–{row['statline_p90']:.1f} pts ({ceil_x:.1f}x ceiling; {row['_risk_tier']}; {dud})"


def setup_bullet(row: pd.Series) -> str:
    rank = int(row["_setup_rank"])
    n = int(row["_setup_n"])
    facts = row["_setup_facts"] or "no standout factors either way"
    return f"Upside setup: {row['_setup_tier']}, #{rank} of {n} on the slate: {facts}"


def build_rationale(row: pd.Series, team_implied_total: dict, dst_miss: float,
                    split: dict = None) -> tuple:
    history_line, has_history = history_bullet(row)
    is_dst = row["position"] == "DST"
    matchup = matchup_bullet_split(row, split) if split is not None else matchup_bullet(row)
    bullets = [
        matchup,
        env_bullet(row, team_implied_total),
        history_line,
        setup_bullet(row) if is_dst else usage_bullet(row),
        range_bullet(row, dst_miss),
    ]
    rationale = "\n".join(f"• {b}" for b in bullets)
    top_factors = "matchup, game environment"
    if has_history:
        top_factors += ", history"
    top_factors += ", upside setup" if is_dst else ", usage"
    top_factors += ", range"
    return top_factors, rationale


OUTPUT_COLUMNS = [
    "position", "rank", "player_id", "player_name", "team", "opponent",
    "salary", "final_projection", "estimated_ownership_pct", "confidence",
    "composite_score", "top_factors", "rationale", "badge", "is_bonus",
    "role_security", "role_tier", "risk_tier", "setup_score", "conf_basis",
]
V4_EXTRA_COLUMNS = [
    "price_tier", "tier_rank", "tier_band", "matchup_tier", "matchup_factor_display",
    "env_tier", "value_per_k", "history_trend", "setup_tier", "tag_bar",
]
V5_EXTRA_COLUMNS = [
    "matchup_split", "matchup_split_tier", "matchup_split_factor", "matchup_rush_factor", "matchup_rec_factor",
]
V6_EXTRA_COLUMNS = ["confidence_abs", "pts_vs_price"]


# =============================================================================
# Price tiers, tiered selection, tag bar & badges
# =============================================================================

def price_tier(site: str, pos: str, salary) -> str:
    prem, mid = PRICE_TIERS[site][pos]
    if salary >= prem:
        return "Premium"
    if mid is not None and salary >= mid:
        return "Mid"
    return "Value"


def tier_band(site: str, pos: str, tier: str) -> str:
    prem, mid = PRICE_TIERS[site][pos]
    if tier == "Premium":
        return f"${prem:,}+"
    if tier == "Mid":
        return f"${mid:,}-{prem - 100:,}"
    return f"under ${(mid if mid is not None else prem):,}"


def select_tiered(gated: pd.DataFrame, startable: pd.DataFrame, pos: str, site: str,
                  slate_id: str = "") -> tuple:
    size = LIST_SIZE[pos]
    tiers = [t for t in TIER_ORDER if t in TIER_MIN[pos]]
    key = ["_q", "composite_score"]
    g = gated.copy()
    g["_tier"] = g["salary"].map(lambda x: price_tier(site, pos, x))
    st = startable.copy()
    st["_tier"] = st["salary"].map(lambda x: price_tier(site, pos, x))
    g = g.sort_values(key, ascending=False)
    chosen, fragile = [], set()
    count = {t: 0 for t in tiers}

    for t in tiers:
        need = TIER_MIN[pos][t]
        if need <= 0:
            continue
        pick = g[g["_tier"] == t].head(need)
        chosen.extend(pick.index.tolist())
        count[t] += len(pick)
        if len(pick) < need:
            extra = st[(st["_tier"] == t) & (~st.index.isin(g.index))].sort_values(key, ascending=False)
            extra = extra.head(need - len(pick))
            chosen.extend(extra.index.tolist())
            fragile.update(extra["player_id"].tolist())
            count[t] += len(extra)
            if count[t] < need:
                print(
                    f"NOTE: {pos} {t} tier has only {count[t]}/{need} startable players on {site}/{slate_id}.",
                    file=sys.stderr,
                )

    for idx, r in g.iterrows():
        if len(chosen) >= size:
            break
        if idx in chosen or count[r["_tier"]] >= TIER_MAX[pos][r["_tier"]]:
            continue
        chosen.append(idx)
        count[r["_tier"]] += 1

    if len(chosen) < size:
        print(f"NOTE: only {len(chosen)}/{size} eligible {pos} players found for {site}/{slate_id}.", file=sys.stderr)

    allp = pd.concat([g, st[st.index.isin(chosen) & ~st.index.isin(g.index)]])
    out = allp.loc[chosen].sort_values(key, ascending=False)
    return out, fragile


TAG_ROLE_TONE = {
    "locked-in role": "pos", "solid role": "neu", "partial role": "warn",
    "fragile role": "neg", "unproven new role": "warn",
}
TAG_RISK_TONE = {
    "low bust risk": "pos", "moderate bust risk": "neu",
    "elevated bust risk": "warn", "high bust risk": "neg",
}
TAG_MATCHUP_TONE = {
    "smash spot": "pos", "favorable": "pos", "neutral": "neu",
    "below average": "neg", "tough": "neg",
}
TAG_ENV_TONE = {
    "elite": "pos", "plus": "pos", "middling": "neu",
    "low-scoring": "neg", "bottom-tier": "neg", "tough": "neg", "brutal": "neg",
}
TAG_SETUP_TONE = {"strong": "pos", "good": "pos", "neutral": "neu", "poor": "neg"}
TAG_TIER_TONE = {"Premium": "prem", "Mid": "mid", "Value": "val"}


def _history_trend(row: pd.Series) -> str:
    pos = row["position"]
    avg = row.get("dk_avg_ppg")
    gp = row.get("games_played")
    gp = 0 if not _is_num(gp) else int(gp)
    if (pos != "DST" and gp <= 0) or not _is_num(avg):
        return ""
    d = row["final_projection"] - avg
    if d >= HISTORY_DIFF_MARGIN:
        return f"Proj above avg (+{d:.1f})"
    if d <= -HISTORY_DIFF_MARGIN:
        return f"Proj below avg ({d:.1f})"
    return ""


def _tag_bar(row: pd.Series, tier: str, ptsk_p75: float, team_implied_total: dict) -> str:
    pos = row["position"]
    items = [(TAG_TIER_TONE[tier], tier)]

    mt_word, mt_text = matchup_chip(row, _split_of(row))
    items.append((TAG_MATCHUP_TONE.get(mt_word, "neu"), mt_text))

    et = row["_env_tier"]
    tot = team_implied_total.get(row["opponent"]) if pos == "DST" else row["implied_total"]
    items.append((
        TAG_ENV_TONE.get(et, "neu"),
        f"{_cap(et)} env ({'opp ' if pos == 'DST' else ''}{tot:.1f})" if _is_num(tot) else f"{_cap(et)} env",
    ))

    if pos == "DST":
        st = row["_setup_tier"]
        if st:
            items.append((TAG_SETUP_TONE.get(st, "neu"), f"Setup {st} (#{int(row['_setup_rank'])}/{int(row['_setup_n'])})"))
    else:
        rt = row["_role_tier"]
        role_tone = TAG_ROLE_TONE.get(rt, "neu")
        if rt == "unproven new role" and row["_rs"] < 45:
            role_tone = "neg"
        items.append((role_tone, f"{_cap(rt)} ({row['_rs']:.0f})"))
        if row["_stepup_frac"] >= STEPUP_COUNT_FRAC:
            items.append(("warn", "Step-up role"))
        k = row["_risk_tier"]
        items.append((TAG_RISK_TONE.get(k, "neu"), _cap(k)))

    ptsk = row["final_projection"] / (row["salary"] / 1000.0)
    items.append(("pos" if ptsk >= ptsk_p75 else "neu", f"{ptsk:.1f} pts/$1K"))

    pvp = row.get("_pvp")
    if _is_num(pvp):
        items.append(("pos" if pvp >= 1.0 else ("neg" if pvp <= -1.0 else "neu"), f"{pvp:+.1f} pts vs price"))

    if (
        bool(row.get("_startable"))
        and _num(row, "estimated_ownership_pct", 100.0) < GPP_LEVERAGE_CHIP_MAX_OWN
        and _num(row, "_z_leverage", 0.0) >= GPP_LEVERAGE_CHIP_MIN_Z
    ):
        items.append(("pos", f"GPP leverage ({row['estimated_ownership_pct']:.0f}% own)"))

    trend = _history_trend(row)
    if trend:
        items.append(("neu", trend))
    return ";".join(f"{tone}:{text}" for tone, text in items)


def _risk_badges(row: pd.Series, base_badges: list, value_tier_row: bool = False,
                 fragile_fill: bool = False, ptsk_p75: float = np.inf) -> list:
    if row["position"] == "DST":
        return []
    tags = []
    badge_val = any(b in ("Value Pick", "Value Candidate") for b in base_badges)
    is_val = value_tier_row or badge_val
    rs, tier = row["_rs"], row["_risk_tier"]
    ptsk = row["final_projection"] / (row["salary"] / 1000.0)
    good_value = (not value_tier_row) or ptsk >= ptsk_p75

    if is_val and good_value and rs >= SOLID_VALUE_MIN_RS and tier in ("low bust risk", "moderate bust risk"):
        tags.append("Solid Value")
    if (is_val or fragile_fill) and (rs < DART_MAX_RS or tier == "high bust risk" or fragile_fill):
        tags.append("Boom/Bust Dart")
    sole_inheritor = STEPUP_USAGE_FROM_ENGINE and bool(row.get("_sole")) and row["_stepup_frac"] >= STEPUP_COUNT_FRAC
    if (not sole_inheritor) and row["estimated_ownership_pct"] >= FRAGILE_CHALK_OWN and (
        rs < FRAGILE_CHALK_RS or tier in ("elevated bust risk", "high bust risk")
    ):
        tags.append("Fragile Chalk")
    return tags


def _build_row(pos: str, row: pd.Series, rank, is_bonus: bool, base_badges: list,
               team_implied_total: dict, dst_miss: float, conf_cap: int = None,
               abs_cap: int = None, site: str = "dk", tiered: bool = False,
               tier_rank=None, ptsk_p75: float = np.inf, fragile_fill: bool = False) -> dict:
    sp = _split_of(row) if tiered else None
    top_factors, rationale = build_rationale(row, team_implied_total, dst_miss, split=sp)
    tier = price_tier(site, pos, row["salary"])
    badge = ", ".join(
        list(base_badges)
        + _risk_badges(
            row, base_badges,
            value_tier_row=tiered and tier == "Value",
            fragile_fill=fragile_fill,
            ptsk_p75=ptsk_p75,
        )
    )
    is_dst = pos == "DST"
    eff_matchup_tier = sp["tier"] if sp else row["_m_tier"]
    return {
        "price_tier": tier,
        "tier_rank": tier_rank if tier_rank is not None else np.nan,
        "tier_band": tier_band(site, pos, tier),
        "matchup_tier": eff_matchup_tier,
        "matchup_factor_display": round(float(row["_display_matchup"]), 2),
        "env_tier": row["_env_tier"],
        "value_per_k": round(float(row["final_projection"] / (row["salary"] / 1000.0)), 2),
        "history_trend": _history_trend(row),
        "setup_tier": row["_setup_tier"] if is_dst else "",
        "tag_bar": _tag_bar(row, tier, ptsk_p75, team_implied_total) if tiered else "",
        "matchup_split": sp["label"] if sp else "",
        "matchup_split_tier": sp["tier"] if sp else "",
        "matchup_split_factor": sp["factor"] if sp and pos != "RB" else np.nan,
        "matchup_rush_factor": sp["rush"] if sp and pos == "RB" else np.nan,
        "matchup_rec_factor": sp["rec"] if sp and pos == "RB" else np.nan,
        "position": pos,
        "rank": rank,
        "player_id": row["player_id"],
        "player_name": row["player_name"],
        "team": row["team"],
        "opponent": row["opponent"],
        "salary": row["salary"],
        "final_projection": row["final_projection"],
        "estimated_ownership_pct": row["estimated_ownership_pct"],
        "confidence": int(row["confidence"]) if conf_cap is None else int(min(row["confidence"], conf_cap)),
        "composite_score": row["composite_score"],
        "top_factors": top_factors,
        "rationale": rationale,
        "badge": badge,
        "is_bonus": is_bonus,
        "role_security": np.nan if is_dst else round(float(row["_rs"]), 1),
        "role_tier": "" if is_dst else row["_role_tier"],
        "risk_tier": "" if is_dst else row["_risk_tier"],
        "setup_score": row["_setup_score"] if is_dst else np.nan,
        "conf_basis": round(float(row["_q"]), 3),
        "confidence_abs": int(row["confidence_abs"]) if abs_cap is None else int(min(row["confidence_abs"], abs_cap)),
        "pts_vs_price": round(float(row["_pvp"]), 2) if _is_num(row.get("_pvp")) else np.nan,
    }


def build_cheat_sheet(site: str, slate_id: str, season: int, week: int,
                      tiered: bool = None) -> pd.DataFrame:
    tiered = TIERED_LISTS if tiered is None else tiered
    cols = (OUTPUT_COLUMNS + V4_EXTRA_COLUMNS + V5_EXTRA_COLUMNS + V6_EXTRA_COLUMNS) if tiered else OUTPUT_COLUMNS

    df_full = read_final_projections(site, slate_id)
    df = df_full[df_full["final_projection"] > 0].copy()
    team_implied_total = df.drop_duplicates("team").set_index("team")["implied_total"].to_dict()
    avg_implied_total = float(np.mean(list(team_implied_total.values()))) if team_implied_total else 0.0
    team_ou = (
        df.drop_duplicates("team").set_index("team")["over_under"].to_dict()
        if "over_under" in df.columns else {}
    )

    scored = []
    for pos, group in df.groupby("position"):
        if pos not in TOP_N_BY_POSITION:
            continue
        scored.append(score_position_group(group, team_implied_total))
    if not scored:
        return pd.DataFrame(columns=cols)
    scored_df = pd.concat(scored, ignore_index=True)

    # Display-only matchup factors (never enter Q or composite_score for skill positions)
    display_matchup = load_display_matchup_factors(site, season, week)
    scored_df["_display_matchup"] = scored_df.apply(
        lambda r: r["matchup_factor"] if r["position"] == "DST"
        else display_matchup.get((r["opponent"], r["position"]), 1.0),
        axis=1,
    )
    scored_df["_m_tier"] = scored_df.apply(
        lambda r: _matchup_tier(round(float(r["_display_matchup"]), 2), r["position"] == "DST"), axis=1
    )
    scored_df["_env_tier"] = scored_df.apply(
        lambda r: env_tier(r, avg_implied_total, team_implied_total), axis=1
    )
    if tiered:
        split_factors = load_split_matchup_factors(site, season, week)
        scored_df["_split"] = pd.Series(
            [split_matchup(r, split_factors) for _, r in scored_df.iterrows()],
            index=scored_df.index, dtype=object,
        )
    else:
        scored_df["_split"] = None

    snaps = load_snap_recent(season, week)
    game_log = load_game_log(season, week, snaps)
    scored_df = compute_role_security(scored_df, df, snaps, game_log)
    scored_df["_log_ok"] = bool(game_log)

    dst_rows = scored_df[scored_df["position"] == "DST"]
    dst_feat = load_dst_features(season, week, dst_rows, team_implied_total, team_ou) if not dst_rows.empty else {}
    rookie_ids = load_rookie_ids(season) if not dst_rows.empty else set()
    weather = load_weather(season, week) if not dst_rows.empty else {}
    scored_df = compute_dst_setup(
        scored_df, df, df_full, team_implied_total, avg_implied_total,
        team_ou, dst_feat, rookie_ids, weather, snaps, week,
    )
    scored_df["sim_optimal_pct"] = scored_df["player_id"].astype(str).map(load_sim_optimal_pct(site, slate_id))
    scored_df = compute_quality(scored_df, site=site if tiered else None)

    scored_df["_pvp"] = np.nan
    if tiered:
        for _, g in scored_df.groupby("position"):
            fit = g[g["_startable"]]
            if len(fit) >= 5 and fit["salary"].nunique() > 2:
                c = np.polyfit(fit["salary"] / 1000.0, fit["final_projection"], 1)
                scored_df.loc[g.index, "_pvp"] = g["final_projection"] - np.polyval(c, g["salary"] / 1000.0)

    dst_miss = load_dst_typical_miss()
    ptsk_p75 = {
        p: float(g.loc[g["_startable"], "_value_raw"].quantile(VALUE_TIER_PTSK_PCTILE))
        if g["_startable"].any() else float(g["_value_raw"].quantile(VALUE_TIER_PTSK_PCTILE))
        for p, g in scored_df.groupby("position")
    }

    rows = []
    for pos, top_n in (LIST_SIZE if tiered else TOP_N_BY_POSITION).items():
        pool = scored_df[scored_df["position"] == pos]
        if pool.empty:
            print(
                f"WARNING: no eligible {pos} players found for {site}/{slate_id} "
                f"-- skipping (thin/empty slate for this position).",
                file=sys.stderr,
            )
            continue

        startable_pool = pool[pool["_startable"]]
        elig = startable_pool if pos == "DST" else startable_pool[startable_pool["_rs_q"] >= RS_MAIN_LIST_MIN]
        if len(elig) < top_n and not tiered:
            print(f"NOTE: only {len(elig)}/{top_n} eligible {pos} players found for {site}/{slate_id}.", file=sys.stderr)

        if tiered:
            top, fragile_fill = select_tiered(elig, startable_pool, pos, site, slate_id)
            top = top.reset_index(drop=True)
        else:
            top = elig.sort_values(["_q", "composite_score"], ascending=False).head(top_n).reset_index(drop=True)
            fragile_fill = set()

        top_ids = set(top["player_id"])
        floor_conf = int(top["confidence"].min()) if len(top) else None
        floor_abs = int(top["confidence_abs"].min()) if len(top) else None

        # Bonus picks gated to startable players (falling back to full pool only if none startable)
        bonus_base = startable_pool if not startable_pool.empty else pool
        if pos == "DST":
            value_pool = bonus_base[bonus_base["salary"] <= bonus_base["salary"].median()]
        else:
            leads = bonus_base[(bonus_base["_team_pos_rank"] == 1) & (bonus_base["_usage_raw"] > 0)]
            value_pool = leads[leads["salary"] <= leads["salary"].median()] if not leads.empty else leads

        best_value_row = value_pool.loc[value_pool["_z_value"].idxmax()] if not value_pool.empty else None
        best_leverage_row = bonus_base.loc[bonus_base["_z_leverage"].idxmax()]

        badges_by_id = {}
        if best_value_row is not None:
            badges_by_id.setdefault(best_value_row["player_id"], []).append("Value Pick")
        badges_by_id.setdefault(best_leverage_row["player_id"], []).append("Leverage Pick")

        displayed_ids = set(top_ids)
        if best_value_row is not None:
            displayed_ids.add(best_value_row["player_id"])
        displayed_ids.add(best_leverage_row["player_id"])

        value_candidate_rows = []
        if pos in VALUE_CANDIDATE_POSITIONS and not tiered:
            candidates = (
                bonus_base[~bonus_base["player_id"].isin(displayed_ids)]
                .sort_values("_value_raw", ascending=False)
                .head(VALUE_CANDIDATE_TOP_N)
            )
            value_candidate_rows = [row for _, row in candidates.iterrows()]
            for row in value_candidate_rows:
                displayed_ids.add(row["player_id"])
                badges_by_id.setdefault(row["player_id"], []).append("Value Candidate")

        tier_counter = {}

        def mk(row, rank, is_bonus):
            tr = None
            if tiered and not is_bonus:
                t = price_tier(site, pos, row["salary"])
                tier_counter[t] = tier_counter.get(t, 0) + 1
                tr = tier_counter[t]
            return _build_row(
                pos, row, rank, is_bonus, badges_by_id.get(row["player_id"], []),
                team_implied_total, dst_miss,
                conf_cap=floor_conf if is_bonus else None,
                abs_cap=floor_abs if is_bonus else None,
                site=site, tiered=tiered, tier_rank=tr, ptsk_p75=ptsk_p75[pos],
                fragile_fill=tiered and row["player_id"] in fragile_fill,
            )

        for rank, (_, row) in enumerate(top.iterrows(), start=1):
            rows.append(mk(row, rank, False))

        bonus_rank = top_n + 1
        if best_value_row is None:
            print(
                f"NOTE: no eligible cheap/real-role value play found for {pos} "
                f"on {site}/{slate_id} -- no Value Pick bonus row added.",
                file=sys.stderr,
            )
        elif best_value_row["player_id"] not in top_ids:
            rows.append(mk(best_value_row, bonus_rank, True))
            bonus_rank += 1

        best_value_id = best_value_row["player_id"] if best_value_row is not None else None
        if best_leverage_row["player_id"] not in top_ids and best_leverage_row["player_id"] != best_value_id:
            rows.append(mk(best_leverage_row, bonus_rank, True))
            bonus_rank += 1

        for row in value_candidate_rows:
            rows.append(mk(row, bonus_rank, True))
            bonus_rank += 1

    return pd.DataFrame(rows, columns=cols)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", choices=["dk", "fd"], required=True)
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--week", type=int, required=True)
    parser.add_argument("--slate-id", type=str, required=True)
    parser.add_argument(
        "--out-dir", type=str, default=None,
        help="Write the CSV here instead of output/ (inputs are still read from output/)",
    )
    parser.add_argument(
        "--no-tiers", action="store_true",
        help="v3 behavior: flat top-N lists, Value Candidate rows, 20-column CSV",
    )
    args = parser.parse_args()

    tiered = TIERED_LISTS and not args.no_tiers
    sheet = build_cheat_sheet(args.site, args.slate_id, args.season, args.week, tiered=tiered)

    out_dir = Path(args.out_dir) if args.out_dir else OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"cheat_sheet_{args.site}_{args.slate_id}.csv"
    sheet.to_csv(out_path, index=False)

    print(f"Wrote {len(sheet)} cheat sheet row(s) to {out_path}")
    if not sheet.empty:
        for pos in TOP_N_BY_POSITION:
            pos_rows = sheet[sheet["position"] == pos]
            if not pos_rows.empty:
                extra = ""
                if tiered:
                    main = pos_rows[~pos_rows["is_bonus"].astype(bool)]
                    tc = main["price_tier"].value_counts()
                    extra = ", tiers " + " / ".join(
                        f"{t} {int(tc.get(t, 0))}" for t in TIER_ORDER if t in TIER_MIN[pos]
                    )
                print(
                    f"  {pos}: {len(pos_rows)} rows, confidence range "
                    f"{pos_rows['confidence'].min()}-{pos_rows['confidence'].max()}{extra}"
                )