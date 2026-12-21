"""
build_projections_statline.py
==============================

Session 10.3a -- the PARALLEL projection engine.

Same job as build_projections.py (Session 2.4): produce
`output/final_projections_{site}_{week}.csv` for a site/season/week. Different
internals: instead of blending points averages, it projects a STAT LINE, then
converts it to that site's points via `scoring_rules.py`, Monte-Carlo'd so the
mean is right despite DK's step-function bonuses and so a per-player sigma
falls out of the same pass.

It EXISTS ALONGSIDE build_projections.py, which is untouched. Per the ROADMAP
card: "Built as a NEW parallel component that co-exists with the current
build_projections.py until the harness says it wins."

Numbered decisions:

  1. SAME OUTPUT FILENAME AND A SUPERSET OF THE SAME SCHEMA. It writes the
     identical path build_projections.py writes, with every legacy column
     present and meaning the same thing, plus new columns appended. That is
     what lets `optimizer.py`, `ownership_heuristic.py`, the frontend and the
     harness all consume it with ZERO changes -- the engines are swapped by
     choosing which script to run, not by teaching everything downstream
     about a second format. The legacy engine's own schema is not touched,
     so Session 2.4's contract is intact (this project's schema-stability
     principle).

     Legacy columns kept, with honest mappings:
       season_avg     -- the stat-line mean with the market factor removed
                         (i.e. the pure usage projection). Not a season
                         average; it is the closest honest analogue and the
                         column is documented here rather than left to be
                         guessed at.
       recent_form    -- same value. There is no second recency scheme in
                         this engine to distinguish it from, and fabricating
                         a fake split would be worse than repeating the real
                         number. Same reasoning build_projections.py's
                         decision #5a already applied to defenses.
       matchup_factor,
       vegas_factor   -- passed through unchanged from Sessions 2.2/2.3, so
                         they still mean what they always meant. Their
                         product is what decision #10 of statline_model.py
                         applies to the efficiency rates.
     New columns appended: sigma, statline_p10, statline_p90, and proj_*
     mean stat-line columns (audit trail -- the whole point of a stat-line
     model is that you can see WHY a projection is what it is).

  2. DST IS REUSED VERBATIM FROM build_projections.py. Session 10.4 owns the
     DST rebuild; re-implementing it here would create a second copy to keep
     in sync and would confound 10.3's measurement with a DST change. The
     import is direct, so a 10.4 fix lands in both engines at once.

     SESSION 10.4 UPDATE: that prediction held. `build_dst_projections()`
     grew a `model=` argument and both engines picked it up with no
     duplicated logic -- this engine just forwards its own `--dst-model`
     flag. Default stays `legacy` here too, so an existing stat-line run is
     unchanged unless the flag is passed.

  3. DST SIGMA IS A MEASURED PLACEHOLDER (SUPERSEDED WHEN
     --dst-model distributional IS PASSED -- Session 10.4 now returns a real
     simulated sigma conditioned on the opponent's implied total, and
     `sigma_source` becomes `dst_simulated_session_10_4`. The constants below
     remain in force for the legacy DST path, which is still the default.) -- not NaN, not zero, and not a
     guess. A defense has no stat-line model until Session 10.4, but a NaN
     here is not an option: Session 10.5's objective
     (`sum(mean) - lambda*sigma`) has to do something with a defense on every
     single lineup, and NaN would either crash it or silently become zero --
     which would assert that a DST has no variance, the least true statement
     available about a DST.

     So it is measured directly, this session, from real data: team-week
     defensive scoring reconstructed over 3,952 real team-weeks (2014-2021)
     by aggregating def_sacks / def_interceptions / fumble_recovery_opp /
     def_safeties / def_tds / special_teams_tds from nflverse weekly stats
     and applying each site's points-allowed brackets to the real final
     scores from nflverse games.csv. Result: mean 6.36, SD 5.78.

     The measurement also CORRECTED the first implementation of this. The
     obvious move -- scale sigma proportionally to the projection -- is
     wrong. Sorting teams into strength quartiles, mean DST scoring rises
     5.24 -> 7.56 (a factor of 1.44) while its SD rises only 5.30 -> 6.21 (a
     factor of 1.17). A good defense is not proportionally more volatile. The
     fitted relationship is therefore affine and mostly flat:
         sigma ~= 3.25 + 0.39 * projection
     which is what ships. Still labelled a placeholder in `sigma_source`,
     because it is an UNCONDITIONAL spread -- Session 10.4's job is to
     condition it on the opponent's implied total, which is the whole reason
     that card exists.

     Known approximations, stated rather than buried: blocked kicks and
     2-point return conversions are not in the reconstruction (nflverse
     weekly stats carry no team-level column for them), and return TDs are
     attributed via players' `special_teams_tds`. Both are small and both
     bias the measured SD slightly LOW, i.e. conservatively.

  4. NO SALARY ANCHOR HERE. Session 10.2 measured the anchor as neutral at
     the points level and explained why (a monotone-in-salary term is nearly
     redundant with the salary cap the ILP already enforces). Its one real
     use, cold start, belongs on the stat-line INPUTS -- Session 10.3b. So
     this engine takes no anchor flags at all rather than offering a knob
     that is known not to work here.

  5. WEEK 1 IS STILL NOT BUILDABLE, and says so. statline_model.py's
     decision #5 keeps projections_baseline.py's lookahead guard, so week 1
     has no prior usage and every projection is 0. Reported explicitly
     instead of emitting a file full of zeros that looks like a bug.

  6. A PLAYER WITH NO USAGE HISTORY GETS 0.0, not a drop -- identical to
     build_projections.py's decision #3, so the two engines' pools differ
     only where the projection genuinely differs, never because one engine
     silently kept or dropped a player the other did not.

  8. THE RECONCILIATION AUDIT TRAIL is written to
     `output/statline_reconcile_{site}_{week}.csv` every run: one row per
     team/component pair with the share used, which basis produced it
     (exclusive / recent / full_season), the raw pool sum, the target and the
     applied scale. Reconciliation adjusts real volume on roughly 80 pairs a
     week and none of it was previously visible after the fact.

  7. THE CONFIRMED-NO-GAME ZERO-OUT IS PRESERVED EXACTLY (build_projections'
     decisions #4a/#4b): team drift is auto-corrected from real data for an
     already-played week, and a player with no real row that week is forced
     to 0.0 rather than neutrally-factored. Reusing the legacy loaders means
     this behaviour is shared code, not a parallel reimplementation that
     could drift.

  9. SESSION 10.3b -- THE VOLUME PRIOR IS OPT-IN AND OFF BY DEFAULT.
     `--volume-prior` turns on price-as-a-cold-start-prior, the
     Vegas-anchored team volume, and the role-change participation override
     together, because they are not separable: cold start needs a team
     volume that is not this season's history (there isn't one in week 1),
     and the role flag needs the price share the cold start already
     computes. Session 10.3b's card listed them as independent bullets;
     probe C measured that they are not. See volume_prior.py decisions
     #1-#8 for the evidence behind each.

     OFF BY DEFAULT, unlike Session 10.4's DST model, and deliberately so:
     10.4 shipped on a measured DST-slot improvement, whereas this card
     ships on a CAPABILITY gate (week 1 becomes buildable, role changes are
     repaired before reconciliation) with no accuracy claim. A component
     that has not been shown to help should not be silently on. Flip the
     default only when a measurement supports it.

     `--volume-prior-floor` (default 0.0) is the mid-season asymptotic
     weight. 0.0 means the prior is a cold-start mechanism ONLY, which is
     what probe A's evidence supports and what the user confirmed: price
     never beat history at any games-played level, so a standing mid-season
     blend is not something to switch on by accident.

Usage:
  python3 scripts/build_projections_statline.py --site dk --season 2021 \
      --week 10 --slate-id rotoguru_2021_wk10
  python3 scripts/build_projections_statline.py --site dk --season 2021 \
      --week 1 --slate-id rotoguru_2021_wk1 --volume-prior
"""

import argparse
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import scoring_rules  # noqa: E402
import statline_model
import weather as weather_mod  # noqa: E402
import sigma_recalibration
import volume_prior  # noqa: E402
from ingest_salaries import SITE_CONFIGS, BASE_TEAM_ABBREV_MAP  # noqa: E402
# Decisions #2 and #7: reuse, never re-implement.
# Session 14.0 additions: CAPTAIN_ROLES, is_showdown_slate,
# apply_captain_multiplier, add_showdown_ownership_columns, and
# _build_kicker_projections -- this engine had none of Phase 13's
# Showdown/Single-Game support or Session 13.1's kicker model wired in.
# Reused directly from build_projections.py for the same reason DST
# already was: one implementation, not a second copy that can drift.
from build_projections import (  # noqa: E402
    CAPTAIN_ROLES,
    NO_GAME_SENTINEL,
    POSITIONS,
    add_ownership_columns,
    add_showdown_ownership_columns,
    apply_captain_multiplier,
    build_dst_projections,
    build_opponent_map,
    build_opponent_map_from_salaries,
    build_vegas_factors,
    is_showdown_slate,
    load_matchup_factors,
    load_real_team_for_week,
    load_salaries,
    load_schedule,
    load_vegas_implied_totals,
    load_team_plays_per_game,
    _build_kicker_projections,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "output"
DATA_DIR = REPO_ROOT / "data"

# Decision #3 -- MEASURED, not assumed: 3,952 real team-weeks, 2014-2021.
# sigma ~= intercept + slope * projection. The slope is well below
# proportional (0.39, not 1.0) because a better defense is barely more
# volatile than a worse one -- see decision #3 for the quartile evidence.
# DK and FD share these values because their defensive scoring components and
# points-allowed brackets are the same; kept per-site so Session 10.4 can
# diverge them without touching any call site.
DST_SIGMA_INTERCEPT = {"dk": 3.25, "fd": 3.25}
DST_SIGMA_SLOPE = {"dk": 0.39, "fd": 0.39}
# Floor/ceiling: the affine fit is only supported over the observed
# projection range, and no real DST has near-zero week-to-week spread.
DST_SIGMA_BOUNDS = (3.0, 9.0)

PROJ_STAT_COLUMNS = [
    "proj_pass_att", "proj_pass_yd", "proj_pass_td", "proj_rush_att",
    "proj_rush_yd", "proj_rush_td", "proj_targets", "proj_rec",
    "proj_rec_yd", "proj_rec_td",
]

LEGACY_COLUMNS = [
    "player_id", "player_name", "position", "team", "salary", "site_player_id",
    "season_avg", "recent_form", "matchup_factor", "vegas_factor",
    "final_projection", "opponent", "implied_total", "over_under",
]

# Session 15 (Pre-Season Hardening) -- decision #A2. games_played/
# participation_effective were always computed internally (statline_model.py
# build_usage()/apply_volume_prior()) but dropped before the final CSV was
# written, so optimizer.py had no way to see them. Exposed here as plain
# passthrough columns -- NOT a new calculation, just stopping the existing
# numbers from being thrown away. participation_effective is used (the
# post-role-change-override value, i.e. the pipeline's own best-effort
# number) rather than raw participation, so this doesn't fight the existing
# volume_prior.py correction, only adds a downstream consumer for it.
#
# NaN in either column means "not applicable / no history to judge from"
# (a true zero-history rookie, or a DST/kicker row, which never go through
# the skill-position usage model at all) -- optimizer.py's floor treats NaN
# as exempt, never as a reason to exclude. This is deliberate: the floor is
# only meaningful when there IS a real games-played history that's thin;
# it is not a stand-in for "we don't know."
AUDIT_COLUMNS = ["games_played", "participation_effective"]


PROPS_MAX_AGE_HOURS = 72
# Share of WRW vacancy bump kept when live multi-book sportsbook props already
# matched the player (sportsbooks already price the injury; prevents double-counting).
# Override via env DFS_WRW_PROPS_SHARE (e.g. "0.0" to disable WRW on props-matched rows).
WRW_PROPS_MATCHED_SHARE = 0.25

# Sub-linear scaling exponent for syncing statline_sigma when post-sim shifts
# (projection_stack, WRW, qb_recal, qb_autopromote) move final_projection away
# from statline_mean. Keeps boosted backups from looking artificially low-variance
# in sim_joint.py.
POST_SHIFT_SIGMA_EXP = 0.65


# p10 calibration (see its use in build_statline_projections): per-position
# (a, b) of the 10% quantile regression actual ~ a + b*final_projection, fit
# on DK 2014-2021 by analysis/backtest_multi/p10_qr.py ("production
# coefficients", QR_final).
P10_QR_DK = {"QB": (-5.4278, 0.7385), "RB": (-0.6876, 0.3312),
             "WR": (-1.2916, 0.3574), "TE": (-0.8211, 0.2701)}


def _wrw_props_scale(df) -> pd.Series:
    """Per-row WRW multiplier: 1.0 when no live props matched, WRW_PROPS_MATCHED_SHARE
    when props_matched is True (sportsbooks already price the vacancy)."""
    try:
        share = float(os.environ.get("DFS_WRW_PROPS_SHARE", WRW_PROPS_MATCHED_SHARE))
        share = float(np.clip(share, 0.0, 1.0))
    except ValueError:
        share = WRW_PROPS_MATCHED_SHARE
    if "props_matched" not in df.columns:
        return pd.Series(1.0, index=df.index, dtype=float)
    matched = df["props_matched"].fillna(False).astype(bool)
    return pd.Series(np.where(matched, share, 1.0), index=df.index, dtype=float)


def _sync_sigma_and_stats_post_shift(df: pd.DataFrame) -> pd.DataFrame:
    """Sync statline_sigma and PROJ_STAT_COLUMNS after post-sim shifts (stack, early blend,
    WRW, qb_recal, qb_autopromote) so sim_joint.py never reads a tiny pre-boost sigma or
    pre-boost proj_pass_att/proj_targets/proj_rush_att for a materially boosted player.

    - For rows with statline_mean > 0.25 and final_projection > 0:
        * statline_sigma scales by clip((final / statline_mean) ** 0.65, 0.5, 4.0) when
          |ratio - 1| > 0.02.
        * PROJ_STAT_COLUMNS scale proportionally by clip(final / statline_mean, 0.35, 6.0)
          when |ratio - 1| > 0.05 (leaving implied rates yd/att, td/att, catch_rate intact),
          with proj_pass_att capped at statline_model.QB_PASS_ATT_CAP.
    - For qb_autopromoted rows whose proj_pass_att is still < 20 after scaling: floors
      proj_pass_att at 28.0 (with baseline yards/TDs) so sim_joint picks them as alloc QB.
    - For any lifted positive-projection row with sigma <= 0: assigns position-median
      sigma/proj * final_projection so sigma_recalibration never sees a zero-sigma player."""
    real = ~df["no_real_game_this_week"].fillna(False).astype(bool) \
        if "no_real_game_this_week" in df.columns else pd.Series(True, index=df.index)
    fin = pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0)
    base = pd.to_numeric(df["statline_mean"], errors="coerce").fillna(0.0)
    sg = pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0)

    has_base = real & (fin > 0) & (base > 0.25)
    ratio = pd.Series(1.0, index=df.index, dtype=float)
    ratio.loc[has_base] = fin[has_base] / base[has_base]

    sig_mask = has_base & (sg > 0) & ((ratio - 1.0).abs() > 0.02)
    if sig_mask.any():
        sig_scale = np.clip(ratio[sig_mask].to_numpy(float) ** POST_SHIFT_SIGMA_EXP, 0.5, 4.0)
        df.loc[sig_mask, "statline_sigma"] = sg[sig_mask].to_numpy(float) * sig_scale

    stat_mask = has_base & ((ratio - 1.0).abs() > 0.05)
    if stat_mask.any():
        st_scale = np.clip(ratio[stat_mask].to_numpy(float), 0.35, 6.0)
        for c in PROJ_STAT_COLUMNS:
            if c in df.columns:
                vals = pd.to_numeric(df.loc[stat_mask, c], errors="coerce").fillna(0.0).to_numpy(float)
                df.loc[stat_mask, c] = vals * st_scale
        if "proj_pass_att" in df.columns:
            pa = pd.to_numeric(df["proj_pass_att"], errors="coerce").fillna(0.0)
            over = stat_mask & (pa > statline_model.QB_PASS_ATT_CAP)
            if over.any():
                cap_ratio = statline_model.QB_PASS_ATT_CAP / pa[over].to_numpy(float)
                for c in ("proj_pass_att", "proj_pass_yd", "proj_pass_td"):
                    if c in df.columns:
                        df.loc[over, c] = pd.to_numeric(df.loc[over, c], errors="coerce").fillna(0.0).to_numpy(float) * cap_ratio

    # Ensure qb_autopromoted QBs have starter-grade pass_att so sim_joint picks them as alloc QB
    if "qb_autopromoted" in df.columns:
        ap = real & df["qb_autopromoted"].fillna(False).astype(bool) & (fin > 0)
        if ap.any() and "proj_pass_att" in df.columns:
            pa = pd.to_numeric(df["proj_pass_att"], errors="coerce").fillna(0.0)
            low_pa = ap & (pa < 20.0)
            if low_pa.any():
                df.loc[low_pa, "proj_pass_att"] = 28.0
                df.loc[low_pa, "proj_pass_yd"] = 28.0 * 6.8
                df.loc[low_pa, "proj_pass_td"] = 28.0 * 0.042

    # Backstop: any lifted positive-projection row still at sigma <= 0 gets position-median sigma/proj
    sg_now = pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0)
    zero_sg = real & (fin > 0) & (sg_now <= 0)
    if zero_sg.any():
        pos = df["position"].astype(str)
        cv = (sg_now / fin.where(fin > 0)).where(sg_now > 0)
        med = cv.groupby(pos).median()
        fb = pos.map(med).fillna(cv.median()).fillna(0.6)
        df.loc[zero_sg, "statline_sigma"] = (fb * fin)[zero_sg]

    n_sig, n_st, n_z = int(sig_mask.sum()), int(stat_mask.sum()), int(zero_sg.sum())
    if n_sig or n_st or n_z:
        print(f"Post-shift sync: rescaled sigma on {n_sig} row(s) (exp {POST_SHIFT_SIGMA_EXP}), "
              f"proj_* stats on {n_st} row(s), zero-sigma backfilled on {n_z} row(s).")
    return df


def _apply_props_anchor(df, variance, slate_id, props_weight, props_file):
    """Blend market prop lines into the per-player usage inputs (see
    props_model.py). Returns df unchanged when disabled/unavailable."""
    if not props_weight or props_weight <= 0:
        return df
    import props_model
    base = Path(props_file) if props_file else DATA_DIR / "props" / f"props_{slate_id}.csv"
    events_path = base.with_name(base.name.replace("props_", "events_", 1))
    if not base.exists() or not events_path.exists():
        print(f"Props anchor: no snapshot at {base.name} -- engine only.")
        return df
    try:
        props = pd.read_csv(base)
        events = pd.read_csv(events_path)
        pulled = pd.to_datetime(props["pulled_at"].iloc[0], format="%Y%m%dT%H%M%SZ", utc=True)
        age_h = (pd.Timestamp.now(tz="UTC") - pulled).total_seconds() / 3600.0
        if age_h > PROPS_MAX_AGE_HOURS:
            print(f"Props anchor: snapshot is {age_h:.0f}h old (> {PROPS_MAX_AGE_HOURS}h) -- engine only.")
            return df
        print(f"Props anchor: using {base.name} pulled {age_h:.1f}h ago ({props['book'].nunique()} books).")
        totals = {}
        if "over_under" in df.columns:
            ou = df.groupby("team")["over_under"].max()
            for e in events.itertuples(index=False):
                totals[e.event_id] = float(ou.get(e.home_abbr, ou.get(e.away_abbr, np.nan)))
        market = props_model.market_means(props, {k: v for k, v in totals.items() if np.isfinite(v)})
        market = props_model.match_market_to_pool(market, events, df)
        anchored = props_model.apply_market_anchor(df, market, variance, props_weight)
        # Keep the engine-only vs market stat means at build time (the final CSV
        # drops these audit columns). Needed later to FIT per-stat blend weights
        # against actual stat lines; cannot be rebuilt after the games are played
        # without look-ahead. Latest build for the slate wins.
        try:
            audit_cols = ["player_id", "player_name", "position", "team"] + [c for c in anchored.columns if c.startswith("props_")]
            (DATA_DIR / "props").mkdir(parents=True, exist_ok=True)
            anchored[audit_cols].to_csv(DATA_DIR / "props" / f"audit_{slate_id}.csv", index=False)
        except Exception as exc:  # noqa: BLE001
            print(f"NOTE: could not write props audit file ({exc}).", file=sys.stderr)
        return anchored
    except Exception as exc:  # noqa: BLE001 -- market data must never break a build
        print(f"WARNING: props anchor failed ({type(exc).__name__}: {exc}); engine only.", file=sys.stderr)
        return df


def _apply_projection_stack(df, site, season, week, slate_id=None, fd_mode="1"):
    """Calibrated stack (projection_stack.py). Failure = engine points unchanged.
    site == "fd" (DFS_D2_FD_STACK, D2 item c): dksal block with a same-week DK price, nosal block for rows
    without one (fd_mode "nosal" = no-salary block only); audit columns fd_stack_*."""
    try:
        import projection_stack
        artifact = projection_stack.load_artifact(site)
        if artifact is None:
            if site == "fd" and fd_mode in ("1", "nosal") and not globals().get("_FD_STACK_WARNED"):
                globals()["_FD_STACK_WARNED"] = True   # once per process
                print("::warning title=FD stack skipped::data/projection_stack_fd.json missing; FD projections built without stack")
                print("WARNING: data/projection_stack_fd.json missing; FD projections built without the stack.")
            return df
        engine = df["engine_projection"]
        if site == "fd":
            dk_sal = None
            if fd_mode != "nosal":
                try:
                    dk_sal = projection_stack.dk_salary_for_fd(df, season, week, slate_id)
                except FileNotFoundError as exc:   # no DK file at all -> every row on the no-salary block
                    print(f"FD stack: {exc}; using the no-salary block for all rows.")
            stacked, block = projection_stack.apply_stack_fd(df, "engine_projection", season, week, artifact, dk_sal)
            df["fd_stack_dk_salary"] = dk_sal if dk_sal is not None else np.nan
        else:
            stacked = projection_stack.apply_stack(df, "engine_projection", site, season, week, artifact)
        matched = (df["props_matched"].fillna(False).astype(bool)
                   if "props_matched" in df.columns else pd.Series(False, index=df.index))
        final = projection_stack.combine(engine, df["statline_mean"], stacked, matched)
        shift = (final - df["statline_mean"]).where(stacked.notna(), 0.0)
        df["final_projection"] = final.where(stacked.notna(), df["final_projection"])
        df["stack_delta"] = shift
        for c in ("statline_p10", "statline_p90"):
            df[c] = (df[c] + shift).clip(lower=0.0)
        if site == "fd":
            df["fd_stack_on"] = stacked.notna().astype(int)
            df["fd_stack_block"] = block.where(stacked.notna(), "")
        n = int(stacked.notna().sum())
        print(f"Projection stack: adjusted {n} player(s); mean delta {shift[stacked.notna()].mean():+.2f} pts "
              f"(range {shift.min():+.1f} to {shift.max():+.1f}).")
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        print(f"WARNING: projection stack failed ({type(exc).__name__}: {exc}); engine points unchanged.", file=sys.stderr)
    return df


# Tracked (coefficients only) so CI/Actions builds use it; was git-ignored under data/fc_history/ until 2026-09-29.
EARLY_BLEND_CONFIG = Path(__file__).resolve().parents[1] / "data" / "early_season_blend_config.json"


def _early_blend_week_params(cfg, week):
    """Weights for `week` from the config ("1", "2", ..., "7+" = weeks 7..max_week). None = no blend."""
    weeks = cfg.get("weeks", {})
    if str(week) in weeks:
        return weeks[str(week)]
    for key, params in weeks.items():
        if key.endswith("+") and int(key[:-1]) <= week <= int(cfg.get("max_week", 18)):
            return params
    return None


def _loud(msg):
    """Loud fallback warning (stderr + GitHub ::warning:: annotation); off: DFS_LOUD_FALLBACKS=0."""
    try:
        from ownership_v2 import loud_warn
        loud_warn(msg)
    except Exception:  # noqa: BLE001
        print(f"WARNING: {msg}", file=sys.stderr)


def _apply_early_season_blend(df, week, cfg_path=EARLY_BLEND_CONFIG):
    """Salary-line blend (analysis/projection_v2/RESULTS.md Task 1 + task1b_week_refit.py).

    QB/RB/WR/TE: S = m_pos*salary_k + b_pos; delta = a + w*(S - final); final = max(0, final + delta);
    statline_p10/p90 shift by the same delta; engine_projection untouched; `early_blend_delta` = applied
    shift. Weights per week x {QB, SKILL} from a config; weeks absent from it get no blend.
    Missing config / any failure = projections unchanged."""
    df["early_blend_delta"] = 0.0
    try:
        if not Path(cfg_path).exists():
            _loud(f"early-season blend config not found ({cfg_path}); blend skipped (projections unchanged).")
            return df
        cfg = json.loads(Path(cfg_path).read_text())
        params = _early_blend_week_params(cfg, week)
        if params is None:
            print(f"Early-season blend: no weights for week {week} (config zeroes it); unchanged.")
            return df
        pos = df["position"].astype(str)
        m = pos.isin(["QB", "RB", "WR", "TE"]) & ~df["no_real_game_this_week"].fillna(False).astype(bool)
        sal = pd.to_numeric(df["salary"], errors="coerce") / 1000.0
        m &= sal.notna() & (sal > 0)
        line = pd.DataFrame({p: cfg["sal_line"][p] for p in ["QB", "RB", "WR", "TE"]}, index=["m", "b"]).T
        S = sal * pos.map(line["m"]) + pos.map(line["b"])
        # Weeks >= 3: QBs are handled by the QB recal (_apply_qb_recal), never this blend
        # (analysis/qb_depth/RESULTS.md B5: the "7+" QB weights lift backups ~1 -> ~6).
        if week >= 3:
            m &= pos != "QB"
        grp = np.where(pos == "QB", "QB", "SKILL")
        a = pd.Series([params[g]["a"] for g in grp], index=df.index)
        w = pd.Series([params[g]["w"] for g in grp], index=df.index)
        final = df["final_projection"]
        new = (final + a + w * (S - final)).clip(lower=0.0)
        delta = (new - final).where(m, 0.0)
        df["final_projection"] = final + delta
        for c in ("statline_p10", "statline_p90"):
            df[c] = (df[c] + delta).clip(lower=0.0)
        df["early_blend_delta"] = delta
        # A blend can lift a zero-sigma row (no-history player) above 0; a positive
        # projection with sigma 0 is "risk-free" to the objective and makes
        # sigma recalibration raise. Give those rows the position's median sigma/proj ratio.
        if "statline_sigma" in df.columns:
            sg = pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0)
            fixed = m & (df["final_projection"] > 0) & (sg <= 0)
            if fixed.any():
                ratio = (sg / df["final_projection"].where(df["final_projection"] > 0)).where(sg > 0)
                med = ratio.groupby(pos).median()
                fb = pos.map(med).fillna(ratio.median()).fillna(0.6)
                df.loc[fixed, "statline_sigma"] = (fb * df["final_projection"])[fixed]
                print(f"Early-season blend: gave {int(fixed.sum())} lifted zero-sigma row(s) a "
                      f"position-median sigma/proj sigma.")
        print(f"Early-season blend (week {week}): adjusted {int(m.sum())} player(s); mean delta "
              f"{delta[m].mean():+.2f}, mean |delta| {delta[m].abs().mean():.2f} "
              f"(range {delta.min():+.1f} to {delta.max():+.1f}).")
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        df["early_blend_delta"] = 0.0
        _loud(f"early-season blend failed ({type(exc).__name__}: {exc}); projections unchanged.")
    return df


# Tracked (coefficients only) so CI/Actions builds use it; was git-ignored under data/fc_history/ until 2026-09-29.
QB_RECAL_CONFIG = Path(__file__).resolve().parents[1] / "data" / "qb_recal_config.json"


def _apply_qb_shift(df, mask, shift, delta, label):
    """Add a flat, clipped shift to final_projection/p10/p90 for masked rows;
    accumulates into `delta` (caller writes it to qb_recal_delta). Shared by
    the wk1-2 and low-sample QB shifts below -- same mechanics as the linear
    recal's own delta application, just a constant instead of a formula."""
    add = pd.Series(0.0, index=df.index).where(~mask, float(shift))
    df["final_projection"] = (df["final_projection"] + add).clip(lower=0.0)
    for c in ("statline_p10", "statline_p90"):
        if c in df.columns:
            df[c] = (df[c] + add).clip(lower=0.0)
    delta = delta + add
    if mask.any():
        print(f"{label}: shifted {int(mask.sum())} QB(s) by {float(shift):+.2f}.")
    return df, delta


QB_CHEAP_RESTACK_COEF = Path(__file__).resolve().parents[1] / "data" / "qb_cheap_restack_coef.json"


def _apply_qb_cheap_restack(df, site, showdown):
    """qb_cheap_restack (analysis/qb_candidate): DK classic QBs under $5,500 get a cheap-tier refit of the
    stack: new = max(0, b0 + b1*engine + b2*salary/1000 + b3*implied_total + b4*proj_rush_yd + downstream),
    downstream = final_projection - engine_projection - stack_delta (includes qb_recal_delta). The delta
    shifts final_projection and statline_p10/p90 (clipped at 0). Coefficients live in the local-only
    data/qb_cheap_restack_coef.json (gitignored, FC-derived fit); missing/unreadable file or any error =
    loud warning, delta 0, projections unchanged. Off: DFS_QB_CHEAP_RESTACK=0."""
    df["qb_cheap_restack_delta"] = 0.0
    if os.environ.get("DFS_QB_CHEAP_RESTACK", "1") == "0":
        return df
    if site != "dk" or showdown:
        return df
    try:
        with open(QB_CHEAP_RESTACK_COEF, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        c = cfg["coef"]
        sal_max = float(cfg.get("salary_max", 5500))
        pos = df["position"].astype(str)
        sal = pd.to_numeric(df["salary"], errors="coerce")
        eng = pd.to_numeric(df["engine_projection"], errors="coerce")
        imp = pd.to_numeric(df["implied_total"], errors="coerce")
        rush = pd.to_numeric(df["proj_rush_yd"], errors="coerce") if "proj_rush_yd" in df.columns \
            else pd.Series(np.nan, index=df.index)
        no_game = df["no_real_game_this_week"].fillna(False).astype(bool) \
            if "no_real_game_this_week" in df.columns else pd.Series(False, index=df.index)
        m = ((pos == "QB") & (sal < sal_max) & (eng > 0) & (imp > 0) & rush.notna() & ~no_game).fillna(False)
        if not m.any():
            print("qb_cheap_restack: 0 target rows")
            return df
        before = df["final_projection"].copy()
        others_before = before[~m].copy()
        f = pd.to_numeric(df["final_projection"], errors="coerce")
        downstream = f - eng - pd.to_numeric(df["stack_delta"], errors="coerce").fillna(0.0)
        raw = (float(c["b0"]) + float(c["engine_projection"]) * eng + float(c["sal_k"]) * (sal / 1000.0)
               + float(c["implied_total"]) * imp + float(c["proj_rush_yd"]) * rush + downstream)
        new = raw.clip(lower=0.0)
        d = (new - f).where(m, 0.0).fillna(0.0)
        df["final_projection"] = f + d
        for col in ("statline_p10", "statline_p90"):
            if col in df.columns:
                df[col] = (pd.to_numeric(df[col], errors="coerce") + d).clip(lower=0.0).where(m, df[col])
        df["qb_cheap_restack_delta"] = d
        assert (df.loc[~m, "final_projection"].to_numpy() == others_before.to_numpy()).all(), \
            "qb_cheap_restack changed a non-target row"
        assert (d[~m] == 0).all()
        dm = d[m]
        print(f"qb_cheap_restack: {int((dm != 0).sum())} of {int(m.sum())} target QB rows changed; "
              f"mean delta {dm.mean():+.3f}, range [{dm.min():+.3f}, {dm.max():+.3f}]")
    except Exception as exc:  # noqa: BLE001
        _loud(f"qb_cheap_restack skipped ({type(exc).__name__}: {exc}); projections unchanged. "
              f"Needs local data/qb_cheap_restack_coef.json (not in git); off: DFS_QB_CHEAP_RESTACK=0.")
        if "before" in locals():
            df["final_projection"] = before
        df["qb_cheap_restack_delta"] = 0.0
    return df


def _apply_qb_recal(df, week, cfg_path=QB_RECAL_CONFIG):
    """QB wk3+ linear recal (analysis/qb_depth/RESULTS.md, "Candidate"), plus
    two additive low-sample shifts (analysis/qb_gap_vs_fc, 2026-10-01).

    Linear recal -- rows: QB, week >= min_week, final_projection >= gate, the team's
    top-projected QB, implied_total > 0, over_under > 0, has a real game. new = a +
    b*proj + c*implied + d*spread + e*rush_pts with spread = over_under/2 - implied
    (+ = underdog) and rush_pts = 0.1*proj_rush_yd + 6*proj_rush_td.

    wk12_shift (config, default off) -- the recal's own min_week gate leaves weeks
    1-2 completely unadjusted; known-starter QBs are under-projected there (-4.0 pt
    bias, history). Flat additive shift to the same top-QB rows, no formula.

    qb_lowsample_shift (config, default off) -- the wk1-2 miss is NOT calendar-bound:
    week 4+ QBs with few prior starts for their CURRENT team (new starter mid-season --
    injury call-up, trade, benching) show the same under-projection, fading toward 0
    as `qb_starts_with_team` rises. Flat additive shift on top of the linear recal for
    those rows specifically.

    final and statline_p10/p90 shift by the combined delta (clip 0); engine_projection
    untouched; `qb_recal_delta` = total applied shift (all three sources). Missing
    config / any failure = projections unchanged."""
    df["qb_recal_delta"] = 0.0
    try:
        if not Path(cfg_path).exists():
            _loud(f"QB recal config not found ({cfg_path}); QB recal skipped (projections unchanged).")
            return df
        cfg = json.loads(Path(cfg_path).read_text())
        final = pd.to_numeric(df["final_projection"], errors="coerce")
        is_qb = (df["position"].astype(str) == "QB") & ~df["no_real_game_this_week"].fillna(False).astype(bool)
        top = pd.Series(False, index=df.index)
        if is_qb.any():
            top.loc[final[is_qb].groupby(df.loc[is_qb, "team"]).idxmax().values] = True
        gate = float(cfg.get("gate_min_proj", 8.0))
        delta = pd.Series(0.0, index=df.index)

        if week < int(cfg.get("min_week", 3)):
            wk12 = cfg.get("wk12_shift", {})
            if wk12.get("enabled"):
                m12 = is_qb & top & (final >= gate) & final.notna()
                df, delta = _apply_qb_shift(df, m12, wk12["shift"], delta,
                                             f"QB wk1-2 shift (week {week})")
            else:
                print(f"QB recal: week {week} < min_week {cfg.get('min_week', 3)} "
                      f"(wk12_shift off); unchanged.")
            df["qb_recal_delta"] = delta
            return df

        k = cfg["coef"]
        it = pd.to_numeric(df["implied_total"], errors="coerce")
        ou = (pd.to_numeric(df["over_under"], errors="coerce") if "over_under" in df.columns
              else pd.Series(np.nan, index=df.index))
        ryd = pd.to_numeric(df["proj_rush_yd"], errors="coerce")
        rtd = pd.to_numeric(df["proj_rush_td"], errors="coerce")
        m = (is_qb & top & (final >= gate) & (it > 0) & (ou > 0)
             & ryd.notna() & rtd.notna() & final.notna())
        spread = ou / 2.0 - it
        rush = 0.1 * ryd + 6.0 * rtd
        new = (k["a"] + k["b_proj"] * final + k["c_implied"] * it + k["d_spread"] * spread
               + k["e_rush_pts"] * rush).clip(lower=0.0)
        recal_delta = (new - final).where(m, 0.0).fillna(0.0)
        df["final_projection"] = df["final_projection"] + recal_delta
        for c in ("statline_p10", "statline_p90"):
            df[c] = (df[c] + recal_delta).clip(lower=0.0)
        delta = delta + recal_delta
        if m.any():
            print(f"QB recal (week {week}): adjusted {int(m.sum())} top QB(s); mean delta "
                  f"{recal_delta[m].mean():+.2f} (range {recal_delta[m].min():+.1f} to {recal_delta[m].max():+.1f}).")
        else:
            print(f"QB recal (week {week}): no QB passed the gate; unchanged.")

        lowsample = cfg.get("qb_lowsample_shift", {})
        if lowsample.get("enabled") and week >= int(lowsample.get("min_week", 4)):
            starts = (pd.to_numeric(df["qb_starts_with_team"], errors="coerce")
                      if "qb_starts_with_team" in df.columns
                      else pd.Series(np.nan, index=df.index))
            m_low = m & starts.notna() & (starts <= int(lowsample.get("max_starts", 1)))
            df, delta = _apply_qb_shift(df, m_low, lowsample["shift"], delta,
                                         f"QB low-sample shift (week {week}, "
                                         f"starts<={lowsample.get('max_starts', 1)})")

        df["qb_recal_delta"] = delta
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        df["qb_recal_delta"] = 0.0
        _loud(f"QB recal failed ({type(exc).__name__}: {exc}); projections unchanged.")
    return df


QB_AUTOPROMOTE_MIN_SALARY = 4500


def _apply_qb_autopromote(df, week):
    """Safety net for a surprise starter (analysis/qb_residual/RESULTS.md: ~2 per slate, avg $4.8K,
    FC 14.0 vs ours 1.4, actual 13.8). A team with a real game and no QB projected >= 8 gets its
    highest-salaried non-OUT QB (salary >= QB_AUTOPROMOTE_MIN_SALARY, projection > 0 -- a 0 means deliberately zeroed) set to a salary-implied
    projection (linear fit on this slate's other QBs projected >= 8). p10/p90 shift by the same
    delta. Quiet by design: audit columns `qb_autopromote_delta` / `qb_autopromoted` only.
    Off: DFS_QB_AUTOPROMOTE=0. Any failure = projections unchanged."""
    df["qb_autopromote_delta"] = 0.0
    df["qb_autopromoted"] = False
    if os.environ.get("DFS_QB_AUTOPROMOTE", "1") == "0":
        return df
    try:
        final = pd.to_numeric(df["final_projection"], errors="coerce")
        sal = pd.to_numeric(df["salary"], errors="coerce")
        real = ~df["no_real_game_this_week"].fillna(False).astype(bool)
        is_qb = (df["position"].astype(str) == "QB") & real
        starters = is_qb & (final >= 8.0)
        if starters.sum() < 6:
            return df
        slope, icpt = np.polyfit(sal[starters], final[starters], 1)
        inj = statline_model.load_injury_status(week)
        out_ids = set(inj.loc[inj["status"].isin(["OUT", "DOUBTFUL"]), "player_id"].astype(str)) \
            if inj is not None and not inj.empty else set()
        have = set(df.loc[starters, "team"])
        done = []
        for team in sorted(set(df.loc[is_qb, "team"]) - have):
            cand = df[is_qb & (df["team"] == team) & ~df["player_id"].astype(str).isin(out_ids)
                      & (sal >= QB_AUTOPROMOTE_MIN_SALARY) & (final > 0)]
            if cand.empty:
                continue
            i = sal[cand.index].idxmax()
            new = max(float(slope * sal[i] + icpt), 0.0)
            d = new - float(final[i])
            if d <= 0:
                continue
            df.loc[i, "final_projection"] = final[i] + d
            for c in ("statline_p10", "statline_p90"):
                df.loc[i, c] = max(float(df.loc[i, c]) + d, 0.0)
            df.loc[i, "qb_autopromote_delta"] = d
            df.loc[i, "qb_autopromoted"] = True
            done.append(f"{team}:{df.loc[i, 'player_name']} {final[i]:.1f}->{new:.1f}")
        if done:
            print(f"QB auto-promote (week {week}): " + "; ".join(done))
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        df["qb_autopromote_delta"] = 0.0
        df["qb_autopromoted"] = False
        print(f"NOTE: QB auto-promote skipped ({type(exc).__name__}: {exc}).")
    return df


def _apply_wrw_rb(df, season, week):
    """Add statline_model.apply_rb_replacement's wrw_delta_pts to final_projection, shifting
    p10/p90 by the same amount. Gated down on props_matched rows (WRW_PROPS_MATCHED_SHARE)
    to avoid double-counting injuries already priced by sportsbooks. Any failure = unchanged."""
    try:
        df = statline_model.apply_rb_replacement(df, season, week, statline_model.load_injury_status(week))
        d = pd.to_numeric(df["wrw_delta_pts"], errors="coerce").fillna(0.0)
        # a zero-sigma row (no simulated distribution) must stay as is: sigma recal fails loud on
        # "positive projection, sigma 0" (hit on the 2024 wk16 rebuild). Promoted next-man-up rows
        # (role_change_injury_flag) are let through: _sync_sigma_and_stats_post_shift() assigns them
        # the position-median sigma right after.
        has_sig = pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0) > 0
        is_promoted = (
            df["role_change_injury_flag"].fillna(False).astype(bool)
            if "role_change_injury_flag" in df.columns
            else pd.Series(False, index=df.index)
        )
        d = d.where(has_sig | is_promoted, 0.0)
        d = d * _wrw_props_scale(df)
        df["wrw_delta_pts"] = d
        m = d > 0
        if m.any():
            for c in ("final_projection", "statline_p10", "statline_p90"):
                df.loc[m, c] = (pd.to_numeric(df.loc[m, c], errors="coerce").fillna(0.0) + d[m]).clip(lower=0.0)
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _loud(f"WRW RB reallocation skipped ({type(exc).__name__}: {exc}); projections unchanged.")
        df["wrw_delta_pts"] = 0.0
        df["wrw_vacated_car"] = 0.0
        df["wrw_stepup_pts"] = 0.0
    return df


def _apply_wrw_te(df, season, week):
    """Add statline_model.apply_te_replacement's wrw_te_delta_pts (TE OUT -> remaining TEs' vacated-target
    redistribution, analysis/role_bump_chalk_gap) to final_projection and p10/p90. Gated down on
    props_matched rows (WRW_PROPS_MATCHED_SHARE). Underpowered WR/TE step-up defaults OFF here
    (enable with DFS_WRTE_STEPUP=1). Off: DFS_WRW_TE=0. Any failure = projections unchanged."""
    os.environ.setdefault("DFS_WRTE_STEPUP", "0")
    try:
        df = statline_model.apply_te_replacement(df, season, week, statline_model.load_injury_status(week))
        d = pd.to_numeric(df["wrw_te_delta_pts"], errors="coerce").fillna(0.0)
        d = d.where(pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0) > 0, 0.0)
        d = d * _wrw_props_scale(df)
        df["wrw_te_delta_pts"] = d
        m = d > 0
        if m.any():
            for c in ("final_projection", "statline_p10", "statline_p90"):
                df.loc[m, c] = (pd.to_numeric(df.loc[m, c], errors="coerce").fillna(0.0) + d[m]).clip(lower=0.0)
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _loud(f"WRW TE reallocation skipped ({type(exc).__name__}: {exc}); projections unchanged.")
        df["wrw_te_delta_pts"] = 0.0
        df["wrw_te_vacated_tgt"] = 0.0
        df["wrw_te_stepup_pts"] = 0.0
    return df


def _apply_wrw_wr(df, season, week):
    """Add statline_model.apply_wr_replacement's wrw_wr_delta_pts (WR OUT -> remaining WR2/WR3 vacated-target
    redistribution, analysis/wr_out_redistribution) to final_projection and p10/p90. Gated down on
    props_matched rows (WRW_PROPS_MATCHED_SHARE). Underpowered WR/TE step-up defaults OFF here
    (enable with DFS_WRTE_STEPUP=1). Off: DFS_WRW_WR=0. Any failure = projections unchanged."""
    os.environ.setdefault("DFS_WRTE_STEPUP", "0")
    try:
        df = statline_model.apply_wr_replacement(df, season, week, statline_model.load_injury_status(week))
        d = pd.to_numeric(df["wrw_wr_delta_pts"], errors="coerce").fillna(0.0)
        # zero-sigma rows stay as is (same as WRW RB/TE); a row already projected 0 is never revived by the bump.
        d = d.where((pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0) > 0)
                    & (pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0) > 0), 0.0)
        d = d * _wrw_props_scale(df)
        df["wrw_wr_delta_pts"] = d
        m = d > 0
        if m.any():
            for c in ("final_projection", "statline_p10", "statline_p90"):
                df.loc[m, c] = (pd.to_numeric(df.loc[m, c], errors="coerce").fillna(0.0) + d[m]).clip(lower=0.0)
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _loud(f"WRW WR reallocation skipped ({type(exc).__name__}: {exc}); projections unchanged.")
        df["wrw_wr_delta_pts"] = 0.0
        df["wrw_wr_vacated_tgt"] = 0.0
        df["wrw_wr_stepup_pts"] = 0.0
    return df


SNAP_ROLE_CLIP_PTS = 1.5


def _apply_snap_role(df, site, season, week):
    """Snap-role projection adjustment (analysis/snap_role_projection_confirm §6; features/coefficients in
    statline_model.snap_role_adjust_pts, data/snap_role_adjust_dk.json). Default OFF (2026 wk2-6 did not
    confirm the 0.018 RMSE history lift and it hurt ownership). Re-enable with DFS_PROJ_SNAP=1.
    Any failure = projections unchanged (loud warning)."""
    df["snap_adj_pts"] = 0.0
    if os.environ.get("DFS_PROJ_SNAP", "0") in ("0", "false", "False") or site != "dk":
        return df
    try:
        p = json.loads(statline_model.SNAP_ROLE_PARAMS.read_text(encoding="utf-8"))
        clip = float(p.get("clip_pts", SNAP_ROLE_CLIP_PTS))
        d = statline_model.snap_role_adjust_pts(df, season, week, params=p).astype(float).clip(-clip, clip)
        # same guards as WRW WR: zero-sigma rows and rows already projected 0 are left alone; confirmed-no-game rows
        # are zeroed further down anyway, so they carry no adj either.
        ok = (pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0) > 0) \
            & (pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0) > 0)
        if "no_real_game_this_week" in df.columns:
            ok &= ~df["no_real_game_this_week"].fillna(False).astype(bool)
        # never take a player below 0
        d = d.where(ok, 0.0).fillna(0.0).clip(lower=-pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0))
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _loud(f"Snap-role adjustment skipped ({type(exc).__name__}: {exc}); projections unchanged.")
        return df
    n = int(d.ne(0).sum())
    if n:
        for c in ("final_projection", "statline_p10", "statline_p90"):
            df[c] = (pd.to_numeric(df[c], errors="coerce").fillna(0.0) + d).clip(lower=0.0)
        df["snap_adj_pts"] = d
        names = df["player_name"].astype(str) if "player_name" in df.columns else df["player_id"].astype(str)
        big = d.abs().sort_values(ascending=False).index[:6]
        print(f"Snap-role adjustment (week {week}): {n} RB/WR/TE row(s) adjusted, net {d.sum():+.1f} pts, "
              f"mean |adj| {d[d.ne(0)].abs().mean():.2f}; largest: "
              + "; ".join(f"{names[i]} {d[i]:+.2f}" for i in big) + ". Off: DFS_PROJ_SNAP=0.")
    elif week > 1:
        _loud(f"Snap-role adjustment ON but adjusted 0 rows for {season} week {week} "
              f"(no snap history / snap data missing?); projections unchanged.")
    return df


RC_CLIP_PTS = 3.0
_RC_WARNED: set = set()


def _rc_warn_once(msg):
    """Role-change warnings print once per process (a history rebuild would otherwise repeat them per slate)."""
    if msg not in _RC_WARNED:
        _RC_WARNED.add(msg)
        _loud(msg)


def _apply_role_change(df, site, season, week):
    """D2 step 8 role-change adjustment (analysis/d2_projection_inputs/DESIGN_role_change.md incl. review R1-R5).
    RB/WR/TE whose same-position, same-team teammate is OUT/DOUBTFUL on the final injury report after >= 50% snaps in
    one of the team's last 2 games get points added (ridge fit on the LOSO residual of the pool-fixed frame, per
    position: b_snap*vac_snap + b_use*vac_use + b_int*vac_snap*(1-own_p4_snap)), clipped +/-RC_CLIP_PTS, added AFTER
    the stack/blends/WRW/snap-role to final_projection and p10/p90. QB is excluded (R5). Zero on rows with
    role_change_injury_flag or qb_autopromoted (the depth-chart layers already moved them), zero-sigma rows, rows
    projected 0 and no-real-game rows; never below 0. Ownership is computed on the pre-RC projection.
    Flag DFS_D2_ROLE_CHANGE, default "0": with it off this returns df untouched and adds NO columns. DK only.
    Audit columns (flag on): d2_rc_on, d2_rc_vac_snap, d2_rc_vac_use, d2_rc_pts. Coefficients: local JSON
    (DFS_D2_RC_PARAMS or data/role_change_adjust_dk.json, never committed). Missing data / any error = projections
    unchanged, one warning."""
    if os.environ.get("DFS_D2_ROLE_CHANGE", "0") not in ("1", "true", "True") or site != "dk":
        return df
    for c in ("d2_rc_on", "d2_rc_vac_snap", "d2_rc_vac_use", "d2_rc_pts"):
        df[c] = 0 if c == "d2_rc_on" else 0.0
    try:
        inj = statline_model.load_injury_status(week)
        if inj is None or inj.empty:
            _rc_warn_once(f"Role-change ON but no injury status for {season} week {week}; projections unchanged.")
            return df
        d, F = statline_model.role_change_adjust_pts(df, season, week, inj)
        if F is None:
            _rc_warn_once(f"Role-change ON but no snap/stat history for {season} week {week}; projections unchanged.")
            return df
        ok = (pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0) > 0) \
            & (pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0) > 0)
        if "no_real_game_this_week" in df.columns:
            ok &= ~df["no_real_game_this_week"].fillna(False).astype(bool)
        if "role_change_injury_flag" in df.columns:
            ok &= ~df["role_change_injury_flag"].fillna(False).astype(bool)
        if "qb_autopromoted" in df.columns:
            ok &= ~df["qb_autopromoted"].fillna(False).astype(bool)
        d = d.where(ok, 0.0).fillna(0.0).clip(lower=-pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0))
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _rc_warn_once(f"Role-change adjustment skipped ({type(exc).__name__}: {exc}); projections unchanged.")
        return df
    n = int(d.ne(0).sum())
    if n:
        for c in ("final_projection", "statline_p10", "statline_p90"):
            df[c] = (pd.to_numeric(df[c], errors="coerce").fillna(0.0) + d).clip(lower=0.0)
        df["d2_rc_pts"] = d
        df["d2_rc_on"] = d.ne(0).astype(int)
        df["d2_rc_vac_snap"] = F["d2_rc_vac_snap"]
        df["d2_rc_vac_use"] = F["d2_rc_vac_use"]
        print(f"Role-change adjustment (week {week}): {n} RB/WR/TE row(s) adjusted, net {d.sum():+.1f} pts. "
              f"Off: DFS_D2_ROLE_CHANGE=0.")
    return df


def _ownership_on_pre_snap(out, own_fn):
    """Run an ownership function on the PRE-snap projection (final_projection - snap_adj_pts; CPT rows carry the
    FLEX adj, so x CAPTAIN_MULTIPLIER there), then restore the snap-adjusted final_projection. Ownership measured
    slightly worse when it saw the snap adj (analysis/snap_role_projection_confirm §2/§5). No adj -> plain call."""
    adj = pd.to_numeric(out["snap_adj_pts"], errors="coerce").fillna(0.0) if "snap_adj_pts" in out.columns else None
    if adj is not None and "d2_rc_pts" in out.columns:   # D2 role-change points are also hidden from ownership
        adj = adj + pd.to_numeric(out["d2_rc_pts"], errors="coerce").fillna(0.0)
    if adj is None or not adj.ne(0).any():
        return own_fn(out)
    try:
        from build_projections import CAPTAIN_MULTIPLIER
        scale = np.where(out["roster_role"].isin(CAPTAIN_ROLES), CAPTAIN_MULTIPLIER, 1.0) \
            if "roster_role" in out.columns else 1.0
        post = out["final_projection"].to_numpy(copy=True)
        pre = out.copy()
        pre["_snap_row"] = np.arange(len(pre))
        pre["final_projection"] = (pd.to_numeric(pre["final_projection"], errors="coerce").fillna(0.0)
                                   - adj.to_numpy() * scale).clip(lower=0.0)
        res = own_fn(pre)
        res["final_projection"] = post[res["_snap_row"].to_numpy()]
        return res.drop(columns="_snap_row")
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _loud(f"Snap-role: pre-snap ownership failed ({type(exc).__name__}: {exc}); ownership sees the "
              f"snap-adjusted projection this run.")
        return own_fn(out)


# Share of the Q-return engine-level delta added AFTER the stack (analysis/q_return_poststack, 2026-10-01).
# Default OFF (extra counterfactual re-sim); re-enable with DFS_Q_RETURN_POST=1.
Q_RETURN_POST_SCALE = 0.6
Q_RETURN_POST_MIN_PE_OLD = 0.3


def _apply_qb_out_teammates(df, week):
    """Same-team WR/TE down-adjustment the first week a team's starting QB is ruled OUT/DOUBTFUL
    (analysis/qb_out_teammate_adjustment/RESULTS.md). Vegas/props already move for this, but the
    stack's low engine weight (WR 16.5%, TE 31.2%) keeps only ~1/3 of that line move, leaving WR/TE
    over-projected 0.44/0.18 pts the first week a new, unproven backup starts -- gone once the backup
    has started before. RB showed no gap (excluded; including it made the held-out fit worse).

    Multiplier 0.93, softened to 0.965 for rows the props anchor already matched (props_matched).
    Off: DFS_QB_OUT_TEAMMATES=0. No depth chart available, or any other failure, degrades to a no-op."""
    df["qb_out_teammates_flag"] = False
    df["qb_out_teammates_mult"] = 1.0
    if os.environ.get("DFS_QB_OUT_TEAMMATES", "1") == "0":
        return df
    try:
        if "qb_starts_with_team" not in df.columns:
            return df
        inj = statline_model.load_injury_status(week)
        if inj is None or inj.empty:
            return df
        depth_chart = statline_model.load_depth_chart()
        if depth_chart is None or depth_chart.empty:
            return df
        out_ids = set(inj.loc[inj["status"].isin(["OUT", "DOUBTFUL"]), "player_id"].astype(str))
        starts_by_id = pd.to_numeric(
            df.assign(player_id=df["player_id"].astype(str))
              .drop_duplicates("player_id")
              .set_index("player_id")["qb_starts_with_team"],
            errors="coerce").fillna(0)
        qb_chart = depth_chart.loc[depth_chart["position"] == "QB"].copy()
        qb_chart["player_id"] = qb_chart["player_id"].astype(str)
        qb_chart["depth_rank"] = pd.to_numeric(qb_chart["depth_rank"], errors="coerce")
        fire_teams = set()
        for team, chart in qb_chart.groupby("team"):
            chart = chart.dropna(subset=["depth_rank"]).sort_values("depth_rank")
            if chart.empty:
                continue
            incumbent_id = chart.iloc[0]["player_id"]
            if incumbent_id not in out_ids or starts_by_id.get(incumbent_id, 0) < 1:
                continue
            remaining = chart.iloc[1:]
            remaining = remaining.loc[~remaining["player_id"].isin(out_ids)]
            if remaining.empty:
                continue
            next_id = remaining.iloc[0]["player_id"]
            if starts_by_id.get(next_id, 0) == 0:
                fire_teams.add(team)
        if not fire_teams:
            return df
        target = df["position"].astype(str).isin(["WR", "TE"]) & df["team"].isin(fire_teams)
        if not target.any():
            return df
        matched = (df["props_matched"].fillna(False).astype(bool) if "props_matched" in df.columns
                   else pd.Series(False, index=df.index))
        mult = pd.Series(0.93, index=df.index).where(~matched, 0.965)
        for c in ("final_projection", "statline_p10", "statline_p90"):
            df.loc[target, c] = (pd.to_numeric(df.loc[target, c], errors="coerce").fillna(0.0)
                                  * mult[target]).clip(lower=0.0)
        df.loc[target, "qb_out_teammates_flag"] = True
        df.loc[target, "qb_out_teammates_mult"] = mult[target]
        print(f"QB-out teammate dampener (week {week}): {sorted(fire_teams)} WR/TE x0.93 "
              f"(x0.965 if props-matched); {int(target.sum())} row(s).")
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        df["qb_out_teammates_flag"] = False
        df["qb_out_teammates_mult"] = 1.0
        _loud(f"QB-out teammate dampener skipped ({type(exc).__name__}: {exc}); projections unchanged.")
    return df


def _apply_q_return_post(df, engine_input, site, variance, n_sims, seed):
    """Q-return RB1 post-stack counterfactual re-sim. Default OFF (opt-in via DFS_Q_RETURN_POST=1)."""
    df["q_return_engine_delta"] = 0.0
    df["q_return_post_pts"] = 0.0
    if os.environ.get("DFS_Q_RETURN_POST", "0") in ("0", "false", "False") or os.environ.get("DFS_Q_RETURN", "1") == "0":
        return df
    try:
        if "q_return_flag" not in engine_input.columns:
            return df
        ratio_cols = [c for c in engine_input.columns if c.startswith("q_return_cf_ratio_")]
        flag = engine_input["q_return_flag"].fillna(False).astype(bool)
        if "no_real_game_this_week" in engine_input.columns:
            flag &= ~engine_input["no_real_game_this_week"].fillna(False).astype(bool)
        if "q_return_pe_old" in engine_input.columns:
            pe_old = pd.to_numeric(engine_input["q_return_pe_old"], errors="coerce").fillna(1.0)
            flag &= pe_old >= Q_RETURN_POST_MIN_PE_OLD
        if not flag.any() or not ratio_cols:
            return df
        rows = engine_input[flag].copy()
        cf = rows.copy()
        for rc in ratio_cols:
            mu_col = rc.replace("q_return_cf_ratio_", "") + "_mu"
            if mu_col in cf.columns:
                r = pd.to_numeric(cf[rc], errors="coerce").fillna(1.0).clip(0.0, 1.0)
                cf[mu_col] = pd.to_numeric(cf[mu_col], errors="coerce").fillna(0.0) * r
        a = statline_model.simulate(rows, site, variance, n_sims=n_sims, seed=seed).set_index("player_id")
        b = statline_model.simulate(cf, site, variance, n_sims=n_sims, seed=seed).set_index("player_id")
        delta = (a["statline_mean"] - b["statline_mean"]).clip(lower=0.0)   # the fix only ever raises volume
        d = df["player_id"].map(delta).fillna(0.0)
        d = d.where(pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0) > 0, 0.0)
        add = Q_RETURN_POST_SCALE * d
        df["q_return_engine_delta"] = d
        df["q_return_post_pts"] = add
        m = add > 0
        if m.any():
            for c in ("final_projection", "statline_p10", "statline_p90"):
                df.loc[m, c] = (pd.to_numeric(df.loc[m, c], errors="coerce").fillna(0.0) + add[m]).clip(lower=0.0)
            print(f"Q-return post-stack: {int(m.sum())} RB1(s) +{Q_RETURN_POST_SCALE} x engine delta "
                  f"(mean +{add[m].mean():.2f} pts; " + ", ".join(
                      f"{n} +{v:.1f}" for n, v in zip(df.loc[m, "player_name"], add[m])) + ").")
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _loud(f"Q-return post-stack add skipped ({type(exc).__name__}: {exc}); projections unchanged.")
        df["q_return_engine_delta"] = 0.0
        df["q_return_post_pts"] = 0.0
    return df


RECONCILE_POST_SCALE = 1.0


def _apply_backup_reconcile_post(df, engine_input, site, variance, n_sims, seed):
    """Joint-reconciliation backup post-stack counterfactual re-sim. Default OFF
    (opt-in via DFS_Q_RETURN_BACKUP_RECONCILE_POST=1)."""
    df["backup_reconcile_engine_delta"] = 0.0
    df["backup_reconcile_post_pts"] = 0.0
    if (os.environ.get("DFS_Q_RETURN_BACKUP_RECONCILE_POST", "0") in ("0", "false", "False")
            or os.environ.get("DFS_BACKUP_DISCOUNT", "1") == "0"
            or os.environ.get("DFS_Q_RETURN", "1") == "0"):
        return df
    try:
        if "q_return_backup_reconciled" not in engine_input.columns:
            return df
        flag = engine_input["q_return_backup_reconciled"].fillna(False).astype(bool)
        if "no_real_game_this_week" in engine_input.columns:
            flag &= ~engine_input["no_real_game_this_week"].fillna(False).astype(bool)
        if not flag.any() or "q_return_backup_reconcile_cf_ratio" not in engine_input.columns:
            return df
        rows = engine_input[flag].copy()
        cf = rows.copy()
        r = pd.to_numeric(cf["q_return_backup_reconcile_cf_ratio"], errors="coerce").fillna(1.0).clip(lower=1.0)
        for comp in ("recv", "rush", "pass"):
            mu_col = f"{comp}_mu"
            if mu_col in cf.columns:
                cf[mu_col] = pd.to_numeric(cf[mu_col], errors="coerce").fillna(0.0) * r
        a = statline_model.simulate(rows, site, variance, n_sims=n_sims, seed=seed).set_index("player_id")
        b = statline_model.simulate(cf, site, variance, n_sims=n_sims, seed=seed).set_index("player_id")
        delta = (a["statline_mean"] - b["statline_mean"]).clip(upper=0.0)   # the fix only ever cuts volume
        d = df["player_id"].map(delta).fillna(0.0)
        d = d.where(pd.to_numeric(df["statline_sigma"], errors="coerce").fillna(0.0) > 0, 0.0)
        add = RECONCILE_POST_SCALE * d
        df["backup_reconcile_engine_delta"] = d
        df["backup_reconcile_post_pts"] = add
        m = add < 0
        if m.any():
            for c in ("final_projection", "statline_p10", "statline_p90"):
                df.loc[m, c] = (pd.to_numeric(df.loc[m, c], errors="coerce").fillna(0.0) + add[m]).clip(lower=0.0)
            print(f"Backup-reconcile post-stack: {int(m.sum())} backup(s) {RECONCILE_POST_SCALE} x engine delta "
                  f"(mean {add[m].mean():.2f} pts; " + ", ".join(
                      f"{n} {v:.1f}" for n, v in zip(df.loc[m, "player_name"], add[m])) + ").")
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        _loud(f"Backup-reconcile post-stack add skipped ({type(exc).__name__}: {exc}); projections unchanged.")
        df["backup_reconcile_engine_delta"] = 0.0
        df["backup_reconcile_post_pts"] = 0.0
    return df


def _apply_ecr_blend(df, slate_id, w_rb, w_te):
    """Opt-in FantasyPros ECR blend for RB/TE (scripts/ecr_blend.py). Failure = projections unchanged."""
    try:
        import ecr_blend
        df, summary = ecr_blend.apply_blend(df, {"RB": w_rb, "TE": w_te}, slate_id)
        print(ecr_blend.describe(summary))
    except Exception as exc:  # noqa: BLE001 -- must never break a build
        print(f"WARNING: ECR blend failed ({type(exc).__name__}: {exc}); projections unchanged.", file=sys.stderr)
    return df


def build_statline_projections(site: str, season: int, week: int, slate_id: str,
                               n_sims: int = statline_model.DEFAULT_SIMS,
                               seed: int = statline_model.DEFAULT_SEED,
                               reconcile_threshold: float = statline_model.RECONCILE_FAIL_THRESHOLD,
                               dst_model_mode: str = "distributional",
                               use_volume_prior: bool = False,
                               prior_floor: float = None,
                               prior_k: float = None,
                               role_change: bool = True,
                               confirmed_starter_override: bool = True,
                               sigma_recal: bool = False,
                               vegas_slate_id: str = None,
                               use_weather: bool = True,
                               ignore_played_week: bool = False,
                               neutral_skill_matchup: bool = True,
                               props_weight: float = 0.0,
                               props_file: str = None,
                               use_stack: bool = False,
                               canonical_teams: bool = False,
                               floor_share_fix: bool = False,
                               qb_rush_scale: float = 1.0,
                               p10_calibration: bool = True,
                               ecr_blend_rb: float = 0.0,
                               ecr_blend_te: float = 0.0,
                               early_blend: bool = False,
                               early_blend_config: str = None,
                               qb_recal: bool = False,
                               qb_recal_config: str = None,
                               skip_ownership: bool = False,
                               ) -> pd.DataFrame:
    """`vegas_slate_id` (Session 14.0 -- this engine never had Session
    13.5-pause's fix at all): defaults to `slate_id`. See
    build_projections.py's build_final_projections() docstring for the
    full reasoning; identical convention, kept so a caller passing
    --vegas-slate-id doesn't need to know which engine is running.
    """
    variance = statline_model.load_variance()
    prior_art = volume_prior.load_prior(site) if use_volume_prior else None
    if prior_art is not None:
        print(f"Volume prior ON -- {volume_prior.describe(prior_art)}; "
              f"mid-season floor {prior_floor if prior_floor is not None else volume_prior.DEFAULT_WEIGHT_FLOOR}, "
              f"k {prior_k if prior_k is not None else volume_prior.DEFAULT_COLD_START_K}, "
              f"role-change {'on' if role_change else 'OFF'}.")
    matchup = load_matchup_factors(site, season, week)
    vegas = load_vegas_implied_totals(vegas_slate_id if vegas_slate_id else slate_id)
    salaries = load_salaries(site, slate_id)
    schedule = load_schedule(season)
    if canonical_teams:
        _canon = {**BASE_TEAM_ABBREV_MAP, "SDG": "LAC"}
        schedule = schedule.copy()
        for _c in ("home_team", "away_team"):
            schedule[_c] = schedule[_c].map(lambda t: _canon.get(t, t))
        salaries = salaries.copy()
        salaries["normalized_team"] = salaries["normalized_team"].map(
            lambda t: _canon.get(t, t))

    opponent_map = build_opponent_map(schedule, week)

    showdown = is_showdown_slate(salaries)
    if showdown:
        build_salaries = salaries[salaries["roster_role"] == "FLEX"].copy()
        captain_salaries = salaries[salaries["roster_role"].isin(CAPTAIN_ROLES)].copy()
        if build_salaries.empty or captain_salaries.empty:
            raise SystemExit(
                f"{slate_id}: slate_format='showdown' but roster_role values "
                f"don't split into FLEX + {sorted(CAPTAIN_ROLES)} as expected "
                f"(Session 13.2 ingest contract). roster_role values present: "
                f"{sorted(salaries['roster_role'].dropna().unique())}."
            )
        print(f"Showdown slate detected (Session 14.0, stat-line engine): "
              f"{len(build_salaries)} FLEX row(s), {len(captain_salaries)} "
              f"captain-equivalent row(s).")
    else:
        build_salaries = salaries
        captain_salaries = None

    slate_teams = set(build_salaries["normalized_team"].dropna().unique())
    schedule_covered = slate_teams & set(opponent_map.keys())
    if not schedule_covered:
        print(
            f"NOTE: schedule has no week-{week} games for slate teams -- "
            f"falling back to vegas over_under pairing (decision #9, Madden Sim path).",
            file=sys.stderr,
        )
        opponent_map = build_opponent_map_from_salaries(build_salaries, site)
        if opponent_map:
            games_found = sorted(set(
                tuple(sorted([k, opponent_map[k]])) for k in opponent_map
            ))
            print(f"  Inferred {len(games_found)} game(s) from salary file: {games_found}", file=sys.stderr)
        else:
            print("  WARNING: could not infer any opponent pairs from salary file. "
                  "All skill players will get opponent=BYE_OR_UNKNOWN.", file=sys.stderr)

    vegas_factors = build_vegas_factors(vegas, opponent_map)

    site_id_col = SITE_CONFIGS[site]["site_id_col"]
    players = build_salaries[build_salaries["position_upper"].isin(POSITIONS)].copy()
    players = players[players["player_id"].notna()]
    players = players.rename(columns={"normalized_team": "team",
                                      "position_upper": "position"})
    players = players[["player_id", "name", "position", "team", "salary", site_id_col]] \
        .rename(columns={"name": "player_name", site_id_col: "site_player_id"})

    # Decision #7: identical team-drift handling to the legacy engine.
    week_was_played, real_team_this_week = load_real_team_for_week(season, week)
    if ignore_played_week and week_was_played:
        print(f"BACKTEST: ignoring week-{week} real results (no team-drift correction, "
              f"no no-game zero-out).")
        week_was_played = False
    players["no_real_game_this_week"] = False
    try:
        _st = statline_model.load_injury_status(week)
        _st = _st[_st["team"].notna()].drop_duplicates("player_id").set_index("player_id")["team"]
        _esp = players["player_id"].map(_st)
        _mism = _esp.notna() & (_esp != players["team"]) & _esp.isin(set(opponent_map.keys()))
        _diff = _mism & _esp.isin(slate_teams)
        if _mism.any():
            _rep = players.loc[_mism, ["player_id", "player_name", "position", "team", "salary"]].copy()
            _rep["espn_team"] = _esp[_mism]
            _rep["applied"] = _diff[_mism]
            for _r in _rep.itertuples():
                if _r.applied:
                    print(f"TEAM RECONCILE: {_r.player_name} ({_r.position}) slate file {_r.team} -> ESPN roster {_r.espn_team}")
                else:
                    print(f"TEAM RECONCILE skipped (team not on slate): {_r.player_name} ({_r.position}) slate file {_r.team}, ESPN roster {_r.espn_team}")
            _rep.to_csv(Path(__file__).resolve().parent.parent / "output" / f"team_mismatch_wk{week}_{slate_id}.csv", index=False)
            players.loc[_diff, "team"] = _esp[_diff]
    except Exception as _e:  # non-fatal, same stance as load_injury_status
        print(f"NOTE: team reconcile vs ESPN roster skipped ({_e})", file=sys.stderr)
    if week_was_played:
        corrected = players["player_id"].map(real_team_this_week)
        played = corrected.notna()
        players.loc[played, "team"] = corrected[played]
        teams_played = set(real_team_this_week.dropna().unique())
        not_yet_played = ~played & ~players["team"].isin(teams_played)
        players["no_real_game_this_week"] = ~played & ~not_yet_played
        played = ~players["no_real_game_this_week"]
        print(f"{int(not_yet_played.sum())} player(s) on teams whose week-{week} game "
              f"hasn't been played yet (partial week) -- left as-is.")
        print(f"{int((~played).sum())} player(s) had no real game in week {week} "
              f"-- final_projection forced to 0.0 (build_projections decision #4b).")

    # --- usage + reconciliation -------------------------------------------
    usage = statline_model.build_usage(season, week, variance)
    if usage.empty and prior_art is None:
        print(f"WARNING: no usage history at all before week {week} "
              f"(decision #5 -- week 1 is not buildable by this engine "
              f"without --volume-prior).", file=sys.stderr)
    elif usage.empty:
        print(f"No usage history before week {week}: building from the price "
              f"prior alone (statline_model decision #14).")

    df = players.merge(usage.drop(columns=["position"], errors="ignore"),
                       on="player_id", how="left")
    n_no_history = int(df["games_played"].isna().sum()) if "games_played" in df else len(df)
    if "games_played" in df:
        df["games_played"] = df["games_played"].fillna(0).astype(int)
    if "qb_starts_with_team" in df:
        df["qb_starts_with_team"] = df["qb_starts_with_team"].fillna(0).astype(int)

    if prior_art is not None:
        df = statline_model.fill_cold_start_rates(df, variance)

    df["opponent"] = df["team"].map(opponent_map)
    df.loc[df["no_real_game_this_week"], "opponent"] = None

    matchup_lookup = matchup.set_index(["team", "position"])["matchup_factor"]
    df["matchup_factor"] = df.apply(
        lambda r: matchup_lookup.get((r["opponent"], r["position"])), axis=1)
    df["matchup_factor"] = df["matchup_factor"].fillna(1.0)
    if neutral_skill_matchup:
        df.loc[df["position"].isin(["QB", "RB", "WR", "TE"]), "matchup_factor"] = 1.0

    merge_cols = ["team", "vegas_factor", "implied_total"]
    if "over_under" in vegas_factors.columns:
        merge_cols.append("over_under")
    df = df.merge(vegas_factors[merge_cols], on="team", how="left")
    for c in ("vegas_factor", "implied_total", "over_under"):
        if c in df.columns:
            df.loc[df["no_real_game_this_week"], c] = None
    df["vegas_factor"] = df["vegas_factor"].fillna(1.0)

    # Decision #10 of statline_model: the market factor scales efficiency.
    df["market_factor"] = df["matchup_factor"] * df["vegas_factor"]

    _wx_cols = list(weather_mod.NEUTRAL)
    weather_factors = (weather_mod.load_weather_factors(season, week) if use_weather
                       else pd.DataFrame(columns=["team", *_wx_cols]))
    weather_factors = weather_factors.drop_duplicates("team")
    df = df.merge(weather_factors, on="team", how="left")
    for c in _wx_cols:
        df[c] = df[c].fillna(1.0)
        df.loc[df["no_real_game_this_week"], c] = 1.0
    _adj = df[(df["pass_eff_factor"] < 1.0) & ~df["no_real_game_this_week"]]
    if len(_adj):
        print("Weather adjustment applied: " + ", ".join(
            f"{t} pass eff x{r.pass_eff_factor:.3f}/vol x{r.pass_vol_factor:.3f}/rush vol x{r.rush_vol_factor:.3f}"
            for t, r in _adj.groupby("team").first().iterrows()))

    team_vol = statline_model.team_volume_history(season, week)

    if prior_art is not None:
        vg = vegas.copy()
        vg["expected_opponent"] = vg["team"].map(opponent_map)
        vg = vg[vg["opponent"] == vg["expected_opponent"]].drop_duplicates("team")
        if "spread" not in vg.columns:
            vg["spread"] = 0.0
        vg = vg.set_index("team")[["implied_total", "spread"]]

        pool_teams = sorted(df.loc[~df["no_real_game_this_week"], "team"]
                            .dropna().astype(str).unique().tolist())

        team_defense = statline_model.team_defense_history(season, week)
        defense_by_team = team_defense.set_index("team")["carries_allowed"] \
            if not team_defense.empty else pd.Series(dtype=float)
        opp_rush_allowed = pd.Series(
            {t: defense_by_team.get(o) for t, o in opponent_map.items()
             if o in defense_by_team.index})

        team_vol = statline_model.vegas_anchored_team_volume(
            team_vol, vg, prior_art, teams=pool_teams,
            opp_rush_allowed=opp_rush_allowed)

        df["_no_usage_history"] = (
            df["games_played"].isna() if "games_played" in df.columns
            else pd.Series(True, index=df.index)
        )
        for c in ("participation", "games_played"):
            if c not in df.columns:
                df[c] = 0.0
        depth_chart = statline_model.load_depth_chart()
        depth_chart = statline_model.promote_depth_for_out_qbs(
            depth_chart, statline_model.load_injury_status(week))
        df = statline_model.apply_volume_prior(
            df, prior_art, team_vol, weight_floor=prior_floor, k=prior_k,
            role_change=role_change,
            absent_discount=(week <= 18),
            depth_chart=depth_chart,
            floor_share_fix=floor_share_fix)
        n_flag = int(df["role_change_flag"].sum())
        n_cold = int((df["games_played"] <= 1).sum())
        print(f"Volume prior applied: {n_flag} role-change flag(s), "
              f"{n_cold} player(s) at 0-1 games of history "
              f"(mean price weight {df['volume_prior_weight'].mean():.3f}).")

        if confirmed_starter_override:
            injury_status = statline_model.load_injury_status(week)
            df = statline_model.apply_confirmed_starter_override(
                df, team_vol, depth_chart, injury_status=injury_status)
            n_starter_flag = int(df["confirmed_starter_flag"].sum())
            n_injury_flag = int(df["role_change_injury_flag"].sum())
            print(f"Confirmed-starter override applied: {n_starter_flag} "
                  f"player(s) restored from 0.0 participation to a "
                  f"confirmed #1 depth-chart role, {n_injury_flag} "
                  f"backup(s) boosted for a real in-week OUT starter.")

            df = statline_model.apply_depth_chart_usage_prior(df, team_vol, depth_chart)
            manual_overrides = statline_model.load_manual_role_overrides(season, week)
            df = statline_model.apply_manual_role_overrides(df, team_vol, manual_overrides)
    else:
        df["_no_usage_history"] = True
        df["games_played"] = np.nan
        df["participation_effective"] = np.nan

    recon_pool = df[~df["no_real_game_this_week"]].copy()
    if not recon_pool.empty and not team_vol.empty:
        _recon_out_ids = None
        if not ignore_played_week:
            _inj = statline_model.load_injury_status(week)
            if _inj is not None and not _inj.empty:
                _recon_out_ids = set(
                    _inj.loc[_inj["status"].astype(str).str.upper().isin(["OUT", "DOUBTFUL"]), "player_id"].astype(str)
                )
        recon_pool, recon_report = statline_model.reconcile_team_shares(
            recon_pool, team_vol, reconcile_threshold, full_usage=usage, out_ids=_recon_out_ids)
        for col in ("recv_mu", "rush_mu", "pass_mu"):
            if col in recon_pool.columns:
                df.loc[recon_pool.index, col] = recon_pool[col]
        if len(recon_report):
            worst = recon_report.reindex(
                recon_report["scale"].sub(1.0).abs().sort_values(ascending=False).index).head(3)
            print(f"Share reconciliation: {len(recon_report)} team/component pair(s) "
                  f"rescaled; largest "
                  f"{', '.join(f'{r.team}/{r.component} {r.scale:.2f}x' for r in worst.itertuples())}.")
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            recon_report.sort_values(
                "scale", key=lambda c: (c - 1.0).abs(), ascending=False
            ).to_csv(OUTPUT_DIR / f"statline_reconcile_{site}_{slate_id}.csv", index=False)

    # --- simulate ----------------------------------------------------------
    usage_cols = [c for c in df.columns
                  if c.endswith(("_mu", "_mu_raw", "_yd_rate", "_td_rate",
                                 "_hist_vol", "_price_share", "_price_volume"))
                  or c in ("catch_rate", "int_rate", "participation",
                           "participation_effective", "market_factor")]
    for c in usage_cols:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)

    if qb_rush_scale != 1.0 and "rush_mu" in df.columns:
        df.loc[df["position"].astype(str) == "QB", "rush_mu"] *= qb_rush_scale

    # --- player-prop market anchor (props_model.py; WK2_POSTMORTEM.md) ------
    df_engine_only = df.copy()
    df = _apply_props_anchor(df, variance, slate_id, props_weight, props_file)
    props_matched_any = ("props_matched" in df.columns
                         and bool(df["props_matched"].fillna(False).astype(bool).any()))

    sim_input = df[~df["no_real_game_this_week"]].copy()
    sim = statline_model.simulate(sim_input, site, variance, n_sims=n_sims, seed=seed)
    stack_active = bool(use_stack and site == "dk" and not showdown)
    fd_mode = os.environ.get("DFS_D2_FD_STACK", "1")
    fd_stack_active = bool(use_stack and site == "fd" and not showdown and fd_mode in ("1", "nosal"))
    if (stack_active or fd_stack_active) and props_matched_any:
        sim_e = statline_model.simulate(df_engine_only[~df_engine_only["no_real_game_this_week"]].copy(),
                                        site, variance, n_sims=n_sims, seed=seed)
    else:
        sim_e = sim
    sim = sim.merge(sim_e[["player_id", "statline_mean"]].rename(columns={"statline_mean": "engine_mean"}),
                    on="player_id", how="left")

    df = df.merge(sim, on="player_id", how="left")
    for c in ["statline_mean", "statline_sigma", "statline_p10", "statline_p90"] + PROJ_STAT_COLUMNS:
        if c not in df.columns:
            df[c] = 0.0
        df[c] = df[c].fillna(0.0)

    df["final_projection"] = df["statline_mean"].clip(lower=0.0)
    df["engine_projection"] = df["engine_mean"].fillna(df["statline_mean"]).clip(lower=0.0)
    df["stack_delta"] = 0.0
    if stack_active:
        df = _apply_projection_stack(df, site, season, week)
    elif fd_stack_active:
        df["fd_stack_on"] = 0
        df["fd_stack_block"] = ""
        df["fd_stack_dk_salary"] = np.nan
        df = _apply_projection_stack(df, site, season, week, slate_id=slate_id, fd_mode=fd_mode)
    if ecr_blend_rb > 0 or ecr_blend_te > 0:
        if site != "dk" or showdown or ignore_played_week:
            print("NOTE: ECR blend requested but it only applies to a live DK classic build; skipped.")
        else:
            df = _apply_ecr_blend(df, slate_id, ecr_blend_rb, ecr_blend_te)
    df["early_blend_delta"] = 0.0
    if early_blend and site == "dk" and not showdown:
        df = _apply_early_season_blend(df, week, early_blend_config or EARLY_BLEND_CONFIG)
    df["qb_recal_delta"] = 0.0
    if qb_recal and site == "dk" and not showdown:
        df = _apply_qb_recal(df, week, qb_recal_config or QB_RECAL_CONFIG)
        df = _apply_qb_autopromote(df, week)
    else:
        df["qb_autopromote_delta"] = 0.0
        df["qb_autopromoted"] = False
    # WRW vacancy reallocations (props-gated to prevent double-counting live sportsbook props)
    df = _apply_wrw_rb(df, season, week)
    df = _apply_wrw_te(df, season, week)
    df = _apply_wrw_wr(df, season, week)
    # Snap-role adjustment (default OFF; opt-in via DFS_PROJ_SNAP=1)
    df = _apply_snap_role(df, site, season, week)
    # D2 step 8 role-change (default OFF; opt-in via DFS_D2_ROLE_CHANGE=1)
    df = _apply_role_change(df, site, season, week)
    # Same-team WR/TE down-adjustment when a starting QB is newly OUT/DOUBTFUL
    df = _apply_qb_out_teammates(df, week)
    # Counterfactual post-stack re-sims (default OFF; opt-in via DFS_Q_RETURN_POST=1 / DFS_Q_RETURN_BACKUP_RECONCILE_POST=1)
    if stack_active:
        df = _apply_q_return_post(df, df_engine_only, site, variance, n_sims, seed)
        df = _apply_backup_reconcile_post(df, df_engine_only, site, variance, n_sims, seed)
    else:
        df["q_return_engine_delta"] = 0.0
        df["q_return_post_pts"] = 0.0
        df["backup_reconcile_engine_delta"] = 0.0
        df["backup_reconcile_post_pts"] = 0.0
    df = _apply_qb_cheap_restack(df, site, showdown)

    # Sync statline_sigma and PROJ_STAT_COLUMNS with post-sim projection shifts so sim_joint.py
    # sees realistic variance and stat shares for boosted backups / autopromoted QBs.
    df = _sync_sigma_and_stats_post_shift(df)

    df["role_change_injury_flag"] = (df["role_change_injury_flag"].fillna(False).astype(bool)
                                     if "role_change_injury_flag" in df.columns else False)
    df["q_return_flag"] = (df["q_return_flag"].fillna(False).astype(bool)
                           if "q_return_flag" in df.columns else False)
    df["wrw_decay_pts"] = (pd.to_numeric(df["wrw_decay_pts"], errors="coerce").fillna(0.0)
                           if "wrw_decay_pts" in df.columns else 0.0)
    df["wrw_stepup_pts"] = (pd.to_numeric(df["wrw_stepup_pts"], errors="coerce").fillna(0.0)
                            if "wrw_stepup_pts" in df.columns else 0.0)
    df["wrw_te_stepup_pts"] = (pd.to_numeric(df["wrw_te_stepup_pts"], errors="coerce").fillna(0.0)
                               if "wrw_te_stepup_pts" in df.columns else 0.0)
    df["wrw_wr_stepup_pts"] = (pd.to_numeric(df["wrw_wr_stepup_pts"], errors="coerce").fillna(0.0)
                               if "wrw_wr_stepup_pts" in df.columns else 0.0)
    df["sigma"] = df["statline_sigma"].clip(lower=0.0)
    df["sigma_source"] = "statline_mc"

    # Decision #1: honest legacy-column mappings.
    safe_factor = df["market_factor"].replace(0, np.nan)
    df["season_avg"] = (df["final_projection"] / safe_factor).fillna(0.0).round(4)

    _PRIMARY_COMPONENT = {"QB": "pass", "RB": "rush", "WR": "recv", "TE": "recv"}
    _mu_raw = pd.Series(np.nan, index=df.index)
    _mu_raw_short = pd.Series(np.nan, index=df.index)
    for _pos, _comp in _PRIMARY_COMPONENT.items():
        _m = df["position"] == _pos
        _col_raw, _col_short = f"{_comp}_mu_raw", f"{_comp}_mu_raw_short"
        if _col_raw in df.columns:
            _mu_raw.loc[_m] = pd.to_numeric(df.loc[_m, _col_raw], errors="coerce")
        if _col_short in df.columns:
            _mu_raw_short.loc[_m] = pd.to_numeric(df.loc[_m, _col_short], errors="coerce")
    _games_ok = pd.to_numeric(df.get("games_played"), errors="coerce").fillna(0) >= 2
    _trend_ratio = pd.Series(1.0, index=df.index)
    _valid = _games_ok & _mu_raw.notna() & _mu_raw_short.notna() & (_mu_raw > 0.01)
    _trend_ratio.loc[_valid] = (_mu_raw_short[_valid] / _mu_raw[_valid]).clip(0.5, 1.5)
    df["usage_trend_ratio"] = _trend_ratio.round(4)
    df["recent_form"] = (df["season_avg"] * _trend_ratio).round(4)

    # Decision #7: confirmed-no-game rows are zeroed outright.
    no_game = df["no_real_game_this_week"]
    df.loc[no_game, ["final_projection", "sigma", "statline_p10", "statline_p90"]] = 0.0
    df.loc[no_game, "sigma_source"] = "no_game"

    if "over_under" not in df.columns:
        df["over_under"] = None
    df["opponent"] = df["opponent"].fillna(NO_GAME_SENTINEL)
    df["implied_total"] = df["implied_total"].fillna(0.0)
    df["over_under"] = df["over_under"].fillna(0.0)

    df.loc[df["_no_usage_history"] | no_game, "games_played"] = np.nan
    df.loc[df["_no_usage_history"] | no_game, "participation_effective"] = np.nan

    skill_out = df[LEGACY_COLUMNS + AUDIT_COLUMNS +
                   ["sigma", "sigma_source", "statline_p10",
                    "statline_p90", "usage_trend_ratio"] + PROJ_STAT_COLUMNS + ["engine_projection", "stack_delta",
                                                               "early_blend_delta", "qb_recal_delta",
                                                               "qb_cheap_restack_delta",
                                                               "qb_autopromote_delta", "qb_autopromoted",
                                                               "wrw_delta_pts", "wrw_vacated_car",
                                                               "wrw_decay_pts", "wrw_stepup_pts",
                                                               "wrw_te_delta_pts", "wrw_te_vacated_tgt",
                                                               "wrw_te_stepup_pts",
                                                               "wrw_wr_delta_pts", "wrw_wr_vacated_tgt",
                                                               "wrw_wr_stepup_pts",
                                                               "snap_adj_pts",
                                                               "role_change_injury_flag",
                                                               "q_return_flag", "q_return_post_pts"]
                   + (["fd_stack_on", "fd_stack_block", "fd_stack_dk_salary"] if fd_stack_active else [])
                   + (["d2_rc_on", "d2_rc_vac_snap", "d2_rc_vac_use", "d2_rc_pts"] if "d2_rc_pts" in df.columns else [])]

    # --- DST (decisions #2, #3; Session 10.4) ------------------------------
    dst_out = build_dst_projections(build_salaries, vegas, site, model=dst_model_mode,
                                    season=season, week=week,
                                    opponent_map=opponent_map, vegas_factors=vegas_factors)
    if "sigma" in dst_out.columns:
        dst_out = dst_out.drop(columns=[c for c in ("dst_p10", "dst_p90")
                                        if c in dst_out.columns])
        dst_out = dst_out.assign(
            sigma=dst_out["sigma"].fillna(0.0).round(4),
            sigma_source=np.where(dst_out["final_projection"] > 0,
                                  "dst_simulated_session_10_4", "no_game"),
            statline_p10=0.0,
            statline_p90=0.0,
        )
    else:
        dst_sigma = (DST_SIGMA_INTERCEPT[site]
                     + DST_SIGMA_SLOPE[site] * dst_out["final_projection"]
                     ).clip(*DST_SIGMA_BOUNDS)
        dst_out = dst_out.assign(
            sigma=dst_sigma.where(dst_out["final_projection"] > 0, 0.0).round(4),
            sigma_source=np.where(dst_out["final_projection"] > 0,
                                  "dst_measured_unconditional_session_10_4_pending",
                                  "no_game"),
            statline_p10=0.0,
            statline_p90=0.0,
        )
    for c in PROJ_STAT_COLUMNS:
        dst_out[c] = 0.0
    for c in AUDIT_COLUMNS:
        dst_out[c] = np.nan
    dst_out["engine_projection"] = dst_out["final_projection"]
    dst_out["stack_delta"] = 0.0
    if fd_stack_active:
        dst_out["fd_stack_on"], dst_out["fd_stack_block"], dst_out["fd_stack_dk_salary"] = 0, "", np.nan
    dst_out["early_blend_delta"] = 0.0
    dst_out["qb_recal_delta"] = 0.0
    dst_out["qb_cheap_restack_delta"] = 0.0
    dst_out["qb_autopromote_delta"] = 0.0
    dst_out["qb_autopromoted"] = False
    dst_out["wrw_delta_pts"] = 0.0
    dst_out["wrw_vacated_car"] = 0.0
    dst_out["wrw_decay_pts"] = 0.0
    dst_out["wrw_stepup_pts"] = 0.0
    dst_out["wrw_te_delta_pts"] = 0.0
    dst_out["wrw_te_vacated_tgt"] = 0.0
    dst_out["wrw_te_stepup_pts"] = 0.0
    dst_out["wrw_wr_delta_pts"] = 0.0
    dst_out["wrw_wr_vacated_tgt"] = 0.0
    dst_out["wrw_wr_stepup_pts"] = 0.0
    dst_out["snap_adj_pts"] = 0.0
    if "d2_rc_pts" in skill_out.columns:
        dst_out["d2_rc_on"], dst_out["d2_rc_vac_snap"], dst_out["d2_rc_vac_use"], dst_out["d2_rc_pts"] = 0, 0.0, 0.0, 0.0
    dst_out["q_return_flag"] = False
    dst_out["q_return_post_pts"] = 0.0
    dst_out["role_change_injury_flag"] = False
    dst_out["usage_trend_ratio"] = 1.0
    dst_out = dst_out[skill_out.columns]

    # --- Kicker (Session 13.1) ---------------------------------------------
    kicker_out = _build_kicker_projections(
        build_salaries, site, opponent_map, vegas_factors=vegas_factors
    )
    if len(kicker_out):
        kicker_out = kicker_out.rename(
            columns={"dst_p10": "statline_p10", "dst_p90": "statline_p90"})
        _kf = weather_factors.set_index("team")["kicker_factor"]
        kicker_out["final_projection"] = kicker_out["final_projection"] * \
            kicker_out["team"].map(_kf).fillna(1.0)
        kicker_out["sigma_source"] = np.where(
            kicker_out["final_projection"] > 0,
            "kicker_session_13_1", "no_game")
        for c in PROJ_STAT_COLUMNS:
            kicker_out[c] = 0.0
        for c in AUDIT_COLUMNS:
            kicker_out[c] = np.nan
        kicker_out["engine_projection"] = kicker_out["final_projection"]
        kicker_out["stack_delta"] = 0.0
        if fd_stack_active:
            kicker_out["fd_stack_on"], kicker_out["fd_stack_block"], kicker_out["fd_stack_dk_salary"] = 0, "", np.nan
        kicker_out["early_blend_delta"] = 0.0
        kicker_out["qb_recal_delta"] = 0.0
        kicker_out["qb_cheap_restack_delta"] = 0.0
        kicker_out["qb_autopromote_delta"] = 0.0
        kicker_out["qb_autopromoted"] = False
        kicker_out["wrw_delta_pts"] = 0.0
        kicker_out["wrw_vacated_car"] = 0.0
        kicker_out["wrw_decay_pts"] = 0.0
        kicker_out["wrw_stepup_pts"] = 0.0
        kicker_out["wrw_te_delta_pts"] = 0.0
        kicker_out["wrw_te_vacated_tgt"] = 0.0
        kicker_out["wrw_te_stepup_pts"] = 0.0
        kicker_out["wrw_wr_delta_pts"] = 0.0
        kicker_out["wrw_wr_vacated_tgt"] = 0.0
        kicker_out["wrw_wr_stepup_pts"] = 0.0
        kicker_out["snap_adj_pts"] = 0.0
        if "d2_rc_pts" in skill_out.columns:
            (kicker_out["d2_rc_on"], kicker_out["d2_rc_vac_snap"], kicker_out["d2_rc_vac_use"],
             kicker_out["d2_rc_pts"]) = 0, 0.0, 0.0, 0.0
        kicker_out["q_return_flag"] = False
        kicker_out["q_return_post_pts"] = 0.0
        kicker_out["role_change_injury_flag"] = False
        kicker_out["usage_trend_ratio"] = 1.0
    kicker_out = kicker_out[skill_out.columns] if len(kicker_out) else \
        pd.DataFrame(columns=skill_out.columns)

    out = pd.concat([skill_out, dst_out, kicker_out], ignore_index=True)

    # Session 10.4b -- sigma dispersion recalibration
    if sigma_recal:
        out = sigma_recalibration.apply_recalibration(out, site)
        if p10_calibration and site == "dk" and not showdown:
            _ab = out["position"].map(P10_QR_DK)
            _m = _ab.notna() & (out["sigma"] > 0)
            _a = _ab[_m].map(lambda t: t[0])
            _b = _ab[_m].map(lambda t: t[1])
            out.loc[_m, "statline_p10"] = (_a + _b * out.loc[_m, "final_projection"]).clip(lower=0.0)
            print(f"p10 calibration: statline_p10 = max(0, a + b*final) for {int(_m.sum())} "
                  f"skill player(s) ({P10_QR_DK}).")

    # Session 14.0: Showdown CPT/MVP derivation + ownership
    if showdown:
        out["roster_role"] = "FLEX"
        captain_out = apply_captain_multiplier(out, captain_salaries, site)
        out = pd.concat([out, captain_out], ignore_index=True)
        out["slate_format"] = "showdown"
        if skip_ownership:
            out["chalk_score"] = np.nan
            out["estimated_ownership_pct"] = np.nan
            out["ownership_available"] = False
        else:
            out = _ownership_on_pre_snap(out, lambda o: add_showdown_ownership_columns(o, site))
    else:
        _avg_col = next((c for c in ("AvgPointsPerGame", "FPPG") if c in build_salaries.columns), None)
        if _avg_col is not None and "player_id" in build_salaries.columns:
            _avg = build_salaries.drop_duplicates("player_id").set_index("player_id")[_avg_col]
            out["dk_avg_ppg"] = pd.to_numeric(out["player_id"].map(_avg), errors="coerce")
        try:
            import ingest_public_ownership as _ipo
            _pub = _ipo.load_public(site, slate_id)
            if _pub:
                out["ffc_own_pct"] = [_pub.get(_ipo.norm_key(n, s_)) for n, s_ in zip(out["player_name"], out["salary"])]
                print(f"Public ownership: matched {out['ffc_own_pct'].notna().sum()} players from FFC table.")
        except Exception as _exc:  # noqa: BLE001 -- optional input, never break a build
            print(f"WARNING: public ownership table not used ({type(_exc).__name__}: {_exc}).")
        if skip_ownership:
            out["chalk_score"] = np.nan
            out["estimated_ownership_pct"] = np.nan
            out["ownership_available"] = False
        else:
            out = _ownership_on_pre_snap(out, lambda o: add_ownership_columns(o, site, season=season, week=week,
                                                                              slate_id=slate_id))
            out["ownership_available"] = True
        out["roster_role"] = None
        out["slate_format"] = "classic"

    ppg, league_avg_ppg = load_team_plays_per_game(season, week)
    out["plays_per_game"] = out["team"].map(ppg).fillna(league_avg_ppg).round(1)

    out = out.sort_values("final_projection", ascending=False).reset_index(drop=True)

    print(f"{n_no_history} player(s) had no usage history before week {week} "
          f"(0.0 projection, decision #6).")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Session 10.3a stat-line projection engine (parallel to build_projections.py).")
    parser.add_argument("--site", choices=["dk", "fd"], required=True)
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--week", type=int, required=True)
    parser.add_argument("--slate-id", required=True)
    parser.add_argument("--vegas-slate-id", default=None,
                        help="Which vegas_implied_totals_{X}.csv to read, if "
                             "it's NOT the same as --slate-id. Defaults to "
                             "--slate-id (Session 14.0 -- same convention as "
                             "the legacy engine).")
    parser.add_argument("--statline-sims", type=int, default=statline_model.DEFAULT_SIMS,
                        help="Monte-Carlo draws per player (decision #1).")
    parser.add_argument("--statline-seed", type=int, default=statline_model.DEFAULT_SEED,
                        help="Seed for this engine's OWN Generator. Never touches "
                             "the global numpy RNG (statline_model decision #2).")
    parser.add_argument("--dst-model", choices=["legacy", "distributional"],
                        default="distributional",
                        help="DST projection model (Session 10.4, DEFAULT "
                             "since that session).")
    parser.add_argument("--volume-prior", action="store_true",
                        help="Enable the Session 10.3b volume prior.")
    parser.add_argument("--volume-prior-floor", type=float, default=None,
                        help="Mid-season asymptotic weight on the price side "
                             f"(default {volume_prior.DEFAULT_WEIGHT_FLOOR}).")
    parser.add_argument("--volume-prior-k", type=float, default=None,
                        help="Half-weight point of the cold-start schedule "
                             f"(default {volume_prior.DEFAULT_COLD_START_K}).")
    parser.add_argument("--no-role-change", action="store_true",
                        help="Disable the participation override only.")
    parser.add_argument("--no-confirmed-starter-override", action="store_true",
                        help="Disable the Session 15.2 confirmed-starter override only.")
    parser.add_argument("--sigma-recalibration", action="store_true",
                        help="Apply the Session 10.4b per-position sigma dispersion correction.")
    parser.add_argument("--props-weight", type=float, default=0.5,
                        help="Weight on the player-prop market in the stat-line means "
                             "(props_model.py). Default 0.5.")
    parser.add_argument("--props-file", default=None,
                        help="Override the props snapshot path (default data/props/props_{slate_id}.csv).")
    parser.add_argument("--no-stack", action="store_true",
                        help="Skip the calibrated projection stack (projection_stack.py).")
    parser.add_argument("--no-p10-calibration", action="store_true",
                        help="Keep the raw Monte Carlo statline_p10.")
    parser.add_argument("--no-weather", action="store_true",
                        help="Skip the game-day weather adjustment (scripts/weather.py).")
    parser.add_argument("--restore-matchup", action="store_true",
                        help="Apply the opponent matchup factor to QB/RB/WR/TE again.")
    parser.add_argument("--backtest-no-leak", action="store_true",
                        help="Backtest rebuilds of an already-played week only.")
    parser.add_argument("--ecr-blend-rb", type=float, default=0.0,
                        help="Weight (0-1) on FantasyPros weekly ECR for DK classic RB projections.")
    parser.add_argument("--ecr-blend-te", type=float, default=0.0,
                        help="Same for TE. Default 0.0 = OFF.")
    parser.add_argument("--early-blend", dest="early_blend", action="store_true", default=True,
                        help="Salary-line blend for DK classic QB/RB/WR/TE (default ON).")
    parser.add_argument("--no-early-blend", dest="early_blend", action="store_false",
                        help="Turn the salary-line blend off.")
    parser.add_argument("--early-blend-config", default=None,
                        help="Override the blend config path.")
    parser.add_argument("--qb-recal", dest="qb_recal", action="store_true", default=True,
                        help="DK classic wk3+ QB recal (default ON).")
    parser.add_argument("--no-qb-recal", dest="qb_recal", action="store_false",
                        help="Turn the QB recal off.")
    parser.add_argument("--qb-recal-config", default=None,
                        help="Override the QB recal config path.")
    parser.add_argument("--reconcile-threshold", type=float,
                        default=statline_model.RECONCILE_FAIL_THRESHOLD,
                        help="Max proportional share-reconciliation rescale before hard error.")
    parser.add_argument("--skip-ownership", action="store_true",
                        help="Skip ownership calculation during build (for workflows that immediately "
                             "run status_check.py apply, avoiding duplicate ownership ILP runs).")
    args = parser.parse_args()

    result = build_statline_projections(
        args.site, args.season, args.week, args.slate_id,
        n_sims=args.statline_sims, seed=args.statline_seed,
        reconcile_threshold=args.reconcile_threshold,
        dst_model_mode=args.dst_model,
        use_volume_prior=args.volume_prior,
        prior_floor=args.volume_prior_floor,
        prior_k=args.volume_prior_k,
        role_change=not args.no_role_change,
        confirmed_starter_override=not args.no_confirmed_starter_override,
        sigma_recal=args.sigma_recalibration,
        vegas_slate_id=args.vegas_slate_id,
        use_weather=not args.no_weather,
        ignore_played_week=args.backtest_no_leak,
        neutral_skill_matchup=not args.restore_matchup,
        props_weight=args.props_weight,
        props_file=args.props_file,
        use_stack=not args.no_stack,
        p10_calibration=not args.no_p10_calibration,
        ecr_blend_rb=args.ecr_blend_rb,
        ecr_blend_te=args.ecr_blend_te,
        early_blend=args.early_blend,
        early_blend_config=args.early_blend_config,
        qb_recal=args.qb_recal,
        qb_recal_config=args.qb_recal_config,
        skip_ownership=args.skip_ownership)

    def _clean_site_id(value):
        if pd.isna(value):
            return None
        s = str(value).strip()
        if s.endswith(".0") and s[:-2].isdigit():
            s = s[:-2]
        return s
    result["site_player_id"] = result["site_player_id"].map(_clean_site_id)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"final_projections_{args.site}_{args.slate_id}.csv"
    result.to_csv(out_path, index=False)

    n_null = result[LEGACY_COLUMNS].isna().any(axis=1).sum()
    n_neg = int((result["final_projection"] < 0).sum())
    n_nonzero = int((result["final_projection"] > 0).sum())
    n_sigma_zero = int(((result["final_projection"] > 0) & (result["sigma"] <= 0)).sum())
    print(f"Wrote {len(result)} players to {out_path}")
    print(f"  Sigma recalibration (10.4b): "
          f"{'ON' if args.sigma_recalibration else 'OFF'}")
    print(f"  Nulls in any legacy column: {n_null} (should be 0)")
    print(f"  Negative final_projection: {n_neg} (should be 0)")
    print(f"  Players with a positive projection: {n_nonzero}")
    print(f"  Positive projection but zero sigma: {n_sigma_zero} (should be 0 -- "
          f"a real projection with no variance would break Session 10.5's objective)")
    if n_nonzero == 0:
        print("  NOTE: every projection is 0.0 -- expected for week 1 "
              "WITHOUT --volume-prior (decision #5). With the prior on, or "
              "for any other week, this is a real problem.")