"""
cheat_sheet.py  (v6, 2026-12-04; v5/v4 kept; v3 behavior preserved behind TIERED_LISTS=False / --no-tiers)
================================

v4 (owner request, 2026-11-24): (1) every row gets a color-coded tag bar (`tag_bar` column,
"tone:text" items joined by ";") -- a quick look at why the player made the list; (2) the list
per position is built by PRICE TIER (Premium / Mid / Value; DST Premium / Value) with per-tier
minimums, ranked by the unchanged quality score Q, so the sheet shows top plays at every price
point and is not just a re-sort of the projections. Value Candidate rows retire (Value-tier
minimums replace them). Fixed list sizes: QB 6 / RB 15 / WR 20 / TE 10 / DST 6. Columns 1-20
are unchanged; new columns are appended. Ownership never enters ranking. Tier cutoffs are
fixed dollars, "reasoned, not fitted" (analysis/nfl_cheat_sheet_v4/PLAN.md section 2d).

v5 (owner request, 2026-11-29; showdown parity): WR, TE and RB matchup text now uses the same
depth-tier split the showdown sheet uses (projections_matchup_showdown.py, same weekly stats).
WR1 / TE1 = the team's top target earner for that slate, read against the defense's factor for
that tier; WR2_3 / TE2_3 = everyone else. RB reads rushing points allowed and receiving points
allowed separately (tier from a carry/target-weighted blend). QB and DST keep the aggregate
factor. The rationale bullet and the matchup tag chip show the split. Five columns are appended
(matchup_split, matchup_split_tier, matchup_split_factor, matchup_rush_factor, matchup_rec_factor);
columns 1-20 are unchanged. Ranking (Q) still reads the aggregate matchup_tier, so list membership
and order do not change in v5, and --no-tiers output is byte-identical to v4.

v6 (owner request, 2026-12-04; "reflect the best plays at different price tiers, and each should score
well relative to its price"): (1) The 1-10 `confidence` grade is now the percentile rank of Q within
(position, price tier) among startable players (non-startable get 1), so a Value-tier 9 means "best
in its tier", not "elite overall". Q itself (`conf_basis`), list membership, order, and badges are
unchanged. The old absolute grade is kept in a new `confidence_abs` column. Bonus rows are still
capped at the lowest grade on the main list. Switch: GRADE_WITHIN_TIER (False restores v5 grades).
(2) A new "+X.X pts vs price" tag chip and `pts_vs_price` column: final_projection minus a straight
line (projection vs salary) fitted on this slate's own startable players at that position; green at
+1.0 or more, red at -1.0 or less. No stored file or new input. Switch: PTS_VS_PRICE. --no-tiers
(v3) output is byte-identical. Evidence (2021-25 history, 86 slates, plus 2026 live): Q beats plain
projection at picking points-over-salary-expectation in all 3 tiers and all 5 seasons (Value +1.72 vs
+1.49, Mid +1.50 vs +1.25, Premium +0.63 vs +0.54), so membership is kept. The old grade had
correlation -0.003 with scoring-well-for-price and 0.56 with salary; graded within tier, grade 1-3
averaged -0.25 pts over price and grade 8-10 averaged +1.69. pts-vs-price ranks scoring-well-for-
price better than Q (0.156 vs 0.105) and is calibrated (projected +2.3 -> actual +1.7).

Weekly "top plays" cheat sheet -- a ranked list per position (v4 sizes QB 6 / RB 15 /
WR 20 / TE 10 / DST 6; v3 --no-tiers sizes QB 5 / RB 10 / WR 15 / TE 5 / DST 5) for the
main classic slate, plus Value / Leverage bonus rows (Value Candidate rows only in v3), each row carrying a 1-10
confidence score, salary/projection/ownership for reference, and a short
plain-English rationale (newline-separated bullets). It is a data-grounded
GUIDE, not a validation or a prediction: every word in a bullet is meant to
match the number behind it. Design: analysis/cheat_sheet_v3/SPEC.md.

Composite score (unchanged from v2). For each position group every player is
z-scored within that position's own pool on the DFS game-theory factors that
apply to it and combined with FACTOR_WEIGHTS:

  - value       final_projection / (salary/1000)
  - ceiling     statline_p90 (Monte Carlo 90th-percentile outcome)
  - floor       statline_p10 (Monte Carlo 10th-percentile outcome)
  - matchup     matchup_factor. NOTE (2026-11-03): build_projections_statline.py
                neutralizes this to a flat 1.0 for QB/RB/WR/TE project-wide
                (neutral_skill_matchup=True; it measurably hurt projection
                accuracy; re-checked 2026-10-26 and 2026-11-03, verdict "keep
                neutralised"). DST's factor is real. So for skill positions
                this contributes nothing to the composite. The rationale's
                matchup bullet is a DIFFERENT, display-only signal -- see
                load_display_matchup_factors().
  - game_env    own team's implied_total for QB/RB/WR/TE; for DST, the
                OPPONENT's implied_total, inverted
  - usage       QB: proj_pass_att. RB: proj_rush_att + proj_targets.
                WR/TE: proj_targets. DST: not applicable (weights renormalized)

Ownership leverage (zscore(projection) - zscore(ownership)) is deliberately
EXCLUDED from the composite (real-data finding 2026-10-24, Jordan Love: it
answers "is this underowned?", not "is this good?"). It still drives the
"Leverage Pick" badge.

v3 changes (owner request, 2026-11-16)
--------------------------------------
1. Matchup words: 5 tiers on fixed cutoffs (smash spot / favorable / neutral /
   below average / tough), separate cutoffs for DST's own matchup_factor.
2. Game environment: 5 tiers (elite / plus / middling / low-scoring /
   bottom-tier; DST on the opponent's total: elite / plus / middling / tough /
   brutal), with game total and spread printed next to the implied total.
3. Range / bust risk no longer comes from the simulated floor (which is a
   fixed fraction of the projection, so it just encodes price/projection
   level). Skill positions get a Role Security score (0-100) from projected
   volume, team share, recent snap %, and stability flags (games played,
   missed time, usage trend, injury step-up dependence, questionable tag),
   and a bust-risk tier from that plus how often the player has actually
   dudded this season (a game under half his own season average). No salary
   term anywhere. Two bullets: "Usage" and "Range".
4. DST gets an "Upside setup" bullet (game environment, spread, game total,
   opposing sack rate and QB INT rate, rookie/low-sample QB, opposing skill
   injuries, weather) and a basic range of projection +/- the DST model's
   held-out typical miss, with the pick-six/safety caveat kept.
5. The "Builds" bullet (share of the user's built lineups) was removed
   2026-11-16 at the owner's request. (Value Candidate rows from the Wk9 Item
   A redesign are kept: top-5 raw $/pt RB/WR/TE not already shown.)
6. Confidence is an absolute quality score Q (see compute_quality()):
   composite strength percentile within the startable pool, role security
   (or DST setup), game environment, matchup, history -- fixed anchors, not
   re-standardized per slate. The main list is ranked by Q and gated on role
   security so a fragile role cannot hold a "top play" slot. Bonus rows use the same Q.
   Under v6 (GRADE_WITHIN_TIER) the 1-10 grade is a within-(position, price tier) rank of Q, so it never rises down the list within a tier but can rise across tiers; bonus rows are capped at the lowest main-list grade.
7. v8 (DK classic only, switch GRADE_FROM_HIT_PROB; False restores the prior grades): the 1-10 grade is a
   confidence vote against the other listed plays at the SAME position on the SAME slate. Each position has its
   own value bar (the salary multiple a typical startable player there clears 22% of the time, 2021-25: QB 3.9x,
   RB 2.9x, WR 3.0x, TE 3.2x, DST 3.5x) and upside bar (cleared 10%: 4.7/3.8/4.1/4.4/4.8x), because one 3x bar
   sorts by position (a typical QB clears 3x 46% of the time, RB 20%). A per-position logistic model (projection,
   salary, role security, game environment, favorite margin; 58 fitted coefficients plus 10 bars) gives p = chance of clearing
   the value bar. grade = clip(round(5 + (p / median_p - 1) / 0.08), 1, 10), median_p = this slate's main-list
   median at the position (DST step 0.16): 5 = a typical listed play, +8% relative chance per point. Chips show
   the absolute chances ("Value 2.9x+: NN%", "Upside 3.8x+: NN%"); columns p_value, p_upside, value_bar_x,
   upside_bar_x. Evidence (8+ vs <=4 hit the value bar): history QB 29.9/18.3, RB 37.4/29.3, WR 29.7/27.2,
   TE 33.6/25.1, DST no separation (23.2/25.8); 2026 QB 47/26, RB 48/24, WR 30/23, TE 24/16. The edge among
   already-listed players is modest: read it as stronger/weaker than the typical listed play, not an absolute
   chance. Bonus rows on DK are capped at 7 (not the main-list floor). The "pts vs price" chip is hidden and
   its column blank on DK. List membership and order are unchanged (still ranked by Q). FD keeps prior grades.
8. New badges appended to the existing badge string: Solid Value, Boom/Bust
   Dart, Fragile Chalk.

Value Pick eligibility (user decision, 2026-11-03, unchanged): the single top
usage-earner at the position on their OWN team, cheaper than the median
team-lead salary (Corey Kiner / Zay Flowers lessons). DST keeps the
cheap-half-of-the-position-pool rule. Only players with final_projection > 0
are eligible (status_check.py zeroes OUT players).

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

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "output"
DATA_DIR = REPO_ROOT / "data"

DEFENSE_POSITION_LABELS = {"DST", "D", "DEF"}

# Fixed per-position list sizes -- user-specified, held constant regardless
# of slate strength.
TOP_N_BY_POSITION = {"QB": 5, "RB": 10, "WR": 15, "TE": 5, "DST": 5}

# ---- v4: price tiers / tiered lists (PLAN.md sections 2d, 3a) ----------------
TIERED_LISTS = True      # False restores v3 selection and the 20-column CSV exactly
LIST_SIZE = {"QB": 6, "RB": 15, "WR": 20, "TE": 10, "DST": 6}
# (premium_floor, mid_floor); mid_floor None = two-tier position (DST). Under the lowest floor = Value.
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
VALUE_TIER_PTSK_PCTILE = 0.75   # "x.x pts/$1K" chip is green at/above this percentile of the position's startable pool

# ---- v5: WR/TE/RB matchup split (showdown parity, 2026-11-29) -----------------
# Depth-tier defense factors come from projections_matchup_showdown.py (same weekly stats file as the
# aggregate). They feed the rationale bullet, the matchup tag chip and the appended split columns only.
# compute_quality() (Q, ranking) still reads the aggregate _m_tier, so membership and order do not change.
DEPTH_TIER_POSITIONS = {"WR", "TE"}

FACTOR_WEIGHTS = {
    "value": 1.0,
    "ceiling": 0.75,
    "floor": 0.75,
    "matchup": 1.0,
    "game_env": 1.0,
    "usage": 1.0,
    "leverage": 1.0,
}

# Value Candidate rows (Wk9 Item A): RB/WR/TE only, top 5 by raw $/pt not
# already displayed.
VALUE_CANDIDATE_POSITIONS = {"RB", "WR", "TE"}
VALUE_CANDIDATE_TOP_N = 5

# ---- matchup tiers (SPEC A) -------------------------------------------------
MATCHUP_CUTS = [(1.15, "smash spot"), (1.05, "favorable"), (0.95, "neutral"), (0.85, "below average")]
DST_MATCHUP_CUTS = [(1.30, "smash spot"), (1.10, "favorable"), (0.90, "neutral"), (0.75, "below average")]

# ---- game environment tiers (SPEC B) ----------------------------------------
# Relative to the slate's own mean implied team total.
GAME_ENV_MARGIN = 2.0
GAME_ENV_STRONG = 5.0
ENV_NAMES_SKILL = ["elite", "plus", "middling", "low-scoring", "bottom-tier"]
ENV_NAMES_DST = ["elite", "plus", "middling", "tough", "brutal"]
SPREAD_PICKEM = 0.5

HISTORY_DIFF_MARGIN = 3.0

# ---- role security (SPEC C3) ------------------------------------------------
VOL_BARS = {"QB": (28.0, 36.0), "RB": (8.0, 18.0), "WR": (4.0, 8.5), "TE": (3.8, 7.8)}
SHARE_BARS = {"RB": (0.30, 0.75), "WR": (0.12, 0.26), "TE": (0.12, 0.24)}
SNAP_BARS = {"QB": (0.50, 0.95), "RB": (0.35, 0.75), "WR": (0.55, 0.85), "TE": (0.55, 0.85)}
W_VOL, W_SHARE, W_SNAP, W_STAB = 0.30, 0.20, 0.20, 0.30
RS_TIERS = [(85.0, "locked-in role"), (65.0, "solid role"), (45.0, "partial role")]  # else fragile
STEPUP_UNPROVEN_FRAC = 0.25
STEPUP_COUNT_FRAC = 0.10
# Confirmed-vacancy inheritor (2026-11-16 reassessment, analysis/cheat_sheet_stepup/RESULTS.md): the step-up
# player's usage inputs are the BASE engine's (e.g. 2.8 carries), not the vacated work, so volume is rescaled by
# final_projection/engine_projection, and a "sole healthy option" (no teammate at the position with a startable
# final projection) gets a lighter stability penalty. 0 / False switches restore v3 behavior.
STEPUP_USAGE_FROM_ENGINE = True
SOLE_TEAMMATE_MIN_PROJ = 5.0
STEPUP_UNPROVEN_T_SOLE = 0.15   # replaces the 0.35 "unproven" stability penalty when sole

# ---- bust-risk tier (SPEC C4) -----------------------------------------------
W_RS_IN_RISK, W_CONS_IN_RISK = 0.65, 0.35
DUD_FRAC = 0.5          # a "dud" is a game under half the player's own season average
DUD_SHRINK_K = 4
DUD_RATE_FLOOR_CAP = 0.5
RISK_TIERS = [(30.0, "low bust risk"), (42.0, "moderate bust risk"), (55.0, "elevated bust risk")]  # else high
DEFAULT_POS_DUD_RATE = {"QB": 0.066, "RB": 0.206, "WR": 0.225, "TE": 0.277}

# ---- confidence / membership (SPEC F, G) ------------------------------------
STARTABLE_MIN_PROJ = {"QB": 12.0, "RB": 5.0, "WR": 5.0, "TE": 4.0, "DST": 0.0}
CONF_W_STRENGTH = 0.45
CONF_W_ROLE = 0.35
CONF_W_ENV = 0.08
CONF_W_MATCHUP = 0.05    # display matchup is deliberately not trusted for ranking; 0 removes it
CONF_W_HISTORY = 0.07
CONF_Q_LO, CONF_Q_HI = 0.40, 1.00
RS_MAIN_LIST_MIN = 45.0  # 0 disables the role gate on the main list
ENV_SCORE = {"elite": 1.0, "plus": 0.75, "middling": 0.5, "low-scoring": 0.25, "tough": 0.25,
             "bottom-tier": 0.0, "brutal": 0.0}
MATCHUP_SCORE = {"smash spot": 1.0, "favorable": 0.75, "neutral": 0.5, "below average": 0.25, "tough": 0.0}
GRADE_WITHIN_TIER = True   # v6: 1-10 grade = rank of Q within (position, price tier); False restores v5 grades
PTS_VS_PRICE = True        # v6 Step 2 chip/column; False restores v5 tag bar
GRADE_FROM_HIT_PROB = True   # v8: DK confidence = slate-relative chance of clearing the position value bar; False restores prior grades exactly
GRADE_BONUS_CAP_DK = 7   # DK bonus rows: never above neutral; they are not main-list plays
GRADE_LIFT_STEP = 0.08          # grade = clip(round(5 + (p/median_p - 1)/step), 1, 10); median_p = this slate's main-list median at the position
GRADE_LIFT_STEP_DST = 0.16      # DST: half the spread (no separation among listed DSTs in 2021-25)
GRADE_VALUE_BAR = {"QB": 3.9, "RB": 2.9, "WR": 3.0, "TE": 3.2, "DST": 3.5}    # x salary a typical startable player clears 22% (2021-25)
GRADE_UPSIDE_BAR = {"QB": 4.7, "RB": 3.8, "WR": 4.1, "TE": 4.4, "DST": 4.8}   # ... clears 10%
# Feature order: [1, ln(max(proj,0.5)), ln(salary/1000), role_security/100 (skill only), env/5, clip(fav,-14,14)/7]
GRADE_COEFS = {"QB": {"value": [2.0992, 1.8357, -4.4857, -0.4781, 0.5131, -0.2675], "upside": [1.866, 2.6416, -6.1328, -0.5138, 0.4442, -0.4335]},
               "RB": {"value": [-1.7337, 0.8414, -1.2811, 1.2195, 0.0817, 0.0474], "upside": [-0.9923, 0.5617, -1.9903, 1.6274, 0.1714, 0.0761]},
               "WR": {"value": [-2.0559, 0.8287, -0.8117, 0.3563, 0.245, -0.1549], "upside": [-2.0576, 0.9005, -1.5096, 0.3983, 0.2443, -0.1303]},
               "TE": {"value": [-1.147, 0.8545, -1.7158, 0.9225, 0.3418, -0.1719], "upside": [-2.3511, 1.6306, -2.4649, 0.2206, 0.2499, -0.1402]},
               "DST": {"value": [-1.2077, 1.3573, -2.573, 0.2497, 0.074], "upside": [-2.5943, 1.7261, -2.8563, 0.1785, -0.0417]}}

# ---- risk badges (SPEC G3) --------------------------------------------------
SOLID_VALUE_MIN_RS = 65.0
DART_MAX_RS = 45.0
FRAGILE_CHALK_OWN = 15.0
FRAGILE_CHALK_RS = 65.0

# ---- DST setup (SPEC D) -----------------------------------------------------
DST_TYPICAL_MISS = 4.3   # fallback; real value read from data/dst_recal_v2.json
DST_SETUP_TIERS = [(4, "strong"), (2, "good"), (0, "neutral")]  # else poor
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


# =============================================================================
# Loaders (each degrades to empty + a NOTE on stderr, never crashes)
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
    """The REAL (un-neutralized) per-team/position defense-vs-position ratio,
    for the rationale text only. Missing file degrades to neutral (1.0)."""
    path = OUTPUT_DIR / f"matchup_factors_{site}_{season}_{week}.csv"
    if not path.exists():
        print(f"NOTE: {path} not found -- rationale matchup clause will read "
              f"neutral (1.0) for every skill-position player.", file=sys.stderr)
        return {}
    mf = pd.read_csv(path)
    return {(r["team"], r["position"]): r["matchup_factor"] for _, r in mf.iterrows()}


def load_snap_recent(season: int, week: int) -> pd.DataFrame:
    """Offense snap rows from weeks BEFORE `week` with offense_snaps > 0, sorted
    by player/week. Empty frame (and a NOTE) if the file is missing."""
    path = DATA_DIR / f"snap_counts_{season}.parquet"
    cols = ["player_id", "week", "offense_snaps", "offense_pct"]
    try:
        s = pd.read_parquet(path)
        s = s[(s["week"] < week) & (s["offense_snaps"] > 0)]
        return s[cols].sort_values(["player_id", "week"]).reset_index(drop=True)
    except Exception as exc:  # noqa: BLE001 -- degrade, never crash
        print(f"NOTE: snap counts unavailable ({path.name}: {type(exc).__name__}) -- "
              f"usage bullets will read 'no snap data yet'.", file=sys.stderr)
        return pd.DataFrame(columns=cols)


def load_game_log(season: int, week: int, snaps: pd.DataFrame) -> dict:
    """{player_id: (n_games, n_duds)} for this season's weeks < `week`. A game
    counts when the player had offense snaps (falls back to any
    attempts/carries/targets when snap data is missing). A dud is a game under
    DUD_FRAC of the player's own season-average PPR points."""
    path = DATA_DIR / f"weekly_stats_{season}.parquet"
    try:
        ws = pd.read_parquet(path)
        if "season_type" in ws.columns:
            ws = ws[ws["season_type"] == "REG"]
        ws = ws[ws["week"] < week]
        if not snaps.empty:
            # Left-join from snaps: a snap-game with no stat line is a real
            # zero-point game (counts toward n and as a dud).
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
        print(f"NOTE: weekly game log unavailable ({path.name}: {type(exc).__name__}) -- "
              f"dud-rate falls back to the position rate.", file=sys.stderr)
        return {}


def load_rookie_ids(season: int) -> set:
    path = DATA_DIR / f"weekly_rosters_{season}.parquet"
    try:
        r = pd.read_parquet(path, columns=["gsis_id", "years_exp", "week"])
        last = r.sort_values("week").drop_duplicates("gsis_id", keep="last")
        return set(last.loc[last["years_exp"] == 0, "gsis_id"].dropna().astype(str))
    except Exception as exc:  # noqa: BLE001
        print(f"NOTE: rosters unavailable ({path.name}: {type(exc).__name__}) -- "
              f"rookie-QB clause skipped.", file=sys.stderr)
        return set()


def load_weather(season: int, week: int) -> dict:
    path = DATA_DIR / f"weather_{season}_wk{week}.csv"
    try:
        w = pd.read_csv(path)
        return {r["team"]: r for _, r in w.drop_duplicates("team").iterrows()}
    except Exception as exc:  # noqa: BLE001
        print(f"NOTE: weather unavailable ({path.name}: {type(exc).__name__}) -- "
              f"weather clause skipped.", file=sys.stderr)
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
    """Sack-rate / opposing-QB INT-rate / dropback features from dst_model, or
    {} if anything fails (the sack/INT/dropback clauses are then dropped)."""
    try:
        _here = str(Path(__file__).resolve().parent)
        if _here not in sys.path:
            sys.path.insert(0, _here)
        import dst_model
        veg = pd.DataFrame({
            "team": dst_rows["team"], "opponent": dst_rows["opponent"],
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
        print(f"NOTE: dst_model features unavailable ({type(exc).__name__}: {exc}) -- "
              f"DST sack/INT/dropback clauses skipped.", file=sys.stderr)
        return {}


# =============================================================================
# Scoring (composite unchanged from v2)
# =============================================================================

def zscore(series: pd.Series) -> pd.Series:
    """Mean-0/std-1 within whatever subset is passed in. A zero-variance
    pool maps to all zeros rather than NaN/inf."""
    std = series.std(ddof=0)
    if not std or np.isnan(std):
        return pd.Series(0.0, index=series.index)
    return (series - series.mean()) / std


def usage_value(row: pd.Series) -> float:
    pos = row["position"]
    if pos == "QB":
        return row["proj_pass_att"]
    if pos == "RB":
        return row["proj_rush_att"] + row["proj_targets"]
    if pos in ("WR", "TE"):
        return row["proj_targets"]
    return np.nan  # DST -- no usage factor


def score_position_group(group: pd.DataFrame, team_implied_total: dict) -> pd.DataFrame:
    g = group.copy()
    pos = g["position"].iloc[0]

    g["_value_raw"] = g["final_projection"] / (g["salary"] / 1000.0)
    g["_ceiling_raw"] = g["statline_p90"]
    g["_floor_raw"] = g["statline_p10"]
    g["_matchup_raw"] = g["matchup_factor"]
    if pos == "DST":
        g["_game_env_raw"] = -g["opponent"].map(team_implied_total)
    else:
        g["_game_env_raw"] = g["implied_total"]
    g["_usage_raw"] = g.apply(usage_value, axis=1)
    g["_leverage_raw"] = zscore(g["final_projection"]) - zscore(g["estimated_ownership_pct"])
    # Rank 1 = the single leading usage-earner at this position on their OWN
    # team (among teammates active this week).
    g["_team_pos_rank"] = g.groupby("team")["_usage_raw"].rank(ascending=False, method="first")

    factor_cols = {
        "value": "_value_raw", "ceiling": "_ceiling_raw", "floor": "_floor_raw",
        "matchup": "_matchup_raw", "game_env": "_game_env_raw", "usage": "_usage_raw",
    }
    weight_sum = pd.Series(0.0, index=g.index)
    composite = pd.Series(0.0, index=g.index)
    for factor, col in factor_cols.items():
        if g[col].isna().all():
            continue  # e.g. usage for DST -- excluded, not zero-filled
        z = zscore(g[col])
        w = FACTOR_WEIGHTS[factor]
        composite += w * z
        weight_sum += w
        g[f"_z_{factor}"] = z
    # Leverage deliberately excluded from the composite (see module docstring).
    g["_z_leverage"] = zscore(g["_leverage_raw"])

    g["composite_score"] = composite / weight_sum
    g["composite_z"] = zscore(g["composite_score"])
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
    """Slate-relative tier on the team's implied total (skill) or, inverted, the
    opponent's (DST)."""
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
    """Adds _rs, _role_tier, _risk, _risk_tier, _flags, _snap3, _snap_n, _share,
    _stepup_pts, _stepup_frac, _dud_n, _dud_games for QB/RB/WR/TE rows (NaN/''
    for DST). No salary term anywhere."""
    s = scored.copy()
    # snap % over the player's last <= 3 games (weeks already < target week)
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
    s["_share"] = np.where(s["position"] == "RB", rush_share, tgt_share)  # QB: unused

    for col in ("wrw_delta_pts", "wrw_wr_delta_pts", "wrw_te_delta_pts"):
        if col not in s.columns:
            s[col] = np.nan
    s["_stepup_pts"] = s[["wrw_delta_pts", "wrw_wr_delta_pts", "wrw_te_delta_pts"]].fillna(0).clip(lower=0).sum(axis=1)
    s["_stepup_frac"] = s["_stepup_pts"] / s["final_projection"]
    # sole healthy option: no OTHER player at the position on his team with a startable final projection
    startable = s[s["final_projection"] >= SOLE_TEAMMATE_MIN_PROJ].groupby(["team", "position"]).size()
    s["_n_mates"] = [max(int(startable.get((t, p), 0)) - (1 if fp >= SOLE_TEAMMATE_MIN_PROJ else 0), 0)
                     for t, p, fp in zip(s["team"], s["position"], s["final_projection"])]
    s["_sole"] = (s["_n_mates"] == 0) & (s["position"] == "RB")  # RB only: the only position the backtest supports
    if "engine_projection" not in s.columns:
        s["engine_projection"] = np.nan

    s["_dud_n"] = s["player_id"].map(lambda p: game_log.get(p, (0, 0))[0])
    s["_dud_games"] = s["player_id"].map(lambda p: game_log.get(p, (0, 0))[1])

    # pooled position dud rate over the startable pool
    pos_dud = dict(DEFAULT_POS_DUD_RATE)
    for p in ("QB", "RB", "WR", "TE"):
        q = s[(s["position"] == p) & (s["final_projection"] >= STARTABLE_MIN_PROJ[p]) & (s["_dud_n"] > 0)]
        if q["_dud_n"].sum() > 0:
            pos_dud[p] = float(q["_dud_games"].sum() / q["_dud_n"].sum())

    out = {k: [] for k in ("_rs", "_risk", "_flags", "_dud_rate", "_usage_eff")}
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
            opp_eff = max(opp_eff, opp * fp / eng)   # base-engine usage -> usage consistent with the final projection
        r_usage_eff = opp_eff
        out["_usage_eff"].append(r_usage_eff)
        V = lin(opp_eff, *VOL_BARS[p])
        if p == "QB":
            S = 1.0 if r["_team_pos_rank"] == 1 else 0.0
        else:
            S = lin(r["_share"], *SHARE_BARS[p]) if _is_num(r["_share"]) else 0.0
        if p != "QB" and frac >= STEPUP_COUNT_FRAC:
            S = 0.5  # share is inflated by the injury step-up; use neutral
        N = lin(r["_snap3"], *SNAP_BARS[p]) if _is_num(r["_snap3"]) else np.nan

        T, flags = 1.0, []
        gp = _num(r, "games_played", 0.0)
        gp = int(gp)
        if gp <= 2:
            T -= 0.40
            flags.append("no games yet this season" if gp == 0
                         else f"only {gp} {'game' if gp == 1 else 'games'} this season")
        elif gp <= 4:
            T -= 0.20
            flags.append(f"only {gp} games this season")
        pe = _num(r, "participation_effective")
        if _is_num(pe) and pe < 1:
            T -= 0.5 * (1 - pe)
            flags.append("missed recent time")
        ut = _num(r, "usage_trend_ratio")
        if _is_num(ut):
            if ut <= 0.80:
                T -= 0.25
                flags.append("usage trending down")
            elif ut <= 0.90:
                T -= 0.10
                flags.append("usage dipping")
            elif ut >= 1.15:
                flags.append("usage trending up")
        if frac >= STEPUP_UNPROVEN_FRAC:
            T -= STEPUP_UNPROVEN_T_SOLE if (STEPUP_USAGE_FROM_ENGINE and r["_sole"]) else 0.35
        elif frac >= STEPUP_COUNT_FRAC:
            T -= 0.15
        if str(r.get("injury_status", "")).upper() == "QUESTIONABLE":
            T -= 0.30
            flags.append("questionable")
        avg = _num(r, "dk_avg_ppg")
        if _is_num(avg) and fp - avg >= 3.0:
            T -= 0.10
        T = float(np.clip(T, 0.0, 1.0))

        parts = [(W_VOL, V), (W_SHARE, S), (W_STAB, T)] + ([(W_SNAP, N)] if _is_num(N) else [])
        RS = 100.0 * sum(w * v for w, v in parts) / sum(w for w, _ in parts)

        n, duds = r["_dud_n"], r["_dud_games"]
        dud_rate = (duds + DUD_SHRINK_K * pos_dud[p]) / (n + DUD_SHRINK_K)
        consistency = 100.0 * (1.0 - float(np.clip(dud_rate / DUD_RATE_FLOOR_CAP, 0, 1)))
        risk = 100.0 - (W_RS_IN_RISK * RS + W_CONS_IN_RISK * consistency)
        out["_rs"].append(RS)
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
# DST upside setup
# =============================================================================

def compute_dst_setup(scored: pd.DataFrame, df_pool: pd.DataFrame, df_full: pd.DataFrame,
                      team_implied_total: dict, avg_implied_total: float, team_ou: dict,
                      dst_feat: dict, rookie_ids: set, weather: dict,
                      snaps: pd.DataFrame = None, week: int = 0) -> pd.DataFrame:
    """Adds _setup_score, _setup_tier, _setup_rank, _setup_facts for DST rows.
    Every clause below traces to a source listed in SPEC D1; clauses whose data
    is unavailable are skipped (never guessed)."""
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
    qbs = (df_pool[df_pool["position"] == "QB"].sort_values("proj_pass_att", ascending=False)
           .drop_duplicates("team").set_index("team"))
    outs = df_full[(df_full.get("injury_status") == "OUT") & df_full["position"].isin(["RB", "WR", "TE"])] \
        if "injury_status" in df_full.columns else df_full.iloc[0:0]

    last_snap_wk = (snaps.groupby("player_id")["week"].max().to_dict()
                    if snaps is not None and not snaps.empty else {})
    scores, facts_out = {}, {}
    for idx, r in dst.iterrows():
        team, opp = r["team"], r["opponent"]
        pos_f, neg_f, sc = [], [], 0
        opp_it = team_implied_total.get(opp)
        own_it = team_implied_total.get(team)
        if _is_num(opp_it):
            d = round(opp_it, 1) - round(avg_implied_total, 1)
            d = round(d, 1)
            if d <= -GAME_ENV_STRONG:
                sc += 2
                pos_f.append(f"{opp} implied only {opp_it:.1f}, {-d:.1f} below the slate average")
            elif d <= -GAME_ENV_MARGIN:
                sc += 1
                pos_f.append(f"{opp} implied only {opp_it:.1f}, {-d:.1f} below the slate average")
            elif d >= GAME_ENV_STRONG:
                sc -= 2
                neg_f.append(f"{opp} implied {opp_it:.1f}, {d:.1f} above the slate average, works against")
            elif d >= GAME_ENV_MARGIN:
                sc -= 1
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
            gp = _num(q, "games_played", 0.0)
            gp = int(gp)
            gtxt = f"{gp} {'game' if gp == 1 else 'games'} this season"
            if str(q["player_id"]) in rookie_ids:
                sc += 1
                pos_f.append(f"rookie QB {q['player_name']} ({'no games yet this season' if gp == 0 else gtxt})")
                if gp <= 3:
                    sc += 1
            elif gp <= 3:
                sc += 1
                pos_f.append(f"{opp} QB {q['player_name']} has " +
                             ("no games yet this season" if gp == 0 else f"only {gtxt}"))
        if "dk_avg_ppg" in outs.columns and "games_played" in outs.columns:
            ko = outs[(outs["team"] == opp) & (outs["dk_avg_ppg"] >= OPP_OUT_MIN_PPG)
                      & (outs["games_played"] >= OPP_OUT_MIN_GAMES)]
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
            wind, gust, rain, temp = (_num(w, "wind_mph"), _num(w, "gust_mph"),
                                      _num(w, "precip_mm_hr"), _num(w, "temp_f"))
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

def _history_score(r: pd.Series) -> float:
    gp = _num(r, "games_played", 0.0)
    avg = _num(r, "dk_avg_ppg")
    if r["position"] != "DST" and gp <= 0:
        return 0.3
    if not _is_num(avg):
        return 0.3
    d = r["final_projection"] - avg
    if d >= HISTORY_DIFF_MARGIN:
        return 0.5
    if d <= -HISTORY_DIFF_MARGIN:
        return 0.7
    return 1.0


def compute_quality(scored: pd.DataFrame, site: str = None) -> pd.DataFrame:
    """Adds _startable, _strength, _q (absolute quality, 0-1) and confidence
    (1-10: within-(position, tier) percentile of Q when GRADE_WITHIN_TIER and site is given, else fixed
    anchors CONF_Q_LO / CONF_Q_HI); confidence_abs keeps the anchored grade."""
    s = scored.copy()
    s["_startable"] = s.apply(lambda r: r["final_projection"] >= STARTABLE_MIN_PROJ[r["position"]], axis=1)
    s["_strength"] = 0.0
    for _, g in s[s["_startable"]].groupby("position"):
        s.loc[g.index, "_strength"] = (g["composite_score"].rank(method="average") - 0.5) / len(g)
    hist = s.apply(_history_score, axis=1)
    env = s["_env_tier"].map(ENV_SCORE).fillna(0.5)
    mat = s["_m_tier"].map(MATCHUP_SCORE).fillna(0.5)
    role = np.where(
        s["position"] == "DST",
        np.clip((s["_setup_score"].fillna(0) + 2) / 8, 0, 1),
        s["_rs"].fillna(0) / 100.0,
    )
    s["_q"] = (CONF_W_STRENGTH * s["_strength"] + CONF_W_ROLE * role + CONF_W_ENV * env
               + CONF_W_MATCHUP * mat + CONF_W_HISTORY * hist)
    conf = 1 + 9 * ((s["_q"] - CONF_Q_LO) / (CONF_Q_HI - CONF_Q_LO)).clip(0, 1)
    s["confidence"] = conf.round().astype(int)
    s["confidence_abs"] = s["confidence"]
    if GRADE_WITHIN_TIER and site is not None:
        s["_ptier"] = [price_tier(site, p, sal) for p, sal in zip(s["position"], s["salary"])]
        st = s[s["_startable"]]
        pct = st.groupby(["position", "_ptier"])["_q"].rank(method="average", pct=True)
        s["confidence"] = 1
        s.loc[pct.index, "confidence"] = (1 + 9 * pct).round().astype(int)
    return s


def compute_hit_probs(s, team_implied_total, avg_implied_total):
    """Adds _pv/_pu: chance of clearing the position's value / upside bar (GRADE_VALUE_BAR / GRADE_UPSIDE_BAR x salary, DK).
    Missing inputs -> neutral (env/fav 0, role 0.5)."""
    s = s.copy(); s["_pv"] = np.nan; s["_pu"] = np.nan
    for i, r in s.iterrows():
        pos = r["position"]
        if pos not in GRADE_COEFS or not _is_num(r["salary"]) or r["salary"] <= 0:
            continue
        own = team_implied_total.get(r["team"]); opp = team_implied_total.get(r["opponent"])
        own = own if _is_num(own) else avg_implied_total; opp = opp if _is_num(opp) else avg_implied_total
        env = (avg_implied_total - opp) if pos == "DST" else (own - avg_implied_total)
        fav = float(np.clip(own - opp, -14, 14))
        x = [1.0, np.log(max(float(r["final_projection"]), 0.5)), np.log(float(r["salary"]) / 1000.0)]
        if pos != "DST":
            x.append((r["_rs"] if _is_num(r["_rs"]) else 50.0) / 100.0)
        x += [env / 5.0, fav / 7.0]
        for k, col in (("value", "_pv"), ("upside", "_pu")):
            s.at[i, col] = 1.0 / (1.0 + np.exp(-float(np.dot(GRADE_COEFS[pos][k], x))))
    return s


# =============================================================================
# Bullets
# =============================================================================

def load_split_matchup_factors(site: str, season: int, week: int) -> dict:
    """{(team, tier): matchup_factor} for WR1 / WR2_3 / TE1 / TE2_3 / RB_rush / RB_rec. Computed in memory by
    projections_matchup_showdown.build_matchup_factors_showdown(), the same function the showdown sheet's
    file comes from, so classic slates need no extra output file and FD gets its own receiving scoring.
    Any failure degrades to {} (NOTE on stderr) and the rationale keeps the aggregate wording."""
    try:
        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from projections_matchup_showdown import build_matchup_factors_showdown
        mf = build_matchup_factors_showdown(site, season, week)
    except Exception as exc:  # noqa: BLE001
        print(f"NOTE: depth-tier matchup split unavailable ({type(exc).__name__}: {exc}) -- WR/TE/RB "
              f"matchup text falls back to the aggregate factor.", file=sys.stderr)
        return {}
    return {(r["team"], r["tier"]): r["matchup_factor"] for _, r in mf.iterrows()}


def split_matchup(row: pd.Series, split: dict):
    """v5 split for one row, or None (QB and DST keep the aggregate; a missing factor also falls back).
    WR/TE: WR1 / TE1 = this slate's top target earner among the team's WRs / TEs (the showdown rule,
    from _team_pos_rank), otherwise WR2_3 / TE2_3. RB: rushing and receiving factors, with the tier
    from a carry/target-weighted blend of the two."""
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
        other_ok = other_mf == other_mf  # not NaN
        return {"label": label, "tier": _matchup_tier(mf), "factor": mf, "rush": np.nan, "rec": np.nan,
                "rush_tier": "", "rec_tier": "",
                "other_label": other_label if other_ok else "", "other_factor": other_mf,
                "other_tier": _matchup_tier(other_mf) if other_ok else ""}
    if pos == "RB":
        if (opp, "RB_rush") not in split or (opp, "RB_rec") not in split:
            return None
        rush = round(float(split[(opp, "RB_rush")]), 2)
        rec = round(float(split[(opp, "RB_rec")]), 2)
        ra, tg = _num(row, "proj_rush_att", 0.0), _num(row, "proj_targets", 0.0)
        blended = (ra * rush + tg * rec) / (ra + tg) if (ra + tg) > 0 else 1.0
        return {"label": "RB", "tier": _matchup_tier(blended), "factor": np.nan, "rush": rush, "rec": rec,
                "rush_tier": _matchup_tier(rush), "rec_tier": _matchup_tier(rec)}
    return None


def _split_of(row):
    """The row's v5 split dict, or None (--no-tiers, QB, DST, or no split available)."""
    sp = row.get("_split") if hasattr(row, "get") else None
    return sp if isinstance(sp, dict) else None


def matchup_bullet_split(row: pd.Series, split: dict) -> str:
    """v5 wording, matching the showdown sheet. WR/TE: the depth tier against the defense's factor for that
    tier, followed by a "teammates at <other tier>" segment giving the same defense's factor for the other
    WR/TE tier (omitted if unavailable). RB: rushing points and receiving points allowed, each with its own tier word."""
    opp = row["opponent"]
    if row["position"] == "RB":
        return (f"Matchup: {opp} allows {split['rush']:.2f}x league-avg rushing pts ({split['rush_tier']}), "
                f"{split['rec']:.2f}x receiving pts ({split['rec_tier']}) to RBs")
    disp = split["label"].replace("2_3", "2/3")
    note = "; small numbers, swings a lot" if split["label"] == "TE2_3" else ""
    gloss = "top target earner this slate" if split["label"].endswith("1") else f"other {row['position']}s this slate"
    other = ""
    if split.get("other_label") and split.get("other_factor") == split.get("other_factor"):
        o_note = "; small numbers, swings a lot" if split["other_label"] == "TE2_3" else ""
        other = (f"; teammates at {split['other_label'].replace('2_3', '2/3')}: "
                 f"{split['other_factor']:.2f}x ({split['other_tier']}{o_note})")
    return (f"Matchup ({disp} = {gloss}): {opp} allows {split['factor']:.2f}x league-avg "
            f"({split['tier']}{note}){other}")


def matchup_chip(row: pd.Series, split) -> tuple:
    """(tier word, chip text) for the tag bar's matchup chip. A split row shows the same number its
    rationale bullet shows; otherwise the v4 aggregate chip."""
    if split is None:
        mt = row["_m_tier"]
        return mt, f"{_cap(mt)} matchup ({float(row['_display_matchup']):.2f}x)"
    if row["position"] == "RB":
        return split["tier"], f"{_cap(split['tier'])} matchup (rush {split['rush']:.2f}x, rec {split['rec']:.2f}x)"
    disp = split["label"].replace("2_3", "2/3")
    return split["tier"], f"{_cap(split['tier'])} matchup, {disp} ({split['factor']:.2f}x)"


def matchup_bullet(row: pd.Series) -> str:
    # _display_matchup is the REAL defense-vs-position signal, NOT the
    # neutralized ranking column -- see module docstring.
    mf = row["_display_matchup"]
    tier = row["_m_tier"]
    if row["position"] == "DST":
        return f"Matchup: {mf:.2f}x matchup factor ({tier})"
    return f"Matchup: {row['opponent']} allows {mf:.2f}x league-avg to {row['position']}s ({tier})"


def env_bullet(row: pd.Series, avg_implied_total: float, team_implied_total: dict) -> str:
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
    """Returns (bullet_text, has_history). Real season-to-date history (DK's/FD's
    own displayed avg pts/game) -- NOT season_avg/recent_form, which are circular
    with final_projection. games_played isn't tracked for DST."""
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
        share = (f", {row['_share']:.0%} of RB carries"
                 if _is_num(row["_share"]) and not row["_stepup_frac"] >= STEPUP_COUNT_FRAC else "")
        text = (f"{touches:.1f} touches projected ({row['proj_rush_att']:.1f} carries + "
                f"{row['proj_targets']:.1f} targets{share})")
    else:
        share = (f" ({row['_share']:.0%} of team targets)"
                 if _is_num(row["_share"]) and not row["_stepup_frac"] >= STEPUP_COUNT_FRAC else "")
        text = f"{row['proj_targets']:.1f} targets projected{share}"
    if row["_stepup_frac"] >= STEPUP_COUNT_FRAC:
        text += f" + injury step-up worth {row['_stepup_pts']:.1f} pts"
        if STEPUP_USAGE_FROM_ENGINE and pos == "RB" and _is_num(row.get("_usage_eff")):
            text += (f"; inheriting vacated work puts him near {row['_usage_eff']:.0f} touches"
                     + (", with no other startable RB on the team" if row.get("_sole") else ""))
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
        return (f"Range: about {lo:.0f}–{hi:.0f} pts in a typical game (DST projections miss by "
                f"{dst_miss:.1f} pts on average, 2021-25); a defensive or return TD or a safety is "
                f"what pushes it higher, and those aren't modeled")
    n, d = int(row["_dud_n"]), int(row["_dud_games"])
    if n > 0:
        dud = f"under half his average in {d} of {n} games"
    else:
        dud = "no games logged yet" if row.get("_log_ok", True) else "game log unavailable"
    return f"Range: {row['statline_p10']:.1f}–{row['statline_p90']:.1f} pts ({row['_risk_tier']}; {dud})"


def setup_bullet(row: pd.Series) -> str:
    rank = int(row["_setup_rank"])
    n = int(row["_setup_n"])
    facts = row["_setup_facts"] or "no standout factors either way"
    return f"Upside setup: {row['_setup_tier']}, #{rank} of {n} on the slate: {facts}"


def build_rationale(row: pd.Series, avg_implied_total: float, team_implied_total: dict,
                    dst_miss: float, split: dict = None) -> tuple:
    history_line, has_history = history_bullet(row)
    is_dst = row["position"] == "DST"
    matchup = matchup_bullet_split(row, split) if split is not None else matchup_bullet(row)
    bullets = [
        matchup,
        env_bullet(row, avg_implied_total, team_implied_total),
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
# v5 (appended after V4): WR/TE/RB depth-tier split. Blank / NaN for QB, DST and --no-tiers.
V5_EXTRA_COLUMNS = [
    "matchup_split", "matchup_split_tier", "matchup_split_factor", "matchup_rush_factor", "matchup_rec_factor",
]
# v6 (appended after V5): absolute (v5) grade and points-vs-price. Tiered lists only.
V6_EXTRA_COLUMNS = ["confidence_abs", "pts_vs_price"]
# v7 (appended after V6): chance of clearing the position value / upside bar. DK tiered lists only.
V7_EXTRA_COLUMNS = ["p_value", "p_upside", "value_bar_x", "upside_bar_x"]


# =============================================================================
# v4: price tiers, tiered selection, tag bar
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
    """Pick LIST_SIZE[pos] rows by quality Q with per-tier minimums/maximums.
    Returns (rows_df sorted by Q, set of fragile-fill player_ids).
    1) top `min` per tier from the role-gated pool; a short tier is filled from startable-but-fragile
       players (they keep their red role/risk chip); 2) remaining slots by Q across tiers within `max`.
    Tiers whose pool is short get a NOTE on stderr."""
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
                print(f"NOTE: {pos} {t} tier has only {count[t]}/{need} startable players on "
                      f"{site}/{slate_id}.", file=sys.stderr)
    for idx, r in g.iterrows():
        if len(chosen) >= size:
            break
        if idx in chosen:
            continue
        if count[r["_tier"]] >= TIER_MAX[pos][r["_tier"]]:
            continue
        chosen.append(idx)
        count[r["_tier"]] += 1
    if len(chosen) < size:
        print(f"NOTE: only {len(chosen)}/{size} eligible {pos} players found for {site}/{slate_id}.",
              file=sys.stderr)
    allp = pd.concat([g, st[st.index.isin(chosen) & ~st.index.isin(g.index)]])
    out = allp.loc[chosen].sort_values(key, ascending=False)
    return out, fragile


TAG_ROLE_TONE = {"locked-in role": "pos", "solid role": "neu", "partial role": "warn",
                 "fragile role": "neg", "unproven new role": "warn"}
TAG_RISK_TONE = {"low bust risk": "pos", "moderate bust risk": "neu", "elevated bust risk": "warn",
                 "high bust risk": "neg"}
TAG_MATCHUP_TONE = {"smash spot": "pos", "favorable": "pos", "neutral": "neu",
                    "below average": "neg", "tough": "neg"}
TAG_ENV_TONE = {"elite": "pos", "plus": "pos", "middling": "neu", "low-scoring": "neg",
                "bottom-tier": "neg", "tough": "neg", "brutal": "neg"}
TAG_SETUP_TONE = {"strong": "pos", "good": "pos", "neutral": "neu", "poor": "neg"}
TAG_TIER_TONE = {"Premium": "prem", "Mid": "mid", "Value": "val"}


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _history_trend(row: pd.Series) -> str:
    """'Proj above avg (+4.1)' / 'Proj below avg (-3.5)' only when the gap clears HISTORY_DIFF_MARGIN
    and real history exists; else ''."""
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
    """'tone:text' items joined by ';'. Every number comes from the same field the rationale uses."""
    pos = row["position"]
    items = [(TAG_TIER_TONE[tier], tier)]
    mt_word, mt_text = matchup_chip(row, _split_of(row))
    items.append((TAG_MATCHUP_TONE.get(mt_word, "neu"), mt_text))
    et = row["_env_tier"]
    tot = team_implied_total.get(row["opponent"]) if pos == "DST" else row["implied_total"]
    items.append((TAG_ENV_TONE.get(et, "neu"),
                  f"{_cap(et)} env ({'opp ' if pos == 'DST' else ''}{tot:.1f})" if _is_num(tot) else f"{_cap(et)} env"))
    if pos == "DST":
        st = row["_setup_tier"]
        if st:
            items.append((TAG_SETUP_TONE.get(st, "neu"),
                          f"Setup {st} (#{int(row['_setup_rank'])}/{int(row['_setup_n'])})"))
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
    if PTS_VS_PRICE and _is_num(pvp):
        items.append(("pos" if pvp >= 1.0 else ("neg" if pvp <= -1.0 else "neu"), f"{pvp:+.1f} pts vs price"))
    pv, pu = row.get("_pv"), row.get("_pu")
    if GRADE_FROM_HIT_PROB and _is_num(pv):
        g = int(row["confidence"])
        items.append(("pos" if g >= 8 else ("neg" if g <= 3 else "neu"), f"Value {GRADE_VALUE_BAR[pos]:.1f}x+: {pv:.0%}"))
        items.append(("pos" if pu >= 0.15 else ("neg" if pu < 0.06 else "neu"), f"Upside {GRADE_UPSIDE_BAR[pos]:.1f}x+: {pu:.0%}"))
    trend = _history_trend(row)
    if trend:
        items.append(("neu", trend))
    return ";".join(f"{tone}:{text}" for tone, text in items)


def _risk_badges(row: pd.Series, base_badges: list, value_tier_row: bool = False,
                 fragile_fill: bool = False, ptsk_p75: float = np.inf) -> list:
    """Solid Value / Boom/Bust Dart / Fragile Chalk (skill positions only).
    A Value-tier row (tiered lists only) must
    clear the green pts/$1K chip bar (>= ptsk_p75) to earn Solid Value. A fragile fill in any
    tier is a warning row, so it always gets Boom/Bust Dart."""
    if row["position"] == "DST":
        return []
    tags = []
    badge_val = any(b in ("Value Pick", "Value Candidate") for b in base_badges)
    is_val = value_tier_row or badge_val
    rs, tier = row["_rs"], row["_risk_tier"]
    ptsk = row["final_projection"] / (row["salary"] / 1000.0)
    # v4 tiered lists only (v3 / --no-tiers behavior is unchanged): bar = the green pts/$1K chip. An OR
    # confidence>=4 clause was tried and let ~all rows through, so it is not used.
    good_value = (not value_tier_row) or ptsk >= ptsk_p75
    if is_val and good_value and rs >= SOLID_VALUE_MIN_RS and tier in ("low bust risk", "moderate bust risk"):
        tags.append("Solid Value")
    if (is_val or fragile_fill) and (rs < DART_MAX_RS or tier == "high bust risk" or fragile_fill):
        tags.append("Boom/Bust Dart")
    sole_inheritor = STEPUP_USAGE_FROM_ENGINE and bool(row.get("_sole")) and row["_stepup_frac"] >= STEPUP_COUNT_FRAC
    if (not sole_inheritor) and row["estimated_ownership_pct"] >= FRAGILE_CHALK_OWN and (
            rs < FRAGILE_CHALK_RS or tier in ("elevated bust risk", "high bust risk")):
        tags.append("Fragile Chalk")
    return tags


def _build_row(pos: str, row: pd.Series, rank, is_bonus: bool, base_badges: list,
               avg_implied_total: float, team_implied_total: dict, dst_miss: float,
               conf_cap: int = None, abs_cap: int = None, site: str = "dk", tiered: bool = False,
               tier_rank=None, ptsk_p75: float = np.inf, fragile_fill: bool = False) -> dict:
    sp = _split_of(row) if tiered else None
    top_factors, rationale = build_rationale(row, avg_implied_total, team_implied_total, dst_miss, split=sp)
    tier = price_tier(site, pos, row["salary"])
    badge = ", ".join(list(base_badges) + _risk_badges(row, base_badges, value_tier_row=tiered and tier == "Value",
                                                                fragile_fill=fragile_fill, ptsk_p75=ptsk_p75))
    is_dst = pos == "DST"
    return {
        "price_tier": tier,
        "tier_rank": tier_rank if tier_rank is not None else np.nan,
        "tier_band": tier_band(site, pos, tier),
        "matchup_tier": row["_m_tier"],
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
        "p_value": round(float(row["_pv"]), 3) if _is_num(row.get("_pv")) else np.nan,
        "p_upside": round(float(row["_pu"]), 3) if _is_num(row.get("_pu")) else np.nan,
        "value_bar_x": GRADE_VALUE_BAR.get(pos, np.nan) if _is_num(row.get("_pv")) else np.nan,
        "upside_bar_x": GRADE_UPSIDE_BAR.get(pos, np.nan) if _is_num(row.get("_pv")) else np.nan,
    }


def build_cheat_sheet(site: str, slate_id: str, season: int, week: int,
                      tiered: bool = None) -> pd.DataFrame:
    tiered = TIERED_LISTS if tiered is None else tiered
    cols = OUTPUT_COLUMNS + V4_EXTRA_COLUMNS + V5_EXTRA_COLUMNS + (V6_EXTRA_COLUMNS if (GRADE_WITHIN_TIER or PTS_VS_PRICE) else []) + (V7_EXTRA_COLUMNS if (GRADE_FROM_HIT_PROB and site == "dk") else []) if tiered else OUTPUT_COLUMNS
    df_full = read_final_projections(site, slate_id)
    df = df_full[df_full["final_projection"] > 0].copy()
    team_implied_total = df.drop_duplicates("team").set_index("team")["implied_total"].to_dict()
    avg_implied_total = float(np.mean(list(team_implied_total.values()))) if team_implied_total else 0.0
    team_ou = (df.drop_duplicates("team").set_index("team")["over_under"].to_dict()
               if "over_under" in df.columns else {})

    scored = []
    for pos, group in df.groupby("position"):
        if pos not in TOP_N_BY_POSITION:
            continue  # ignore anything outside the five tracked positions
        scored.append(score_position_group(group, team_implied_total))
    if not scored:
        return pd.DataFrame(columns=cols)
    scored_df = pd.concat(scored, ignore_index=True)

    # Display-only real DVP signal for the matchup bullet (see docstring).
    display_matchup = load_display_matchup_factors(site, season, week)
    scored_df["_display_matchup"] = scored_df.apply(
        lambda r: r["matchup_factor"] if r["position"] == "DST"
        else display_matchup.get((r["opponent"], r["position"]), 1.0),
        axis=1,
    )
    scored_df["_m_tier"] = scored_df.apply(
        lambda r: _matchup_tier(round(float(r["_display_matchup"]), 2), r["position"] == "DST"), axis=1)
    scored_df["_env_tier"] = scored_df.apply(
        lambda r: env_tier(r, avg_implied_total, team_implied_total), axis=1)
    # v5: WR/TE/RB depth-tier split for the rationale and tag chip (tiered lists only; ranking untouched)
    if tiered:
        split_factors = load_split_matchup_factors(site, season, week)
        scored_df["_split"] = pd.Series([split_matchup(r, split_factors) for _, r in scored_df.iterrows()],
                                        index=scored_df.index, dtype=object)
    else:
        scored_df["_split"] = None

    # Role security / bust risk (skill) and upside setup (DST)
    snaps = load_snap_recent(season, week)
    game_log = load_game_log(season, week, snaps)
    scored_df = compute_role_security(scored_df, df, snaps, game_log)
    scored_df["_log_ok"] = bool(game_log)

    dst_rows = scored_df[scored_df["position"] == "DST"]
    dst_feat = load_dst_features(season, week, dst_rows, team_implied_total, team_ou) if not dst_rows.empty else {}
    rookie_ids = load_rookie_ids(season) if not dst_rows.empty else set()
    weather = load_weather(season, week) if not dst_rows.empty else {}
    scored_df = compute_dst_setup(scored_df, df, df_full, team_implied_total, avg_implied_total,
                                  team_ou, dst_feat, rookie_ids, weather, snaps, week)
    scored_df = compute_quality(scored_df, site=site if tiered else None)
    if tiered and GRADE_FROM_HIT_PROB and site == "dk":
        scored_df = compute_hit_probs(scored_df, team_implied_total, avg_implied_total)
    scored_df["_pvp"] = np.nan
    if PTS_VS_PRICE and not (tiered and GRADE_FROM_HIT_PROB and site == "dk"):
        for pos, g in scored_df.groupby("position"):
            fit = g[g["_startable"]]
            if len(fit) >= 5 and fit["salary"].nunique() > 2:
                c = np.polyfit(fit["salary"] / 1000.0, fit["final_projection"], 1)
                scored_df.loc[g.index, "_pvp"] = g["final_projection"] - np.polyval(c, g["salary"] / 1000.0)
    dst_miss = load_dst_typical_miss()

    ptsk_p75 = {p: float(g.loc[g["_startable"], "_value_raw"].quantile(VALUE_TIER_PTSK_PCTILE))
                for p, g in scored_df.groupby("position")}

    rows = []
    for pos, top_n in (LIST_SIZE if tiered else TOP_N_BY_POSITION).items():
        pool = scored_df[scored_df["position"] == pos]
        if pool.empty:
            print(f"WARNING: no eligible {pos} players found for {site}/{slate_id} "
                  f"-- skipping (thin/empty slate for this position).", file=sys.stderr)
            continue

        # Main list: startable players (and, for skill positions, a real
        # enough role) ranked by absolute quality Q.
        elig = pool[pool["_startable"]]
        if pos != "DST":
            elig = elig[elig["_rs"] >= RS_MAIN_LIST_MIN]
        if len(elig) < top_n and not tiered:
            print(f"NOTE: only {len(elig)}/{top_n} eligible {pos} players found "
                  f"for {site}/{slate_id}.", file=sys.stderr)
        if tiered:
            top, fragile_fill = select_tiered(elig, pool[pool["_startable"]], pos, site, slate_id)
            top = top.reset_index(drop=True)
        else:
            top = elig.sort_values(["_q", "composite_score"], ascending=False).head(top_n).reset_index(drop=True)
            fragile_fill = set()
        top_ids = set(top["player_id"])
        dk_grade = tiered and GRADE_FROM_HIT_PROB and site == "dk" and "_pv" in top.columns
        grade_med = float(top["_pv"].median()) if dk_grade and top["_pv"].notna().any() else np.nan

        def slate_grade(r):
            """DK: 5 = median main-list play at this position on this slate; step GRADE_LIFT_STEP per +8% relative chance."""
            if not (_is_num(grade_med) and grade_med > 0 and _is_num(r.get("_pv"))):
                return int(r["confidence"])
            step = GRADE_LIFT_STEP_DST if pos == "DST" else GRADE_LIFT_STEP
            return int(np.clip(np.round(5 + (float(r["_pv"]) / grade_med - 1) / step), 1, 10))
        if dk_grade:
            top["confidence"] = [slate_grade(r) for _, r in top.iterrows()]
        floor_conf = int(top["confidence"].min()) if len(top) else None
        floor_abs = int(top["confidence_abs"].min()) if len(top) else None

        # Guaranteed Value/Leverage slots (user decision, 2026-10-24) and the
        # Value Pick eligibility rule (user decision, 2026-11-03) are
        # unchanged from v2, drawn from the full position pool: Value Pick =
        # best $/pt among the team-lead players cheaper than the median lead
        # salary (DST: cheap half of the pool); Leverage Pick = best
        # projection-minus-ownership z.
        if pos == "DST":
            value_pool = pool[pool["salary"] <= pool["salary"].median()]
        else:
            leads = pool[(pool["_team_pos_rank"] == 1) & (pool["_usage_raw"] > 0)]
            value_pool = leads[leads["salary"] <= leads["salary"].median()] if not leads.empty else leads
        best_value_row = (
            value_pool.loc[value_pool["_z_value"].idxmax()] if not value_pool.empty else None
        )
        best_leverage_row = pool.loc[pool["_z_leverage"].idxmax()]
        badges_by_id = {}
        if best_value_row is not None:
            badges_by_id.setdefault(best_value_row["player_id"], []).append("Value Pick")
        badges_by_id.setdefault(best_leverage_row["player_id"], []).append("Leverage Pick")

        displayed_ids = set(top_ids)
        if best_value_row is not None:
            displayed_ids.add(best_value_row["player_id"])
        displayed_ids.add(best_leverage_row["player_id"])

        # Value Candidate rows (Wk9 Item A): RB/WR/TE, top 5 by raw $/pt not
        # already displayed.
        value_candidate_rows = []
        if pos in VALUE_CANDIDATE_POSITIONS and not tiered:
            candidates = pool[~pool["player_id"].isin(displayed_ids)].sort_values(
                "_value_raw", ascending=False).head(VALUE_CANDIDATE_TOP_N)
            value_candidate_rows = [row for _, row in candidates.iterrows()]
            for row in value_candidate_rows:
                displayed_ids.add(row["player_id"])
                badges_by_id.setdefault(row["player_id"], []).append("Value Candidate")

        tier_counter = {}

        def mk(row, rank, is_bonus, dk_grade=dk_grade, slate_grade=slate_grade):
            tr = None
            if tiered and not is_bonus:
                t = price_tier(site, pos, row["salary"])
                tier_counter[t] = tier_counter.get(t, 0) + 1
                tr = tier_counter[t]
            if dk_grade:
                row = row.copy()
                row["confidence"] = min(slate_grade(row), GRADE_BONUS_CAP_DK) if is_bonus else slate_grade(row)
            return _build_row(pos, row, rank, is_bonus, badges_by_id.get(row["player_id"], []),
                              avg_implied_total, team_implied_total, dst_miss,
                              conf_cap=floor_conf if (is_bonus and not dk_grade) else None,
                              abs_cap=floor_abs if (is_bonus and not dk_grade) else None,
                              site=site, tiered=tiered, tier_rank=tr, ptsk_p75=ptsk_p75[pos],
                              fragile_fill=tiered and row["player_id"] in fragile_fill)

        for rank, (_, row) in enumerate(top.iterrows(), start=1):
            rows.append(mk(row, rank, False))

        bonus_rank = top_n + 1
        if best_value_row is None:
            print(f"NOTE: no eligible cheap/real-role value play found for {pos} "
                  f"on {site}/{slate_id} -- no Value Pick bonus row added.", file=sys.stderr)
        elif best_value_row["player_id"] not in top_ids:
            rows.append(mk(best_value_row, bonus_rank, True))
            bonus_rank += 1
        best_value_id = best_value_row["player_id"] if best_value_row is not None else None
        if (best_leverage_row["player_id"] not in top_ids
                and best_leverage_row["player_id"] != best_value_id):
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
    parser.add_argument("--out-dir", type=str, default=None,
                        help="Write the CSV here instead of output/ (inputs are still read from output/)")
    parser.add_argument("--no-tiers", action="store_true",
                        help="v3 behavior: flat top-N lists, Value Candidate rows, 20-column CSV")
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
                    extra = ", tiers " + " / ".join(f"{t} {int(tc.get(t, 0))}" for t in TIER_ORDER if t in TIER_MIN[pos])
                print(f"  {pos}: {len(pos_rows)} rows, confidence range "
                      f"{pos_rows['confidence'].min()}-{pos_rows['confidence'].max()}{extra}")
