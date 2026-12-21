"""
sim_joint_showdown.py -- correlated joint DK-points simulation for DK Showdown slates (sims selection layer, B2).

A Showdown pool lists every player twice (CPT row and FLEX row, same player_id). This module works in ROW space:
  1. players are simulated ONCE on the FLEX rows only (sim_joint._joint_run), so no receiver is listed twice in a
     team's target pool;
  2. kickers get a simple independent draw: mean + sigma * (Gamma(4,1) - 4) / 2, the same right-skewed shape sim_joint
     gives DST (owner decision Q6: independent in v1, no link to the offense);
  3. every row's marginal is remapped by sim_joint._marginal_remap (mean == final_projection, sd == sigma);
  4. each CPT row's draw is exactly 1.5 x the same player's FLEX draw (same draw index). The CPT row's own
     final_projection is already 1.5x, so CPT means come out exact with no second remap.
sim_joint.py is NOT edited; its internals are reused. Never touches the global RNG.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import sim_candidates as sc  # noqa: E402
import sim_joint as sj  # noqa: E402
import statline_model as sm  # noqa: E402

CPT_MULT = 1.5
K_SIGMA_FALLBACK = 4.5  # used only if a kicker row has no usable sigma (same fallback sim_joint uses for DST)
_NO_DUD = pd.DataFrame(columns=["player_id", "dud_rate", "role_security"])


def split_rows(fp: pd.DataFrame):
    """Row indices of `fp` (reset index) for FLEX rows and, aligned to them, the CPT row of the same player."""
    fp = fp.reset_index(drop=True)
    role = fp["roster_role"].astype(str).to_numpy()
    flex_idx = np.where(role == "FLEX")[0]
    cpt_idx_all = np.where(role == "CPT")[0]
    pid = fp["player_id"].astype(str).to_numpy()
    if len(set(pid[flex_idx])) != len(flex_idx):
        raise ValueError("player_id must be unique among FLEX rows")
    if len(set(pid[cpt_idx_all])) != len(cpt_idx_all):
        raise ValueError("player_id must be unique among CPT rows")
    cpt_of = {pid[i]: i for i in cpt_idx_all}
    missing = [pid[i] for i in flex_idx if pid[i] not in cpt_of]
    if missing:
        raise ValueError(f"FLEX rows without a CPT row: {missing[:5]}")
    cpt_idx = np.array([cpt_of[pid[i]] for i in flex_idx])
    return flex_idx, cpt_idx


def simulate_joint_showdown(fp: pd.DataFrame, variance: dict, params: sj.JointParams = sj.JointParams(),
                            n_sims: int = 600, seed: int = sm.DEFAULT_SEED, dud: pd.DataFrame = None):
    """fp: Showdown final_projections frame (CPT + FLEX rows per player, any order).
    Returns (pts_rows[len(fp), n_sims] float32 aligned to fp row order, audit dict)."""
    fp = fp.reset_index(drop=True).copy()
    fp["player_id"] = fp["player_id"].astype(str)
    flex_idx, cpt_idx = split_rows(fp)
    fpf = fp.iloc[flex_idx].reset_index(drop=True)
    fpc = fp.iloc[cpt_idx].reset_index(drop=True)
    # CPT rows must carry exactly 1.5x the FLEX projection (the ingest contract); never multiply again.
    dif = np.abs(pd.to_numeric(fpc["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
                 - CPT_MULT * pd.to_numeric(fpf["final_projection"], errors="coerce").fillna(0.0).to_numpy(float))
    if dif.max() > 1e-6:
        raise ValueError(f"CPT final_projection is not 1.5x FLEX (max diff {dif.max():.3g})")

    P = sc.build_sim_pool(fpf, variance, _NO_DUD if dud is None else dud)
    assert P["player_id"].is_unique, "pool passed to _joint_run must have unique player_id"
    m = len(P)
    anchor = pd.to_numeric(P["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    pos = P["position"].to_numpy(object)
    act = P["active"].to_numpy(bool)

    raw, info = sj._joint_run(P, "dk", variance, params, n_sims, seed)

    # --- kickers: offense-coupled right-skewed draw (v2, Phase 4) ---
    # z = rho * z(own-team QB/RB/WR/TE total) + sqrt(1-rho^2) * Gamma(4,1) residual; the marginal remap
    # below still forces mean == final_projection and sd == sigma. rho: DFS_SD_K_RHO (0..0.85, default 0.28).
    import os
    try:
        k_rho = float(np.clip(float(os.environ.get("DFS_SD_K_RHO", "0.28")), 0.0, 0.85))
    except ValueError:
        k_rho = 0.28
    rng_k = np.random.default_rng([int(seed), 17])
    k_rows = np.where(act & (pos == "K"))[0]
    team_arr = P["team"].astype(str).to_numpy()
    sigma = pd.to_numeric(P["sigma"], errors="coerce").to_numpy(float)
    off_pos_mask = act & np.isin(pos, ("QB", "RB", "WR", "TE"))
    for i in k_rows:
        sg = sigma[i]
        if not np.isfinite(sg) or sg <= 0:
            sg = K_SIGMA_FALLBACK
            sigma[i] = sg
        z_ind = (rng_k.gamma(4.0, 1.0, size=n_sims) - 4.0) / 2.0
        off_idx = np.where(off_pos_mask & (team_arr == team_arr[i]))[0]
        if k_rho > 0.0 and len(off_idx):
            off_tot = raw[off_idx].sum(axis=0).astype(np.float64)
            sd_off = float(off_tot.std())
            if sd_off > 1e-9:
                z_off = (off_tot - float(off_tot.mean())) / sd_off
                z = k_rho * z_off + np.sqrt(max(0.0, 1.0 - k_rho * k_rho)) * z_ind
            else:
                z = z_ind
        else:
            z = z_ind
        raw[i] = anchor[i] + sg * z

    dud_v = (pd.to_numeric(P["dud_rate"], errors="coerce").to_numpy(float)
             if "dud_rate" in P.columns else np.full(m, np.nan))
    dud_v = np.where(np.isfinite(dud_v), dud_v, [sj._POS_DUD.get(p_, np.nan) for p_ in pos])
    rs = (pd.to_numeric(P["role_security"], errors="coerce").to_numpy(float)
          if "role_security" in P.columns else np.full(m, 50.0))
    rs = np.where(np.isfinite(rs), rs, 50.0)
    d_target = np.where(np.isfinite(dud_v) & act & np.isin(pos, ("QB", "RB", "WR", "TE")),
                        np.clip(dud_v * (1.0 + params.rs_tail_beta * (1.0 - rs / 100.0)), 0.0, 0.6), np.nan)
    pts_flex, ra = sj._marginal_remap(raw, anchor, sigma, d_target, pos, act, params, seed)
    del raw
    flex32 = pts_flex.astype(np.float32)
    cpt32 = (np.float32(CPT_MULT) * flex32).astype(np.float32)

    pts_rows = np.zeros((len(fp), n_sims), dtype=np.float32)
    pts_rows[flex_idx] = flex32
    pts_rows[cpt_idx] = cpt32

    # --- audit ---
    fin_rows = pd.to_numeric(fp["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    act_rows = fin_rows > 0
    mean_err = np.abs(pts_rows.astype(np.float64).mean(axis=1) - fin_rows)
    sd_rows = pts_rows.astype(np.float64).std(axis=1, ddof=1)
    sg_rows = pd.to_numeric(fp["sigma"], errors="coerce").to_numpy(float)
    audit = {
        "max_mean_err": float(mean_err[act_rows].max()) if act_rows.any() else 0.0,
        "n_players_simulated": int(m), "n_rows": int(len(fp)),
        "n_kickers_drawn": int(len(k_rows)),
        "k_sd_over_sigma": {fp["player_name"].iat[flex_idx[i]]: float(sd_rows[flex_idx[i]] / sigma[i])
                            for i in k_rows if sigma[i] > 0},
        "game_key": {str(k): v for k, v in info["game_key"].items()},
        "alloc_qb": {str(k): int(v) for k, v in info["alloc_qb"].items()},
        "td_deficit_teams": sorted(info["td_deficit_teams"]),
        "k_model": f"offense-coupled (rho={k_rho:.2f}) + Gamma(4,1) residual, remapped to exact mean/sigma (v2)",
        "dud_source": "position defaults (no dud features for Showdown)" if dud is None else "provided",
        "params": dict(params.__dict__), "n_sims": int(n_sims), "seed": int(seed),
        "flex_idx": flex_idx, "cpt_idx": cpt_idx,
    }
    audit.update(_corr_readout(pts_flex, P, info))
    return pts_rows, audit


def _corr_readout(pts_flex: np.ndarray, P: pd.DataFrame, info: dict) -> dict:
    """corr(K, own QB) and corr(QB, WR1) averaged over teams (Fisher z). Report only."""
    pos = P["position"].to_numpy(object)
    team = P["team"].to_numpy(object)
    act = P["active"].to_numpy(bool)
    recv = P["recv_mu"].to_numpy(float)
    z_k, z_w = [], []
    for t, qi in info["alloc_qb"].items():
        idx = np.where((team == t) & act)[0]
        ks = [i for i in idx if pos[i] == "K"]
        wrs = sorted([i for i in idx if pos[i] == "WR"], key=lambda i: (-recv[i], i))
        if ks and pts_flex[qi].std() > 1e-9 and pts_flex[ks[0]].std() > 1e-9:
            z_k.append(np.arctanh(np.clip(np.corrcoef(pts_flex[qi], pts_flex[ks[0]])[0, 1], -0.999, 0.999)))
        if wrs and pts_flex[qi].std() > 1e-9 and pts_flex[wrs[0]].std() > 1e-9:
            z_w.append(np.arctanh(np.clip(np.corrcoef(pts_flex[qi], pts_flex[wrs[0]])[0, 1], -0.999, 0.999)))
    return {"corr_k_own_qb": float(np.tanh(np.mean(z_k))) if z_k else None,
            "corr_qb_wr1": float(np.tanh(np.mean(z_w))) if z_w else None}
