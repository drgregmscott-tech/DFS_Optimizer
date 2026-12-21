"""
ownership_model.py
===================

Week 2 (2026) post-mortem -- layered ownership model, DK classic only.

WHY THIS EXISTS
---------------
ownership_heuristic.py scores players on value-per-dollar percentiles and a
U-shaped salary tier. It never asks "what would our own projections push
people toward", so it contradicted the optimizer built on the same
projections: on the real wk2 main slate the heuristic gave Bijan Robinson 4%
ownership while the optimizer put him in 67-93% of lineups, and the field
actually had him at 43% (Jeanty 5% vs 45%, Achane wk1 5% vs 58%).

WHAT IT DOES
------------
For every player with a positive projection it builds these features, fits a
logistic-scale linear model to real ownership (fit_ownership_model.py), and
renormalizes to the same per-position roster-slot budgets the heuristic uses
(so the total stays 900% for a classic slate):

  l_est      logit of the heuristic's estimated_ownership_pct
  l_exp      logit of the player's exposure across EXPOSURE_LINEUPS optimizer
             lineups built with EXPOSURE_RANDOMIZATION_PCT noise on the
             projections (EXPOSURE_STACK_FRAC of lineups include a free-team
             QB + >=1 WR/TE stack so secondary stack-driven WR/TE ownership
             is captured instead of treating every lineup as unstacked)
  sal        salary in $K
  top1sal    1 if the player has the highest salary at his position on the slate
  cv         sigma / projection (projection uncertainty)
  dart       1 for RB/WR/TE priced <= $4,500
  lo_proj    1 for RB/WR projected < 8

When OWNERSHIP_V2_ENABLED is True (default), refine_ownership() hands off to
ownership_v2.refine_v2(), which blends FFC ONLY on players FFC actually lists
and keeps unlisted mid-tier players on pure v2 + tail_floor.

Any failure here falls back to the heuristic's numbers with a printed
warning -- ownership must never take down a projection build.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"

EXPOSURE_LINEUPS = 300
EXPOSURE_RANDOMIZATION_PCT = 25.0
EXPOSURE_SEED = 7
# Share of exposure-probe lineups that enforce a free-team QB + >=1 WR/TE stack
# (reflects real DK classic SE/GPP stacking so secondary WR/TE stack ownership
# shows up in l_exp). Override via env DFS_OWN_EXP_STACK_FRAC (0 = unstacked).
EXPOSURE_STACK_FRAC = 0.65
_FREE_QB_STACK = "__FREE_QB_STACK__"

# Logistic scale ceiling: no player is predicted above this share of lineups.
OWNERSHIP_CAP_PCT = 75.0
LOGIT_FLOOR = 0.003

FEATURES = ["l_est", "l_exp", "sal", "top1sal", "cv", "dart", "lo_proj", "pub_val"]
FFC_FEATURES = ["l_ffc", "ffc_listed"]
MIN_FFC_LISTED = 25
DEFENSE_LABELS = {"DST", "D", "DEF"}

FFC_STATE_PATH = DATA_DIR / "ownership_ffc_mode_state.json"


def ffc_sticky_enabled() -> bool:
    return os.environ.get("DFS_OWN_FFC_STICKY", "1").strip().lower() not in ("0", "false", "off", "no")


def _ffc_state_key(site: str, slate_id: str) -> str:
    return f"{site}:{slate_id}"


def _load_ffc_state() -> dict:
    try:
        with open(FFC_STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001 -- missing/corrupt state = nothing locked yet
        return {}


def _is_ffc_locked(site: str, slate_id: str) -> bool:
    try:
        return bool(_load_ffc_state().get(_ffc_state_key(site, slate_id), {}).get("locked"))
    except Exception:  # noqa: BLE001
        return False


def _mark_ffc_locked(site: str, slate_id: str, matched: int) -> None:
    try:
        key = _ffc_state_key(site, slate_id)
        state = _load_ffc_state()
        if state.get(key, {}).get("locked"):
            return
        state[key] = {
            "locked": True,
            "matched_at_lock": int(matched),
            "locked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        FFC_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(FFC_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
    except Exception:  # noqa: BLE001 -- state bookkeeping must never break a build
        pass


def artifact_path(site: str, variant: str = "") -> Path:
    return DATA_DIR / f"ownership_model_{site}{variant}.json"


def load_artifact(site: str, variant: str = ""):
    path = artifact_path(site, variant)
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _logit(pct, cap=OWNERSHIP_CAP_PCT):
    x = np.clip(np.asarray(pct, dtype=float) / cap, LOGIT_FLOOR, 1.0 - LOGIT_FLOOR)
    return np.log(x / (1.0 - x))


def _inv_logit(z, cap=OWNERSHIP_CAP_PCT):
    return cap / (1.0 + np.exp(-np.asarray(z, dtype=float)))


def _exposure_stack_frac() -> float:
    try:
        v = float(os.environ.get("DFS_OWN_EXP_STACK_FRAC", EXPOSURE_STACK_FRAC))
        return float(np.clip(v, 0.0, 1.0))
    except ValueError:
        return EXPOSURE_STACK_FRAC


def optimizer_exposure(df: pd.DataFrame, site: str, n_lineups: int = EXPOSURE_LINEUPS,
                       randomization_pct: float = EXPOSURE_RANDOMIZATION_PCT,
                       seed: int = EXPOSURE_SEED,
                       stack_frac: float = None) -> pd.Series:
    """% of `n_lineups` uniqueness-1 optimizer lineups each player appears in,
    using the project's own solve_lineup(). The first `stack_frac` (default 65%)
    of solves include a lightweight free-team QB + >=1 WR/TE constraint so
    secondary stack-driven WR/TE ownership is reflected in l_exp. Index =
    player_id. Players with no positive projection are absent (exposure 0)."""
    import optimizer
    from ingest_salaries import SITE_CONFIGS

    cfg = SITE_CONFIGS[site]
    fixed_counts, flex_count = optimizer.parse_roster_requirements(cfg["roster_slots"])
    players = df.copy()
    for col in ("final_projection", "salary", "sigma"):
        if col in players.columns:
            players[col] = pd.to_numeric(players[col], errors="coerce")
    if "sigma" not in players.columns:
        players["sigma"] = 0.0
    players["sigma"] = players["sigma"].fillna(0.0)
    players["final_projection"] = players["final_projection"].fillna(0.0)
    if "injury_status" in players.columns:
        bad_inj = {"OUT", "DOUBTFUL", "IR", "INACTIVE", "SUSPENDED"}
        players = players[~players["injury_status"].astype(str).str.upper().isin(bad_inj)]
    players = players[players["final_projection"] > 0].copy()
    # FD exports defense as "D"; the roster slot is "DEF" -- canonicalize so the DEF slot isn't empty.
    canonical_def = next((s for s in cfg["roster_slots"] if s in DEFENSE_LABELS), None)
    if canonical_def:
        is_def = players["position"].astype(str).str.upper().isin(DEFENSE_LABELS)
        players.loc[is_def, "position"] = canonical_def
    # FD's official rule: max 4 players from any one team.
    fd_team_caps = (
        {t: 4 for t in players["team"].dropna().astype(str).unique()}
        if site == "fd" else None
    )

    eff_stack_frac = _exposure_stack_frac() if stack_frac is None else float(np.clip(stack_frac, 0.0, 1.0))
    n_stacked = int(round(n_lineups * eff_stack_frac))

    orig_add_stack = optimizer.add_stack_constraints

    def _free_qb_stack_wrapper(prob, x, pl, stack_mode, *args, **kw):
        if kw.get("target_team") != _FREE_QB_STACK:
            return orig_add_stack(prob, x, pl, stack_mode, *args, **kw)
        import pulp
        teams = pl["team"].to_numpy(object)
        pos = pl["position"].to_numpy(object)
        pids = pl["player_id"].to_numpy(object)
        qbs_by_t, pc_by_t = {}, {}
        for t_, p_, i_ in zip(teams, pos, pids):
            if i_ not in x:
                continue
            if p_ == "QB":
                qbs_by_t.setdefault(t_, []).append(i_)
            elif p_ in ("WR", "TE"):
                pc_by_t.setdefault(t_, []).append(i_)
        for k, t_ in enumerate(sorted(qbs_by_t)):
            pcs = pc_by_t.get(t_, [])
            if pcs:
                prob += (
                    pulp.lpSum(x[i] for i in pcs) >= pulp.lpSum(x[i] for i in qbs_by_t[t_]),
                    f"exp_free_qb_stack_{k}",
                )

    rng = np.random.default_rng(seed)
    counts = {}
    previous = []
    made = 0
    if n_stacked > 0:
        optimizer.add_stack_constraints = _free_qb_stack_wrapper
    try:
        for i in range(n_lineups):
            opt = optimizer.randomize_projections(players, randomization_pct, rng)
            sel = None
            if i < n_stacked:
                try:
                    sel = optimizer.solve_lineup(
                        players, cfg["salary_cap"], fixed_counts, flex_count,
                        previous_lineups=previous, uniqueness=1, optimization_projection=opt,
                        stack_mode="qb", target_team=_FREE_QB_STACK,
                        max_team_players=fd_team_caps)
                except RuntimeError:
                    sel = None
            if sel is None:
                sel = optimizer.solve_lineup(
                    players, cfg["salary_cap"], fixed_counts, flex_count,
                    previous_lineups=previous, uniqueness=1, optimization_projection=opt,
                    stack_mode="none", max_team_players=fd_team_caps)
            ids = set(sel["player_id"])
            previous.append(ids)
            for pid in ids:
                counts[pid] = counts.get(pid, 0) + 1
            made += 1
    finally:
        optimizer.add_stack_constraints = orig_add_stack
    if made == 0:
        raise RuntimeError("no lineups generated")
    return pd.Series(counts, dtype=float) / made * 100.0


def build_features(df: pd.DataFrame, exposure: pd.Series, site: str = "dk") -> pd.DataFrame:
    """Feature frame aligned to df.index. Requires final_projection, salary,
    position, sigma and the heuristic's estimated_ownership_pct. Normalizes FD ($60k)
    salaries by 1.2x onto the DK ($50k) feature scale when site == 'fd' (DK unchanged)."""
    cap_scale = 1.2 if site == "fd" else 1.0
    out = pd.DataFrame(index=df.index)
    est = pd.to_numeric(df["estimated_ownership_pct"], errors="coerce").fillna(0.0)
    exp = df["player_id"].map(exposure).fillna(0.0)
    proj = pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0)
    sal = pd.to_numeric(df["salary"], errors="coerce").fillna(0.0)
    sal_eq = sal / cap_scale
    sigma = pd.to_numeric(df["sigma"], errors="coerce").fillna(0.0) if "sigma" in df.columns \
        else pd.Series(0.0, index=df.index)
    pos = df["position"].astype(str)
    out["l_est"] = _logit(est)
    out["l_exp"] = _logit(exp)
    out["sal"] = sal_eq / 1000.0
    rank = sal.where(proj > 0).groupby(pos).rank(ascending=False, method="min")
    out["top1sal"] = (rank <= 1).astype(float)
    out["cv"] = (sigma / proj.clip(lower=0.5)).clip(upper=5.0)
    out["dart"] = ((sal_eq <= 4500.0) & pos.isin(["RB", "WR", "TE"])).astype(float)
    lo_cut = 7.5 if site == "fd" else 8.0
    out["lo_proj"] = ((proj < lo_cut) & pos.isin(["RB", "WR"])).astype(float)
    avg = (pd.to_numeric(df["dk_avg_ppg"], errors="coerce") if "dk_avg_ppg" in df.columns
           else pd.Series(np.nan, index=df.index))
    out["pub_val"] = (avg / (sal_eq / 1000.0).clip(lower=1.0)).fillna(0.0).clip(upper=15.0)
    ffc = pd.to_numeric(df["ffc_own_pct"], errors="coerce") if "ffc_own_pct" in df.columns \
        else pd.Series(np.nan, index=df.index)
    out["ffc_listed"] = ffc.notna().astype(float)
    out["l_ffc"] = _logit(ffc.fillna(1.0))
    return out


def predict(df: pd.DataFrame, features: pd.DataFrame, artifact: dict, budgets: dict,
            group_col: str = "position_group") -> pd.Series:
    """Model prediction, renormalized within each position group to `budgets`
    (same roster-slot budgets the heuristic uses). Zero-projection players get 0."""
    coefs = artifact["coefs"]
    z = np.full(len(df), float(coefs["intercept"]))
    for name in artifact.get("features", FEATURES):
        z = z + float(coefs[name]) * features[name].to_numpy(float)
    raw = pd.Series(_inv_logit(z, artifact.get("cap", OWNERSHIP_CAP_PCT)), index=df.index)
    raw = raw.where(pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0) > 0, 0.0)
    cap = float(artifact.get("cap", OWNERSHIP_CAP_PCT))
    budget = df[group_col].map(budgets)
    scaled = pd.Series(0.0, index=df.index)
    for _, idx in df.groupby(group_col).groups.items():
        r = raw.loc[idx].to_numpy(float)
        b = float(budget.loc[idx].iloc[0]) if not pd.isna(budget.loc[idx].iloc[0]) else 0.0
        out = np.zeros(len(r))
        free = r > 0
        remaining = b
        for _ in range(10):
            tot = r[free].sum()
            if tot <= 0 or remaining <= 0:
                break
            trial = np.where(free, r / tot * remaining, 0.0)
            over = free & (trial > cap)
            if not over.any():
                out = np.where(free, trial, out)
                break
            out = np.where(over, cap, out)
            remaining -= cap * over.sum()
            free = free & ~over
        scaled.loc[idx] = out
    return scaled.clip(lower=0.0, upper=cap)


# Ownership v2 switch (2026-09-29, scripts/ownership_v2.py). Default ON.
# Off: set env DFS_OWNERSHIP_V2=0 (or this constant to False).
OWNERSHIP_V2_ENABLED = True


def ownership_v2_enabled() -> bool:
    env = os.environ.get("DFS_OWNERSHIP_V2")
    if env is not None:
        return env.strip().lower() not in ("0", "false", "off", "no")
    return OWNERSHIP_V2_ENABLED


def _loud(msg):
    """Loud fallback warning (stderr + GitHub ::warning:: annotation); off: DFS_LOUD_FALLBACKS=0."""
    try:
        import ownership_v2
        ownership_v2.loud_warn(msg)
    except Exception:  # noqa: BLE001
        print(f"WARNING: {msg}", file=sys.stderr)


def refine_ownership(scored: pd.DataFrame, site: str, budgets: dict,
                     season: int = None, week: int = None, slate_id: str = None) -> pd.DataFrame:
    """Called from build_projections.add_ownership_columns() after the
    heuristic has produced chalk_score / estimated_ownership_pct on `scored`.
    Returns `scored` with estimated_ownership_pct replaced by the ownership
    model and the heuristic kept as estimated_ownership_pct_heuristic.
    DK classic: layered model (+FFC) then ownership v2. FD classic (Phase 4, 2026-12-21): layered
    model from ownership_model_fd.json, else the DK artifact on cap-scaled features, with FD's
    300-ILP exposure (max 4/team); returns before the DK-only v2 step. Off: DFS_OWN_FD_LAYERED=0.
    A missing artifact or any error returns the heuristic unchanged."""
    if site not in ("dk", "fd"):
        return scored
    if site == "fd" and os.environ.get("DFS_OWN_FD_LAYERED", "1").strip().lower() in ("0", "false", "off", "no"):
        return scored

    artifact = load_artifact(site)
    borrowed_dk = False
    if artifact is None and site == "fd":
        artifact = load_artifact("dk")
        borrowed_dk = artifact is not None
    if artifact is None:
        return scored

    ffc_used = False
    if site == "dk":
        matched = pd.to_numeric(scored["ffc_own_pct"], errors="coerce").notna().sum() \
            if "ffc_own_pct" in scored.columns else 0
        ffc_eligible = matched >= MIN_FFC_LISTED
        sticky = ffc_sticky_enabled() and slate_id
        if ffc_eligible:
            if sticky:
                _mark_ffc_locked(site, slate_id, matched)
        elif sticky and matched > 0 and _is_ffc_locked(site, slate_id):
            ffc_eligible = True
            print(f"Ownership: FFC table thin this run ({matched} matched, need {MIN_FFC_LISTED}) "
                  f"but {slate_id} locked into FFC mode earlier this week -- keeping it.")
        if ffc_eligible:
            ffc_artifact = load_artifact(site, "_ffc")
            if ffc_artifact is not None:
                artifact = ffc_artifact
                ffc_used = True
                print("Ownership: using public-ownership (FFC) table.")

    try:
        heuristic = scored["estimated_ownership_pct"].copy()
        exposure = optimizer_exposure(scored, site)
        feats = build_features(scored, exposure, site=site)
        new = predict(scored, feats, artifact, budgets)
        out = scored.copy()
        out["estimated_ownership_pct_heuristic"] = heuristic
        out["estimated_ownership_pct"] = new
        if site == "fd":
            src_lbl = "cap-scaled DK layered model + FD 300-ILP exposure" if borrowed_dk else "FD layered model"
            print(f"Ownership (FD): ON ({src_lbl}; max 4/team enforced). Switch off with DFS_OWN_FD_LAYERED=0.")
            return out
    except Exception as exc:  # noqa: BLE001 -- ownership must never break a build
        print(f"WARNING: layered ownership model failed ({type(exc).__name__}: {exc}); "
              f"keeping the heuristic estimate.", file=sys.stderr)
        return scored

    if not ownership_v2_enabled():
        return out
    if week is None:
        _loud("ownership v2 needs the slate week (not passed); keeping the previous layered model.")
        return out
    try:
        import ownership_v2
        final, v2_only = ownership_v2.refine_v2(scored, feats, new, ffc_used, site, season, week)
        out["est_own_live_old"] = new
        out["est_own_v2_only"] = v2_only.fillna(new).round(4)
        out["estimated_ownership_pct"] = final.fillna(new)
        for col, arr in getattr(ownership_v2, "LAST_AUDIT", {}).items():
            if len(arr) == len(out):
                out[col] = np.round(np.asarray(arr, float), 4)
        print(f"Ownership v2: ON ({'listed-only FFC log-blend, a=' + str(ownership_v2.FFC_BLEND_ALPHA) if ffc_used else 'no FFC table -> v2 alone'}; "
              f"DST = v2 DST model). Previous model kept as est_own_live_old. "
              f"Switch off with DFS_OWNERSHIP_V2=0.")
        return out
    except Exception as exc:  # noqa: BLE001 -- ownership must never break a build
        _loud(f"ownership v2 failed ({type(exc).__name__}: {exc}); keeping the previous layered model.")
        return out
