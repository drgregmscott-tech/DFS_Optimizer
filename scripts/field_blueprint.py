"""
field_blueprint.py -- NFL Classic SE GPP Field Blueprint (Chalk Skeletons, Chalk Triage & Structural Pivots).

Read-only curation & strategy layer (never feeds weights back into optimizer.py).
Reuses the repo's exact correlated simulator (sim_joint.py), calibrated opponent field (sim_field.py),
and SE GPP scorer (sim_select.py) to answer:
  1. What 3-4 full 9-man Chalk Lineup Skeletons is the field converging on (incl. the "Cash QB" build)?
  2. Which chalk pieces are "Good Chalk" (keep as your foundation) vs. Salary-Enabler / Fragile Leaks?
  3. How do you fade the Cash QB (absorbing the full 4-6 slot stack & salary ripple) WITHOUT getting
     pushed off the slate's genuinely great plays?
  4. If you keep the Cash QB, where are the unique stack twists and verified 2-for-2 Lock-and-Key swaps?
  5. In the ~35% of correlated sims where the Cash QB underperforms, which pivot stacks & players spike?

Usage (from NFL repo root):
  python scripts/field_blueprint.py --site dk --slate-id dk_classic_wk15_main_20Dec2026
  python scripts/field_blueprint.py --site dk --slate-id dk_classic_wk15_main_20Dec2026 \\
      --field-cache-dir /tmp/nfl_field_cache --out-json /tmp/field_blueprint_wk15.json
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pulp

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import optimizer as opt  # noqa: E402
import sim_candidates as sc  # noqa: E402
import sim_field  # noqa: E402
import sim_joint  # noqa: E402
import sim_select as ss  # noqa: E402
import statline_model as sm  # noqa: E402

SKILL_POS = ("RB", "WR", "TE")
PASS_POS = ("WR", "TE")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _zscore(arr: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    x = np.asarray(arr, dtype=np.float64)
    ref = x[mask] if (mask is not None and np.any(mask)) else x
    ref = ref[np.isfinite(ref)]
    if len(ref) < 2:
        return np.zeros_like(x)
    mu, sd = float(np.mean(ref)), float(np.std(ref))
    if sd <= 1e-9:
        return np.zeros_like(x)
    return np.where(np.isfinite(x), (x - mu) / sd, 0.0)


def _num_col(df: pd.DataFrame, col: str, default: float = 0.0) -> np.ndarray:
    if col not in df.columns:
        return np.full(len(df), default, dtype=np.float64)
    return pd.to_numeric(df[col], errors="coerce").fillna(default).to_numpy(dtype=np.float64)


def _json_clean(obj):
    if isinstance(obj, dict):
        return {str(k): _json_clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_clean(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        val = float(obj)
        return None if not np.isfinite(val) else val
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return _json_clean(obj.tolist())
    return obj


def _price_tier(pos: str, sal: float, site: str) -> str:
    s = float(sal) / (1.2 if site == "fd" else 1.0)
    if pos == "QB":
        return "Premium" if s >= 6800 else ("Mid" if s >= 5800 else "Value")
    if pos == "RB":
        return "Premium" if s >= 7000 else ("Mid" if s >= 5800 else "Value")
    if pos == "WR":
        return "Premium" if s >= 7000 else ("Mid" if s >= 5500 else "Value")
    if pos == "TE":
        return "Premium" if s >= 5500 else ("Mid" if s >= 4000 else "Value")
    return "Premium" if s >= 3300 else "Value"


def _is_cheap_enabler(pos: str, sal: float, site: str) -> bool:
    s = float(sal) / (1.2 if site == "fd" else 1.0)
    if pos in ("RB", "WR"):
        return s <= 5400
    if pos == "TE":
        return s <= 4400
    if pos in opt.DEFENSE_POSITION_LABELS:
        return s <= 3100
    return s <= 5600


def _load_cheat_sheet(site: str, slate_id: str, path_override: str | None = None) -> pd.DataFrame | None:
    p = Path(path_override) if path_override else REPO / "output" / f"cheat_sheet_{site}_{slate_id}.csv"
    if not p.exists():
        return None
    df = pd.read_csv(p, dtype={"player_id": str})
    return df


def _attach_context_columns(fp: pd.DataFrame, cs: pd.DataFrame | None, pts: np.ndarray, site: str) -> pd.DataFrame:
    """Enrich fp (in-memory copy) with role_security, cheat_conf, sim_p10/p90, spread_fav, and ffc_own_pct."""
    df = fp.copy().reset_index(drop=True)
    df["player_id"] = df["player_id"].astype(str)
    fin = _num_col(df, "final_projection", 0.0)
    sal = _num_col(df, "salary", 0.0)
    own = _num_col(df, "estimated_ownership_pct", 0.0)
    imp = _num_col(df, "implied_total", 22.0)
    ou = _num_col(df, "over_under", 44.0)
    opp_imp = np.where((ou > 0) & (imp > 0), ou - imp, 22.0)
    df["opp_implied_total"] = opp_imp
    df["spread_fav"] = np.where((ou > 0) & (imp > 0), imp - opp_imp, 0.0)

    sim_p10 = np.percentile(pts, 10, axis=1)
    sim_p90 = np.percentile(pts, 90, axis=1)
    csv_p10 = _num_col(df, "statline_p10", np.nan)
    csv_p90 = _num_col(df, "statline_p90", np.nan)
    df["eff_p10"] = np.where(np.isfinite(csv_p10) & (csv_p10 > 0), csv_p10, sim_p10)
    df["eff_p90"] = np.where(np.isfinite(csv_p90) & (csv_p90 > 0), csv_p90, sim_p90)

    if "ffc_own_pct" in df.columns:
        df["ffc_own_pct"] = pd.to_numeric(df["ffc_own_pct"], errors="coerce")
    else:
        df["ffc_own_pct"] = np.nan

    # Merge cheat sheet role_security / confidence / risk_tier when present
    if cs is not None and not cs.empty:
        keep_cols = [c for c in ("player_id", "confidence", "role_security", "role_tier", "risk_tier", "badge", "price_tier")
                     if c in cs.columns]
        cs_sub = cs[keep_cols].drop_duplicates(subset=["player_id"]).copy()
        df = df.merge(cs_sub, on="player_id", how="left", suffixes=("", "_cs"))
    if "role_security" not in df.columns:
        df["role_security"] = np.nan
    if "confidence" not in df.columns:
        df["confidence"] = np.nan
    if "risk_tier" not in df.columns:
        df["risk_tier"] = ""
    if "badge" not in df.columns:
        df["badge"] = ""

    # Fallback role_security proxy for players not on the cheat sheet (and DSTs)
    part = _num_col(df, "participation_effective", 0.8)
    floor_ratio = np.where(fin > 1e-6, df["eff_p10"].to_numpy(float) / np.maximum(fin, 1.0), 0.25)
    proxy_rs = np.clip(55.0 * np.clip(part, 0.0, 1.0) + 45.0 * np.clip(floor_ratio / 0.45, 0.0, 1.0), 20.0, 95.0)
    is_def = df["position"].isin(opt.DEFENSE_POSITION_LABELS).to_numpy()
    proxy_rs = np.where(is_def, 75.0, proxy_rs)
    rs_col = pd.to_numeric(df["role_security"], errors="coerce").to_numpy(float)
    df["eff_role_security"] = np.where(np.isfinite(rs_col), rs_col, proxy_rs)
    df["eff_price_tier"] = [_price_tier(str(p), s, site) for p, s in zip(df["position"], sal)]
    df["is_active"] = (fin > 0) & (~df.get("injury_status", pd.Series("", index=df.index)).fillna("").isin(["OUT", "DOUBTFUL", "IR"]))
    df["value_per_k"] = np.where(sal > 0, fin / (sal / 1000.0), 0.0)
    df["own_clean"] = own
    return df


# ---------------------------------------------------------------------------
# Cash QB Detection
# ---------------------------------------------------------------------------

def detect_cash_qbs(df: pd.DataFrame, override_name: str | None = None) -> tuple[int, list[dict]]:
    """Rank active QBs by Cash/Comfort gravity: proj + ownership + p10 floor + implied total + favorite spread."""
    qb_mask = df["is_active"].to_numpy(bool) & (df["position"].to_numpy(object) == "QB") & (
        _num_col(df, "final_projection") >= 10.0
    )
    qbs = np.where(qb_mask)[0]
    if len(qbs) == 0:
        raise SystemExit("No active startable QBs found in projections.")

    proj = _num_col(df, "final_projection")
    own = _num_col(df, "own_clean")
    p10 = _num_col(df, "eff_p10")
    imp = _num_col(df, "implied_total", 22.0)
    fav = np.clip(_num_col(df, "spread_fav", 0.0), -7.0, 10.0)

    z_proj = _zscore(proj, qb_mask)
    z_own = _zscore(own, qb_mask)
    z_p10 = _zscore(p10, qb_mask)
    z_imp = _zscore(imp, qb_mask)
    z_fav = _zscore(fav, qb_mask)
    score = 0.35 * z_proj + 0.30 * z_own + 0.15 * z_p10 + 0.10 * z_imp + 0.10 * z_fav

    board = []
    for i in qbs:
        ffc_v = df["ffc_own_pct"].iat[i]
        board.append({
            "idx": int(i),
            "player_id": str(df["player_id"].iat[i]),
            "player_name": str(df["player_name"].iat[i]),
            "team": str(df["team"].iat[i]),
            "opponent": str(df["opponent"].iat[i]) if "opponent" in df.columns else "",
            "salary": int(df["salary"].iat[i]),
            "proj": float(proj[i]),
            "p10": float(p10[i]),
            "p90": float(df["eff_p90"].iat[i]),
            "own_pct": float(own[i]),
            "ffc_own_pct": (float(ffc_v) if pd.notna(ffc_v) else None),
            "implied_total": float(imp[i]),
            "over_under": float(df["over_under"].iat[i]) if "over_under" in df.columns else 0.0,
            "spread_fav": float(df["spread_fav"].iat[i]),
            "cash_qb_score": float(score[i]),
        })
    board.sort(key=lambda r: -r["cash_qb_score"])

    cash_idx = board[0]["idx"]
    if override_name:
        needle = override_name.strip().lower()
        matches = [r["idx"] for r in board if needle in r["player_name"].lower() or needle == r["team"].lower()]
        if not matches:
            raise SystemExit(f"--cash-qb {override_name!r} did not match any active QB.")
        cash_idx = matches[0]
    return cash_idx, board


# ---------------------------------------------------------------------------
# Fast Vectorized Field & Sim-Equity X-Ray
# ---------------------------------------------------------------------------

def analyze_field_and_sims(df: pd.DataFrame, field: dict, pts: np.ndarray, cash_qb_idx: int,
                           *, bust_pct: float = 35.0, top_frac: float = 0.01, chunk: int = 250) -> dict:
    """Mine the M x 9 opponent field matrix and S x m correlated sim matrix in pure NumPy.

    Computes:
      - Exact field ownership & player-to-player co-occurrence matrix P(i & j)
      - Exact Top-1% winning-lineup ownership per player (overall AND conditional on Cash QB busting!)
      - Exact Top-1% winning-lineup share per QB and per (QB + primary stack partner)
    """
    F = sim_field.field_matrix(field)  # [N, 9]: qb, rb0, rb1, wr0, wr1, wr2, te, flex, dst
    N, C = F.shape
    m, S = pts.shape
    team_arr = df["team"].astype(str).to_numpy()
    pos_arr = df["position"].astype(str).to_numpy()
    own_arr = _num_col(df, "own_clean")

    all_t = sorted(set(team_arr))
    t2i = {t: k for k, t in enumerate(all_t)}
    team_id = np.array([t2i[t] for t in team_arr], dtype=np.int32)

    # Binary incidence [N, m] for fast co-occurrence F_bin.T @ F_bin / N
    F_bin = np.zeros((N, m), dtype=np.float32)
    row_ix = np.arange(N)[:, None]
    F_bin[row_ix, F] = 1.0
    field_counts = F_bin.sum(axis=0).astype(np.float64)
    field_own_pct = field_counts / N * 100.0
    co_occ_pct = ((F_bin.T @ F_bin) / N) * 100.0  # [m, m]

    # Identify each field lineup's primary QB stack partner (prefer WR/TE, then RB; -1 if unstacked)
    skill_F = F[:, 1:8]  # [N, 7]
    qb_F = F[:, 0]
    is_tm = (team_id[skill_F] == team_id[qb_F][:, None])
    is_pass = np.isin(pos_arr[skill_F], PASS_POS)
    slot_sc = np.where(is_tm, own_arr[skill_F] + np.where(is_pass, 1000.0, 0.0), -1.0)
    best_slot = np.argmax(slot_sc, axis=1)
    has_stack = slot_sc[np.arange(N), best_slot] >= 0
    primary_partner = np.where(has_stack, skill_F[np.arange(N), best_slot], -1)

    stack_keys_raw = qb_F.astype(np.int64) * (m + 1) + (primary_partner.astype(np.int64) + 1)
    uniq_stack_keys, field_stack_code = np.unique(stack_keys_raw, return_inverse=True)
    K_stacks = len(uniq_stack_keys)
    stack_field_counts = np.bincount(field_stack_code, minlength=K_stacks).astype(np.float64)

    # Cash QB bust mask: bottom `bust_pct`% of correlated sims for the Cash QB
    qb_scores = pts[cash_qb_idx].astype(np.float64)
    qb_bust_cutoff = float(np.percentile(qb_scores, bust_pct))
    qb_bust_mask = qb_scores <= qb_bust_cutoff
    n_bust_sims = int(qb_bust_mask.sum())

    # Single chunked pass over all S sims: track Top-1% finishing field lineups overall & on Cash-QB busts
    k_top = max(1, int(round(top_frac * N)))
    win_player_cnt = np.zeros(m, dtype=np.float64)
    bust_player_cnt = np.zeros(m, dtype=np.float64)
    win_qb_cnt = np.zeros(m, dtype=np.float64)
    bust_qb_cnt = np.zeros(m, dtype=np.float64)
    win_stack_cnt = np.zeros(K_stacks, dtype=np.float64)
    bust_stack_cnt = np.zeros(K_stacks, dtype=np.float64)

    for s0 in range(0, S, chunk):
        s1 = min(S, s0 + chunk)
        p = np.asarray(pts[:, s0:s1], dtype=np.float64)
        fs = p[F[:, 0]].copy()
        for col in range(1, C):
            fs += p[F[:, col]]
        # Top-k_top lineups per sim (O(N) argpartition)
        top_idx = np.argpartition(fs, N - k_top, axis=0)[N - k_top:, :]  # [k_top, c]
        flat_top = top_idx.ravel()
        win_player_cnt += np.bincount(F[flat_top].ravel(), minlength=m)
        win_qb_cnt += np.bincount(qb_F[flat_top], minlength=m)
        win_stack_cnt += np.bincount(field_stack_code[flat_top], minlength=K_stacks)

        bmask_c = qb_bust_mask[s0:s1]
        if np.any(bmask_c):
            b_flat = top_idx[:, bmask_c].ravel()
            bust_player_cnt += np.bincount(F[b_flat].ravel(), minlength=m)
            bust_qb_cnt += np.bincount(qb_F[b_flat], minlength=m)
            bust_stack_cnt += np.bincount(field_stack_code[b_flat], minlength=K_stacks)

    tot_win_lu = float(S * k_top)
    tot_bust_lu = float(max(n_bust_sims * k_top, 1))

    win_share_pct = win_player_cnt / tot_win_lu * 100.0
    bust_win_share_pct = bust_player_cnt / tot_bust_lu * 100.0
    win_edge_pp = win_share_pct - field_own_pct
    top1_mult = np.where(field_counts >= 25, win_share_pct / np.maximum(field_own_pct, 0.1), np.nan)
    bust_gain_pp = bust_win_share_pct - win_share_pct

    # Stack table decoded from uniq_stack_keys
    stack_rows = []
    for code, raw_k in enumerate(uniq_stack_keys):
        fc = stack_field_counts[code]
        if fc < 15:
            continue
        q_i = int(raw_k // (m + 1))
        p_i = int(raw_k % (m + 1)) - 1
        f_pct = fc / N * 100.0
        w_pct = win_stack_cnt[code] / tot_win_lu * 100.0
        b_pct = bust_stack_cnt[code] / tot_bust_lu * 100.0
        stack_rows.append({
            "qb_idx": q_i,
            "partner_idx": p_i,
            "qb_name": str(df["player_name"].iat[q_i]),
            "qb_team": str(df["team"].iat[q_i]),
            "partner_name": (str(df["player_name"].iat[p_i]) if p_i >= 0 else "Unstacked"),
            "partner_pos": (str(df["position"].iat[p_i]) if p_i >= 0 else "-"),
            "field_pct": float(f_pct),
            "win_share_pct": float(w_pct),
            "bust_win_share_pct": float(b_pct),
            "win_edge_pp": float(w_pct - f_pct),
            "top1_mult": float(w_pct / max(f_pct, 0.05)),
            "bust_gain_pp": float(b_pct - w_pct),
        })

    return {
        "F": F,
        "F_bin": F_bin,
        "field_counts": field_counts,
        "field_own_pct": field_own_pct,
        "co_occ_pct": co_occ_pct,
        "primary_partner": primary_partner,
        "qb_bust_cutoff": qb_bust_cutoff,
        "qb_bust_mask": qb_bust_mask,
        "n_bust_sims": n_bust_sims,
        "win_share_pct": win_share_pct,
        "bust_win_share_pct": bust_win_share_pct,
        "win_edge_pp": win_edge_pp,
        "top1_mult": top1_mult,
        "bust_gain_pp": bust_gain_pp,
        "win_qb_pct": win_qb_cnt / tot_win_lu * 100.0,
        "bust_qb_pct": bust_qb_cnt / tot_bust_lu * 100.0,
        "stack_rows": stack_rows,
    }


# ---------------------------------------------------------------------------
# Lightweight PuLP ILP Builder (Cash Comfort Anchor & Structural Pivot Forks)
# ---------------------------------------------------------------------------

def solve_classic_ilp(df: pd.DataFrame, weights: np.ndarray, cfg: dict, site: str, *,
                      min_salary: int, lock_idx: list[int] | None = None,
                      exclude_idx: list[int] | None = None,
                      require_qb_stack: int = 1,
                      require_bring_back: bool = False,
                      good_chalk_idx: list[int] | None = None,
                      min_good_chalk: int = 0,
                      max_good_chalk: int | None = None,
                      prior_lineups: list[set[int]] | None = None,
                      max_shared_prior: int | None = None) -> list[int] | None:
    """Solve one legal 9-man NFL Classic lineup maximizing sum(weights[i] * x[i])."""
    active = np.where(df["is_active"].to_numpy(bool))[0]
    excl = set(exclude_idx or [])
    lock = set(lock_idx or [])
    if lock & excl:
        return None
    elig = [int(i) for i in active if int(i) not in excl]
    if not lock.issubset(set(elig)):
        return None

    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    opp = (df["opponent"].fillna("").astype(str).to_numpy()
           if "opponent" in df.columns else np.full(len(df), "", dtype=object))
    sal = _num_col(df, "salary")
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    prob = pulp.LpProblem("blueprint_ilp", pulp.LpMaximize)
    x = {i: pulp.LpVariable(f"x_{i}", cat="Binary") for i in elig}
    prob += pulp.lpSum(float(weights[i]) * x[i] for i in elig)

    # Roster counts
    qbs = [i for i in elig if pos[i] == "QB"]
    rbs = [i for i in elig if pos[i] == "RB"]
    wrs = [i for i in elig if pos[i] == "WR"]
    tes = [i for i in elig if pos[i] == "TE"]
    defs = [i for i in elig if pos[i] in def_labels]
    skills = rbs + wrs + tes

    prob += pulp.lpSum(x[i] for i in elig) == 9
    prob += pulp.lpSum(x[i] for i in qbs) == 1
    prob += pulp.lpSum(x[i] for i in defs) == 1
    prob += pulp.lpSum(x[i] for i in rbs) >= 2
    prob += pulp.lpSum(x[i] for i in rbs) <= 3
    prob += pulp.lpSum(x[i] for i in wrs) >= 3
    prob += pulp.lpSum(x[i] for i in wrs) <= 4
    prob += pulp.lpSum(x[i] for i in tes) >= 1
    prob += pulp.lpSum(x[i] for i in tes) <= 2
    prob += pulp.lpSum(x[i] for i in skills) == 7

    # Salary window
    prob += pulp.lpSum(float(sal[i]) * x[i] for i in elig) <= float(cfg["cap"])
    if min_salary > 0:
        prob += pulp.lpSum(float(sal[i]) * x[i] for i in elig) >= float(min_salary)

    # Locks
    for i in lock:
        prob += x[i] == 1

    # No skill vs opposing DST
    for d in defs:
        d_opp = opp[d]
        if d_opp and d_opp != "BYE_OR_UNKNOWN":
            opp_off = [i for i in (qbs + skills) if team[i] == d_opp]
            for i in opp_off:
                prob += x[d] + x[i] <= 1

    # FanDuel max 4 players per team (including defense)
    if site == "fd":
        for t in sorted({team[i] for i in elig}):
            t_rows = [i for i in elig if team[i] == t]
            if len(t_rows) > 4:
                prob += pulp.lpSum(x[i] for i in t_rows) <= 4

    # QB stack requirement (WR/TE teammates) & optional bring-back
    if require_qb_stack > 0:
        for q in qbs:
            t_pass = [i for i in (wrs + tes) if team[i] == team[q]]
            if len(t_pass) < require_qb_stack:
                prob += x[q] == 0
            else:
                prob += pulp.lpSum(x[i] for i in t_pass) >= require_qb_stack * x[q]
    if require_bring_back:
        for q in qbs:
            q_opp = opp[q]
            bb_pool = [i for i in skills if q_opp and team[i] == q_opp]
            if not bb_pool:
                prob += x[q] == 0
            else:
                prob += pulp.lpSum(x[i] for i in bb_pool) >= x[q]

    # Good Chalk anchor bounds
    if good_chalk_idx:
        gc = [i for i in good_chalk_idx if i in x]
        if min_good_chalk > 0:
            if len(gc) < min_good_chalk:
                return None
            prob += pulp.lpSum(x[i] for i in gc) >= min_good_chalk
        if max_good_chalk is not None and len(gc) > max_good_chalk:
            prob += pulp.lpSum(x[i] for i in gc) <= max_good_chalk

    # Prior-lineup diversity cuts
    if prior_lineups and max_shared_prior is not None:
        for prev in prior_lineups:
            shared = [i for i in prev if i in x]
            if shared:
                prob += pulp.lpSum(x[i] for i in shared) <= max_shared_prior

    status = prob.solve(pulp.PULP_CBC_CMD(msg=False))
    if pulp.LpStatus[status] != "Optimal":
        return None
    picked = sorted([i for i in elig if pulp.value(x[i]) is not None and pulp.value(x[i]) > 0.5])
    return picked if len(picked) == 9 else None


# ---------------------------------------------------------------------------
# Section 1: Chalk Skeletons (1 Cash Comfort ILP + Top 3 Modal Field Paths)
# ---------------------------------------------------------------------------

def build_chalk_skeletons(df: pd.DataFrame, xray: dict, cash_qb_idx: int, cfg: dict, site: str,
                          min_salary: int, n_modal: int = 3) -> list[dict]:
    """Return 1 Cash/Comfort ILP skeleton + up to n_modal distinct Modal Field Path skeletons from sim_field."""
    F = xray["F"]
    N = len(F)
    active = df["is_active"].to_numpy(bool)
    proj = _num_col(df, "final_projection")
    own = _num_col(df, "own_clean")
    rs = _num_col(df, "eff_role_security")

    # Skeleton #1: Deterministic Cash / Comfort Build around the Cash QB
    w_comfort = (0.45 * _zscore(proj, active)
                 + 0.35 * _zscore(np.log1p(np.maximum(own, 0.0)), active)
                 + 0.20 * _zscore(rs, active))
    skel1_idx = solve_classic_ilp(df, w_comfort, cfg, site, min_salary=min_salary,
                                  lock_idx=[cash_qb_idx], require_qb_stack=1)
    if skel1_idx is None:
        skel1_idx = solve_classic_ilp(df, w_comfort, cfg, site, min_salary=min_salary,
                                      lock_idx=[cash_qb_idx], require_qb_stack=0)

    skeletons = []
    if skel1_idx is not None:
        # Compute conditional ownership inside Cash QB field lineups
        qb_rows = np.where(F[:, 0] == cash_qb_idx)[0]
        cond_own = (xray["F_bin"][qb_rows].mean(axis=0) * 100.0) if len(qb_rows) else xray["field_own_pct"]
        skeletons.append({
            "label": f"Cash / Comfort Build ({df['player_name'].iat[cash_qb_idx]} Anchor)",
            "kind": "cash_comfort_ilp",
            "qb_idx": int(cash_qb_idx),
            "field_lane_pct": float(len(qb_rows) / N * 100.0),
            "player_indices": skel1_idx,
            "sticky_core": _extract_sticky_core(df, cond_own, xray["field_own_pct"], cash_qb_idx),
        })

    # Skeletons #2..#4: Top modal distinct QB paths mined directly from sim_field
    qb_counts = np.bincount(F[:, 0], minlength=len(df))
    top_qbs = np.argsort(-qb_counts)
    added = 0
    seen_sets = {tuple(sorted(s["player_indices"])) for s in skeletons}

    for q_i in top_qbs:
        if added >= n_modal or qb_counts[q_i] < max(50, int(0.02 * N)):
            break
        q_rows = np.where(F[:, 0] == q_i)[0]
        lane_pct = len(q_rows) / N * 100.0
        sub_F = F[q_rows]
        cond_p = xray["F_bin"][q_rows].mean(axis=0)  # [m] in 0..1
        log_cond = np.log(np.maximum(cond_p, 1e-6))
        # Highest-density real lineup in this QB cluster (preferring stacked lineups if >=50% of cluster stacks)
        dens = log_cond[sub_F].sum(axis=1)
        order = np.argsort(-dens)
        picked = None
        for o in order[:50]:
            cand = sorted(int(x) for x in sub_F[o])
            if tuple(cand) not in seen_sets:
                picked = cand
                break
        if picked is None:
            picked = sorted(int(x) for x in sub_F[order[0]])
        seen_sets.add(tuple(picked))
        added += 1
        qb_nm = str(df["player_name"].iat[q_i])
        qb_tm = str(df["team"].iat[q_i])
        tag = "Modal Cash-QB Path" if int(q_i) == int(cash_qb_idx) else f"Modal Field Path #{added}"
        skeletons.append({
            "label": f"{tag}: {qb_nm} ({qb_tm}) — {lane_pct:.1f}% of field",
            "kind": "modal_field",
            "qb_idx": int(q_i),
            "field_lane_pct": float(lane_pct),
            "player_indices": picked,
            "sticky_core": _extract_sticky_core(df, cond_p * 100.0, xray["field_own_pct"], int(q_i)),
        })

    return skeletons


def _extract_sticky_core(df: pd.DataFrame, cond_own_pct: np.ndarray, field_own_pct: np.ndarray,
                         qb_idx: int, top_n: int = 4) -> list[dict]:
    """Top non-QB players glued to this QB cluster by conditional ownership, with lift P(i|QB)/P(i)."""
    order = np.argsort(-cond_own_pct)
    out = []
    for i in order:
        if int(i) == int(qb_idx):
            continue
        c_pct = float(cond_own_pct[i])
        f_pct = float(field_own_pct[i])
        if c_pct < 12.0:
            break
        out.append({
            "idx": int(i),
            "player_name": str(df["player_name"].iat[i]),
            "position": str(df["position"].iat[i]),
            "team": str(df["team"].iat[i]),
            "salary": int(df["salary"].iat[i]),
            "cond_own_pct": round(c_pct, 1),
            "field_own_pct": round(f_pct, 1),
            "lift": round(c_pct / max(f_pct, 0.25), 2),
        })
        if len(out) >= top_n:
            break
    return out


# ---------------------------------------------------------------------------
# Section 2: Chalk Triage ("Keep Good Chalk" vs. "Attack Leaks")
# ---------------------------------------------------------------------------

def build_chalk_triage(df: pd.DataFrame, xray: dict, skeletons: list[dict], cash_qb_idx: int,
                       site: str) -> tuple[list[dict], dict[int, str]]:
    """Classify every chalk player into CASH_QB_FORK, GOOD_CHALK, SALARY_ENABLER, FRAGILE_LEAK, or NEUTRAL."""
    skel_players = set()
    for sk in skeletons:
        skel_players.update(sk["player_indices"])

    f_own = xray["field_own_pct"]
    w_share = xray["win_share_pct"]
    w_edge = xray["win_edge_pp"]
    t1_mult = xray["top1_mult"]
    co_occ = xray["co_occ_pct"]
    cash_qb_own = max(float(f_own[cash_qb_idx]), 0.5)
    cash_qb_team = str(df["team"].iat[cash_qb_idx])

    # Include all skeleton players + anyone >= 12% model own or >= 20% FFC own
    ffc = df["ffc_own_pct"].to_numpy(float)
    chalk_set = set(skel_players)
    for i in np.where(df["is_active"].to_numpy(bool))[0]:
        if f_own[i] >= 12.0 or (np.isfinite(ffc[i]) and ffc[i] >= 20.0):
            chalk_set.add(int(i))

    rows = []
    tag_map: dict[int, str] = {}
    for i in sorted(chalk_set):
        pos = str(df["position"].iat[i])
        tm = str(df["team"].iat[i])
        sal = int(df["salary"].iat[i])
        rs = float(df["eff_role_security"].iat[i])
        cond_with_cqb = float(co_occ[cash_qb_idx, i] / cash_qb_own * 100.0)
        cond_lift = cond_with_cqb / max(float(f_own[i]), 0.25)
        mult = float(t1_mult[i]) if np.isfinite(t1_mult[i]) else 1.0
        edge = float(w_edge[i])
        cheap = _is_cheap_enabler(pos, sal, site)

        if i == cash_qb_idx:
            verdict = "CASH QB (FORK)"
        elif tm == cash_qb_team and pos in PASS_POS and f_own[i] >= 10.0:
            verdict = "CASH STACK (FORK)"
        elif (edge >= -0.8 or mult >= 0.96) and rs >= 68.0 and pos != "QB":
            verdict = "GOOD CHALK (KEEP)"
        elif cheap and (cond_lift >= 1.12 or f_own[i] >= 10.0) and mult < 0.96:
            verdict = "ENABLER (DUP TRAP)"
        elif edge < -1.2 or mult < 0.88 or (f_own[i] >= 12.0 and rs < 62.0):
            verdict = "FRAGILE LEAK (PIVOT)"
        elif pos == "QB" and f_own[i] >= 8.0:
            verdict = "ALT CHALK QB"
        else:
            verdict = "NEUTRAL CHALK"

        tag_map[i] = verdict
        ffc_v = ffc[i]
        ffc_gap = (float(ffc_v) - float(f_own[i])) if np.isfinite(ffc_v) else None
        rows.append({
            "idx": int(i),
            "player_id": str(df["player_id"].iat[i]),
            "player_name": str(df["player_name"].iat[i]),
            "position": pos,
            "team": tm,
            "salary": sal,
            "proj": float(df["final_projection"].iat[i]),
            "p90": float(df["eff_p90"].iat[i]),
            "field_own_pct": float(f_own[i]),
            "ffc_own_pct": (float(ffc_v) if np.isfinite(ffc_v) else None),
            "ffc_gap_pp": (round(ffc_gap, 1) if ffc_gap is not None else None),
            "win_share_pct": float(w_share[i]),
            "win_edge_pp": float(edge),
            "top1_mult": round(mult, 2),
            "cond_with_cash_qb_pct": round(cond_with_cqb, 1),
            "role_security": round(rs, 1),
            "in_skeletons": sum(1 for sk in skeletons if i in sk["player_indices"]),
            "verdict": verdict,
        })

    order_rank = {
        "CASH QB (FORK)": 0,
        "CASH STACK (FORK)": 1,
        "GOOD CHALK (KEEP)": 2,
        "ENABLER (DUP TRAP)": 3,
        "FRAGILE LEAK (PIVOT)": 4,
        "ALT CHALK QB": 5,
        "NEUTRAL CHALK": 6,
    }
    rows.sort(key=lambda r: (order_rank.get(r["verdict"], 9), -r["field_own_pct"]))
    return rows, tag_map


# ---------------------------------------------------------------------------
# Section 3A: "Fade the Cash QB, Keep the Good Chalk" Structural Forks
# ---------------------------------------------------------------------------

def build_cash_qb_fade_forks(df: pd.DataFrame, xray: dict, triage: list[dict], skel1_idx: list[int],
                             cash_qb_idx: int, cfg: dict, site: str, min_salary: int,
                             field: dict, pts: np.ndarray, contest_size: int, field_n: int,
                             workers: int, fw=None, n_forks: int = 3) -> list[dict]:
    """Generate & SE-GPP-score full structural rebuilds fading the Cash QB while keeping 2-4 Good Chalk anchors."""
    active = df["is_active"].to_numpy(bool)
    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    proj = _num_col(df, "final_projection")
    p90 = _num_col(df, "eff_p90")
    own = _num_col(df, "own_clean")
    win_sh = xray["win_share_pct"]
    bust_sh = xray["bust_win_share_pct"]
    bust_gain = xray["bust_gain_pp"]
    t1_mult = np.nan_to_num(xray["top1_mult"], nan=1.0)
    cash_qb_team = str(df["team"].iat[cash_qb_idx])

    # Good Chalk anchors (exclude QBs and Cash QB's own WR/TE stack pieces so we genuinely fade his passing game;
    # keep his RB or opposing bring-back RBs/WRs if they graded Good Chalk!)
    good_chalk = [
        r["idx"] for r in triage
        if r["verdict"] == "GOOD CHALK (KEEP)"
        and not (r["team"] == cash_qb_team and r["position"] in PASS_POS)
        and r["position"] not in opt.DEFENSE_POSITION_LABELS
    ]
    # Also prioritize Good Chalk that actually appeared in Skeleton #1
    good_chalk_in_s1 = [i for i in good_chalk if i in skel1_idx]
    anchor_pool = good_chalk if len(good_chalk) >= 3 else list(dict.fromkeys(good_chalk + [
        r["idx"] for r in triage
        if r["verdict"] == "NEUTRAL CHALK" and r["position"] in SKILL_POS and r["win_edge_pp"] >= -1.5
    ]))
    leaks = [r["idx"] for r in triage if r["verdict"] in ("FRAGILE LEAK (PIVOT)", "ENABLER (DUP TRAP)")]

    # Pick top 6-7 pivot QBs (not the Cash QB), blending overall Top-1% equity & Cash-QB-bust spike
    qb_rows = np.where(active & (pos == "QB") & (proj >= 13.0))[0]
    pivot_qbs = []
    for q in qb_rows:
        if int(q) == int(cash_qb_idx):
            continue
        qb_sc = (0.40 * float(bust_sh[q])
                 + 0.35 * float(win_sh[q])
                 + 0.25 * float(max(bust_gain[q], 0.0) * 3.0)
                 + 0.15 * float(proj[q]))
        # Slight bonus for under-owned QBs (< 10% own)
        if own[q] < 10.0:
            qb_sc += 1.5
        pivot_qbs.append((qb_sc, int(q)))
    pivot_qbs.sort(reverse=True)
    target_qbs = [q for _, q in pivot_qbs[:7]]

    z_proj = _zscore(proj, active)
    z_p90 = _zscore(p90, active)
    z_own = _zscore(np.log1p(np.maximum(own, 0.0)), active)
    z_win = _zscore(win_sh, active)
    z_bust = _zscore(bust_sh, active)

    # 4 complementary SE GPP objective lenses per pivot QB
    obj_recipes = [
        ("Balanced SE GPP + Bust Lift", 0.40 * z_proj + 0.30 * z_p90 + 0.30 * z_bust - 0.25 * z_own, 1, False, []),
        ("Double-Stack + Bring-Back",   0.35 * z_proj + 0.35 * z_p90 + 0.30 * z_win  - 0.20 * z_own, 2, True,  []),
        ("Fade Top Chalk Leak",         0.40 * z_proj + 0.30 * z_p90 + 0.30 * z_win  - 0.25 * z_own, 1, True,  leaks[:2]),
        ("High-Ceiling Leverage",       0.25 * z_proj + 0.45 * z_p90 + 0.30 * z_bust - 0.35 * z_own, 1, False, leaks[:1]),
    ]

    # Exclude Cash QB (and optionally his top chalk WR on some passes, kept clean: always exclude Cash QB)
    cand_list = []
    cand_meta = []
    seen = {tuple(sorted(skel1_idx))}

    for q in target_qbs:
        for rname, w_vec, stk_k, bb, extra_excl in obj_recipes:
            excl = list(set([cash_qb_idx] + extra_excl))
            picked = None
            for req_gc in (min(3, len(anchor_pool)), min(2, len(anchor_pool)), min(1, len(anchor_pool)), 0):
                picked = solve_classic_ilp(
                    df, w_vec, cfg, site, min_salary=min_salary,
                    lock_idx=[q], exclude_idx=excl,
                    require_qb_stack=stk_k, require_bring_back=bb,
                    good_chalk_idx=anchor_pool, min_good_chalk=req_gc, max_good_chalk=4,
                )
                if picked is not None:
                    break
            if picked is None:
                continue
            key = tuple(sorted(picked))
            if key in seen:
                continue
            seen.add(key)
            cand_list.append(picked)
            cand_meta.append({"qb_idx": q, "recipe": rname, "stack_k": stk_k, "bring_back": bb})

    if not cand_list:
        return []

    # Score all Pivot Fork candidates in ONE batch via sim_select.score_candidates()
    m = len(df)
    inc = np.zeros((len(cand_list), m), dtype=np.float32)
    for r, idxs in enumerate(cand_list):
        inc[r, idxs] = 1.0
    met, top1_ind, _ = ss.score_candidates(
        inc, field, pts, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )
    bust_mask = xray["qb_bust_mask"]
    bust_top1 = (top1_ind[:, bust_mask].mean(axis=1) * 100.0) if np.any(bust_mask) else met["top1_pct"].to_numpy()

    # Pick top n_forks with DISTINCT pivot QBs, ranked by SE GPP proxy_ev (sim_roi)
    order = np.argsort(-met["proxy_ev"].to_numpy())
    used_qbs = set()
    forks = []
    s1_set = set(skel1_idx)
    gc_set = set(anchor_pool)

    for r in order:
        qi = cand_meta[r]["qb_idx"]
        if qi in used_qbs:
            continue
        used_qbs.add(qi)
        idxs = cand_list[r]
        kept = sorted(set(idxs) & s1_set)
        kept_gc = sorted(set(idxs) & gc_set)
        dropped = sorted(s1_set - set(idxs))
        added = sorted(set(idxs) - s1_set)
        q_team = str(df["team"].iat[qi])
        stack_mates = [i for i in idxs if i != qi and str(df["team"].iat[i]) == q_team and pos[i] in PASS_POS]
        q_opp = str(df["opponent"].iat[qi]) if "opponent" in df.columns else ""
        bb_mates = [i for i in idxs if q_opp and str(df["team"].iat[i]) == q_opp and pos[i] in SKILL_POS]

        # Co-occurrence of primary stack in sim_field
        if stack_mates:
            stk_co = float(min(xray["co_occ_pct"][qi, sm_i] for sm_i in stack_mates))
        else:
            stk_co = float(xray["field_own_pct"][qi])

        forks.append({
            "qb_idx": qi,
            "qb_name": str(df["player_name"].iat[qi]),
            "qb_team": q_team,
            "recipe": cand_meta[r]["recipe"],
            "stack_mates": [f"{df['player_name'].iat[i]} ({pos[i]})" for i in stack_mates],
            "bring_backs": [f"{df['player_name'].iat[i]} ({pos[i]})" for i in bb_mates],
            "stack_field_co_occ_pct": round(stk_co, 2),
            "player_indices": idxs,
            "kept_from_cash": kept,
            "kept_good_chalk": kept_gc,
            "dropped_from_cash": dropped,
            "added_in_fork": added,
            "salary": int(df["salary"].iloc[idxs].sum()),
            "proj_sum": float(proj[idxs].sum()),
            "own_sum": float(own[idxs].sum()),
            "sim_roi": float(met["sim_roi"].iat[r]),
            "proxy_ev": float(met["proxy_ev"].iat[r]),
            "top1_pct": float(met["top1_pct"].iat[r]),
            "bust_top1_pct": float(bust_top1[r]),
            "cash_pct": float(met["cash_pct"].iat[r]),
            "dup_exp": float(met["dup_exp"].iat[r]),
            "dup_factor": float(met["dup_factor"].iat[r]),
        })
        if len(forks) >= n_forks:
            break
    return forks


# ---------------------------------------------------------------------------
# Section 3B: "Keep the Cash QB" — Stack Twists & Verified 2-for-2 Swaps
# ---------------------------------------------------------------------------

def build_cash_qb_twists(df: pd.DataFrame, xray: dict, cash_qb_idx: int) -> list[dict]:
    """Compare chalk Cash QB stacks vs. under-owned correlated stack twists."""
    rows = [r for r in xray["stack_rows"] if r["qb_idx"] == cash_qb_idx and r["partner_idx"] >= 0]
    rows.sort(key=lambda r: -r["field_pct"])
    return rows[:6]


def build_two_for_two_pivots(df: pd.DataFrame, xray: dict, triage_tags: dict[int, str], skel1_idx: list[int],
                             skel1_metrics: dict, cfg: dict, site: str, min_salary: int,
                             field: dict, pts: np.ndarray, contest_size: int, field_n: int,
                             workers: int, fw=None, top_anchors: int = 3) -> list[dict]:
    """Find & verify 2-for-2 'Break the Lock-and-Key' swaps inside Skeleton #1."""
    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    opp = (df["opponent"].fillna("").astype(str).to_numpy()
           if "opponent" in df.columns else np.full(len(df), "", dtype=object))
    sal = _num_col(df, "salary")
    proj = _num_col(df, "final_projection")
    p90 = _num_col(df, "eff_p90")
    own = _num_col(df, "own_clean")
    co_occ = xray["co_occ_pct"]
    win_sh = xray["win_share_pct"]
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    skill_in_s1 = [i for i in skel1_idx if pos[i] in SKILL_POS]
    s1_sal_tot = float(sal[skel1_idx].sum())
    dst_in_s1 = [i for i in skel1_idx if pos[i] in def_labels]
    dst_opp = opp[dst_in_s1[0]] if dst_in_s1 else ""

    # Rank pairs inside Skeleton #1 by duplication pressure (prefer pairs with an Enabler or Fragile Leak)
    s1_pairs = []
    for a_pos in range(len(skill_in_s1)):
        for b_pos in range(a_pos + 1, len(skill_in_s1)):
            a, b = skill_in_s1[a_pos], skill_in_s1[b_pos]
            co = float(co_occ[a, b])
            leak_bonus = sum(1 for x in (a, b) if triage_tags.get(x, "") in ("ENABLER (DUP TRAP)", "FRAGILE LEAK (PIVOT)"))
            sal_spread = abs(float(sal[a]) - float(sal[b]))
            # Prioritize high-duplication punt+stud or leak pairs
            priority = co + 8.0 * leak_bonus + (sal_spread / 1500.0)
            s1_pairs.append((priority, co, a, b))
    s1_pairs.sort(reverse=True)
    target_pairs = s1_pairs[:top_anchors]

    # Candidate replacement skill players (startable, not in Skeleton #1, not vs S1's DST)
    s1_set = set(skel1_idx)
    rep_pool = []
    for i in np.where(df["is_active"].to_numpy(bool))[0]:
        if int(i) in s1_set or pos[i] not in SKILL_POS:
            continue
        if dst_opp and team[i] == dst_opp:
            continue
        min_p = 6.0 if pos[i] == "TE" else 8.5
        if proj[i] >= min_p:
            rep_pool.append(int(i))

    sal_down = 500.0 if site == "fd" else 400.0
    sal_up = 300.0 if site == "fd" else 200.0
    m = len(df)
    all_swapped_lu = []
    swap_meta = []

    for _, co_ab, a, b in target_pairs:
        rem7 = [i for i in skel1_idx if i not in (a, b)]
        rem_rb = sum(1 for i in rem7 if pos[i] == "RB")
        rem_wr = sum(1 for i in rem7 if pos[i] == "WR")
        rem_te = sum(1 for i in rem7 if pos[i] == "TE")
        rem_sal = s1_sal_tot - sal[a] - sal[b]
        target_pair_sal = sal[a] + sal[b]

        # Check all legal replacement pairs (c, d)
        pre_cands = []
        for idx_c in range(len(rep_pool)):
            c = rep_pool[idx_c]
            for idx_d in range(idx_c + 1, len(rep_pool)):
                d = rep_pool[idx_d]
                s_cd = sal[c] + sal[d]
                if not (target_pair_sal - sal_down <= s_cd <= target_pair_sal + sal_up):
                    continue
                tot_s = rem_sal + s_cd
                if tot_s > cfg["cap"] or tot_s < min_salary:
                    continue
                rb_n = rem_rb + (pos[c] == "RB") + (pos[d] == "RB")
                wr_n = rem_wr + (pos[c] == "WR") + (pos[d] == "WR")
                te_n = rem_te + (pos[c] == "TE") + (pos[d] == "TE")
                if not (2 <= rb_n <= 3 and 3 <= wr_n <= 4 and 1 <= te_n <= 2):
                    continue
                if site == "fd":
                    t_counts = pd.Series([team[i] for i in rem7] + [team[c], team[d]]).value_counts()
                    if int(t_counts.max()) > 4:
                        continue
                co_cd = float(co_occ[c, d])
                if co_cd > 2.5:
                    continue
                # Fast pre-rank before exact sim scoring
                score_cd = (win_sh[c] + win_sh[d]) + 0.35 * (p90[c] + p90[d]) + 0.50 * (proj[c] + proj[d]) - 2.0 * co_cd
                pre_cands.append((score_cd, c, d, co_cd))
        pre_cands.sort(reverse=True)
        for _, c, d, co_cd in pre_cands[:12]:
            lu = sorted(rem7 + [c, d])
            all_swapped_lu.append(lu)
            swap_meta.append({
                "out_pair": (a, b),
                "in_pair": (c, d),
                "out_co_occ_pct": co_ab,
                "in_co_occ_pct": co_cd,
            })

    if not all_swapped_lu:
        return []

    inc = np.zeros((len(all_swapped_lu), m), dtype=np.float32)
    for r, lu in enumerate(all_swapped_lu):
        inc[r, lu] = 1.0
    met, _, _ = ss.score_candidates(
        inc, field, pts, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )

    # Group best 2 verified swaps per anchor pair
    grouped: dict[tuple[int, int], list[dict]] = {}
    for r, smeta in enumerate(swap_meta):
        a, b = smeta["out_pair"]
        c, d = smeta["in_pair"]
        rec = {
            "out_a": f"{df['player_name'].iat[a]} ({pos[a]} {team[a]} ${int(sal[a]):,}, {own[a]:.1f}%)",
            "out_b": f"{df['player_name'].iat[b]} ({pos[b]} {team[b]} ${int(sal[b]):,}, {own[b]:.1f}%)",
            "in_c": f"{df['player_name'].iat[c]} ({pos[c]} {team[c]} ${int(sal[c]):,}, {own[c]:.1f}%)",
            "in_d": f"{df['player_name'].iat[d]} ({pos[d]} {team[d]} ${int(sal[d]):,}, {own[d]:.1f}%)",
            "out_sal": int(sal[a] + sal[b]),
            "in_sal": int(sal[c] + sal[d]),
            "out_co_occ_pct": round(smeta["out_co_occ_pct"], 2),
            "in_co_occ_pct": round(smeta["in_co_occ_pct"], 2),
            "proj_delta": round(float((proj[c] + proj[d]) - (proj[a] + proj[b])), 2),
            "p90_delta": round(float((p90[c] + p90[d]) - (p90[a] + p90[b])), 2),
            "sim_roi": float(met["sim_roi"].iat[r]),
            "sim_roi_delta": round(float(met["sim_roi"].iat[r] - skel1_metrics["sim_roi"]), 2),
            "top1_pct": float(met["top1_pct"].iat[r]),
            "dup_exp": float(met["dup_exp"].iat[r]),
            "dup_exp_delta": round(float(met["dup_exp"].iat[r] - skel1_metrics["dup_exp"]), 2),
        }
        grouped.setdefault((a, b), []).append(rec)

    out = []
    for pair_key, items in grouped.items():
        items.sort(key=lambda x: -x["sim_roi"])
        out.append({
            "anchor_out": (items[0]["out_a"], items[0]["out_b"]),
            "out_sal": items[0]["out_sal"],
            "out_co_occ_pct": items[0]["out_co_occ_pct"],
            "best_swaps": items[:2],
        })
    return out


# ---------------------------------------------------------------------------
# Section 3C & Section 4: Conditional Bust Board + Salary-Band Dead Zones
# ---------------------------------------------------------------------------

def build_conditional_bust_board(df: pd.DataFrame, xray: dict, cash_qb_idx: int) -> dict:
    """Top stacks & individual beneficiaries when the Cash QB finishes in his bottom 35% of sims."""
    bust_stacks = [
        r for r in xray["stack_rows"]
        if r["qb_idx"] != cash_qb_idx and r["partner_idx"] >= 0 and r["field_pct"] >= 0.4
    ]
    bust_stacks.sort(key=lambda r: -(r["bust_gain_pp"] + 0.35 * r["win_edge_pp"]))

    active = np.where(df["is_active"].to_numpy(bool))[0]
    cash_qb_team = str(df["team"].iat[cash_qb_idx])
    cash_qb_opp = str(df["opponent"].iat[cash_qb_idx]) if "opponent" in df.columns else ""
    indiv = []
    for i in active:
        if int(i) == int(cash_qb_idx) or xray["field_own_pct"][i] < 0.8:
            continue
        pos = str(df["position"].iat[i])
        if pos == "QB":
            continue
        tm = str(df["team"].iat[i])
        angle = ""
        if tm == cash_qb_team and pos == "RB":
            angle = "Cash-QB Team RB (steals TDs)"
        elif cash_qb_opp and tm == cash_qb_opp and pos in opt.DEFENSE_POSITION_LABELS:
            angle = "Opposing DST vs Cash QB"
        elif cash_qb_opp and tm == cash_qb_opp:
            angle = "Same-Game Opposing Skill"
        indiv.append({
            "player_name": str(df["player_name"].iat[i]),
            "position": pos,
            "team": tm,
            "salary": int(df["salary"].iat[i]),
            "field_own_pct": round(float(xray["field_own_pct"][i]), 1),
            "win_share_pct": round(float(xray["win_share_pct"][i]), 1),
            "bust_win_share_pct": round(float(xray["bust_win_share_pct"][i]), 1),
            "bust_gain_pp": round(float(xray["bust_gain_pp"][i]), 2),
            "angle": angle,
        })
    indiv.sort(key=lambda r: -r["bust_gain_pp"])
    return {
        "cash_qb_name": str(df["player_name"].iat[cash_qb_idx]),
        "cash_qb_bust_cutoff_pts": round(xray["qb_bust_cutoff"], 2),
        "n_bust_sims": xray["n_bust_sims"],
        "top_pivot_stacks": bust_stacks[:6],
        "top_beneficiaries": indiv[:8],
    }


def build_dead_zones(df: pd.DataFrame, xray: dict) -> list[dict]:
    """Compare Field Roster % vs. Top-1% Win-Share % by (Position, Price Tier)."""
    pos = df["position"].astype(str).to_numpy()
    tier = df["eff_price_tier"].astype(str).to_numpy()
    f_own = xray["field_own_pct"]
    w_sh = xray["win_share_pct"]
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    norm_pos = np.where(np.isin(pos, list(def_labels)), "DST", pos)
    rows = []
    for p in ("QB", "RB", "WR", "TE", "DST"):
        tiers = ("Premium", "Value") if p == "DST" else ("Premium", "Mid", "Value")
        for t in tiers:
            mask = (norm_pos == p) & (tier == t) & df["is_active"].to_numpy(bool)
            if not np.any(mask):
                continue
            fp_sum = float(f_own[mask].sum())
            ws_sum = float(w_sh[mask].sum())
            rows.append({
                "position": p,
                "price_tier": t,
                "n_players": int(mask.sum()),
                "field_share_pct": round(fp_sum, 1),
                "win_share_pct": round(ws_sum, 1),
                "edge_pp": round(ws_sum - fp_sum, 1),
            })
    return rows


# ---------------------------------------------------------------------------
# Terminal Report Printer
# ---------------------------------------------------------------------------

def _fmt_slot_lineup(df: pd.DataFrame, idxs: list[int], cfg: dict, xray: dict, tags: dict[int, str]) -> pd.DataFrame:
    sel = df.iloc[idxs].copy().reset_index(drop=True)
    lu = opt.assign_roster_slots(sel, cfg["fixed_counts"], None, None)
    id_to_i = {str(df["player_id"].iat[i]): i for i in idxs}
    lu["_idx"] = [id_to_i[str(pid)] for pid in lu["player_id"]]
    # assign_roster_slots renames final_projection -> projection; restore it.
    lu["final_projection"] = [float(df["final_projection"].iat[i]) for i in lu["_idx"]]
    lu["field_own"] = [xray["field_own_pct"][i] for i in lu["_idx"]]
    lu["win_share"] = [xray["win_share_pct"][i] for i in lu["_idx"]]
    lu["ffc_own"] = [df["ffc_own_pct"].iat[i] for i in lu["_idx"]]
    lu["rs"] = [df["eff_role_security"].iat[i] for i in lu["_idx"]]
    lu["tag"] = [tags.get(i, "") for i in lu["_idx"]]
    return lu


def print_report(site: str, slate_id: str, df: pd.DataFrame, cfg: dict, xray: dict,
                 qb_board: list[dict], cash_qb_idx: int, skeletons: list[dict],
                 triage: list[dict], triage_tags: dict[int, str],
                 forks: list[dict], twists: list[dict], two_for_twos: list[dict],
                 bust_board: dict, dead_zones: list[dict], timings: dict):
    bar = "=" * 96
    sub = "-" * 96
    print(f"\n{bar}")
    print(f" NFL CLASSIC SE GPP FIELD BLUEPRINT | {site.upper()} | {slate_id}")
    print(f"{bar}")

    # 0. Cash QB Gravity Board
    print("\n[0] CASH QB GRAVITY BOARD (Who anchors the slate's comfortable builds?)")
    print(f"  {'QB':<24} {'Tm':<4} {'Opp':<4} {'Sal':>6} {'Proj':>6} {'p10':>5} {'Imp':>5} {'Fav':>6} {'Own%':>6} {'FFC%':>6} {'Score':>6}")
    for r in qb_board[:5]:
        star = " *" if r["idx"] == cash_qb_idx else "  "
        ffc_s = f"{r['ffc_own_pct']:5.1f}%" if r["ffc_own_pct"] is not None else "    --"
        print(f"{star}{r['player_name']:<24} {r['team']:<4} {r['opponent']:<4} ${r['salary']:>5,} "
              f"{r['proj']:>6.2f} {r['p10']:>5.1f} {r['implied_total']:>5.1f} {r['spread_fav']:>+6.1f} "
              f"{r['own_pct']:>5.1f}% {ffc_s} {r['cash_qb_score']:>+6.2f}")
    print("  (* = Selected Cash QB anchor for structural fade analysis; override with --cash-qb)")

    # 1. Chalk Lineup Skeletons
    print(f"\n{sub}")
    print("[1] THE FIELD'S HAND — FULL CHALK LINEUP SKELETONS (Scored in SE GPP Sims)")
    print(sub)
    for k, sk in enumerate(skeletons, start=1):
        m = sk["sim_metrics"]
        print(f"\n  SKELETON #{k}: {sk['label']}")
        print(f"  Sal ${m['salary']:,} | Proj {m['proj_sum']:.1f} | Own {m['own_sum']:.1f}% | "
              f"SE GPP Sim ROI {m['sim_roi']:+.1f}% | Top-1% {m['top1_pct']:.2f}% | "
              f"Cash {m['cash_pct']:.1f}% | Exp Dups {m['dup_exp']:.2f}")
        lu = _fmt_slot_lineup(df, sk["player_indices"], cfg, xray, triage_tags)
        print(f"    {'Slot':<5} {'Player':<24} {'Tm':<4} {'Sal':>6} {'Proj':>6} {'Own%':>6} {'FFC%':>6} {'WinSh%':>7} {'RS':>4}  Tag")
        for _, r in lu.iterrows():
            ffc_s = f"{r['ffc_own']:5.1f}%" if pd.notna(r["ffc_own"]) else "    --"
            print(f"    {str(r['roster_slot']):<5} {str(r['player_name']):<24} {str(r['team']):<4} "
                  f"${int(r['salary']):>5,} {float(r['final_projection']):>6.2f} "
                  f"{float(r['field_own']):>5.1f}% {ffc_s} {float(r['win_share']):>6.1f}% "
                  f"{float(r['rs']):>4.0f}  {r['tag']}")
        if sk["sticky_core"]:
            core_txt = ", ".join(
                f"{c['player_name']} ({c['position']} ${c['salary']:,}: {c['cond_own_pct']:.0f}% here vs {c['field_own_pct']:.0f}% overall, {c['lift']:.2f}x)"
                for c in sk["sticky_core"]
            )
            print(f"    Sticky Core: {core_txt}")

    # 2. Chalk Triage Board
    print(f"\n{sub}")
    print("[2] CHALK TRIAGE — KEEP THE GOOD CHALK, ATTACK THE LEAKS")
    print(sub)
    print(f"  {'Verdict':<21} {'Player':<23} {'Pos':<4} {'Tm':<4} {'Sal':>6} {'Own%':>6} {'FFC%':>6} {'WinSh%':>7} {'Edge':>6} {'T1x':>5} {'w/CQB':>6} {'RS':>4}")
    for r in triage[:22]:
        ffc_s = f"{r['ffc_own_pct']:5.1f}%" if r["ffc_own_pct"] is not None else "    --"
        print(f"  {r['verdict']:<21} {r['player_name']:<23} {r['position']:<4} {r['team']:<4} "
              f"${r['salary']:>5,} {r['field_own_pct']:>5.1f}% {ffc_s} {r['win_share_pct']:>6.1f}% "
              f"{r['win_edge_pp']:>+5.1f} {r['top1_mult']:>5.2f} {r['cond_with_cash_qb_pct']:>5.1f}% {r['role_security']:>4.0f}")

    # 3A. Fade the Cash QB, Keep the Good Chalk
    s1_m = skeletons[0]["sim_metrics"] if skeletons else {"sim_roi": 0.0, "dup_exp": 0.0}
    print(f"\n{sub}")
    print(f"[3A] PIVOT LANE A — FADE THE CASH QB ({df['player_name'].iat[cash_qb_idx]}), KEEP THE GOOD CHALK (Full Structural Forks)")
    print(sub)
    if not forks:
        print("  (No feasible structural forks found.)")
    for k, fk in enumerate(forks, start=1):
        roi_d = fk["sim_roi"] - s1_m["sim_roi"]
        stk_str = " + ".join([f"{fk['qb_name']} ({fk['qb_team']})"] + fk["stack_mates"])
        bb_str = (" | Bring-back: " + ", ".join(fk["bring_backs"])) if fk["bring_backs"] else ""
        print(f"\n  FORK #{k}: {stk_str}{bb_str}  [Stack co-own: {fk['stack_field_co_occ_pct']:.1f}% | {fk['recipe']}]")
        print(f"  Sal ${fk['salary']:,} | Proj {fk['proj_sum']:.1f} | Own {fk['own_sum']:.1f}% | "
              f"Sim ROI {fk['sim_roi']:+.1f}% ({roi_d:+.1f} vs Cash) | Top-1% {fk['top1_pct']:.2f}% | "
              f"Top-1% if Cash QB Busts {fk['bust_top1_pct']:.2f}% | Exp Dups {fk['dup_exp']:.2f} (vs {s1_m['dup_exp']:.2f})")
        kept_str = ", ".join(f"{df['player_name'].iat[i]} ({df['position'].iat[i]})" for i in fk["kept_from_cash"])
        gc_str = ", ".join(f"{df['player_name'].iat[i]} ({df['position'].iat[i]})" for i in fk["kept_good_chalk"])
        add_str = ", ".join(f"{df['player_name'].iat[i]} ({df['position'].iat[i]} ${int(df['salary'].iat[i]):,}, {xray['field_own_pct'][i]:.1f}%)"
                            for i in fk["added_in_fork"])
        print(f"    Kept Good Chalk ({len(fk['kept_good_chalk'])}): {gc_str or 'None'}")
        print(f"    Kept from Cash  ({len(fk['kept_from_cash'])}): {kept_str or 'None'}")
        print(f"    Pivoted Into    ({len(fk['added_in_fork'])}): {add_str}")

    # 3B. Keep the Cash QB — Stack Twists & 2-for-2 Lock-and-Key Swaps
    print(f"\n{sub}")
    print(f"[3B] PIVOT LANE B — KEEP {df['player_name'].iat[cash_qb_idx].upper()}, BREAK DUPLICATION (Stack Twists & 2-for-2 Swaps)")
    print(sub)
    if twists:
        print("  Cash QB Stack Pairings in Field:")
        print(f"    {'Partner':<24} {'Pos':<4} {'Field%':>7} {'WinSh%':>7} {'Edge':>6} {'Top1x':>6}")
        for tw in twists:
            print(f"    {tw['partner_name']:<24} {tw['partner_pos']:<4} {tw['field_pct']:>6.2f}% "
                  f"{tw['win_share_pct']:>6.2f}% {tw['win_edge_pp']:>+5.2f} {tw['top1_mult']:>5.2f}x")
    if two_for_twos:
        print("\n  Verified 2-for-2 'Break the Lock-and-Key' Swaps inside Skeleton #1:")
        for blk in two_for_twos:
            print(f"\n    BREAK PAIR (${blk['out_sal']:,}, {blk['out_co_occ_pct']:.1f}% field co-own):")
            print(f"      OUT: {blk['anchor_out'][0]}  +  {blk['anchor_out'][1]}")
            for sw in blk["best_swaps"]:
                print(f"      IN : {sw['in_c']}  +  {sw['in_d']}  (${sw['in_sal']:,}, {sw['in_co_occ_pct']:.2f}% co-own)")
                print(f"           Sim ROI {sw['sim_roi']:+.1f}% ({sw['sim_roi_delta']:+.1f} vs Cash) | "
                      f"Top-1% {sw['top1_pct']:.2f}% | Exp Dups {sw['dup_exp']:.2f} ({sw['dup_exp_delta']:+.2f}) | "
                      f"Proj {sw['proj_delta']:+.1f} | p90 {sw['p90_delta']:+.1f}")

    # 3C. Conditional Cash-QB Bust Board
    print(f"\n{sub}")
    print(f"[3C] PIVOT LANE C — IF {bust_board['cash_qb_name'].upper()} UNDERPERFORMS "
          f"(<= {bust_board['cash_qb_bust_cutoff_pts']:.1f} pts, bottom 35% of sims)")
    print(sub)
    print("  Top Pivot QB Stacks Spiking in Cash-QB-Bust Sims:")
    print(f"    {'QB':<22} {'Partner':<22} {'Field%':>7} {'WinSh%':>7} {'BustSh%':>8} {'BustLift':>9}")
    for st in bust_board["top_pivot_stacks"]:
        print(f"    {st['qb_name']:<22} {st['partner_name']:<22} {st['field_pct']:>6.2f}% "
              f"{st['win_share_pct']:>6.2f}% {st['bust_win_share_pct']:>7.2f}% {st['bust_gain_pp']:>+8.2f}pp")
    print("\n  Top Non-QB Beneficiaries Spiking in Cash-QB-Bust Sims:")
    print(f"    {'Player':<24} {'Pos':<4} {'Tm':<4} {'Sal':>6} {'Own%':>6} {'WinSh%':>7} {'BustSh%':>8} {'Lift':>7}  Angle")
    for b in bust_board["top_beneficiaries"]:
        print(f"    {b['player_name']:<24} {b['position']:<4} {b['team']:<4} ${b['salary']:>5,} "
              f"{b['field_own_pct']:>5.1f}% {b['win_share_pct']:>6.1f}% {b['bust_win_share_pct']:>7.1f}% "
              f"{b['bust_gain_pp']:>+6.2f}  {b['angle']}")

    # 4. Salary-Band Dead Zones
    print(f"\n{sub}")
    print("[4] SALARY-BAND DEAD ZONES (Field Roster % vs. Top-1% Win-Share %)")
    print(sub)
    print(f"  {'Pos':<5} {'Price Tier':<10} {'Players':>7} {'Field%':>8} {'WinSh%':>8} {'Edge':>8}")
    for dz in dead_zones:
        flag = "  <-- DEAD ZONE" if dz["edge_pp"] >= 5.0 else ("  <-- OVERCROWDED" if dz["edge_pp"] <= -5.0 else "")
        print(f"  {dz['position']:<5} {dz['price_tier']:<10} {dz['n_players']:>7d} "
              f"{dz['field_share_pct']:>7.1f}% {dz['win_share_pct']:>7.1f}% {dz['edge_pp']:>+7.1f}pp{flag}")

    print(f"\n{bar}")
    print(f" Timings (s): {timings} | Note: Strategy/curation layer only (no ILP weight distortion).")
    print(f"{bar}\n")


# ---------------------------------------------------------------------------
# Main Orchestration
# ---------------------------------------------------------------------------

def run(site: str, slate_id: str, *, projections_csv: str | None = None, cheat_sheet_csv: str | None = None,
        cash_qb: str | None = None, n_sims: int = 5000, field_n: int = 15000, contest_size: int = 10000,
        seed: int = sm.DEFAULT_SEED, field_cache_dir: str | None = None, field_batch: int = 100000,
        workers: int = 4, use_dud: bool = True, out_json: str | None = None) -> dict:
    t_all = time.time()
    timings = {}
    if site not in ("dk", "fd"):
        raise SystemExit("--site must be 'dk' or 'fd'.")

    config = opt.SITE_CONFIGS[site]
    fixed_counts, flex_count = opt.parse_roster_requirements(config["roster_slots"])
    cfg = dict(cap=config["salary_cap"], fixed_counts=fixed_counts, flex_count=flex_count,
               roster_slots=config["roster_slots"])
    min_salary = int(sim_field.SITE_MIN_SALARY[site])

    if projections_csv:
        fp = pd.read_csv(projections_csv, dtype={"player_id": str})
    else:
        fp = opt.load_final_projections(site, slate_id).reset_index(drop=True)
    if opt.is_showdown_pool(fp):
        raise SystemExit("field_blueprint.py currently targets NFL Classic slates only.")
    fp["player_id"] = fp["player_id"].astype(str)
    cs = _load_cheat_sheet(site, slate_id, cheat_sheet_csv)

    # 1. Build/load calibrated opponent field
    t0 = time.time()
    field, finfo = sim_field.build_field(
        fp, field_n, seed + 2, field_batch, cache_dir=field_cache_dir,
        min_salary=min_salary, cap_salary=cfg["cap"], max_per_team=(4 if site == "fd" else None),
    )
    fw = finfo.get("w")
    timings["field"] = round(time.time() - t0, 2)

    # 2. Run correlated joint sims
    t0 = time.time()
    season, week = opt.infer_season_week_from_slate_id(slate_id)
    variance = sm.load_variance()
    dud = sc.load_dud_features(site, slate_id, season, week) if use_dud else \
        pd.DataFrame(columns=["player_id", "dud_rate", "role_security"])
    P = sc.build_sim_pool(fp, variance, dud)
    _, pts, _ = sim_joint.simulate_joint(P, site, variance, sim_joint.JointParams(), n_sims=n_sims, seed=seed + 1)
    timings["sims"] = round(time.time() - t0, 2)

    # 3. Enrich pool & detect Cash QB
    df = _attach_context_columns(fp, cs, pts, site)
    cash_qb_idx, qb_board = detect_cash_qbs(df, override_name=cash_qb)

    # 4. Field + Sim-Equity X-Ray
    t0 = time.time()
    xray = analyze_field_and_sims(df, field, pts, cash_qb_idx)
    timings["xray"] = round(time.time() - t0, 2)

    # 5. Build & SE-GPP-score the 4 Chalk Skeletons
    t0 = time.time()
    skeletons = build_chalk_skeletons(df, xray, cash_qb_idx, cfg, site, min_salary, n_modal=3)
    m = len(df)
    inc_sk = np.zeros((len(skeletons), m), dtype=np.float32)
    for r, sk in enumerate(skeletons):
        inc_sk[r, sk["player_indices"]] = 1.0
    sk_met, _, _ = ss.score_candidates(
        inc_sk, field, pts, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )
    proj = _num_col(df, "final_projection")
    own = _num_col(df, "own_clean")
    for r, sk in enumerate(skeletons):
        idxs = sk["player_indices"]
        sk["sim_metrics"] = {
            "salary": int(df["salary"].iloc[idxs].sum()),
            "proj_sum": round(float(proj[idxs].sum()), 2),
            "own_sum": round(float(own[idxs].sum()), 1),
            "sim_roi": round(float(sk_met["sim_roi"].iat[r]), 2),
            "proxy_ev": round(float(sk_met["proxy_ev"].iat[r]), 4),
            "top1_pct": round(float(sk_met["top1_pct"].iat[r]), 2),
            "cash_pct": round(float(sk_met["cash_pct"].iat[r]), 2),
            "dup_exp": round(float(sk_met["dup_exp"].iat[r]), 2),
            "dup_factor": round(float(sk_met["dup_factor"].iat[r]), 4),
        }
    timings["skeletons"] = round(time.time() - t0, 2)

    # 6. Chalk Triage
    triage, triage_tags = build_chalk_triage(df, xray, skeletons, cash_qb_idx, site)

    # 7. Structural Pivot Playbook (Lanes A, B, C) & Dead Zones
    t0 = time.time()
    skel1_idx = skeletons[0]["player_indices"]
    skel1_met = skeletons[0]["sim_metrics"]
    forks = build_cash_qb_fade_forks(
        df, xray, triage, skel1_idx, cash_qb_idx, cfg, site, min_salary,
        field, pts, contest_size, field_n, workers, fw=fw, n_forks=3,
    )
    twists = build_cash_qb_twists(df, xray, cash_qb_idx)
    two_for_twos = build_two_for_two_pivots(
        df, xray, triage_tags, skel1_idx, skel1_met, cfg, site, min_salary,
        field, pts, contest_size, field_n, workers, fw=fw, top_anchors=3,
    )
    bust_board = build_conditional_bust_board(df, xray, cash_qb_idx)
    dead_zones = build_dead_zones(df, xray)
    timings["pivots"] = round(time.time() - t0, 2)
    timings["total"] = round(time.time() - t_all, 2)

    print_report(
        site, slate_id, df, cfg, xray, qb_board, cash_qb_idx, skeletons,
        triage, triage_tags, forks, twists, two_for_twos, bust_board, dead_zones, timings,
    )

    payload = _json_clean({
        "site": site,
        "slate_id": slate_id,
        "contest_size": contest_size,
        "n_sims": n_sims,
        "field_n": field_n,
        "field_cache": finfo.get("cache", "n/a"),
        "cash_qb_board": qb_board[:8],
        "selected_cash_qb": qb_board[[r["idx"] for r in qb_board].index(cash_qb_idx)],
        "chalk_skeletons": [
            {
                **{k: v for k, v in sk.items() if k != "player_indices"},
                "roster": _fmt_slot_lineup(df, sk["player_indices"], cfg, xray, triage_tags)[
                    ["roster_slot", "player_id", "player_name", "position", "team", "salary",
                     "final_projection", "field_own", "ffc_own", "win_share", "rs", "tag"]
                ].to_dict(orient="records"),
            }
            for sk in skeletons
        ],
        "chalk_triage": triage,
        "pivot_lane_a_cash_qb_fades": [
            {
                **{k: v for k, v in fk.items() if k not in ("player_indices", "kept_from_cash", "kept_good_chalk", "dropped_from_cash", "added_in_fork")},
                "kept_good_chalk": [str(df["player_name"].iat[i]) for i in fk["kept_good_chalk"]],
                "kept_from_cash": [str(df["player_name"].iat[i]) for i in fk["kept_from_cash"]],
                "added_in_fork": [str(df["player_name"].iat[i]) for i in fk["added_in_fork"]],
                "roster": _fmt_slot_lineup(df, fk["player_indices"], cfg, xray, triage_tags)[
                    ["roster_slot", "player_id", "player_name", "position", "team", "salary",
                     "final_projection", "field_own", "win_share", "tag"]
                ].to_dict(orient="records"),
            }
            for fk in forks
        ],
        "pivot_lane_b_cash_qb_twists": twists,
        "pivot_lane_b_two_for_two": two_for_twos,
        "pivot_lane_c_cash_qb_bust": bust_board,
        "salary_dead_zones": dead_zones,
        "timings_s": timings,
    })

    if out_json:
        out_p = Path(out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, indent=2, allow_nan=False))
        print(f"Wrote JSON blueprint -> {out_p}")
    return payload


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default="dk", choices=["dk", "fd"])
    ap.add_argument("--slate-id", required=True, help="e.g. dk_classic_wk15_main_20Dec2026")
    ap.add_argument("--projections-csv", default=None, help="Optional override path to final_projections CSV")
    ap.add_argument("--cheat-sheet-csv", default=None, help="Optional override path to cheat_sheet CSV")
    ap.add_argument("--cash-qb", default=None, help="Override Cash QB anchor by player name or team (e.g. 'Jordan Love')")
    ap.add_argument("--n-sims", type=int, default=5000, help="Correlated joint sims (default 5000)")
    ap.add_argument("--field-n", type=int, default=15000, help="Synthetic opponent field size (default 15000)")
    ap.add_argument("--contest-size", type=int, default=10000, help="SE GPP reference contest size (default 10000)")
    ap.add_argument("--seed", type=int, default=sm.DEFAULT_SEED)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--field-cache-dir", default=None, help="Cache dir outside repo for sim_field (optional)")
    ap.add_argument("--out-json", default=None, help="Optional path to save structured JSON blueprint")
    args = ap.parse_args(argv)

    if args.field_cache_dir:
        c_res = Path(args.field_cache_dir).resolve()
        r_res = REPO.resolve()
        if c_res == r_res or r_res in c_res.parents:
            raise SystemExit(f"--field-cache-dir {c_res} is inside the repo; choose a dir outside the repo.")

    run(
        args.site, args.slate_id,
        projections_csv=args.projections_csv,
        cheat_sheet_csv=args.cheat_sheet_csv,
        cash_qb=args.cash_qb,
        n_sims=args.n_sims,
        field_n=args.field_n,
        contest_size=args.contest_size,
        seed=args.seed,
        field_cache_dir=args.field_cache_dir,
        workers=args.workers,
        out_json=args.out_json,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())