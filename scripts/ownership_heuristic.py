"""
ownership_heuristic.py
=======================

Session 4.1 / 11.0 / 15.3 -- Chalk Score & Estimated Ownership Heuristic.
Phase 3 Audit Fix (2026-12-21):
  - All 5 percentile features now rank strictly over active players
    (final_projection > 0 and not OUT/DOUBTFUL/IR/INACTIVE/SUSPENDED),
    preventing inactive/scratched rows from compressing active scores.
  - share_real_signal (Decision #8/#9) now averages strictly over active
    skill rows with non-null participation_effective (excluding DST/K NaNs
    and 0-proj inactive bench rows so dampening never silently disables
    mid-season).
  - Added FanDuel Classic 0.5-PPR FLEX budget split (54% RB / 34% WR / 12% TE).
  - Added water-filling cap in compute_estimated_ownership() so capping a
    player at 100% redistributes overflow rather than shrinking group totals.
  - Standalone CLI now supports --slate-id alongside --week.
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_salaries import SITE_CONFIGS  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
OUTPUT_DIR = REPO_ROOT / "output"

NAME_RECOGNITION_PATH = DATA_DIR / "name_recognition_flags.csv"

VALUE_WEIGHT = 0.35
PROJECTION_WEIGHT = 0.15
SALARY_TIER_WEIGHT = 0.15
VEGAS_WEIGHT = 0.20
OVER_UNDER_WEIGHT = 0.15
MAX_NAME_RECOGNITION_BONUS = 20

PARTICIPATION_CONFIDENCE_FLOOR = 0.35
VALUE_SALARY_FLOOR = 2400
MIN_GROUP_SIZE_FOR_RELIABLE_PERCENTILE = 5
INACTIVE_INJURY_STATUSES = {"OUT", "DOUBTFUL", "IR", "INACTIVE", "SUSPENDED"}

FLEX_ELIGIBLE_POSITIONS = {"RB", "WR", "TE"}

# Site-specific FLEX budget split (RB/WR/TE). DK measured from 2026 real %Drafted;
# FD 0.5-PPR tilts heavier RB / lighter TE than DK full-PPR.
FLEX_SPLIT_BY_SITE = {
    "dk": {"RB": 0.49, "WR": 0.34, "TE": 0.17},
    "fd": {"RB": 0.54, "WR": 0.34, "TE": 0.12},
}

OWNERSHIP_SOFTMAX_TEMPERATURE = 15.0
OWNERSHIP_SOFTMAX_TEMPERATURE_BY_POSITION = {
    "QB": 14.0,
    "RB": 11.0,
    "WR": 17.0,
    "TE": 17.0,
}


def _active_mask(df: pd.DataFrame) -> pd.Series:
    proj = pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0)
    active = proj > 0.0
    if "injury_status" in df.columns:
        inj_bad = df["injury_status"].astype(str).str.upper().isin(INACTIVE_INJURY_STATUSES)
        active = active & ~inj_bad
    return active


def load_final_projections(site: str, slate_or_week: str) -> pd.DataFrame:
    path = OUTPUT_DIR / f"final_projections_{site}_{slate_or_week}.csv"
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Run build_projections_statline.py --site {site} "
            f"--slate-id {slate_or_week} first."
        )
    df = pd.read_csv(path, dtype={"player_id": str})
    required = {
        "player_id", "player_name", "position", "salary",
        "final_projection", "implied_total", "over_under",
    }
    missing = required - set(df.columns)
    if missing:
        raise SystemExit(f"{path} is missing expected columns: {sorted(missing)}.")
    return df


def load_name_recognition_flags() -> pd.DataFrame:
    cols = ["player_id", "player_name", "flag_weight", "notes"]
    if not NAME_RECOGNITION_PATH.exists():
        print(
            f"NOTE: {NAME_RECOGNITION_PATH} not found -- every player gets "
            f"a 0 name-recognition bonus.",
            file=sys.stderr,
        )
        return pd.DataFrame(columns=["player_id", "flag_weight"])

    df = pd.read_csv(NAME_RECOGNITION_PATH, dtype={"player_id": str})
    missing = set(cols[:3]) - set(df.columns)
    if missing:
        raise SystemExit(
            f"{NAME_RECOGNITION_PATH} is missing expected columns: {sorted(missing)}."
        )
    out_of_range = df[(df["flag_weight"] < 0) | (df["flag_weight"] > MAX_NAME_RECOGNITION_BONUS)]
    if not out_of_range.empty:
        raise SystemExit(
            f"{NAME_RECOGNITION_PATH} has flag_weight values outside "
            f"0-{MAX_NAME_RECOGNITION_BONUS} for: "
            f"{out_of_range['player_name'].tolist()}."
        )
    return df[["player_id", "flag_weight"]].drop_duplicates(subset=["player_id"])


def build_position_group(df: pd.DataFrame, site: str) -> pd.Series:
    defense_values = SITE_CONFIGS[site]["defense_position_values"]
    return df["position"].where(~df["position"].isin(defense_values), "DST")


def compute_chalk_scores(df: pd.DataFrame, site: str, group_col: str = None) -> pd.DataFrame:
    df = df.copy()
    if group_col is None:
        df["position_group"] = build_position_group(df, site)
        group_col = "position_group"

    active = _active_mask(df)
    use_active_filter = bool(active.any())
    rank_mask = active if use_active_filter else pd.Series(True, index=df.index)

    group_counts = df.loc[rank_mask].groupby(group_col).size()
    thin_groups = group_counts[group_counts < MIN_GROUP_SIZE_FOR_RELIABLE_PERCENTILE]
    if not thin_groups.empty:
        print(
            f"WARNING: value_percentile/salary_tier_score/raw_projection_percentile "
            f"are less meaningful for thin active '{group_col}' groups -- sizes: "
            f"{thin_groups.to_dict()}",
            file=sys.stderr,
        )

    effective_salary = pd.to_numeric(df["salary"], errors="coerce").clip(lower=VALUE_SALARY_FLOOR)
    safe_salary = effective_salary.where(effective_salary > 0)
    proj_num = pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0)
    df["value"] = (proj_num / (safe_salary / 1000.0)).where(rank_mask, 0.0).fillna(0.0)

    # All 5 percentile features rank strictly across active players (inactive rows -> 0.0)
    df["value_percentile"] = (
        df["value"].where(rank_mask).groupby(df[group_col]).rank(pct=True).fillna(0.0) * 100.0
    )
    df["raw_projection_percentile"] = (
        proj_num.where(rank_mask).groupby(df[group_col]).rank(pct=True).fillna(0.0) * 100.0
    )
    salary_pct = effective_salary.where(rank_mask).groupby(df[group_col]).rank(pct=True)
    df["salary_tier_score"] = ((salary_pct - 0.5).abs() * 2.0 * 100.0).fillna(0.0)

    imp_num = pd.to_numeric(df["implied_total"], errors="coerce").fillna(0.0)
    ou_num = pd.to_numeric(df["over_under"], errors="coerce").fillna(0.0)
    df["vegas_percentile"] = imp_num.where(rank_mask).rank(pct=True).fillna(0.0) * 100.0
    df["over_under_percentile"] = ou_num.where(rank_mask).rank(pct=True).fillna(0.0) * 100.0

    flags = load_name_recognition_flags()
    df = df.drop(columns=["flag_weight"], errors="ignore").merge(flags, on="player_id", how="left")
    df["flag_weight"] = pd.to_numeric(df["flag_weight"], errors="coerce").fillna(0.0)
    n_flagged = int((df["flag_weight"] > 0).sum())
    print(
        f"{n_flagged} player(s) received a name-recognition bonus "
        f"from {NAME_RECOGNITION_PATH.name}."
    )

    if "participation_effective" in df.columns:
        participation = pd.to_numeric(df["participation_effective"], errors="coerce")
        MIN_REAL_SIGNAL_SHARE = 0.5
        # Phase 3 fix: evaluate real-signal share ONLY across active skill rows
        # (excludes DST/K NaNs and 0-proj inactive scrubs from the denominator).
        skill_denom = (active & participation.notna()) if use_active_filter else participation.notna()
        share_real_signal = float((participation[skill_denom] > 0).mean()) if skill_denom.any() else 0.0
        has_real_signal = share_real_signal >= MIN_REAL_SIGNAL_SHARE
        if has_real_signal:
            df["participation_confidence"] = (
                PARTICIPATION_CONFIDENCE_FLOOR
                + (1.0 - PARTICIPATION_CONFIDENCE_FLOOR) * participation
            ).fillna(1.0)
        else:
            print(
                f"NOTE: only {share_real_signal:.1%} of active skill-position players "
                f"have participation_effective > 0.0 (below {MIN_REAL_SIGNAL_SHARE:.0%}) "
                f"-- true Week 1/no-history slate; participation dampening skipped.",
                file=sys.stderr,
            )
            df["participation_confidence"] = 1.0
    else:
        print(
            "NOTE: 'participation_effective' not found -- participation dampening skipped.",
            file=sys.stderr,
        )
        df["participation_confidence"] = 1.0

    base_blend = (
        VALUE_WEIGHT * df["value_percentile"]
        + PROJECTION_WEIGHT * df["raw_projection_percentile"]
        + SALARY_TIER_WEIGHT * df["salary_tier_score"]
        + VEGAS_WEIGHT * df["vegas_percentile"]
        + OVER_UNDER_WEIGHT * df["over_under_percentile"]
    )
    headroom = 100.0 - base_blend
    boosted_blend = base_blend + df["flag_weight"] * (headroom / 100.0)
    chalk = (boosted_blend * df["participation_confidence"]).clip(lower=0.0, upper=100.0)
    df["chalk_score"] = chalk.where(rank_mask, 0.0)

    return df


def compute_position_slot_budgets(site: str) -> dict:
    slots = SITE_CONFIGS[site]["roster_slots"]
    defense_values = SITE_CONFIGS[site]["defense_position_values"]
    budgets: dict = {}

    hard_slots = [s for s in slots if s != "FLEX"]
    for s in hard_slots:
        group = "DST" if s in defense_values else s
        budgets[group] = budgets.get(group, 0.0) + 100.0

    n_flex = slots.count("FLEX")
    if n_flex:
        split = FLEX_SPLIT_BY_SITE.get(
            site, {g: 1.0 / len(FLEX_ELIGIBLE_POSITIONS) for g in FLEX_ELIGIBLE_POSITIONS}
        )
        total_w = sum(split[g] for g in FLEX_ELIGIBLE_POSITIONS)
        for group in FLEX_ELIGIBLE_POSITIONS:
            budgets[group] = budgets.get(group, 0.0) + n_flex * 100.0 * split[group] / total_w

    expected_total = len(slots) * 100.0
    actual_total = sum(budgets.values())
    if abs(actual_total - expected_total) > 0.01:
        raise SystemExit(
            f"compute_position_slot_budgets({site!r}) internal check failed: "
            f"budgets sum to {actual_total}, expected {expected_total}."
        )
    return budgets


def compute_showdown_role_budgets(site: str) -> dict:
    slots = SITE_CONFIGS[site]["showdown"]["roster_slots"]
    n_flex = slots.count("FLEX")
    n_captain = len(slots) - n_flex
    return {"FLEX": n_flex * 100.0, "CPT_MVP": n_captain * 100.0}


def build_showdown_role_group(df: pd.DataFrame) -> pd.Series:
    return df["roster_role"].map({"CPT": "CPT_MVP", "MVP": "CPT_MVP", "FLEX": "FLEX"})


def _waterfill_allocate(weights: np.ndarray, budget: float, cap: float = 100.0) -> np.ndarray:
    """Distribute `budget` proportionally to `weights` with per-player ceiling `cap`,
    redistributing any capped overflow across uncapped positive-weight players."""
    out = np.zeros(len(weights), dtype=float)
    free = weights > 0.0
    rem = float(budget)
    for _ in range(10):
        tot = float(weights[free].sum())
        if tot <= 0.0 or rem <= 1e-9:
            break
        trial = np.where(free, weights / tot * rem, 0.0)
        over = free & (trial > cap)
        if not over.any():
            out = np.where(free, trial, out)
            break
        out = np.where(over, cap, out)
        rem -= cap * int(over.sum())
        free &= ~over
    return np.clip(out, 0.0, cap)


def compute_estimated_ownership(
    df: pd.DataFrame, site: str, group_col: str = None, budgets: dict = None
) -> pd.DataFrame:
    df = df.copy()
    if group_col is None:
        group_col = "position_group"
    if budgets is None:
        budgets = compute_position_slot_budgets(site)

    if group_col == "position_group":
        temperature = (
            df[group_col]
            .map(OWNERSHIP_SOFTMAX_TEMPERATURE_BY_POSITION)
            .fillna(OWNERSHIP_SOFTMAX_TEMPERATURE)
        )
    else:
        temperature = OWNERSHIP_SOFTMAX_TEMPERATURE

    has_signal = _active_mask(df)
    weights = np.zeros(len(df), dtype=float)
    if has_signal.any():
        scaled = (df.loc[has_signal, "chalk_score"] / (
            temperature.loc[has_signal] if isinstance(temperature, pd.Series) else temperature
        )).to_numpy(dtype=float)
        # Subtract per-group max inside the loop below for numerical stability
        weights[has_signal.to_numpy()] = scaled

    est_own = np.zeros(len(df), dtype=float)
    all_zero_groups = []
    pos_idx = np.arange(len(df))

    for grp, grp_df in df.groupby(group_col, sort=False):
        ix = df.index.get_indexer(grp_df.index)
        sig = has_signal.to_numpy()[ix]
        budget = float(budgets.get(grp, 0.0))
        if budget <= 0.0 or len(ix) == 0:
            continue
        if not sig.any():
            all_zero_groups.append(grp)
            w = np.ones(len(ix), dtype=float)
        else:
            sc = weights[ix]
            m = float(sc[sig].max())
            w = np.where(sig, np.exp(sc - m), 0.0)
        est_own[ix] = _waterfill_allocate(w, budget, cap=100.0)

    if all_zero_groups:
        print(
            f"WARNING: '{group_col}' group(s) {sorted(all_zero_groups)} have no active "
            f"players (final_projection > 0) -- falling back to even budget split.",
            file=sys.stderr,
        )

    df["estimated_ownership_pct"] = est_own
    group_totals = df.groupby(group_col)["estimated_ownership_pct"].sum()
    print(
        f"estimated_ownership_pct summed per '{group_col}' group "
        "(should equal that group's roster-slot budget):"
    )
    for group, total in group_totals.sort_index().items():
        print(f"  {group}: {total:.1f}% (budget: {budgets.get(group, float('nan')):.1f}%)")

    return df


def build_chalk_scores(site: str, slate_or_week: str) -> pd.DataFrame:
    projections = load_final_projections(site, slate_or_week)
    scored = compute_chalk_scores(projections, site)
    scored = compute_estimated_ownership(scored, site)
    out_cols = [
        "player_id", "player_name", "position", "salary", "final_projection",
        "chalk_score", "estimated_ownership_pct",
    ]
    return scored[out_cols].sort_values("chalk_score", ascending=False).reset_index(drop=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", choices=["dk", "fd"], required=True)
    parser.add_argument("--slate-id", default=None, help="Slate ID (preferred, e.g. dk_classic_wk15_main_20Dec2026).")
    parser.add_argument("--week", type=int, default=None, help="Legacy week fallback if --slate-id is omitted.")
    args = parser.parse_args()

    key = args.slate_id if args.slate_id else (str(args.week) if args.week is not None else None)
    if not key:
        parser.error("Provide --slate-id (or legacy --week).")

    result = build_chalk_scores(args.site, key)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"chalk_scores_{args.site}_{key}.csv"
    result.to_csv(out_path, index=False)

    n_null = result.isna().any(axis=1).sum()
    n_chalk_bad = ((result["chalk_score"] < 0) | (result["chalk_score"] > 100)).sum()
    n_own_bad = ((result["estimated_ownership_pct"] < 0) | (result["estimated_ownership_pct"] > 100)).sum()
    print(f"Wrote {len(result)} players to {out_path}")
    print(f"  Nulls: {n_null} | chalk out-of-range: {n_chalk_bad} | own out-of-range: {n_own_bad}")