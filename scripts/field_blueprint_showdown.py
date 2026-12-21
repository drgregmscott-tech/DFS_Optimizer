"""
field_blueprint_showdown.py -- NFL Showdown SE GPP Field Blueprint (DK Showdown).

Read-only curation & strategy layer (never feeds weights back into optimizer.py).
Reuses sim_joint_showdown.py (offense-coupled kickers, CPT = 1.5x FLEX),
sim_field_showdown.py (ownership-calibrated 6-man field), and
sim_select_showdown.py (Showdown-native 15%-rake payout curve) with split-sample
out-of-sample evaluation (pts_search on seed+1, pts_eval on seed+101) to answer:
  0. Who is the Cash Captain anchoring the field's comfortable 6-man builds?
  1. What 4 full 6-man Chalk Skeletons is the field converging on (incl. Team Split & $ Left)?
  2. Which CPT & FLEX chalk plays are Good Chalk (keep) vs. Enablers / Overowned Leaks?
  3A. Lane A -- Fade the Cash CPT: top OOS alternative CPT + Game-Script / $ Left forks.
  3B. Lane B -- Keep the Cash CPT: Team-Split & $ Left breakdown + OOS 2-for-2 FLEX swaps.
  3C. Lane C -- If the Cash CPT busts (bottom 25% of correlated sims), who spikes?
  4. Showdown Sweet Spots & Dead Zones (Team Splits, $ Left Bands, CPT Positions).

Usage:
  python3 scripts/field_blueprint_showdown.py --site dk --slate-id dk_showdown_wk15_NE_KC_21Dec2026 \\
      --out-json output/field_blueprint_dk_dk_showdown_wk15_NE_KC_21Dec2026.json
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
import sim_field_showdown as sfs  # noqa: E402
import sim_joint  # noqa: E402
import sim_joint_showdown as sjs  # noqa: E402
import sim_select as ss  # noqa: E402
import sim_select_showdown as sss  # noqa: E402
import statline_model as sm  # noqa: E402

CAP_SALARY = 50000
ROSTER_SIZE = 6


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


def _team_split_label(df: pd.DataFrame, row_idxs: list[int]) -> str:
    roles = df["roster_role"].iloc[row_idxs].astype(str).to_numpy()
    teams = df["team"].iloc[row_idxs].astype(str).to_numpy()
    cpt_pos = int(np.where(roles == "CPT")[0][0])
    cpt_team = teams[cpt_pos]
    n_cpt_team = int((teams == cpt_team).sum())
    n_opp = ROSTER_SIZE - n_cpt_team
    return f"{n_cpt_team}-{n_opp} ({cpt_team} CPT)"


def _sal_left_band(sal_left: float) -> str:
    if sal_left <= 400:
        return "$0-$400"
    if sal_left <= 1400:
        return "$500-$1,400"
    if sal_left <= 2900:
        return "$1,500-$2,900"
    return "$3,000+"


def _field_overlap_metrics_sd(inc: np.ndarray, F_bin: np.ndarray) -> list[dict]:
    """Player-row overlap metrics against N x m Showdown field matrix (6-slot lineups)."""
    if len(inc) == 0:
        return []
    ov = inc @ F_bin.T  # [K, N]
    out = []
    for r in range(inc.shape[0]):
        row = ov[r]
        out.append({
            "avg_shared": round(float(row.mean()), 2),
            "max_overlap": int(np.rint(row.max())),
            "pct_field_ge4": round(float((row >= 3.5).mean() * 100.0), 2),
            "pct_field_ge5": round(float((row >= 4.5).mean() * 100.0), 3),
            "exact_field_hits": int((row >= 5.5).sum()),
        })
    return out


def _load_cheat_sheet(site: str, slate_id: str, path_override: str | None = None) -> pd.DataFrame | None:
    p = Path(path_override) if path_override else REPO / "output" / f"cheat_sheet_{site}_{slate_id}.csv"
    if not p.exists():
        return None
    return pd.read_csv(p, dtype={"player_id": str})


def _attach_context_sd(fp: pd.DataFrame, cs: pd.DataFrame | None, pts: np.ndarray) -> pd.DataFrame:
    df = fp.copy().reset_index(drop=True)
    df["player_id"] = df["player_id"].astype(str)
    df["roster_role"] = df["roster_role"].astype(str).str.upper().replace({"MVP": "CPT"})
    df[opt.ROW_KEY_COL] = df["player_id"] + "::" + df["roster_role"]

    fin = _num_col(df, "final_projection", 0.0)
    sal = _num_col(df, "salary", 0.0)
    own = _num_col(df, "estimated_ownership_pct", 0.0)
    sim_p10 = np.percentile(pts, 10, axis=1)
    sim_p90 = np.percentile(pts, 90, axis=1)
    csv_p10 = _num_col(df, "statline_p10", np.nan)
    csv_p90 = _num_col(df, "statline_p90", np.nan)
    df["eff_p10"] = np.where(np.isfinite(csv_p10) & (csv_p10 > 0), csv_p10, sim_p10)
    df["eff_p90"] = np.where(np.isfinite(csv_p90) & (csv_p90 > 0), csv_p90, sim_p90)
    df["sim_mean"] = pts.mean(axis=1)

    if cs is not None and not cs.empty:
        keep_cols = [c for c in ("player_id", "confidence", "role_security", "role_tier", "risk_tier", "badge")
                     if c in cs.columns]
        cs_sub = cs[keep_cols].drop_duplicates(subset=["player_id"]).copy()
        df = df.merge(cs_sub, on="player_id", how="left", suffixes=("", "_cs"))
    for col, val in (("role_security", np.nan), ("confidence", np.nan), ("risk_tier", ""), ("badge", "")):
        if col not in df.columns:
            df[col] = val

    part = _num_col(df, "participation_effective", 0.8)
    floor_ratio = np.where(fin > 1e-6, df["eff_p10"].to_numpy(float) / np.maximum(fin, 1.0), 0.25)
    proxy_rs = np.clip(55.0 * np.clip(part, 0.0, 1.0) + 45.0 * np.clip(floor_ratio / 0.45, 0.0, 1.0), 20.0, 95.0)
    is_kd = df["position"].isin(list(opt.DEFENSE_POSITION_LABELS) + ["K"]).to_numpy()
    proxy_rs = np.where(is_kd, 75.0, proxy_rs)
    rs_col = pd.to_numeric(df["role_security"], errors="coerce").to_numpy(float)
    df["eff_role_security"] = np.where(np.isfinite(rs_col), rs_col, proxy_rs)
    df["is_active"] = (fin > 0) & (~df.get("injury_status", pd.Series("", index=df.index)).fillna("").isin(["OUT", "DOUBTFUL", "IR"]))
    df["flex_equiv_sal"] = np.where(df["roster_role"] == "CPT", sal / 1.5, sal)
    df["own_clean"] = own
    return df


# ---------------------------------------------------------------------------
# Fast Vectorized Showdown Field & Sim X-Ray
# ---------------------------------------------------------------------------

def build_field_base_sd(df: pd.DataFrame, F: np.ndarray, pts: np.ndarray, *,
                        top_frac: float = 0.01, chunk: int = 300) -> dict:
    N, C = F.shape
    m, S = pts.shape
    sal = _num_col(df, "salary")
    team = df["team"].astype(str).to_numpy()
    pos = df["position"].astype(str).to_numpy()

    F_bin = np.zeros((N, m), dtype=np.float32)
    F_bin[np.arange(N)[:, None], F] = 1.0
    field_counts = F_bin.sum(axis=0).astype(np.float64)
    field_own_pct = field_counts / N * 100.0
    co_occ_pct = ((F_bin.T @ F_bin) / N) * 100.0

    # Per-lineup team split (k = players on CPT's team, 1..5), $ left, and CPT position
    cpt_col = F[:, 0]
    flex_cols = F[:, 1:]
    cpt_team_k = np.clip((team[flex_cols] == team[cpt_col][:, None]).sum(axis=1) + 1, 1, 5)
    sal_left = np.maximum(0.0, CAP_SALARY - sal[F].sum(axis=1))
    sal_band_code = np.where(sal_left <= 400, 0, np.where(sal_left <= 1400, 1, np.where(sal_left <= 2900, 2, 3)))

    k_top = max(1, int(round(top_frac * N)))
    top_idx_all = np.empty((k_top, S), dtype=np.int32)
    win_row_cnt = np.zeros(m, dtype=np.float64)
    win_split_cnt = np.zeros(6, dtype=np.float64)
    win_sband_cnt = np.zeros(4, dtype=np.float64)

    for s0 in range(0, S, chunk):
        s1 = min(S, s0 + chunk)
        p = np.asarray(pts[:, s0:s1], dtype=np.float64)
        fs = p[F[:, 0]].copy()
        for col in range(1, C):
            fs += p[F[:, col]]
        top_idx = np.argpartition(fs, N - k_top, axis=0)[N - k_top:, :]
        top_idx_all[:, s0:s1] = top_idx.astype(np.int32)
        flat = top_idx.ravel()
        win_row_cnt += np.bincount(F[flat].ravel(), minlength=m)
        win_split_cnt += np.bincount(cpt_team_k[flat], minlength=6)
        win_sband_cnt += np.bincount(sal_band_code[flat], minlength=4)

    tot_win = float(S * k_top)
    win_share_pct = win_row_cnt / tot_win * 100.0
    win_edge_pp = win_share_pct - field_own_pct
    top1_mult = np.where(field_counts >= 20, win_share_pct / np.maximum(field_own_pct, 0.1), np.nan)

    return {
        "F": F,
        "F_bin": F_bin,
        "cpt_col": cpt_col,
        "cpt_team_k": cpt_team_k,
        "sal_left": sal_left,
        "sal_band_code": sal_band_code,
        "field_counts": field_counts,
        "field_own_pct": field_own_pct,
        "co_occ_pct": co_occ_pct,
        "top_idx_all": top_idx_all,
        "k_top": k_top,
        "tot_win": tot_win,
        "win_share_pct": win_share_pct,
        "win_edge_pp": win_edge_pp,
        "top1_mult": top1_mult,
        "win_split_pct": win_split_cnt / tot_win * 100.0,
        "field_split_pct": np.bincount(cpt_team_k, minlength=6) / N * 100.0,
        "win_sband_pct": win_sband_cnt / tot_win * 100.0,
        "field_sband_pct": np.bincount(sal_band_code, minlength=4) / N * 100.0,
    }


def detect_cash_cpts(df: pd.DataFrame, base: dict, override_name: str | None = None) -> tuple[int, list[dict]]:
    cpt_mask = (df["is_active"].to_numpy(bool)
                & (df["roster_role"].to_numpy(object) == "CPT")
                & (_num_col(df, "final_projection") >= 10.0)
                & (~df["position"].isin(list(opt.DEFENSE_POSITION_LABELS)).to_numpy()))
    cpts = np.where(cpt_mask)[0]
    if len(cpts) == 0:
        raise SystemExit("No active startable CPT rows found in Showdown projections.")

    proj = _num_col(df, "final_projection")
    p10 = _num_col(df, "eff_p10")
    p90 = _num_col(df, "eff_p90")
    rs = _num_col(df, "eff_role_security")
    fld_own = base["field_own_pct"]
    win_sh = base["win_share_pct"]

    flex_of = {
        str(df["player_id"].iat[i]): i
        for i in np.where(df["roster_role"].to_numpy(object) == "FLEX")[0]
    }
    score = (0.35 * _zscore(proj, cpt_mask)
             + 0.35 * _zscore(fld_own, cpt_mask)
             + 0.15 * _zscore(p10, cpt_mask)
             + 0.15 * _zscore(rs, cpt_mask))

    board = []
    for i in cpts:
        pid = str(df["player_id"].iat[i])
        fi = flex_of.get(pid)
        flex_o = float(fld_own[fi]) if fi is not None else 0.0
        t1x = float(win_sh[i] / max(fld_own[i], 0.1)) if fld_own[i] >= 0.5 else 1.0
        board.append({
            "idx": int(i),
            "flex_idx": (int(fi) if fi is not None else None),
            "player_id": pid,
            "player_name": str(df["player_name"].iat[i]),
            "position": str(df["position"].iat[i]),
            "team": str(df["team"].iat[i]),
            "salary": int(df["salary"].iat[i]),
            "proj": round(float(proj[i]), 2),
            "p10": round(float(p10[i]), 1),
            "p90": round(float(p90[i]), 1),
            "cpt_own_pct": round(float(fld_own[i]), 1),
            "flex_own_pct": round(flex_o, 1),
            "total_own_pct": round(float(fld_own[i]) + flex_o, 1),
            "cpt_win_share_pct": round(float(win_sh[i]), 1),
            "cpt_top1_mult": round(t1x, 2),
            "cash_cpt_score": round(float(score[i]), 2),
        })
    board.sort(key=lambda r: -r["cash_cpt_score"])
    cash_idx = board[0]["idx"]
    if override_name:
        needle = override_name.strip().lower()
        matches = [r["idx"] for r in board if needle in r["player_name"].lower()]
        if not matches:
            raise SystemExit(f"--cash-cpt {override_name!r} did not match any active CPT.")
        cash_idx = matches[0]
    return cash_idx, board


def analyze_for_cash_cpt(df: pd.DataFrame, base: dict, pts_search: np.ndarray, pts_eval: np.ndarray,
                         cash_cpt_idx: int, *, bust_pct: float = 25.0) -> dict:
    F = base["F"]
    m = len(df)
    top_idx_all = base["top_idx_all"]
    k_top = base["k_top"]

    sc_s = pts_search[cash_cpt_idx].astype(np.float64)
    bust_cut_s = float(np.percentile(sc_s, bust_pct))
    bust_mask_s = sc_s <= bust_cut_s
    n_bust_s = int(bust_mask_s.sum())

    sc_e = pts_eval[cash_cpt_idx].astype(np.float64)
    bust_mask_e = sc_e <= float(np.percentile(sc_e, bust_pct))

    b_flat = top_idx_all[:, bust_mask_s].ravel()
    bust_row_cnt = np.bincount(F[b_flat].ravel(), minlength=m).astype(np.float64)
    tot_bust = float(max(n_bust_s * k_top, 1))
    bust_win_share_pct = bust_row_cnt / tot_bust * 100.0
    bust_gain_pp = bust_win_share_pct - base["win_share_pct"]

    return {
        **base,
        "bust_pct": float(bust_pct),
        "cpt_bust_cutoff": bust_cut_s,
        "cpt_sim_mean": float(sc_s.mean()),
        "cpt_sim_median": float(np.median(sc_s)),
        "bust_mask_search": bust_mask_s,
        "bust_mask_eval": bust_mask_e,
        "n_bust_sims": n_bust_s,
        "bust_win_share_pct": bust_win_share_pct,
        "bust_gain_pp": bust_gain_pp,
    }


# ---------------------------------------------------------------------------
# Showdown 6-Man PuLP ILP Solver
# ---------------------------------------------------------------------------

def solve_showdown_ilp(df: pd.DataFrame, weights: np.ndarray, *,
                       min_salary: int = 0, max_salary: int = CAP_SALARY,
                       lock_rows: list[int] | None = None,
                       exclude_rows: list[int] | None = None,
                       exclude_pids: set[str] | None = None,
                       require_cpt_qb: bool = True,
                       exclude_dst_cpt: bool = True,
                       exclude_skill_vs_opp_dst: bool = True,
                       exact_cpt_team_count: int | None = None,
                       min_flex_proj: float = 3.0,
                       prior_lineups: list[set[int]] | None = None,
                       max_shared_prior: int | None = None) -> list[int] | None:
    active = np.where(df["is_active"].to_numpy(bool))[0]
    lock = set(lock_rows or [])
    excl = set(exclude_rows or [])
    excl_p = set(exclude_pids or set())
    if lock & excl:
        return None

    pid = df["player_id"].astype(str).to_numpy()
    role = df["roster_role"].astype(str).to_numpy()
    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    sal = _num_col(df, "salary")
    proj = _num_col(df, "final_projection")
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    elig = []
    for i in active:
        ii = int(i)
        if ii in excl or (pid[ii] in excl_p and ii not in lock):
            continue
        if ii not in lock:
            if exclude_dst_cpt and role[ii] == "CPT" and pos[ii] in def_labels:
                continue
            if role[ii] == "FLEX" and min_flex_proj > 0 and proj[ii] < min_flex_proj:
                continue
        elig.append(ii)
    if not lock.issubset(set(elig)):
        return None

    prob = pulp.LpProblem("sd_blueprint_ilp", pulp.LpMaximize)
    x = {i: pulp.LpVariable(f"x_{i}", cat="Binary") for i in elig}
    prob += pulp.lpSum(float(weights[i]) * x[i] for i in elig)

    cpts = [i for i in elig if role[i] == "CPT"]
    flexs = [i for i in elig if role[i] == "FLEX"]
    prob += pulp.lpSum(x[i] for i in cpts) == 1
    prob += pulp.lpSum(x[i] for i in flexs) == 5
    prob += pulp.lpSum(float(sal[i]) * x[i] for i in elig) <= float(max_salary)
    if min_salary > 0:
        prob += pulp.lpSum(float(sal[i]) * x[i] for i in elig) >= float(min_salary)

    for i in lock:
        prob += x[i] == 1

    # Mutual exclusivity per player_id (cannot play both CPT & FLEX)
    by_pid: dict[str, list[int]] = {}
    for i in elig:
        by_pid.setdefault(pid[i], []).append(i)
    for rows_p in by_pid.values():
        if len(rows_p) > 1:
            prob += pulp.lpSum(x[i] for i in rows_p) <= 1

    # Both teams must be represented (>= 1 each)
    teams_present = sorted({team[i] for i in elig})
    if len(teams_present) != 2:
        return None
    for t in teams_present:
        t_rows = [i for i in elig if team[i] == t]
        prob += pulp.lpSum(x[i] for i in t_rows) >= 1

    # WR/TE captain requires own-team QB in FLEX
    if require_cpt_qb:
        for c in cpts:
            if pos[c] in ("WR", "TE"):
                qbs_f = [f for f in flexs if team[f] == team[c] and pos[f] == "QB"]
                if not qbs_f:
                    prob += x[c] == 0
                else:
                    prob += x[c] <= pulp.lpSum(x[f] for f in qbs_f)

    # No skill player vs opposing DST
    if exclude_skill_vs_opp_dst:
        for d in elig:
            if pos[d] in def_labels:
                opp_t = teams_present[1] if team[d] == teams_present[0] else teams_present[0]
                for s in elig:
                    if team[s] == opp_t and pos[s] not in def_labels:
                        prob += x[d] + x[s] <= 1

    # Optional exact CPT-team split (e.g. 3 for 3-3, 4 for 4-2 CPT-heavy)
    if exact_cpt_team_count is not None:
        t_a, t_b = teams_present
        c_a = pulp.lpSum(x[i] for i in cpts if team[i] == t_a)
        c_b = pulp.lpSum(x[i] for i in cpts if team[i] == t_b)
        tot_a = pulp.lpSum(x[i] for i in elig if team[i] == t_a)
        tot_b = pulp.lpSum(x[i] for i in elig if team[i] == t_b)
        k_req = int(exact_cpt_team_count)
        prob += tot_a >= k_req - 6 * (1 - c_a)
        prob += tot_a <= k_req + 6 * (1 - c_a)
        prob += tot_b >= k_req - 6 * (1 - c_b)
        prob += tot_b <= k_req + 6 * (1 - c_b)

    if prior_lineups and max_shared_prior is not None:
        for prev in prior_lineups:
            shared = [i for i in prev if i in x]
            if shared:
                prob += pulp.lpSum(x[i] for i in shared) <= max_shared_prior

    status = prob.solve(pulp.PULP_CBC_CMD(msg=False))
    if pulp.LpStatus[status] != "Optimal":
        return None
    picked = [i for i in elig if pulp.value(x[i]) is not None and pulp.value(x[i]) > 0.5]
    if len(picked) != ROSTER_SIZE:
        return None
    # Put CPT row first, FLEX sorted by descending projection
    cpt_r = [i for i in picked if role[i] == "CPT"]
    flex_r = sorted([i for i in picked if role[i] == "FLEX"], key=lambda i: -proj[i])
    return cpt_r + flex_r


# ---------------------------------------------------------------------------
# Blueprint Sections
# ---------------------------------------------------------------------------

def _score_lineup_list_sd(df: pd.DataFrame, lineups_idxs: list[list[int]], F: np.ndarray,
                          pts: np.ndarray, contest_size: int, field_n: int, workers: int) -> pd.DataFrame:
    m = len(df)
    inc = np.zeros((len(lineups_idxs), m), dtype=np.float32)
    for r, idxs in enumerate(lineups_idxs):
        inc[r, idxs] = 1.0
    met, top1_ind, _ = ss.score_candidates(
        inc, None, pts, contest_size=contest_size, field_n=field_n,
        paid_frac=sss.PAID_FRAC, workers=workers, roster_size=ROSTER_SIZE, field_mat=F,
    )
    met = sss.score_showdown_payout_ev(met, inc, F, pts)
    return met, top1_ind, inc


def build_skeletons_sd(df: pd.DataFrame, xray: dict, cash_cpt_idx: int, n_modal: int = 3) -> list[dict]:
    F = xray["F"]
    N = len(F)
    active = df["is_active"].to_numpy(bool)
    proj = _num_col(df, "final_projection")
    fld_own = xray["field_own_pct"]
    rs = _num_col(df, "eff_role_security")
    startable = active & (proj >= 4.0)

    w_comfort = (proj
                 + 1.0 * _zscore(np.log1p(np.maximum(fld_own, 0.0)), startable)
                 + 0.6 * _zscore(rs, startable))
    s1 = solve_showdown_ilp(df, w_comfort, min_salary=48500, lock_rows=[cash_cpt_idx])
    if s1 is None:
        s1 = solve_showdown_ilp(df, w_comfort, min_salary=45000, lock_rows=[cash_cpt_idx])

    skeletons = []
    if s1 is not None:
        c_rows = np.where(F[:, 0] == cash_cpt_idx)[0]
        skeletons.append({
            "label": f"Cash / Comfort Build ({df['player_name'].iat[cash_cpt_idx]} CPT)",
            "kind": "cash_comfort_ilp",
            "cpt_idx": int(cash_cpt_idx),
            "field_lane_pct": round(float(len(c_rows) / N * 100.0), 1),
            "row_indices": s1,
        })

    cpt_counts = np.bincount(F[:, 0], minlength=len(df))
    seen = [set(s["row_indices"]) for s in skeletons]
    z_proj = _zscore(proj, startable)
    added = 0
    for c_i in np.argsort(-cpt_counts):
        if added >= n_modal or cpt_counts[c_i] < max(30, int(0.03 * N)):
            break
        c_rows = np.where(F[:, 0] == c_i)[0]
        cond_p = xray["F_bin"][c_rows].mean(axis=0)
        w_modal = np.log(np.maximum(cond_p, 1e-4)) + 0.18 * z_proj
        picked = solve_showdown_ilp(
            df, w_modal, min_salary=48000, lock_rows=[int(c_i)],
            exclude_dst_cpt=False, prior_lineups=seen, max_shared_prior=5,
        )
        if picked is None:
            continue
        seen.append(set(picked))
        added += 1
        lane_pct = len(c_rows) / N * 100.0
        nm = str(df["player_name"].iat[c_i])
        tm = str(df["team"].iat[c_i])
        tag = "Modal Cash-CPT Path" if int(c_i) == int(cash_cpt_idx) else f"Modal CPT Path #{added}"
        skeletons.append({
            "label": f"{tag}: {nm} CPT ({tm}) -- {lane_pct:.1f}% of field",
            "kind": "modal_field_ilp",
            "cpt_idx": int(c_i),
            "field_lane_pct": round(float(lane_pct), 1),
            "row_indices": picked,
        })
    return skeletons


def build_triage_sd(df: pd.DataFrame, xray: dict, cash_cpt_idx: int) -> tuple[list[dict], dict[int, str]]:
    f_own = xray["field_own_pct"]
    w_sh = xray["win_share_pct"]
    w_edge = xray["win_edge_pp"]
    t1m = xray["top1_mult"]
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    rows = []
    tags: dict[int, str] = {}
    for i in np.where(df["is_active"].to_numpy(bool))[0]:
        ii = int(i)
        role = str(df["roster_role"].iat[ii])
        pos = str(df["position"].iat[ii])
        sal = int(df["salary"].iat[ii])
        rs = float(df["eff_role_security"].iat[ii])
        mult = float(t1m[ii]) if np.isfinite(t1m[ii]) else 1.0
        edge = float(w_edge[ii])
        min_own = 7.0 if role == "CPT" else 18.0
        is_cheap_enabler = (role == "FLEX") and (sal <= 3800 or pos in ("K",) or pos in def_labels)

        if ii == cash_cpt_idx:
            verdict = "CASH CPT (FORK)"
        elif f_own[ii] < min_own:
            verdict = "LOW-OWN PIECE"
        elif mult >= 1.03 and rs >= 68.0:
            verdict = "GOOD CHALK (KEEP)"
        elif mult >= 1.03 and rs < 68.0:
            verdict = "BOOM-BUST CHALK (GPP)"
        elif is_cheap_enabler and mult < 0.94:
            verdict = "ENABLER (DUP TRAP)"
        elif mult < 0.94 or edge <= -2.0:
            verdict = "OVEROWNED LEAK (PIVOT)"
        else:
            verdict = "NEUTRAL CHALK"
        tags[ii] = verdict

        if ii == cash_cpt_idx or f_own[ii] >= min_own:
            rows.append({
                "idx": ii,
                "player_id": str(df["player_id"].iat[ii]),
                "player_name": str(df["player_name"].iat[ii]),
                "roster_role": role,
                "position": pos,
                "team": str(df["team"].iat[ii]),
                "salary": sal,
                "proj": round(float(df["final_projection"].iat[ii]), 2),
                "field_own_pct": round(float(f_own[ii]), 1),
                "win_share_pct": round(float(w_sh[ii]), 1),
                "win_edge_pp": round(edge, 1),
                "top1_mult": round(mult, 2),
                "role_security": round(rs, 1),
                "verdict": verdict,
            })

    rank_ord = {
        "CASH CPT (FORK)": 0, "GOOD CHALK (KEEP)": 1, "BOOM-BUST CHALK (GPP)": 2,
        "ENABLER (DUP TRAP)": 3, "OVEROWNED LEAK (PIVOT)": 4, "NEUTRAL CHALK": 5,
    }
    rows.sort(key=lambda r: (0 if r["roster_role"] == "CPT" else 1, rank_ord.get(r["verdict"], 9), -r["field_own_pct"]))
    return rows, tags


def build_fade_forks_sd(df: pd.DataFrame, xray: dict, triage: list[dict], skel1_idxs: list[int],
                        cash_cpt_idx: int, F: np.ndarray, pts_search: np.ndarray, pts_eval: np.ndarray,
                        contest_size: int, field_n: int, workers: int, n_forks: int = 3) -> list[dict]:
    active = df["is_active"].to_numpy(bool)
    role = df["roster_role"].astype(str).to_numpy()
    pos = df["position"].astype(str).to_numpy()
    proj = _num_col(df, "final_projection")
    p90 = _num_col(df, "eff_p90")
    fld_own = xray["field_own_pct"]
    win_sh = xray["win_share_pct"]
    bust_sh = xray["bust_win_share_pct"]
    startable = active & (proj >= 4.0)
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    cash_cpt_pid = str(df["player_id"].iat[cash_cpt_idx])
    leaks = [r["idx"] for r in triage if r["verdict"] in ("OVEROWNED LEAK (PIVOT)", "ENABLER (DUP TRAP)")]

    cpt_cands = []
    for i in np.where(active & (role == "CPT") & (proj >= 10.0) & (~np.isin(pos, list(def_labels))))[0]:
        if int(i) == int(cash_cpt_idx):
            continue
        sc_c = 0.40 * bust_sh[i] + 0.35 * win_sh[i] + 0.25 * p90[i] + (2.0 if fld_own[i] < 12.0 else 0.0)
        cpt_cands.append((float(sc_c), int(i)))
    cpt_cands.sort(reverse=True)
    target_cpts = [i for _, i in cpt_cands[:7]]

    z_proj = _zscore(proj, startable)
    z_p90 = _zscore(p90, startable)
    z_own = _zscore(np.log1p(np.maximum(fld_own, 0.0)), startable)
    z_bust = _zscore(bust_sh, startable)
    z_win = _zscore(win_sh, startable)

    recipes = [
        ("Balanced Fade (Demote/Keep Open)", 0.40 * z_proj + 0.30 * z_p90 + 0.30 * z_bust - 0.25 * z_own, 47000, 50000, None, set()),
        ("Full Cash-CPT Fade + $ Left",      0.35 * z_proj + 0.35 * z_p90 + 0.30 * z_bust - 0.30 * z_own, 45500, 49200, None, {cash_cpt_pid}),
        ("4-2 CPT-Heavy Script + Fade Leaks",0.35 * z_proj + 0.35 * z_p90 + 0.30 * z_win  - 0.25 * z_own, 46500, 50000, 4, set()),
        ("3-3 Shootout Script + $ Left",     0.35 * z_proj + 0.35 * z_p90 + 0.30 * z_win  - 0.30 * z_own, 46000, 49300, 3, set()),
    ]

    cand_list, cand_meta = [], []
    seen = {tuple(sorted(skel1_idxs))}
    for c_i in target_cpts:
        for rname, w_vec, min_s, max_s, split_k, excl_pids in recipes:
            excl_r = [cash_cpt_idx] + (leaks[:2] if "Leaks" in rname else [])
            picked = solve_showdown_ilp(
                df, w_vec, min_salary=min_s, max_salary=max_s,
                lock_rows=[c_i], exclude_rows=excl_r, exclude_pids=excl_pids,
                exact_cpt_team_count=split_k,
            )
            if picked is None:
                continue
            key = tuple(sorted(picked))
            if key in seen:
                continue
            seen.add(key)
            cand_list.append(picked)
            cand_meta.append({"cpt_idx": c_i, "recipe": rname})

    if not cand_list:
        return []

    met_s, _, _ = _score_lineup_list_sd(df, cand_list, F, pts_search, contest_size, field_n, workers)
    order = np.argsort(-met_s["sim_roi"].to_numpy())
    sel_rows, used_cpts = [], set()
    for r in order:
        ci = cand_meta[r]["cpt_idx"]
        if ci in used_cpts:
            continue
        used_cpts.add(ci)
        sel_rows.append(int(r))
        if len(sel_rows) >= n_forks:
            break

    sel_lu = [cand_list[r] for r in sel_rows]
    met_e, top1_e, inc_sel = _score_lineup_list_sd(df, sel_lu, F, pts_eval, contest_size, field_n, workers)
    ov_sel = _field_overlap_metrics_sd(inc_sel, xray["F_bin"])
    bmask = xray["bust_mask_eval"]
    bust_t1 = (top1_e[:, bmask].mean(axis=1) * 100.0) if np.any(bmask) else met_e["top1_pct"].to_numpy()

    forks = []
    for k_i, r in enumerate(sel_rows):
        idxs = cand_list[r]
        ci = cand_meta[r]["cpt_idx"]
        sal_used = int(df["salary"].iloc[idxs].sum())
        forks.append({
            "cpt_idx": ci,
            "cpt_name": str(df["player_name"].iat[ci]),
            "cpt_pos": str(df["position"].iat[ci]),
            "cpt_team": str(df["team"].iat[ci]),
            "cpt_own_pct": round(float(fld_own[ci]), 1),
            "recipe": cand_meta[r]["recipe"],
            "team_split": _team_split_label(df, idxs),
            "row_indices": idxs,
            "salary": sal_used,
            "salary_left": CAP_SALARY - sal_used,
            "proj_sum": round(float(proj[idxs].sum()), 2),
            "own_sum": round(float(fld_own[idxs].sum()), 1),
            "sim_roi": round(float(met_e["sim_roi"].iat[k_i]), 2),
            "top1_pct": round(float(met_e["top1_pct"].iat[k_i]), 2),
            "bust_top1_pct": round(float(bust_t1[k_i]), 2),
            "cash_pct": round(float(met_e["cash_pct"].iat[k_i]), 2),
            "dup_exp": round(float(met_e["dup_exp"].iat[k_i]), 2),
            "crowd": ov_sel[k_i],
        })
    return forks


def build_two_for_two_flex_swaps(df: pd.DataFrame, xray: dict, skel1_idxs: list[int],
                                 skel1_met: dict, cash_cpt_idx: int, F: np.ndarray,
                                 pts_search: np.ndarray, pts_eval: np.ndarray,
                                 contest_size: int, field_n: int, workers: int,
                                 top_anchors: int = 3) -> list[dict]:
    """2-for-2 FLEX swaps keeping the Cash CPT, explicitly allowing up to $3,000 extra $ left for uniqueness."""
    pid = df["player_id"].astype(str).to_numpy()
    role = df["roster_role"].astype(str).to_numpy()
    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    sal = _num_col(df, "salary")
    proj = _num_col(df, "final_projection")
    p90 = _num_col(df, "eff_p90")
    fld_own = xray["field_own_pct"]
    co_occ = xray["co_occ_pct"]
    win_sh = xray["win_share_pct"]
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    cpt_pos = pos[cash_cpt_idx]
    cpt_team = team[cash_cpt_idx]
    flex_in_s1 = [i for i in skel1_idxs if role[i] == "FLEX"]
    s1_sal = float(sal[skel1_idxs].sum())
    s1_pids = {pid[i] for i in skel1_idxs}

    pairs = []
    for a_i in range(len(flex_in_s1)):
        for b_i in range(a_i + 1, len(flex_in_s1)):
            a, b = flex_in_s1[a_i], flex_in_s1[b_i]
            pairs.append((float(co_occ[a, b]), a, b))
    pairs.sort(reverse=True)

    rep_pool = [
        int(i) for i in np.where(df["is_active"].to_numpy(bool) & (role == "FLEX") & (proj >= 3.5))[0]
        if pid[int(i)] not in s1_pids
    ]

    all_lu, meta = [], []
    used = 0
    for co_ab, a, b in pairs:
        if used >= top_anchors:
            break
        rem4 = [i for i in skel1_idxs if i not in (a, b)]
        rem_sal = s1_sal - sal[a] - sal[b]
        target_pair = sal[a] + sal[b]
        pre = []
        for ic in range(len(rep_pool)):
            c = rep_pool[ic]
            for id_ in range(ic + 1, len(rep_pool)):
                d = rep_pool[id_]
                if pid[c] == pid[d]:
                    continue
                s_cd = sal[c] + sal[d]
                # Allow leaving up to $3,000 more salary on the table for Showdown uniqueness
                if s_cd > target_pair + 400.0 or s_cd < target_pair - 3200.0:
                    continue
                tot_s = rem_sal + s_cd
                if tot_s > CAP_SALARY or tot_s < 44500.0:
                    continue
                lu6 = rem4 + [c, d]
                # Both teams represented
                if len({team[i] for i in lu6}) < 2:
                    continue
                # Preserve WR/TE CPT + own QB legality
                if cpt_pos in ("WR", "TE"):
                    if not any(role[i] == "FLEX" and pos[i] == "QB" and team[i] == cpt_team for i in lu6):
                        continue
                # No skill vs opp DST
                dsts = [i for i in lu6 if pos[i] in def_labels]
                if any(team[s] != team[d_] and pos[s] not in def_labels for d_ in dsts for s in lu6):
                    continue
                co_cd = float(co_occ[c, d])
                sc_cd = (win_sh[c] + win_sh[d]) + 0.35 * (p90[c] + p90[d]) + 0.45 * (proj[c] + proj[d]) - 0.5 * co_cd
                pre.append((sc_cd, c, d, co_cd))
        if not pre:
            continue
        used += 1
        pre.sort(reverse=True)
        for _, c, d, co_cd in pre[:12]:
            lu6 = [cash_cpt_idx] + sorted([i for i in (rem4 + [c, d]) if i != cash_cpt_idx], key=lambda i: -proj[i])
            all_lu.append(lu6)
            meta.append({"out_pair": (a, b), "in_pair": (c, d), "out_co": co_ab, "in_co": co_cd})

    if not all_lu:
        return []

    met_s, _, _ = _score_lineup_list_sd(df, all_lu, F, pts_search, contest_size, field_n, workers)
    by_anc: dict[tuple[int, int], list[tuple[float, int]]] = {}
    for r, smeta in enumerate(meta):
        by_anc.setdefault(smeta["out_pair"], []).append((float(met_s["sim_roi"].iat[r]), r))

    picked_rs = []
    for _, items in by_anc.items():
        items.sort(reverse=True)
        picked_rs.extend(r for _, r in items[:2])

    sel_lu = [all_lu[r] for r in picked_rs]
    met_e, _, inc_sel = _score_lineup_list_sd(df, sel_lu, F, pts_eval, contest_size, field_n, workers)
    ov_sel = _field_overlap_metrics_sd(inc_sel, xray["F_bin"])

    grouped: dict[tuple[int, int], list[dict]] = {}
    for k_i, r in enumerate(picked_rs):
        smeta = meta[r]
        a, b = smeta["out_pair"]
        c, d = smeta["in_pair"]
        tot_s = int(df["salary"].iloc[all_lu[r]].sum())
        rec = {
            "out_a": f"{df['player_name'].iat[a]} ({pos[a]} {team[a]} ${int(sal[a]):,}, {fld_own[a]:.1f}%)",
            "out_b": f"{df['player_name'].iat[b]} ({pos[b]} {team[b]} ${int(sal[b]):,}, {fld_own[b]:.1f}%)",
            "in_c": f"{df['player_name'].iat[c]} ({pos[c]} {team[c]} ${int(sal[c]):,}, {fld_own[c]:.1f}%)",
            "in_d": f"{df['player_name'].iat[d]} ({pos[d]} {team[d]} ${int(sal[d]):,}, {fld_own[d]:.1f}%)",
            "out_co_occ_pct": round(smeta["out_co"], 1),
            "in_co_occ_pct": round(smeta["in_co"], 1),
            "salary_left": CAP_SALARY - tot_s,
            "proj_delta": round(float((proj[c] + proj[d]) - (proj[a] + proj[b])), 2),
            "sim_roi": round(float(met_e["sim_roi"].iat[k_i]), 2),
            "sim_roi_delta": round(float(met_e["sim_roi"].iat[k_i] - skel1_met["sim_roi"]), 2),
            "top1_pct": round(float(met_e["top1_pct"].iat[k_i]), 2),
            "dup_exp": round(float(met_e["dup_exp"].iat[k_i]), 2),
            "crowd": ov_sel[k_i],
        }
        grouped.setdefault((a, b), []).append(rec)

    out = []
    for _, items in grouped.items():
        items.sort(key=lambda x: -x["sim_roi"])
        out.append({
            "anchor_out": (items[0]["out_a"], items[0]["out_b"]),
            "out_co_occ_pct": items[0]["out_co_occ_pct"],
            "best_swaps": items[:2],
        })
    return out


def build_bust_board_sd(df: pd.DataFrame, xray: dict, cash_cpt_idx: int) -> dict:
    active = np.where(df["is_active"].to_numpy(bool))[0]
    role = df["roster_role"].astype(str).to_numpy()
    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    c_team = team[cash_cpt_idx]
    c_pid = str(df["player_id"].iat[cash_cpt_idx])
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    alt_cpts, flex_spikes = [], []
    for i in active:
        ii = int(i)
        if str(df["player_id"].iat[ii]) == c_pid or xray["field_own_pct"][ii] < 0.8:
            continue
        tm = team[ii]
        p = pos[ii]
        if tm == c_team and p == "RB":
            angle = "Same-Team RB (TD steals)"
        elif tm == c_team and p in ("WR", "TE"):
            angle = "Same-Team Pass Pivot"
        elif tm == c_team and p in ("K",):
            angle = "Same-Team K (Stalled drives)"
        elif tm != c_team and p in def_labels:
            angle = "Opp DST (Cash-CPT Shutdown)"
        elif tm != c_team:
            angle = "Opp Team Script Spike"
        else:
            angle = "Alt Script Pivot"
        row = {
            "player_name": str(df["player_name"].iat[ii]),
            "roster_role": role[ii],
            "position": p,
            "team": tm,
            "salary": int(df["salary"].iat[ii]),
            "field_own_pct": round(float(xray["field_own_pct"][ii]), 1),
            "win_share_pct": round(float(xray["win_share_pct"][ii]), 1),
            "bust_win_share_pct": round(float(xray["bust_win_share_pct"][ii]), 1),
            "bust_gain_pp": round(float(xray["bust_gain_pp"][ii]), 2),
            "angle": angle,
        }
        if role[ii] == "CPT":
            alt_cpts.append(row)
        else:
            flex_spikes.append(row)

    alt_cpts.sort(key=lambda r: -r["bust_gain_pp"])
    flex_spikes.sort(key=lambda r: -r["bust_gain_pp"])
    return {
        "cash_cpt_name": str(df["player_name"].iat[cash_cpt_idx]),
        "bust_pct": round(xray["bust_pct"], 1),
        "cash_cpt_bust_cutoff_pts": round(xray["cpt_bust_cutoff"], 2),
        "cash_cpt_sim_mean": round(xray["cpt_sim_mean"], 2),
        "top_pivot_cpts": alt_cpts[:6],
        "top_flex_beneficiaries": flex_spikes[:8],
    }


def build_sweet_spots_sd(df: pd.DataFrame, base: dict) -> dict:
    # 1. Team splits (CPT-team count k = 1..5)
    split_labels = {5: "5-1 (CPT Heavy)", 4: "4-2 (CPT Heavy)", 3: "3-3 (Balanced)",
                    2: "2-4 (Opp Heavy)", 1: "1-5 (Opp Onslaught)"}
    splits = []
    for k in (5, 4, 3, 2, 1):
        fp_s = float(base["field_split_pct"][k])
        ws_s = float(base["win_split_pct"][k])
        edge = round(ws_s - fp_s, 1)
        splits.append({
            "bucket": split_labels[k],
            "field_share_pct": round(fp_s, 1),
            "win_share_pct": round(ws_s, 1),
            "edge_pp": edge,
            "signal": "UNDEROWNED EDGE" if edge >= 2.0 else ("OVERCROWDED" if edge <= -2.0 else ""),
        })

    # 2. Salary-left bands
    sb_labels = ["$0-$400", "$500-$1,400", "$1,500-$2,900", "$3,000+"]
    sal_bands = []
    for b in range(4):
        fp_s = float(base["field_sband_pct"][b])
        ws_s = float(base["win_sband_pct"][b])
        edge = round(ws_s - fp_s, 1)
        sal_bands.append({
            "bucket": sb_labels[b],
            "field_share_pct": round(fp_s, 1),
            "win_share_pct": round(ws_s, 1),
            "edge_pp": edge,
            "signal": "UNDEROWNED EDGE" if edge >= 2.0 else ("OVERCROWDED" if edge <= -2.0 else ""),
        })

    # 3. CPT positions
    pos = df["position"].astype(str).to_numpy()
    role = df["roster_role"].astype(str).to_numpy()
    def_labels = set(opt.DEFENSE_POSITION_LABELS)
    norm_pos = np.where(np.isin(pos, list(def_labels)), "DST", pos)
    cpt_pos_rows = []
    for p in ("QB", "WR", "RB", "TE", "K", "DST"):
        m = (role == "CPT") & (norm_pos == p) & df["is_active"].to_numpy(bool)
        if not np.any(m):
            continue
        fp_s = float(base["field_own_pct"][m].sum())
        ws_s = float(base["win_share_pct"][m].sum())
        edge = round(ws_s - fp_s, 1)
        cpt_pos_rows.append({
            "bucket": f"{p} CPT",
            "field_share_pct": round(fp_s, 1),
            "win_share_pct": round(ws_s, 1),
            "edge_pp": edge,
            "signal": "UNDEROWNED EDGE" if edge >= 2.5 else ("OVERCROWDED" if edge <= -2.5 else ""),
        })

    return {"team_splits": splits, "salary_left_bands": sal_bands, "cpt_positions": cpt_pos_rows}


def build_lane_rec_sd(df: pd.DataFrame, cash_cpt_idx: int, skeletons: list[dict],
                      forks: list[dict], swaps: list[dict]) -> dict:
    nm = str(df["player_name"].iat[cash_cpt_idx])
    s1 = skeletons[0]["sim_metrics"] if skeletons else {"sim_roi": 0.0, "top1_pct": 0.0}
    best_a = forks[0] if forks else None
    all_b = [sw for blk in swaps for sw in blk.get("best_swaps", [])]
    best_b = max(all_b, key=lambda x: x["sim_roi"]) if all_b else None

    a_roi = float(best_a["sim_roi"]) if best_a else -999.0
    b_roi = float(best_b["sim_roi"]) if best_b else -999.0
    c_roi = float(s1["sim_roi"])

    if best_a and a_roi >= b_roi + 12.0:
        lane = "LANE_A"
        headline = f"FADE {nm.upper()} AT CPT (Lane A)"
        hint = f"Exclude {nm}:CPT (keep FLEX open or full fade) or target {best_a['cpt_name']} CPT ({best_a['team_split']}, ${best_a['salary_left']:,} left)."
    elif best_b and b_roi >= a_roi + 12.0:
        lane = "LANE_B"
        headline = f"KEEP {nm.upper()} CPT, BREAK DUPLICATION (Lane B)"
        hint = f"Lock {nm}:CPT, leave ${best_b['salary_left']:,} salary on the table, and swap off chalk FLEX enablers."
    else:
        lane = "SPLIT"
        headline = "CLOSE CALL -- COMPETE BOTH LANES IN SIM ENGINE"
        hint = "Exclude Overowned Leaks/Enablers only (leave CPT open and min-salary $0) so Sim Engine competes both lanes."

    return {
        "recommended_lane": lane,
        "headline": headline,
        "reason": f"Best Fade ({a_roi:+.1f}% OOS ROI) vs. Best Keep-CPT Swap ({b_roi:+.1f}% OOS ROI) vs. Cash Skeleton ({c_roi:+.1f}% OOS ROI).",
        "action_hint": hint,
        "cash_oos_roi": round(c_roi, 2),
        "best_lane_a_oos_roi": (round(a_roi, 2) if best_a else None),
        "best_lane_b_oos_roi": (round(b_roi, 2) if best_b else None),
    }


def _roster_records_sd(df: pd.DataFrame, row_idxs: list[int], xray: dict, tags: dict[int, str]) -> list[dict]:
    out = []
    flex_n = 0
    for i in row_idxs:
        r = str(df["roster_role"].iat[i])
        slot = "CPT" if r == "CPT" else f"FLEX{(flex_n := flex_n + 1)}"
        out.append({
            "roster_slot": slot,
            "roster_role": r,
            "player_id": str(df["player_id"].iat[i]),
            "player_name": str(df["player_name"].iat[i]),
            "position": str(df["position"].iat[i]),
            "team": str(df["team"].iat[i]),
            "salary": int(df["salary"].iat[i]),
            "final_projection": round(float(df["final_projection"].iat[i]), 2),
            "field_own": round(float(xray["field_own_pct"][i]), 1),
            "win_share": round(float(xray["win_share_pct"][i]), 1),
            "rs": round(float(df["eff_role_security"].iat[i]), 0),
            "tag": tags.get(i, ""),
        })
    return out


def _print_report_sd(slate_id: str, df: pd.DataFrame, view: dict, cpt_board: list[dict],
                     sweet_spots: dict, timings: dict):
    bar = "=" * 98
    sub = "-" * 98
    rec = view["lane_recommendation"]
    xray = view["xray"]
    print(f"\n{bar}")
    print(f" NFL SHOWDOWN SE GPP FIELD BLUEPRINT | DK | {slate_id} | Split-Sample OOS Eval")
    print(f"{bar}")
    print(f" RECOMMENDED LANE: {rec['recommended_lane']} -- {rec['headline']}")
    print(f"   Why : {rec['reason']}")
    print(f"   Do  : {rec['action_hint']}")
    print(f"{bar}")

    print("\n[0] CASH CPT GRAVITY BOARD")
    print(f"  {'CPT Player':<22} {'Pos':<4} {'Tm':<4} {'Sal':>7} {'Proj':>6} {'CPT%':>6} {'FLX%':>6} {'Tot%':>6} {'WinSh%':>7} {'T1x':>5} {'Score':>6}")
    for r in cpt_board[:7]:
        star = " *" if r["idx"] == view["cash_cpt_idx"] else "  "
        print(f"{star}{r['player_name']:<22} {r['position']:<4} {r['team']:<4} ${r['salary']:>6,} "
              f"{r['proj']:>6.2f} {r['cpt_own_pct']:>5.1f}% {r['flex_own_pct']:>5.1f}% {r['total_own_pct']:>5.1f}% "
              f"{r['cpt_win_share_pct']:>6.1f}% {r['cpt_top1_mult']:>5.2f} {r['cash_cpt_score']:>+6.2f}")

    print(f"\n{sub}\n[1] CHALK 6-MAN SKELETONS (OOS Showdown SE GPP Sims)\n{sub}")
    for k, sk in enumerate(view["skeletons"], start=1):
        m, cr = sk["sim_metrics"], sk["crowd"]
        print(f"\n  SKELETON #{k}: {sk['label']} | {sk['team_split']}")
        print(f"  Sal ${m['salary']:,} (${m['salary_left']:,} left) | Proj {m['proj_sum']:.1f} | Own {m['own_sum']:.1f}% | "
              f"OOS ROI {m['sim_roi']:+.1f}% | Top-1% {m['top1_pct']:.2f}% | Cash {m['cash_pct']:.1f}% | "
              f"Dups {m['dup_exp']:.2f} | Fld>=5/6 {cr['pct_field_ge5']:.2f}%")
        for r in _roster_records_sd(df, sk["row_indices"], xray, view["triage_tags"]):
            print(f"    {r['roster_slot']:<5} {r['player_name']:<22} {r['position']:<4} {r['team']:<4} "
                  f"${r['salary']:>6,} {r['final_projection']:>6.2f}  Fld {r['field_own']:>5.1f}%  Win {r['win_share']:>5.1f}%  {r['tag']}")

    print(f"\n{sub}\n[2] CPT & FLEX CHALK TRIAGE\n{sub}")
    print(f"  {'Role':<5} {'Verdict':<22} {'Player':<22} {'Pos':<4} {'Tm':<4} {'Sal':>7} {'Fld%':>6} {'WinSh%':>7} {'Edge':>6} {'T1x':>5}")
    for r in view["triage"][:22]:
        print(f"  {r['roster_role']:<5} {r['verdict']:<22} {r['player_name']:<22} {r['position']:<4} {r['team']:<4} "
              f"${r['salary']:>6,} {r['field_own_pct']:>5.1f}% {r['win_share_pct']:>6.1f}% {r['win_edge_pp']:>+5.1f} {r['top1_mult']:>5.2f}")

    print(f"\n{sub}\n[3A] LANE A -- FADE CASH CPT FORKS (OOS Verified)\n{sub}")
    for k, fk in enumerate(view["forks"], start=1):
        cr = fk["crowd"]
        print(f"  FORK #{k}: {fk['cpt_name']} CPT ({fk['cpt_pos']} {fk['cpt_team']}, {fk['cpt_own_pct']:.1f}%) | "
              f"{fk['team_split']} | ${fk['salary_left']:,} left | [{fk['recipe']}]")
        print(f"    OOS ROI {fk['sim_roi']:+.1f}% | Top-1% {fk['top1_pct']:.2f}% | Bust Top-1% {fk['bust_top1_pct']:.2f}% | "
              f"Dups {fk['dup_exp']:.2f} | Fld>=5/6 {cr['pct_field_ge5']:.2f}%")

    print(f"\n{sub}\n[3B] LANE B -- KEEP CASH CPT, 2-FOR-2 FLEX SWAPS ($ Left Uniqueness)\n{sub}")
    for blk in view["two_for_twos"]:
        print(f"  BREAK FLEX PAIR ({blk['out_co_occ_pct']:.1f}% co-own): {blk['anchor_out'][0]} + {blk['anchor_out'][1]}")
        for sw in blk["best_swaps"]:
            print(f"    IN: {sw['in_c']} + {sw['in_d']} | ${sw['salary_left']:,} left | "
                  f"OOS ROI {sw['sim_roi']:+.1f}% ({sw['sim_roi_delta']:+.1f}) | Dups {sw['dup_exp']:.2f}")

    print(f"\n{sub}\n[4] SHOWDOWN SWEET SPOTS & DEAD ZONES\n{sub}")
    for sec_title, rows in (("Team Splits", sweet_spots["team_splits"]),
                            ("Salary-Left Bands", sweet_spots["salary_left_bands"]),
                            ("CPT Positions", sweet_spots["cpt_positions"])):
        print(f"  {sec_title}:")
        for r in rows:
            sig = f"  <-- {r['signal']}" if r["signal"] else ""
            print(f"    {r['bucket']:<22} Fld {r['field_share_pct']:>5.1f}% | Win {r['win_share_pct']:>5.1f}% | {r['edge_pp']:>+5.1f}pp{sig}")
    print(f"\n{bar}\n Timings (s): {timings}\n{bar}\n")


def run(site: str, slate_id: str, *, cash_cpt: str | None = None, bust_pct: float = 25.0,
        alt_cash_cpts: int | None = None, n_sims: int = 4000, field_n: int = 6000,
        contest_size: int = 6000, seed: int = sm.DEFAULT_SEED, field_cache_dir: str | None = None,
        workers: int = 4, out_json: str | None = None) -> dict:
    if site != "dk":
        raise SystemExit("field_blueprint_showdown.py supports DK Showdown only (--site dk).")
    t_all = time.time()
    timings = {}

    fp = opt.load_showdown_pool(site, slate_id).reset_index(drop=True)
    cs = _load_cheat_sheet(site, slate_id)

    t0 = time.time()
    F, finfo = sfs.build_field_sd(fp, field_n, seed + 2, cache_dir=field_cache_dir)
    timings["field"] = round(time.time() - t0, 2)

    t0 = time.time()
    variance = sm.load_variance()
    pts_search, _ = sjs.simulate_joint_showdown(fp, variance, sim_joint.JointParams(), n_sims=n_sims, seed=seed + 1)
    pts_eval, _ = sjs.simulate_joint_showdown(fp, variance, sim_joint.JointParams(), n_sims=n_sims, seed=seed + 101)
    timings["sims_2x"] = round(time.time() - t0, 2)

    t0 = time.time()
    df = _attach_context_sd(fp, cs, pts_search)
    base = build_field_base_sd(df, F, pts_search)
    cash_cpt_idx, cpt_board = detect_cash_cpts(df, base, override_name=cash_cpt)
    sweet_spots = build_sweet_spots_sd(df, base)
    timings["xray_base"] = round(time.time() - t0, 2)

    t0 = time.time()
    n_views = alt_cash_cpts if alt_cash_cpts is not None else (2 if out_json else 1)
    target_cpts = [cash_cpt_idx]
    for r in cpt_board:
        if len(target_cpts) >= max(1, int(n_views)):
            break
        if r["idx"] not in target_cpts:
            target_cpts.append(r["idx"])

    views = {}
    proj = _num_col(df, "final_projection")
    fld_own = base["field_own_pct"]
    for ci in target_cpts:
        xray = analyze_for_cash_cpt(df, base, pts_search, pts_eval, ci, bust_pct=bust_pct)
        skeletons = build_skeletons_sd(df, xray, ci, n_modal=3)
        sk_lu = [sk["row_indices"] for sk in skeletons]
        sk_met, _, inc_sk = _score_lineup_list_sd(df, sk_lu, F, pts_eval, contest_size, field_n, workers)
        sk_ov = _field_overlap_metrics_sd(inc_sk, xray["F_bin"])
        for r, sk in enumerate(skeletons):
            idxs = sk["row_indices"]
            s_used = int(df["salary"].iloc[idxs].sum())
            sk["team_split"] = _team_split_label(df, idxs)
            sk["sim_metrics"] = {
                "salary": s_used, "salary_left": CAP_SALARY - s_used,
                "proj_sum": round(float(proj[idxs].sum()), 2),
                "own_sum": round(float(fld_own[idxs].sum()), 1),
                "sim_roi": round(float(sk_met["sim_roi"].iat[r]), 2),
                "top1_pct": round(float(sk_met["top1_pct"].iat[r]), 2),
                "cash_pct": round(float(sk_met["cash_pct"].iat[r]), 2),
                "dup_exp": round(float(sk_met["dup_exp"].iat[r]), 2),
            }
            sk["crowd"] = sk_ov[r]

        triage, triage_tags = build_triage_sd(df, xray, ci)
        s1_idxs = skeletons[0]["row_indices"]
        s1_met = skeletons[0]["sim_metrics"]
        forks = build_fade_forks_sd(df, xray, triage, s1_idxs, ci, F, pts_search, pts_eval, contest_size, field_n, workers)
        swaps = build_two_for_two_flex_swaps(df, xray, s1_idxs, s1_met, ci, F, pts_search, pts_eval, contest_size, field_n, workers)
        bust_board = build_bust_board_sd(df, xray, ci)
        lane_rec = build_lane_rec_sd(df, ci, skeletons, forks, swaps)
        sel_cpt = cpt_board[[r["idx"] for r in cpt_board].index(ci)]
        views[ci] = {
            "cash_cpt_idx": ci, "selected_cash_cpt": sel_cpt, "xray": xray,
            "skeletons": skeletons, "triage": triage, "triage_tags": triage_tags,
            "forks": forks, "two_for_twos": swaps, "bust_board": bust_board,
            "lane_recommendation": lane_rec,
        }
    timings["views"] = round(time.time() - t0, 2)
    timings["total"] = round(time.time() - t_all, 2)

    primary = views[cash_cpt_idx]
    _print_report_sd(slate_id, df, primary, cpt_board, sweet_spots, timings)

    def _ser(v):
        xr, tg = v["xray"], v["triage_tags"]
        return {
            "selected_cash_cpt": v["selected_cash_cpt"],
            "lane_recommendation": v["lane_recommendation"],
            "chalk_skeletons": [
                {**{k: val for k, val in sk.items() if k != "row_indices"},
                 "roster": _roster_records_sd(df, sk["row_indices"], xr, tg)}
                for sk in v["skeletons"]
            ],
            "chalk_triage": v["triage"],
            "pivot_lane_a_cash_cpt_fades": [
                {**{k: val for k, val in fk.items() if k != "row_indices"},
                 "roster": _roster_records_sd(df, fk["row_indices"], xr, tg)}
                for fk in v["forks"]
            ],
            "pivot_lane_b_two_for_two": v["two_for_twos"],
            "pivot_lane_c_cash_cpt_bust": v["bust_board"],
        }

    primary_ser = _ser(primary)
    views_by_id = {str(df["player_id"].iat[ci]): _ser(v) for ci, v in views.items()}
    payload = _json_clean({
        "schema_version": "showdown_v1",
        "format": "showdown",
        "site": site,
        "slate_id": slate_id,
        "contest_size": contest_size,
        "n_sims": n_sims,
        "eval_mode": "split_sample_oos",
        "field_n": field_n,
        "field_cache": finfo.get("cache", "n/a"),
        "cash_cpt_board": cpt_board[:8],
        "default_cash_cpt_id": str(df["player_id"].iat[cash_cpt_idx]),
        **primary_ser,
        "sweet_spots": sweet_spots,
        "views_by_cash_cpt": views_by_id,
        "timings_s": timings,
    })

    if out_json:
        out_p = Path(out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, indent=2, allow_nan=False))
        print(f"Wrote Showdown JSON blueprint ({len(views_by_id)} Cash-CPT view(s)) -> {out_p}")
    return payload


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default="dk", choices=["dk"])
    ap.add_argument("--slate-id", required=True)
    ap.add_argument("--cash-cpt", default=None, help="Optional override Cash CPT by player name")
    ap.add_argument("--bust-pct", type=float, default=25.0)
    ap.add_argument("--alt-cash-cpts", type=int, default=None)
    ap.add_argument("--n-sims", type=int, default=4000)
    ap.add_argument("--field-n", type=int, default=6000)
    ap.add_argument("--contest-size", type=int, default=6000)
    ap.add_argument("--seed", type=int, default=sm.DEFAULT_SEED)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--field-cache-dir", default=None)
    ap.add_argument("--out-json", default=None)
    args = ap.parse_args(argv)
    run(
        args.site, args.slate_id, cash_cpt=args.cash_cpt, bust_pct=args.bust_pct,
        alt_cash_cpts=args.alt_cash_cpts, n_sims=args.n_sims, field_n=args.field_n,
        contest_size=args.contest_size, seed=args.seed, workers=args.workers,
        field_cache_dir=args.field_cache_dir, out_json=args.out_json,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
