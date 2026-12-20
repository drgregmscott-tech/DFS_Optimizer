"""
field_blueprint.py -- NFL Classic SE GPP Field Blueprint (Chalk Skeletons, Chalk Triage & Structural Pivots).

Read-only curation & strategy layer (never feeds weights back into optimizer.py).
Reuses the repo's exact correlated simulator (sim_joint.py), calibrated opponent field (sim_field.py),
and SE GPP scorer (sim_select.py) with split-sample (out-of-sample) evaluation to answer:
  1. What 3-4 full 9-man Chalk Lineup Skeletons is the field converging on (incl. the "Cash QB" build)?
  2. Which chalk pieces are "Good Chalk" (keep as your foundation) vs. Salary-Enabler / Overowned Leaks?
  3. How do you fade the Cash QB + stack (absorbing the full 4-6 slot ripple) WITHOUT getting
     pushed off the slate's genuinely great plays?
  4. If you keep the Cash QB, where are the stack twists and stack-legal 2-for-2 Lock-and-Key swaps?
  5. In the bottom 25% of correlated sims where the Cash QB busts, which pivot stacks & players spike?

Usage (from NFL repo root):
  python scripts/field_blueprint.py --site dk --slate-id dk_classic_wk15_main_20Dec2026
  python scripts/field_blueprint.py --site dk --slate-id dk_classic_wk15_main_20Dec2026 \\
      --field-cache-dir /tmp/nfl_field_cache --out-json output/field_blueprint_dk_dk_classic_wk15_main_20Dec2026.json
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


def _ffc_alert(ffc_val: float | None, ref_own: float) -> str:
    """Flag large FFC-vs-model/field disagreements as a news/staleness radar (never alters sims)."""
    if ffc_val is None or not np.isfinite(ffc_val):
        return ""
    gap = float(ffc_val) - float(ref_own)
    ratio = float(ffc_val) / max(float(ref_own), 1.0)
    if gap >= 25.0 or (ffc_val >= 25.0 and ratio >= 2.5):
        return f"FFC +{gap:.0f}pp! (news?)"
    if gap >= 15.0:
        return f"FFC +{gap:.0f}pp"
    if gap <= -15.0:
        return f"FFC {gap:.0f}pp"
    return ""


def _field_overlap_metrics(inc: np.ndarray, F_bin: np.ndarray) -> list[dict]:
    """Compute exact player-overlap crowd metrics for each candidate against the N x m field matrix."""
    if len(inc) == 0:
        return []
    ov = inc @ F_bin.T  # [K, N]
    out = []
    for r in range(inc.shape[0]):
        row = ov[r]
        out.append({
            "avg_shared": round(float(row.mean()), 2),
            "max_overlap": int(np.rint(row.max())),
            "pct_field_ge5": round(float((row >= 4.5).mean() * 100.0), 2),
            "pct_field_ge6": round(float((row >= 5.5).mean() * 100.0), 3),
            "exact_field_hits": int((row >= 8.5).sum()),
        })
    return out


def _parse_stack_rules(stack_size: str, bring_back: str) -> tuple[int, int | None, int, int | None]:
    """Return (min_qb_stack, max_qb_stack, min_bring_back, max_bring_back)."""
    s = str(stack_size).strip().lower()
    if s == "1":
        min_s, max_s = 1, 1
    elif s == "2":
        min_s, max_s = 2, 2
    elif s == "1+":
        min_s, max_s = 1, None
    elif s == "any":
        min_s, max_s = 0, None
    else:
        raise SystemExit(f"Unsupported --stack-size {stack_size!r}; use 1, 2, 1+, or any.")

    b = str(bring_back).strip().lower()
    if b == "0":
        min_b, max_b = 0, 0
    elif b == "1":
        min_b, max_b = 1, 1
    elif b == "1+":
        min_b, max_b = 1, None
    elif b == "any":
        min_b, max_b = 0, None
    else:
        raise SystemExit(f"Unsupported --bring-back {bring_back!r}; use 0, 1, 1+, or any.")
    return min_s, max_s, min_b, max_b


def _load_cheat_sheet(site: str, slate_id: str, path_override: str | None = None) -> pd.DataFrame | None:
    p = Path(path_override) if path_override else REPO / "output" / f"cheat_sheet_{site}_{slate_id}.csv"
    if not p.exists():
        return None
    return pd.read_csv(p, dtype={"player_id": str})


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
    sim_p50 = np.percentile(pts, 50, axis=1)
    sim_p90 = np.percentile(pts, 90, axis=1)
    sim_mean = pts.mean(axis=1)
    csv_p10 = _num_col(df, "statline_p10", np.nan)
    csv_p90 = _num_col(df, "statline_p90", np.nan)
    df["eff_p10"] = np.where(np.isfinite(csv_p10) & (csv_p10 > 0), csv_p10, sim_p10)
    df["eff_p90"] = np.where(np.isfinite(csv_p90) & (csv_p90 > 0), csv_p90, sim_p90)
    df["sim_mean"] = sim_mean
    df["sim_p50"] = sim_p50

    if "ffc_own_pct" in df.columns:
        df["ffc_own_pct"] = pd.to_numeric(df["ffc_own_pct"], errors="coerce")
    else:
        df["ffc_own_pct"] = np.nan

    if cs is not None and not cs.empty:
        keep_cols = [c for c in ("player_id", "confidence", "role_security", "role_tier", "risk_tier", "badge", "price_tier")
                     if c in cs.columns]
        cs_sub = cs[keep_cols].drop_duplicates(subset=["player_id"]).copy()
        df = df.merge(cs_sub, on="player_id", how="left", suffixes=("", "_cs"))
    for col, val in (("role_security", np.nan), ("confidence", np.nan), ("risk_tier", ""), ("badge", "")):
        if col not in df.columns:
            df[col] = val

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

def detect_cash_qbs(df: pd.DataFrame, field_own_pct: np.ndarray | None = None,
                    override_name: str | None = None) -> tuple[int, list[dict]]:
    """Rank active QBs by Cash/Comfort gravity: proj + ownership + p10 floor + implied total + favorite spread."""
    qb_mask = df["is_active"].to_numpy(bool) & (df["position"].to_numpy(object) == "QB") & (
        _num_col(df, "final_projection") >= 10.0
    )
    qbs = np.where(qb_mask)[0]
    if len(qbs) == 0:
        raise SystemExit("No active startable QBs found in projections.")

    proj = _num_col(df, "final_projection")
    mod_own = _num_col(df, "own_clean")
    fld_own = field_own_pct if field_own_pct is not None else mod_own
    p10 = _num_col(df, "eff_p10")
    imp = _num_col(df, "implied_total", 22.0)
    fav = np.clip(_num_col(df, "spread_fav", 0.0), -7.0, 10.0)

    z_proj = _zscore(proj, qb_mask)
    z_own = _zscore(fld_own, qb_mask)
    z_p10 = _zscore(p10, qb_mask)
    z_imp = _zscore(imp, qb_mask)
    z_fav = _zscore(fav, qb_mask)
    score = 0.35 * z_proj + 0.30 * z_own + 0.15 * z_p10 + 0.10 * z_imp + 0.10 * z_fav

    board = []
    for i in qbs:
        ffc_v = df["ffc_own_pct"].iat[i]
        ffc_f = float(ffc_v) if pd.notna(ffc_v) else None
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
            "model_own_pct": float(mod_own[i]),
            "field_own_pct": float(fld_own[i]),
            "ffc_own_pct": ffc_f,
            "ffc_alert": _ffc_alert(ffc_f, float(fld_own[i])),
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
# Fast Vectorized Field & Sim-Equity X-Ray (Split Base + Per-Cash-QB Bust Pass)
# ---------------------------------------------------------------------------

def build_field_base(df: pd.DataFrame, field: dict, pts: np.ndarray, *,
                     top_frac: float = 0.01, chunk: int = 250) -> dict:
    """Cash-QB-independent field & Top-1% sim pass (reused if multiple Cash QBs are rendered)."""
    F = sim_field.field_matrix(field)  # [N, 9]
    N, C = F.shape
    m, S = pts.shape
    team_arr = df["team"].astype(str).to_numpy()
    pos_arr = df["position"].astype(str).to_numpy()
    own_arr = _num_col(df, "own_clean")

    all_t = sorted(set(team_arr))
    t2i = {t: k for k, t in enumerate(all_t)}
    team_id = np.array([t2i[t] for t in team_arr], dtype=np.int32)

    F_bin = np.zeros((N, m), dtype=np.float32)
    F_bin[np.arange(N)[:, None], F] = 1.0
    field_counts = F_bin.sum(axis=0).astype(np.float64)
    field_own_pct = field_counts / N * 100.0
    co_occ_pct = ((F_bin.T @ F_bin) / N) * 100.0  # [m, m]

    # Identify each field lineup's primary QB stack partner (prefer WR/TE, then RB; -1 if unstacked)
    skill_F = F[:, 1:8]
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

    # Single chunked pass over all S search sims: store Top-k_top lineup indices [k_top, S] (~6MB for N=15k, S=5k)
    k_top = max(1, int(round(top_frac * N)))
    top_idx_all = np.empty((k_top, S), dtype=np.int32)
    win_player_cnt = np.zeros(m, dtype=np.float64)
    win_qb_cnt = np.zeros(m, dtype=np.float64)
    win_stack_cnt = np.zeros(K_stacks, dtype=np.float64)

    for s0 in range(0, S, chunk):
        s1 = min(S, s0 + chunk)
        p = np.asarray(pts[:, s0:s1], dtype=np.float64)
        fs = p[F[:, 0]].copy()
        for col in range(1, C):
            fs += p[F[:, col]]
        top_idx = np.argpartition(fs, N - k_top, axis=0)[N - k_top:, :]
        top_idx_all[:, s0:s1] = top_idx.astype(np.int32)
        flat_top = top_idx.ravel()
        win_player_cnt += np.bincount(F[flat_top].ravel(), minlength=m)
        win_qb_cnt += np.bincount(qb_F[flat_top], minlength=m)
        win_stack_cnt += np.bincount(field_stack_code[flat_top], minlength=K_stacks)

    tot_win_lu = float(S * k_top)
    win_share_pct = win_player_cnt / tot_win_lu * 100.0
    win_edge_pp = win_share_pct - field_own_pct
    top1_mult = np.where(field_counts >= 25, win_share_pct / np.maximum(field_own_pct, 0.1), np.nan)

    return {
        "F": F,
        "F_bin": F_bin,
        "qb_F": qb_F,
        "field_counts": field_counts,
        "field_own_pct": field_own_pct,
        "co_occ_pct": co_occ_pct,
        "primary_partner": primary_partner,
        "uniq_stack_keys": uniq_stack_keys,
        "field_stack_code": field_stack_code,
        "stack_field_counts": stack_field_counts,
        "top_idx_all": top_idx_all,
        "k_top": k_top,
        "tot_win_lu": tot_win_lu,
        "win_share_pct": win_share_pct,
        "win_edge_pp": win_edge_pp,
        "top1_mult": top1_mult,
        "win_qb_pct": win_qb_cnt / tot_win_lu * 100.0,
        "win_stack_cnt": win_stack_cnt,
    }


def analyze_for_cash_qb(df: pd.DataFrame, base: dict, pts_search: np.ndarray, pts_eval: np.ndarray,
                        cash_qb_idx: int, *, bust_pct: float = 25.0) -> dict:
    """Fast (<0.1s) Cash-QB-specific conditional bust slice on top of build_field_base()."""
    F = base["F"]
    N = len(F)
    m = len(df)
    top_idx_all = base["top_idx_all"]
    k_top = base["k_top"]
    uniq_stack_keys = base["uniq_stack_keys"]
    K_stacks = len(uniq_stack_keys)

    qb_scores_s = pts_search[cash_qb_idx].astype(np.float64)
    qb_bust_cutoff = float(np.percentile(qb_scores_s, bust_pct))
    qb_bust_mask_s = qb_scores_s <= qb_bust_cutoff
    n_bust_s = int(qb_bust_mask_s.sum())

    # Out-of-sample bust mask on pts_eval using exact same bust_pct quantile on pts_eval
    qb_scores_e = pts_eval[cash_qb_idx].astype(np.float64)
    qb_bust_cutoff_e = float(np.percentile(qb_scores_e, bust_pct))
    qb_bust_mask_e = qb_scores_e <= qb_bust_cutoff_e

    b_flat = top_idx_all[:, qb_bust_mask_s].ravel()
    bust_player_cnt = np.bincount(F[b_flat].ravel(), minlength=m).astype(np.float64)
    bust_qb_cnt = np.bincount(base["qb_F"][b_flat], minlength=m).astype(np.float64)
    bust_stack_cnt = np.bincount(base["field_stack_code"][b_flat], minlength=K_stacks).astype(np.float64)

    tot_bust_lu = float(max(n_bust_s * k_top, 1))
    bust_win_share_pct = bust_player_cnt / tot_bust_lu * 100.0
    bust_gain_pp = bust_win_share_pct - base["win_share_pct"]

    stack_rows = []
    for code, raw_k in enumerate(uniq_stack_keys):
        fc = base["stack_field_counts"][code]
        if fc < 15:
            continue
        q_i = int(raw_k // (m + 1))
        p_i = int(raw_k % (m + 1)) - 1
        f_pct = fc / N * 100.0
        w_pct = base["win_stack_cnt"][code] / base["tot_win_lu"] * 100.0
        b_pct = bust_stack_cnt[code] / tot_bust_lu * 100.0
        stack_rows.append({
            "qb_idx": q_i,
            "partner_idx": p_i,
            "qb_name": str(df["player_name"].iat[q_i]),
            "qb_team": str(df["team"].iat[q_i]),
            "partner_name": (str(df["player_name"].iat[p_i]) if p_i >= 0 else "Unstacked"),
            "partner_pos": (str(df["position"].iat[p_i]) if p_i >= 0 else "-"),
            "partner_proj": (float(df["final_projection"].iat[p_i]) if p_i >= 0 else 0.0),
            "field_pct": float(f_pct),
            "win_share_pct": float(w_pct),
            "bust_win_share_pct": float(b_pct),
            "win_edge_pp": float(w_pct - f_pct),
            "top1_mult": float(w_pct / max(f_pct, 0.05)),
            "bust_gain_pp": float(b_pct - w_pct),
        })

    return {
        **base,
        "bust_pct": float(bust_pct),
        "qb_bust_cutoff": qb_bust_cutoff,
        "qb_bust_cutoff_eval": qb_bust_cutoff_e,
        "qb_sim_mean": float(qb_scores_s.mean()),
        "qb_sim_median": float(np.median(qb_scores_s)),
        "qb_bust_mask_search": qb_bust_mask_s,
        "qb_bust_mask_eval": qb_bust_mask_e,
        "n_bust_sims": n_bust_s,
        "bust_win_share_pct": bust_win_share_pct,
        "bust_gain_pp": bust_gain_pp,
        "bust_qb_pct": bust_qb_cnt / tot_bust_lu * 100.0,
        "stack_rows": stack_rows,
    }


# ---------------------------------------------------------------------------
# Lightweight PuLP ILP Builder (Cash Comfort, Modal Field, & Structural Forks)
# ---------------------------------------------------------------------------

def solve_classic_ilp(df: pd.DataFrame, weights: np.ndarray, cfg: dict, site: str, *,
                      min_salary: int, lock_idx: list[int] | None = None,
                      exclude_idx: list[int] | None = None,
                      min_qb_stack: int = 1,
                      max_qb_stack: int | None = None,
                      min_bring_back: int = 0,
                      max_bring_back: int | None = None,
                      max_te: int = 1,
                      min_skill_proj: float = 0.0,
                      min_te_proj: float = 0.0,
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

    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    opp = (df["opponent"].fillna("").astype(str).to_numpy()
           if "opponent" in df.columns else np.full(len(df), "", dtype=object))
    sal = _num_col(df, "salary")
    proj = _num_col(df, "final_projection")
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    elig = []
    for i in active:
        ii = int(i)
        if ii in excl:
            continue
        if ii not in lock:
            if pos[ii] in ("RB", "WR") and min_skill_proj > 0 and proj[ii] < min_skill_proj:
                continue
            if pos[ii] == "TE" and min_te_proj > 0 and proj[ii] < min_te_proj:
                continue
        elig.append(ii)
    if not lock.issubset(set(elig)):
        return None

    prob = pulp.LpProblem("blueprint_ilp", pulp.LpMaximize)
    x = {i: pulp.LpVariable(f"x_{i}", cat="Binary") for i in elig}
    prob += pulp.lpSum(float(weights[i]) * x[i] for i in elig)

    qbs = [i for i in elig if pos[i] == "QB"]
    rbs = [i for i in elig if pos[i] == "RB"]
    wrs = [i for i in elig if pos[i] == "WR"]
    tes = [i for i in elig if pos[i] == "TE"]
    defs = [i for i in elig if pos[i] in def_labels]
    skills = rbs + wrs + tes

    eff_max_te = max(1, min(2, int(max_te)))
    prob += pulp.lpSum(x[i] for i in elig) == 9
    prob += pulp.lpSum(x[i] for i in qbs) == 1
    prob += pulp.lpSum(x[i] for i in defs) == 1
    prob += pulp.lpSum(x[i] for i in rbs) >= 2
    prob += pulp.lpSum(x[i] for i in rbs) <= 3
    prob += pulp.lpSum(x[i] for i in wrs) >= 3
    prob += pulp.lpSum(x[i] for i in wrs) <= 4
    prob += pulp.lpSum(x[i] for i in tes) >= 1
    prob += pulp.lpSum(x[i] for i in tes) <= eff_max_te
    prob += pulp.lpSum(x[i] for i in skills) == 7

    prob += pulp.lpSum(float(sal[i]) * x[i] for i in elig) <= float(cfg["cap"])
    if min_salary > 0:
        prob += pulp.lpSum(float(sal[i]) * x[i] for i in elig) >= float(min_salary)

    for i in lock:
        prob += x[i] == 1

    # No offense vs opposing DST
    for d in defs:
        d_opp = opp[d]
        if d_opp and d_opp != "BYE_OR_UNKNOWN":
            for i in (qbs + skills):
                if team[i] == d_opp:
                    prob += x[d] + x[i] <= 1

    # FanDuel max 4 players per team (including defense)
    if site == "fd":
        for t in sorted({team[i] for i in elig}):
            t_rows = [i for i in elig if team[i] == t]
            if len(t_rows) > 4:
                prob += pulp.lpSum(x[i] for i in t_rows) <= 4

    # QB stack constraints (WR/TE pass-catchers)
    for q in qbs:
        t_pass = [i for i in (wrs + tes) if team[i] == team[q]]
        if min_qb_stack > 0:
            if len(t_pass) < min_qb_stack:
                prob += x[q] == 0
            else:
                prob += pulp.lpSum(x[i] for i in t_pass) >= min_qb_stack * x[q]
        if max_qb_stack is not None and t_pass:
            prob += pulp.lpSum(x[i] for i in t_pass) <= max_qb_stack + 7 * (1 - x[q])

        # Opposing skill bring-back constraints
        q_opp = opp[q]
        bb_pool = [i for i in skills if q_opp and team[i] == q_opp]
        if min_bring_back > 0:
            if len(bb_pool) < min_bring_back:
                prob += x[q] == 0
            else:
                prob += pulp.lpSum(x[i] for i in bb_pool) >= min_bring_back * x[q]
        if max_bring_back is not None and bb_pool:
            prob += pulp.lpSum(x[i] for i in bb_pool) <= max_bring_back + 7 * (1 - x[q])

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
# Section 1: Chalk Skeletons (1 Cash Comfort ILP + Top 3 Conditional Modal ILPs)
# ---------------------------------------------------------------------------

def build_chalk_skeletons(df: pd.DataFrame, xray: dict, cash_qb_idx: int, cfg: dict, site: str,
                          min_salary: int, *, min_qb_stack: int = 1, max_qb_stack: int | None = 1,
                          min_bring_back: int = 0, max_bring_back: int | None = 0,
                          max_te: int = 1, n_modal: int = 3) -> list[dict]:
    """Return 1 Cash/Comfort ILP skeleton + up to n_modal distinct Conditional Modal Field skeletons."""
    F = xray["F"]
    N = len(F)
    active = df["is_active"].to_numpy(bool)
    proj = _num_col(df, "final_projection")
    fld_own = xray["field_own_pct"]
    rs = _num_col(df, "eff_role_security")
    startable = active & (proj >= 6.0)

    # Skeleton #1: Cash / Comfort Build anchored on raw projection + modest ownership/RS comfort gravity
    # (keeps Cash/Comfort within ~1-2 pts of optimal projection rather than sacrificing 4 pts for a 7-pt enabler)
    w_comfort = (proj
                 + 1.25 * _zscore(np.log1p(np.maximum(fld_own, 0.0)), startable)
                 + 0.75 * _zscore(rs, startable))
    skel1_idx = solve_classic_ilp(
        df, w_comfort, cfg, site, min_salary=min_salary,
        lock_idx=[cash_qb_idx],
        min_qb_stack=min_qb_stack, max_qb_stack=max_qb_stack,
        min_bring_back=min_bring_back, max_bring_back=max_bring_back,
        max_te=max_te, min_skill_proj=5.5, min_te_proj=4.5,
    )
    if skel1_idx is None:
        skel1_idx = solve_classic_ilp(
            df, w_comfort, cfg, site, min_salary=min_salary,
            lock_idx=[cash_qb_idx], min_qb_stack=min_qb_stack, max_te=max_te,
        )

    skeletons = []
    if skel1_idx is not None:
        qb_rows = np.where(F[:, 0] == cash_qb_idx)[0]
        cond_own = (xray["F_bin"][qb_rows].mean(axis=0) * 100.0) if len(qb_rows) else fld_own
        skeletons.append({
            "label": f"Cash / Comfort Build ({df['player_name'].iat[cash_qb_idx]} Anchor)",
            "kind": "cash_comfort_ilp",
            "qb_idx": int(cash_qb_idx),
            "field_lane_pct": float(len(qb_rows) / N * 100.0),
            "player_indices": skel1_idx,
            "sticky_core": _extract_sticky_core(df, cond_own, fld_own, cash_qb_idx),
        })

    # Skeletons #2..#4: Conditional Modal Field Centroid ILPs for top distinct QB paths
    # (avoids noisy 3%-owned single-draw fillers and artificial 1/N self-duplication artifacts)
    qb_counts = np.bincount(F[:, 0], minlength=len(df))
    top_qbs = np.argsort(-qb_counts)
    added = 0
    seen_sets = [set(s["player_indices"]) for s in skeletons]
    z_proj = _zscore(proj, startable)

    for q_i in top_qbs:
        if added >= n_modal or qb_counts[q_i] < max(50, int(0.02 * N)):
            break
        q_rows = np.where(F[:, 0] == q_i)[0]
        lane_pct = len(q_rows) / N * 100.0
        cond_p = xray["F_bin"][q_rows].mean(axis=0)  # [m] in 0..1
        has_stack_rate = float((xray["primary_partner"][q_rows] >= 0).mean())
        req_stk = 1 if has_stack_rate >= 0.40 else 0

        # Conditional consensus objective: log conditional ownership + mild projection tie-breaker
        w_modal = np.log(np.maximum(cond_p, 1e-4)) + 0.18 * z_proj
        picked = solve_classic_ilp(
            df, w_modal, cfg, site, min_salary=min_salary,
            lock_idx=[int(q_i)],
            min_qb_stack=req_stk, max_qb_stack=None,
            min_bring_back=0, max_bring_back=None,
            max_te=max_te, min_skill_proj=5.0, min_te_proj=4.0,
            prior_lineups=seen_sets, max_shared_prior=8,
        )
        if picked is None:
            picked = solve_classic_ilp(
                df, w_modal, cfg, site, min_salary=min_salary,
                lock_idx=[int(q_i)], min_qb_stack=req_stk, max_te=max_te,
            )
        if picked is None:
            continue
        seen_sets.append(set(picked))
        added += 1
        qb_nm = str(df["player_name"].iat[q_i])
        qb_tm = str(df["team"].iat[q_i])
        tag = "Modal Cash-QB Path" if int(q_i) == int(cash_qb_idx) else f"Modal Field Path #{added}"
        skeletons.append({
            "label": f"{tag}: {qb_nm} ({qb_tm}) -- {lane_pct:.1f}% of field",
            "kind": "modal_field_ilp",
            "qb_idx": int(q_i),
            "field_lane_pct": float(lane_pct),
            "player_indices": picked,
            "sticky_core": _extract_sticky_core(df, cond_p * 100.0, fld_own, int(q_i)),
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
    """Classify true chalk players into sharp, non-contradictory triage buckets + FFC news alerts."""
    f_own = xray["field_own_pct"]
    w_share = xray["win_share_pct"]
    w_edge = xray["win_edge_pp"]
    t1_mult = xray["top1_mult"]
    co_occ = xray["co_occ_pct"]
    cash_qb_own = max(float(f_own[cash_qb_idx]), 0.5)
    cash_qb_team = str(df["team"].iat[cash_qb_idx])
    ffc = df["ffc_own_pct"].to_numpy(float)
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    # Identify Cash QB's primary stack partners (>= 8% field own or >= 15% conditional with Cash QB)
    cash_stack_set = set()
    for i in np.where(df["is_active"].to_numpy(bool))[0]:
        pos = str(df["position"].iat[i])
        tm = str(df["team"].iat[i])
        if tm == cash_qb_team and pos in PASS_POS:
            cond_cqb = float(co_occ[cash_qb_idx, i] / cash_qb_own * 100.0)
            if f_own[i] >= 8.0 or cond_cqb >= 15.0:
                cash_stack_set.add(int(i))

    # Eligibility gate for the Chalk Triage board: true chalk (>=10% RB/WR, >=8% TE/DST, >=7% QB) OR big FFC alert (>=25%)
    chalk_set = {int(cash_qb_idx)} | cash_stack_set
    for i in np.where(df["is_active"].to_numpy(bool))[0]:
        pos = str(df["position"].iat[i])
        min_own = 7.0 if pos == "QB" else (8.0 if (pos == "TE" or pos in def_labels) else 10.0)
        if f_own[i] >= min_own or (np.isfinite(ffc[i]) and ffc[i] >= 25.0):
            chalk_set.add(int(i))

    def _classify(i: int) -> str:
        pos = str(df["position"].iat[i])
        sal = int(df["salary"].iat[i])
        rs = float(df["eff_role_security"].iat[i])
        cond_with_cqb = float(co_occ[cash_qb_idx, i] / cash_qb_own * 100.0)
        cond_lift = cond_with_cqb / max(float(f_own[i]), 0.25)
        mult = float(t1_mult[i]) if np.isfinite(t1_mult[i]) else 1.0
        edge = float(w_edge[i])
        cheap = _is_cheap_enabler(pos, sal, site)
        min_own = 7.0 if pos == "QB" else (8.0 if (pos == "TE" or pos in def_labels) else 10.0)

        if i == cash_qb_idx:
            return "CASH QB (FORK)"
        if i in cash_stack_set:
            return "CASH STACK (FORK)"
        if f_own[i] < min_own:
            return "FFC NEWS WATCH" if (np.isfinite(ffc[i]) and ffc[i] >= 25.0) else "LOW-OWN PIECE"
        if pos == "QB":
            return "ALT CHALK QB"
        if mult >= 1.02 and rs >= 68.0:
            return "GOOD CHALK (KEEP)"
        if mult >= 1.02 and rs < 68.0:
            return "BOOM-BUST CHALK (GPP)"
        if cheap and (cond_lift >= 1.12 or f_own[i] >= 10.0) and mult < 0.94:
            return "ENABLER (DUP TRAP)"
        if mult < 0.94 or edge <= -1.5:
            return "OVEROWNED LEAK (PIVOT)"
        return "NEUTRAL CHALK"

    # Build full tag_map for all skeleton players + chalk_set
    skel_players = set()
    for sk in skeletons:
        skel_players.update(sk["player_indices"])

    tag_map: dict[int, str] = {}
    for i in sorted(chalk_set | skel_players):
        tag_map[i] = _classify(i)

    rows = []
    for i in sorted(chalk_set):
        pos = str(df["position"].iat[i])
        tm = str(df["team"].iat[i])
        sal = int(df["salary"].iat[i])
        rs = float(df["eff_role_security"].iat[i])
        cond_with_cqb = float(co_occ[cash_qb_idx, i] / cash_qb_own * 100.0)
        mult = float(t1_mult[i]) if np.isfinite(t1_mult[i]) else 1.0
        edge = float(w_edge[i])
        ffc_v = ffc[i]
        ffc_f = float(ffc_v) if np.isfinite(ffc_v) else None
        ffc_gap = (ffc_f - float(f_own[i])) if ffc_f is not None else None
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
            "ffc_own_pct": ffc_f,
            "ffc_gap_pp": (round(ffc_gap, 1) if ffc_gap is not None else None),
            "ffc_alert": _ffc_alert(ffc_f, float(f_own[i])),
            "win_share_pct": float(w_share[i]),
            "win_edge_pp": float(edge),
            "top1_mult": round(mult, 2),
            "cond_with_cash_qb_pct": round(cond_with_cqb, 1),
            "role_security": round(rs, 1),
            "in_skeletons": sum(1 for sk in skeletons if i in sk["player_indices"]),
            "verdict": tag_map[i],
        })

    order_rank = {
        "CASH QB (FORK)": 0,
        "CASH STACK (FORK)": 1,
        "GOOD CHALK (KEEP)": 2,
        "BOOM-BUST CHALK (GPP)": 3,
        "ENABLER (DUP TRAP)": 4,
        "OVEROWNED LEAK (PIVOT)": 5,
        "ALT CHALK QB": 6,
        "NEUTRAL CHALK": 7,
        "FFC NEWS WATCH": 8,
    }
    rows.sort(key=lambda r: (order_rank.get(r["verdict"], 9), -r["field_own_pct"]))
    return rows, tag_map


# ---------------------------------------------------------------------------
# Section 3A: "Fade the Cash QB, Keep the Good Chalk" Structural Forks
# ---------------------------------------------------------------------------

def build_cash_qb_fade_forks(df: pd.DataFrame, xray: dict, triage: list[dict], skel1_idx: list[int],
                             cash_qb_idx: int, cfg: dict, site: str, min_salary: int,
                             field: dict, pts_search: np.ndarray, pts_eval: np.ndarray,
                             contest_size: int, field_n: int, workers: int, *,
                             fw=None, min_qb_stack: int = 1, max_qb_stack: int | None = 1,
                             min_bring_back: int = 0, max_bring_back: int | None = 0,
                             max_te: int = 1, n_forks: int = 3) -> list[dict]:
    """Generate structural Cash-QB+Stack fades honoring build rules; rank on search sims, score on eval sims."""
    active = df["is_active"].to_numpy(bool)
    pos = df["position"].astype(str).to_numpy()
    proj = _num_col(df, "final_projection")
    p90 = _num_col(df, "eff_p90")
    fld_own = xray["field_own_pct"]
    win_sh = xray["win_share_pct"]
    bust_sh = xray["bust_win_share_pct"]
    bust_gain = xray["bust_gain_pp"]
    cash_qb_team = str(df["team"].iat[cash_qb_idx])
    startable = active & (proj >= 6.0)

    # Always exclude Cash QB + his chalk pass-catchers (CASH STACK) so fades truly gain when Cash QB busts
    cash_stack_excl = [r["idx"] for r in triage if r["verdict"] == "CASH STACK (FORK)"]
    base_excl = list(set([cash_qb_idx] + cash_stack_excl))

    # Good Chalk anchor pool (strictly non-QB, non-DST, non-Cash-Stack)
    good_chalk = [
        r["idx"] for r in triage
        if r["verdict"] == "GOOD CHALK (KEEP)"
        and r["idx"] not in base_excl
        and not (r["team"] == cash_qb_team and r["position"] in PASS_POS)
        and r["position"] not in opt.DEFENSE_POSITION_LABELS
    ]
    anchor_pool = list(good_chalk)
    if len(anchor_pool) < 3:
        extra = [
            r["idx"] for r in triage
            if r["verdict"] in ("NEUTRAL CHALK", "BOOM-BUST CHALK (GPP)")
            and r["idx"] not in base_excl
            and r["position"] in SKILL_POS
            and r["top1_mult"] >= 0.97
        ]
        anchor_pool = list(dict.fromkeys(anchor_pool + extra))

    leaks = [r["idx"] for r in triage if r["verdict"] in ("OVEROWNED LEAK (PIVOT)", "ENABLER (DUP TRAP)")]

    # Top 7 pivot QBs (not Cash QB), blending Bust Top-1% share, overall Top-1% share, and bust lift
    qb_rows = np.where(active & (pos == "QB") & (proj >= 13.0))[0]
    pivot_qbs = []
    for q in qb_rows:
        if int(q) == int(cash_qb_idx):
            continue
        qb_sc = (0.40 * float(bust_sh[q])
                 + 0.35 * float(win_sh[q])
                 + 0.25 * float(max(bust_gain[q], 0.0) * 3.0)
                 + 0.15 * float(proj[q])
                 + (1.5 if fld_own[q] < 10.0 else 0.0))
        pivot_qbs.append((qb_sc, int(q)))
    pivot_qbs.sort(reverse=True)
    target_qbs = [q for _, q in pivot_qbs[:7]]

    z_proj = _zscore(proj, startable)
    z_p90 = _zscore(p90, startable)
    z_own = _zscore(np.log1p(np.maximum(fld_own, 0.0)), startable)
    z_win = _zscore(win_sh, startable)
    z_bust = _zscore(bust_sh, startable)

    # All 4 lenses honor the user's stack_size, bring_back, and max_te constraints
    obj_recipes = [
        ("Balanced SE GPP + Bust Lift", 0.40 * z_proj + 0.30 * z_p90 + 0.30 * z_bust - 0.25 * z_own, 2, []),
        ("Fade Top Chalk Leaks",        0.40 * z_proj + 0.30 * z_p90 + 0.30 * z_win  - 0.25 * z_own, 2, leaks[:2]),
        ("High-Ceiling Leverage",       0.25 * z_proj + 0.45 * z_p90 + 0.30 * z_bust - 0.35 * z_own, 2, leaks[:1]),
        ("Good-Chalk Core + Pivot QB",  0.35 * z_proj + 0.35 * z_p90 + 0.30 * z_win  - 0.30 * z_own, 3, leaks[:1]),
    ]

    cand_list = []
    cand_meta = []
    seen = {tuple(sorted(skel1_idx))}

    for q in target_qbs:
        for rname, w_vec, target_gc, extra_excl in obj_recipes:
            excl = list(set(base_excl + extra_excl))
            picked = None
            for req_gc in (min(target_gc, len(anchor_pool)), min(2, len(anchor_pool)), min(1, len(anchor_pool)), 0):
                picked = solve_classic_ilp(
                    df, w_vec, cfg, site, min_salary=min_salary,
                    lock_idx=[q], exclude_idx=excl,
                    min_qb_stack=min_qb_stack, max_qb_stack=max_qb_stack,
                    min_bring_back=min_bring_back, max_bring_back=max_bring_back,
                    max_te=max_te, min_skill_proj=5.5, min_te_proj=4.5,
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
            cand_meta.append({"qb_idx": q, "recipe": rname})

    if not cand_list:
        return []

    # Step 1: Rank all candidates on pts_search (in-sample discovery)
    m = len(df)
    inc = np.zeros((len(cand_list), m), dtype=np.float32)
    for r, idxs in enumerate(cand_list):
        inc[r, idxs] = 1.0
    met_s, _, _ = ss.score_candidates(
        inc, field, pts_search, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )

    order = np.argsort(-met_s["proxy_ev"].to_numpy())
    selected_rows = []
    used_qbs = set()
    for r in order:
        qi = cand_meta[r]["qb_idx"]
        if qi in used_qbs:
            continue
        used_qbs.add(qi)
        selected_rows.append(int(r))
        if len(selected_rows) >= n_forks:
            break

    # Step 2: Evaluate ONLY the selected winners on pts_eval (strict out-of-sample)
    inc_sel = inc[selected_rows]
    met_e, top1_e, _ = ss.score_candidates(
        inc_sel, field, pts_eval, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )
    ov_sel = _field_overlap_metrics(inc_sel, xray["F_bin"])
    bust_mask_e = xray["qb_bust_mask_eval"]
    bust_top1_e = (top1_e[:, bust_mask_e].mean(axis=1) * 100.0) if np.any(bust_mask_e) else met_e["top1_pct"].to_numpy()

    forks = []
    s1_set = set(skel1_idx)
    gc_set = set(good_chalk)

    for k_i, r in enumerate(selected_rows):
        qi = cand_meta[r]["qb_idx"]
        idxs = cand_list[r]
        # Disjoint 3-way partition summing cleanly to 9:
        kept_from_cash = sorted(set(idxs) & s1_set)
        added_good_chalk = sorted((set(idxs) - s1_set) & gc_set)
        leverage_pivots = sorted(set(idxs) - s1_set - gc_set)
        all_good_chalk_in_fork = sorted(set(idxs) & gc_set)

        q_team = str(df["team"].iat[qi])
        stack_mates = [i for i in idxs if i != qi and str(df["team"].iat[i]) == q_team and pos[i] in PASS_POS]
        q_opp = str(df["opponent"].iat[qi]) if "opponent" in df.columns else ""
        bb_mates = [i for i in idxs if q_opp and str(df["team"].iat[i]) == q_opp and pos[i] in SKILL_POS]
        stk_co = float(min(xray["co_occ_pct"][qi, sm_i] for sm_i in stack_mates)) if stack_mates else float(fld_own[qi])

        forks.append({
            "qb_idx": qi,
            "qb_name": str(df["player_name"].iat[qi]),
            "qb_team": q_team,
            "recipe": cand_meta[r]["recipe"],
            "stack_mates": [f"{df['player_name'].iat[i]} ({pos[i]})" for i in stack_mates],
            "bring_backs": [f"{df['player_name'].iat[i]} ({pos[i]})" for i in bb_mates],
            "stack_field_co_occ_pct": round(stk_co, 2),
            "player_indices": idxs,
            "kept_from_cash": kept_from_cash,
            "added_good_chalk": added_good_chalk,
            "leverage_pivots": leverage_pivots,
            "good_chalk_count": len(all_good_chalk_in_fork),
            "salary": int(df["salary"].iloc[idxs].sum()),
            "proj_sum": round(float(proj[idxs].sum()), 2),
            "own_sum": round(float(fld_own[idxs].sum()), 1),
            "sim_roi": round(float(met_e["sim_roi"].iat[k_i]), 2),
            "proxy_ev": round(float(met_e["proxy_ev"].iat[k_i]), 4),
            "top1_pct": round(float(met_e["top1_pct"].iat[k_i]), 2),
            "bust_top1_pct": round(float(bust_top1_e[k_i]), 2),
            "cash_pct": round(float(met_e["cash_pct"].iat[k_i]), 2),
            "dup_exp": round(float(met_e["dup_exp"].iat[k_i]), 2),
            "dup_factor": round(float(met_e["dup_factor"].iat[k_i]), 4),
            "crowd": ov_sel[k_i],
        })
    return forks


# ---------------------------------------------------------------------------
# Section 3B: "Keep the Cash QB" -- Stack Twists & Stack-Legal 2-for-2 Swaps
# ---------------------------------------------------------------------------

def build_cash_qb_twists(df: pd.DataFrame, xray: dict, cash_qb_idx: int) -> list[dict]:
    """Compare chalk Cash QB stacks vs. viable under-owned correlated stack twists."""
    rows = [
        r for r in xray["stack_rows"]
        if r["qb_idx"] == cash_qb_idx and r["partner_idx"] >= 0
        and (r["field_pct"] >= 0.40 or r["partner_proj"] >= 6.0)
    ]
    rows.sort(key=lambda r: -r["field_pct"])
    return rows[:6]


def build_two_for_two_pivots(df: pd.DataFrame, xray: dict, triage_tags: dict[int, str], skel1_idx: list[int],
                             skel1_metrics: dict, cash_qb_idx: int, cfg: dict, site: str, min_salary: int,
                             field: dict, pts_search: np.ndarray, pts_eval: np.ndarray,
                             contest_size: int, field_n: int, workers: int, *,
                             fw=None, min_qb_stack: int = 1, max_qb_stack: int | None = 1,
                             min_bring_back: int = 0, max_bring_back: int | None = 0,
                             max_te: int = 1, top_anchors: int = 3) -> list[dict]:
    """Find & OOS-verify stack-legal 2-for-2 'Break the Lock-and-Key' swaps inside Skeleton #1."""
    pos = df["position"].astype(str).to_numpy()
    team = df["team"].astype(str).to_numpy()
    opp = (df["opponent"].fillna("").astype(str).to_numpy()
           if "opponent" in df.columns else np.full(len(df), "", dtype=object))
    sal = _num_col(df, "salary")
    proj = _num_col(df, "final_projection")
    p90 = _num_col(df, "eff_p90")
    fld_own = xray["field_own_pct"]
    co_occ = xray["co_occ_pct"]
    win_sh = xray["win_share_pct"]
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    cash_qb_team = str(team[cash_qb_idx])
    cash_qb_opp = str(opp[cash_qb_idx])
    eff_max_te = max(1, min(2, int(max_te)))

    skill_in_s1 = [i for i in skel1_idx if pos[i] in SKILL_POS]
    s1_sal_tot = float(sal[skel1_idx].sum())
    dst_in_s1 = [i for i in skel1_idx if pos[i] in def_labels]
    dst_opp = opp[dst_in_s1[0]] if dst_in_s1 else ""

    # Rank pairs inside Skeleton #1 by duplication pressure (preferring Enablers / Overowned Leaks)
    s1_pairs = []
    for a_pos in range(len(skill_in_s1)):
        for b_pos in range(a_pos + 1, len(skill_in_s1)):
            a, b = skill_in_s1[a_pos], skill_in_s1[b_pos]
            co = float(co_occ[a, b])
            leak_bonus = sum(1 for x in (a, b) if triage_tags.get(x, "") in ("ENABLER (DUP TRAP)", "OVEROWNED LEAK (PIVOT)"))
            sal_spread = abs(float(sal[a]) - float(sal[b]))
            priority = co + 8.0 * leak_bonus + (sal_spread / 1500.0)
            s1_pairs.append((priority, co, a, b))
    s1_pairs.sort(reverse=True)

    s1_set = set(skel1_idx)
    rep_pool = []
    for i in np.where(df["is_active"].to_numpy(bool))[0]:
        ii = int(i)
        if ii in s1_set or pos[ii] not in SKILL_POS:
            continue
        if dst_opp and team[ii] == dst_opp:
            continue
        min_p = 5.5 if pos[ii] == "TE" else 8.0
        if proj[ii] >= min_p:
            rep_pool.append(ii)

    sal_down = 500.0 if site == "fd" else 400.0
    sal_up = 300.0 if site == "fd" else 200.0
    m = len(df)
    all_swapped_lu = []
    swap_meta = []
    used_anchors = 0

    for _, co_ab, a, b in s1_pairs:
        if used_anchors >= top_anchors:
            break
        rem7 = [i for i in skel1_idx if i not in (a, b)]
        rem_rb = sum(1 for i in rem7 if pos[i] == "RB")
        rem_wr = sum(1 for i in rem7 if pos[i] == "WR")
        rem_te = sum(1 for i in rem7 if pos[i] == "TE")
        rem_stk = sum(1 for i in rem7 if team[i] == cash_qb_team and pos[i] in PASS_POS)
        rem_bb = sum(1 for i in rem7 if cash_qb_opp and team[i] == cash_qb_opp and pos[i] in SKILL_POS)
        rem_sal = s1_sal_tot - sal[a] - sal[b]
        target_pair_sal = sal[a] + sal[b]

        pre_cands = []
        for idx_c in range(len(rep_pool)):
            c = rep_pool[idx_c]
            c_stk = int(team[c] == cash_qb_team and pos[c] in PASS_POS)
            c_bb = int(bool(cash_qb_opp) and team[c] == cash_qb_opp and pos[c] in SKILL_POS)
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
                if not (2 <= rb_n <= 3 and 3 <= wr_n <= 4 and 1 <= te_n <= eff_max_te):
                    continue
                # Preserve Cash QB stack legality & bring-back rule
                stk_n = rem_stk + c_stk + int(team[d] == cash_qb_team and pos[d] in PASS_POS)
                if stk_n < min_qb_stack or (max_qb_stack is not None and stk_n > max_qb_stack):
                    continue
                bb_n = rem_bb + c_bb + int(bool(cash_qb_opp) and team[d] == cash_qb_opp and pos[d] in SKILL_POS)
                if bb_n < min_bring_back or (max_bring_back is not None and bb_n > max_bring_back):
                    continue
                if site == "fd":
                    t_counts = pd.Series([team[i] for i in rem7] + [team[c], team[d]]).value_counts()
                    if int(t_counts.max()) > 4:
                        continue
                co_cd = float(co_occ[c, d])
                if co_cd > 2.5:
                    continue
                score_cd = (win_sh[c] + win_sh[d]) + 0.35 * (p90[c] + p90[d]) + 0.50 * (proj[c] + proj[d]) - 2.0 * co_cd
                pre_cands.append((score_cd, c, d, co_cd))
        if not pre_cands:
            continue
        used_anchors += 1
        pre_cands.sort(reverse=True)
        for _, c, d, co_cd in pre_cands[:12]:
            all_swapped_lu.append(sorted(rem7 + [c, d]))
            swap_meta.append({
                "out_pair": (a, b),
                "in_pair": (c, d),
                "out_co_occ_pct": co_ab,
                "in_co_occ_pct": co_cd,
            })

    if not all_swapped_lu:
        return []

    # Step 1: Rank swaps on pts_search
    inc = np.zeros((len(all_swapped_lu), m), dtype=np.float32)
    for r, lu in enumerate(all_swapped_lu):
        inc[r, lu] = 1.0
    met_s, _, _ = ss.score_candidates(
        inc, field, pts_search, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )

    by_anchor: dict[tuple[int, int], list[tuple[float, int]]] = {}
    for r, smeta in enumerate(swap_meta):
        by_anchor.setdefault(smeta["out_pair"], []).append((float(met_s["proxy_ev"].iat[r]), r))

    picked_rows = []
    for pair_key, scored_rs in by_anchor.items():
        scored_rs.sort(reverse=True)
        for _, r in scored_rs[:2]:
            picked_rows.append(r)

    # Step 2: Evaluate ONLY the winning swaps on pts_eval (out-of-sample) + field overlap
    inc_sel = inc[picked_rows]
    met_e, _, _ = ss.score_candidates(
        inc_sel, field, pts_eval, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )
    ov_sel = _field_overlap_metrics(inc_sel, xray["F_bin"])

    grouped: dict[tuple[int, int], list[dict]] = {}
    for k_i, r in enumerate(picked_rows):
        smeta = swap_meta[r]
        a, b = smeta["out_pair"]
        c, d = smeta["in_pair"]
        rec = {
            "out_a": f"{df['player_name'].iat[a]} ({pos[a]} {team[a]} ${int(sal[a]):,}, {fld_own[a]:.1f}%)",
            "out_b": f"{df['player_name'].iat[b]} ({pos[b]} {team[b]} ${int(sal[b]):,}, {fld_own[b]:.1f}%)",
            "in_c": f"{df['player_name'].iat[c]} ({pos[c]} {team[c]} ${int(sal[c]):,}, {fld_own[c]:.1f}%)",
            "in_d": f"{df['player_name'].iat[d]} ({pos[d]} {team[d]} ${int(sal[d]):,}, {fld_own[d]:.1f}%)",
            "out_sal": int(sal[a] + sal[b]),
            "in_sal": int(sal[c] + sal[d]),
            "out_co_occ_pct": round(smeta["out_co_occ_pct"], 2),
            "in_co_occ_pct": round(smeta["in_co_occ_pct"], 2),
            "proj_delta": round(float((proj[c] + proj[d]) - (proj[a] + proj[b])), 2),
            "p90_delta": round(float((p90[c] + p90[d]) - (p90[a] + p90[b])), 2),
            "sim_roi": round(float(met_e["sim_roi"].iat[k_i]), 2),
            "sim_roi_delta": round(float(met_e["sim_roi"].iat[k_i] - skel1_metrics["sim_roi"]), 2),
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
            "out_sal": items[0]["out_sal"],
            "out_co_occ_pct": items[0]["out_co_occ_pct"],
            "best_swaps": items[:2],
        })
    return out


# ---------------------------------------------------------------------------
# Section 3C & Section 4: Conditional Bust Board + Salary-Band Sweet Spots / Dead Zones
# ---------------------------------------------------------------------------

def build_conditional_bust_board(df: pd.DataFrame, xray: dict, cash_qb_idx: int) -> dict:
    """Top stacks & individual beneficiaries when the Cash QB finishes in his bottom bust_pct% of sims."""
    bust_stacks = [
        r for r in xray["stack_rows"]
        if r["qb_idx"] != cash_qb_idx and r["partner_idx"] >= 0 and r["field_pct"] >= 0.4
    ]
    bust_stacks.sort(key=lambda r: -(r["bust_gain_pp"] + 0.35 * r["win_edge_pp"]))

    active = np.where(df["is_active"].to_numpy(bool))[0]
    cash_qb_team = str(df["team"].iat[cash_qb_idx])
    cash_qb_opp = str(df["opponent"].iat[cash_qb_idx]) if "opponent" in df.columns else ""
    ou_arr = _num_col(df, "over_under", 44.0)
    sal_arr = _num_col(df, "salary", 0.0)
    def_labels = set(opt.DEFENSE_POSITION_LABELS)

    # Salaries of Cash QB's chalk pass-catchers for direct-salary-pivot tagging
    cqb_stack_sals = [
        float(sal_arr[i]) for i in active
        if str(df["team"].iat[i]) == cash_qb_team and str(df["position"].iat[i]) in PASS_POS
        and xray["field_own_pct"][i] >= 8.0
    ]

    indiv = []
    for i in active:
        if int(i) == int(cash_qb_idx) or xray["field_own_pct"][i] < 1.0:
            continue
        pos = str(df["position"].iat[i])
        if pos == "QB":
            continue
        tm = str(df["team"].iat[i])
        tier = str(df["eff_price_tier"].iat[i])
        if tm == cash_qb_team and pos == "RB":
            angle = "Cash-QB Team RB (TD steals)"
        elif tm == cash_qb_team and pos in def_labels:
            angle = "Cash-QB Team DST (Low-pass script)"
        elif cash_qb_opp and tm == cash_qb_opp and pos in def_labels:
            angle = "Opp DST vs Cash QB"
        elif cash_qb_opp and tm == cash_qb_opp:
            angle = "Same-Game Opp Skill"
        elif pos in PASS_POS and any(abs(float(sal_arr[i]) - cs) <= 600.0 for cs in cqb_stack_sals):
            angle = "Direct Salary Pivot off Stack"
        elif ou_arr[i] >= 46.5:
            angle = f"Alt High-Total ({ou_arr[i]:.1f} O/U)"
        elif tier == "Premium":
            angle = f"Pay-Up {pos} Anchor"
        else:
            angle = f"{tier} {pos} Leverage"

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
        "bust_pct": round(xray["bust_pct"], 1),
        "cash_qb_bust_cutoff_pts": round(xray["qb_bust_cutoff"], 2),
        "cash_qb_sim_mean": round(xray["qb_sim_mean"], 2),
        "cash_qb_sim_median": round(xray["qb_sim_median"], 2),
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
            edge = round(ws_sum - fp_sum, 1)
            signal = "UNDEROWNED EDGE (TARGET)" if edge >= 3.0 else ("OVERCROWDED (DEAD ZONE)" if edge <= -3.0 else "")
            rows.append({
                "position": p,
                "price_tier": t,
                "n_players": int(mask.sum()),
                "field_share_pct": round(fp_sum, 1),
                "win_share_pct": round(ws_sum, 1),
                "edge_pp": edge,
                "signal": signal,
            })
    return rows


# ---------------------------------------------------------------------------
# Terminal Report Printer (Pure ASCII-safe for Windows & Linux consoles)
# ---------------------------------------------------------------------------

def _fmt_slot_lineup(df: pd.DataFrame, idxs: list[int], cfg: dict, xray: dict, tags: dict[int, str]) -> pd.DataFrame:
    sel = df.iloc[idxs].copy().reset_index(drop=True)
    lu = opt.assign_roster_slots(sel, cfg["fixed_counts"], None, None)
    id_to_i = {str(df["player_id"].iat[i]): i for i in idxs}
    lu["_idx"] = [id_to_i[str(pid)] for pid in lu["player_id"]]
    lu["final_projection"] = [float(df["final_projection"].iat[i]) for i in lu["_idx"]]
    lu["field_own"] = [xray["field_own_pct"][i] for i in lu["_idx"]]
    lu["win_share"] = [xray["win_share_pct"][i] for i in lu["_idx"]]
    lu["ffc_own"] = [df["ffc_own_pct"].iat[i] for i in lu["_idx"]]
    lu["rs"] = [df["eff_role_security"].iat[i] for i in lu["_idx"]]
    lu["tag"] = [tags.get(i, "") for i in lu["_idx"]]
    return lu


def build_lane_recommendation(df: pd.DataFrame, cash_qb_idx: int, skeletons: list[dict],
                              forks: list[dict], two_for_twos: list[dict]) -> dict:
    """Recommend Lane A (Fade Cash QB), Lane B (Keep Cash QB & Break Dups), or Split from OOS metrics."""
    qb_name = str(df["player_name"].iat[cash_qb_idx])
    s1 = skeletons[0]["sim_metrics"] if skeletons else {"sim_roi": 0.0, "top1_pct": 0.0}
    best_a = forks[0] if forks else None
    all_b = [sw for blk in two_for_twos for sw in blk.get("best_swaps", [])]
    best_b = max(all_b, key=lambda x: x["sim_roi"]) if all_b else None

    a_roi = float(best_a["sim_roi"]) if best_a else -999.0
    a_t1 = float(best_a["top1_pct"]) if best_a else 0.0
    b_roi = float(best_b["sim_roi"]) if best_b else -999.0
    b_t1 = float(best_b["top1_pct"]) if best_b else 0.0
    c_roi = float(s1["sim_roi"])

    if best_a and (a_roi >= b_roi + 15.0 and a_t1 >= b_t1 + 0.25):
        lane = "LANE_A"
        headline = f"FADE {qb_name.upper()} + STACK (Lane A)"
        action_hint = f"Exclude {qb_name} + Cash Stack + Leaks, or target {best_a['qb_name']} + {', '.join(best_a['stack_mates'])}."
    elif best_b and (b_roi >= a_roi + 15.0 and b_t1 >= a_t1 + 0.25):
        lane = "LANE_B"
        headline = f"KEEP {qb_name.upper()}, BREAK DUPLICATION (Lane B)"
        action_hint = f"Keep {qb_name}, exclude Overowned Leaks/Enablers, and run Sim Engine."
    else:
        lane = "SPLIT"
        headline = "CLOSE CALL -- COMPETE BOTH LANES IN SIM ENGINE"
        action_hint = "Exclude Overowned Leaks/Enablers only (leave QB open) so Sim Engine competes Lane A & B head-to-head."

    a_txt = (f"Best Fade ({best_a['qb_name']} + {', '.join(best_a['stack_mates'])}: "
             f"{a_roi:+.1f}% OOS ROI, {a_t1:.2f}% Top-1%, {best_a['bust_top1_pct']:.2f}% Bust Top-1%)") if best_a else "No Fade"
    b_txt = (f"Best Keep-QB Swap ({b_roi:+.1f}% OOS ROI, {b_t1:.2f}% Top-1%)") if best_b else "No Swap"
    return {
        "recommended_lane": lane,
        "headline": headline,
        "reason": f"{a_txt} vs. {b_txt} vs. Cash Skeleton ({c_roi:+.1f}% OOS ROI).",
        "action_hint": action_hint,
        "cash_oos_roi": round(c_roi, 2),
        "best_lane_a_oos_roi": (round(a_roi, 2) if best_a else None),
        "best_lane_b_oos_roi": (round(b_roi, 2) if best_b else None),
    }


def print_report(site: str, slate_id: str, df: pd.DataFrame, cfg: dict, xray: dict,
                 qb_board: list[dict], cash_qb_idx: int, build_rules: dict,
                 skeletons: list[dict], triage: list[dict], triage_tags: dict[int, str],
                 forks: list[dict], twists: list[dict], two_for_twos: list[dict],
                 bust_board: dict, dead_zones: list[dict], timings: dict,
                 lane_rec: dict | None = None):
    bar = "=" * 102
    sub = "-" * 102
    print(f"\n{bar}")
    print(f" NFL CLASSIC SE GPP FIELD BLUEPRINT | {site.upper()} | {slate_id} | "
          f"Rules: QB+{build_rules['stack_size']}, BB={build_rules['bring_back']}, MaxTE={build_rules['max_te']} | OOS Eval")
    print(f"{bar}")
    if lane_rec:
        print(f" RECOMMENDED LANE: {lane_rec['recommended_lane']} -- {lane_rec['headline']}")
        print(f"   Why : {lane_rec['reason']}")
        print(f"   Do  : {lane_rec['action_hint']}")
        print(f"{bar}")

    # 0. Cash QB Gravity Board
    print("\n[0] CASH QB GRAVITY BOARD (Who anchors the slate's comfortable builds?)")
    print(f"  {'QB':<24} {'Tm':<4} {'Opp':<4} {'Sal':>6} {'Proj':>6} {'p10':>5} {'Imp':>5} {'Fav':>6} {'Mod%':>6} {'Fld%':>6} {'FFC%':>6} {'Score':>6}  Alert")
    for r in qb_board[:6]:
        star = " *" if r["idx"] == cash_qb_idx else "  "
        ffc_s = f"{r['ffc_own_pct']:5.1f}%" if r["ffc_own_pct"] is not None else "    --"
        print(f"{star}{r['player_name']:<24} {r['team']:<4} {r['opponent']:<4} ${r['salary']:>5,} "
              f"{r['proj']:>6.2f} {r['p10']:>5.1f} {r['implied_total']:>5.1f} {r['spread_fav']:>+6.1f} "
              f"{r['model_own_pct']:>5.1f}% {r['field_own_pct']:>5.1f}% {ffc_s} {r['cash_qb_score']:>+6.2f}  {r['ffc_alert']}")
    print("  (* = Selected Cash QB anchor for structural fade analysis; override with --cash-qb)")

    # 1. Chalk Lineup Skeletons
    print(f"\n{sub}")
    print("[1] THE FIELD'S HAND -- FULL CHALK LINEUP SKELETONS (Out-of-Sample SE GPP Sims)")
    print(sub)
    for k, sk in enumerate(skeletons, start=1):
        m = sk["sim_metrics"]
        cr = sk["crowd"]
        print(f"\n  SKELETON #{k}: {sk['label']}")
        print(f"  Sal ${m['salary']:,} | Proj {m['proj_sum']:.1f} | FldOwn {m['own_sum']:.1f}% | "
              f"OOS ROI {m['sim_roi']:+.1f}% | Top-1% {m['top1_pct']:.2f}% | Cash {m['cash_pct']:.1f}% | "
              f"Crowd: Fld>=6/9 {cr['pct_field_ge6']:.2f}%, MaxOv {cr['max_overlap']}/9, AvgSh {cr['avg_shared']:.2f}")
        lu = _fmt_slot_lineup(df, sk["player_indices"], cfg, xray, triage_tags)
        print(f"    {'Slot':<5} {'Player':<24} {'Tm':<4} {'Sal':>6} {'Proj':>6} {'Fld%':>6} {'FFC%':>6} {'WinSh%':>7} {'RS':>4}  Tag")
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
    print("[2] CHALK TRIAGE -- KEEP THE GOOD CHALK, ATTACK THE LEAKS")
    print(sub)
    print(f"  {'Verdict':<22} {'Player':<22} {'Pos':<4} {'Tm':<4} {'Sal':>6} {'Fld%':>6} {'FFC%':>6} {'WinSh%':>7} {'Edge':>6} {'T1x':>5} {'w/CQB':>6} {'RS':>4}  Alert")
    for r in triage[:28]:
        ffc_s = f"{r['ffc_own_pct']:5.1f}%" if r["ffc_own_pct"] is not None else "    --"
        print(f"  {r['verdict']:<22} {r['player_name']:<22} {r['position']:<4} {r['team']:<4} "
              f"${r['salary']:>5,} {r['field_own_pct']:>5.1f}% {ffc_s} {r['win_share_pct']:>6.1f}% "
              f"{r['win_edge_pp']:>+5.1f} {r['top1_mult']:>5.2f} {r['cond_with_cash_qb_pct']:>5.1f}% {r['role_security']:>4.0f}  {r['ffc_alert']}")

    # 3A. Fade the Cash QB, Keep the Good Chalk
    s1_m = skeletons[0]["sim_metrics"] if skeletons else {"sim_roi": 0.0}
    s1_cr = skeletons[0]["crowd"] if skeletons else {"pct_field_ge6": 0.0, "max_overlap": 0}
    print(f"\n{sub}")
    print(f"[3A] PIVOT LANE A -- FADE {df['player_name'].iat[cash_qb_idx].upper()} + STACK, KEEP GOOD CHALK (OOS Structural Forks)")
    print(sub)
    if not forks:
        print("  (No feasible structural forks found.)")
    for k, fk in enumerate(forks, start=1):
        roi_d = fk["sim_roi"] - s1_m["sim_roi"]
        stk_str = " + ".join([f"{fk['qb_name']} ({fk['qb_team']})"] + fk["stack_mates"])
        bb_str = (" | Bring-back: " + ", ".join(fk["bring_backs"])) if fk["bring_backs"] else ""
        cr = fk["crowd"]
        print(f"\n  FORK #{k}: {stk_str}{bb_str}  [Stack co-own: {fk['stack_field_co_occ_pct']:.1f}% | {fk['recipe']}]")
        print(f"  Sal ${fk['salary']:,} | Proj {fk['proj_sum']:.1f} | FldOwn {fk['own_sum']:.1f}% | "
              f"OOS ROI {fk['sim_roi']:+.1f}% ({roi_d:+.1f} vs Cash) | Top-1% {fk['top1_pct']:.2f}% | "
              f"Bust Top-1% {fk['bust_top1_pct']:.2f}% | Fld>=6/9 {cr['pct_field_ge6']:.2f}% (vs {s1_cr['pct_field_ge6']:.2f}%)")
        kept_str = ", ".join(f"{df['player_name'].iat[i]} ({df['position'].iat[i]})" for i in fk["kept_from_cash"])
        add_gc_str = ", ".join(f"{df['player_name'].iat[i]} ({df['position'].iat[i]} ${int(df['salary'].iat[i]):,}, {xray['field_own_pct'][i]:.1f}%)"
                               for i in fk["added_good_chalk"])
        lev_str = ", ".join(f"{df['player_name'].iat[i]} ({df['position'].iat[i]} ${int(df['salary'].iat[i]):,}, {xray['field_own_pct'][i]:.1f}%)"
                            for i in fk["leverage_pivots"])
        print(f"    Kept from Cash         ({len(fk['kept_from_cash'])}): {kept_str or 'None'}")
        print(f"    Added Good Chalk       ({len(fk['added_good_chalk'])}): {add_gc_str or 'None'}")
        print(f"    Leverage / Stack Pivots({len(fk['leverage_pivots'])}): {lev_str or 'None'}")

    # 3B. Keep the Cash QB -- Stack Twists & 2-for-2 Lock-and-Key Swaps
    print(f"\n{sub}")
    print(f"[3B] PIVOT LANE B -- KEEP {df['player_name'].iat[cash_qb_idx].upper()}, BREAK DUPLICATION (Stack Twists & Stack-Legal 2-for-2 Swaps)")
    print(sub)
    if twists:
        print("  Cash QB Stack Pairings in Field:")
        print(f"    {'Partner':<24} {'Pos':<4} {'Field%':>7} {'WinSh%':>7} {'Edge':>6} {'Top1x':>6}")
        for tw in twists:
            print(f"    {tw['partner_name']:<24} {tw['partner_pos']:<4} {tw['field_pct']:>6.2f}% "
                  f"{tw['win_share_pct']:>6.2f}% {tw['win_edge_pp']:>+5.2f} {tw['top1_mult']:>5.2f}x")
    if two_for_twos:
        print("\n  OOS-Verified Stack-Legal 2-for-2 'Break the Lock-and-Key' Swaps inside Skeleton #1:")
        for blk in two_for_twos:
            print(f"\n    BREAK PAIR (${blk['out_sal']:,}, {blk['out_co_occ_pct']:.1f}% field co-own):")
            print(f"      OUT: {blk['anchor_out'][0]}  +  {blk['anchor_out'][1]}")
            for sw in blk["best_swaps"]:
                cr = sw["crowd"]
                print(f"      IN : {sw['in_c']}  +  {sw['in_d']}  (${sw['in_sal']:,}, {sw['in_co_occ_pct']:.2f}% co-own)")
                print(f"           OOS ROI {sw['sim_roi']:+.1f}% ({sw['sim_roi_delta']:+.1f} vs Cash) | "
                      f"Top-1% {sw['top1_pct']:.2f}% | Fld>=6/9 {cr['pct_field_ge6']:.2f}% (vs {s1_cr['pct_field_ge6']:.2f}%) | "
                      f"Proj {sw['proj_delta']:+.1f} | p90 {sw['p90_delta']:+.1f}")

    # 3C. Conditional Cash-QB Bust Board
    print(f"\n{sub}")
    print(f"[3C] PIVOT LANE C -- IF {bust_board['cash_qb_name'].upper()} BUSTS "
          f"(<= {bust_board['cash_qb_bust_cutoff_pts']:.1f} pts, bottom {bust_board['bust_pct']:.0f}% | "
          f"sim mean {bust_board['cash_qb_sim_mean']:.1f}, med {bust_board['cash_qb_sim_median']:.1f})")
    print(sub)
    print("  Top Pivot QB Stacks Spiking in Cash-QB-Bust Sims:")
    print(f"    {'QB':<22} {'Partner':<22} {'Field%':>7} {'WinSh%':>7} {'BustSh%':>8} {'BustLift':>9}")
    for st in bust_board["top_pivot_stacks"]:
        print(f"    {st['qb_name']:<22} {st['partner_name']:<22} {st['field_pct']:>6.2f}% "
              f"{st['win_share_pct']:>6.2f}% {st['bust_win_share_pct']:>7.2f}% {st['bust_gain_pp']:>+8.2f}pp")
    print("\n  Top Non-QB Beneficiaries Spiking in Cash-QB-Bust Sims:")
    print(f"    {'Player':<23} {'Pos':<4} {'Tm':<4} {'Sal':>6} {'Fld%':>6} {'WinSh%':>7} {'BustSh%':>8} {'Lift':>7}  Angle")
    for b in bust_board["top_beneficiaries"]:
        print(f"    {b['player_name']:<23} {b['position']:<4} {b['team']:<4} ${b['salary']:>5,} "
              f"{b['field_own_pct']:>5.1f}% {b['win_share_pct']:>6.1f}% {b['bust_win_share_pct']:>7.1f}% "
              f"{b['bust_gain_pp']:>+6.2f}  {b['angle']}")

    # 4. Salary-Band Sweet Spots & Dead Zones
    print(f"\n{sub}")
    print("[4] SALARY-BAND SWEET SPOTS & DEAD ZONES (Field Roster % vs. Top-1% Win-Share %)")
    print(sub)
    print(f"  {'Pos':<5} {'Price Tier':<10} {'Players':>7} {'Field%':>8} {'WinSh%':>8} {'Edge':>8}  Signal")
    for dz in dead_zones:
        sig = f"  <-- {dz['signal']}" if dz["signal"] else ""
        print(f"  {dz['position']:<5} {dz['price_tier']:<10} {dz['n_players']:>7d} "
              f"{dz['field_share_pct']:>7.1f}% {dz['win_share_pct']:>7.1f}% {dz['edge_pp']:>+7.1f}pp{sig}")

    print(f"\n{bar}")
    print(f" Timings (s): {timings} | Note: Strategy/curation layer only (no ILP weight distortion).")
    print(f"{bar}\n")


# ---------------------------------------------------------------------------
# Per-Cash-QB Blueprint Assembly & Main Orchestration
# ---------------------------------------------------------------------------

def _build_view_for_cash_qb(df: pd.DataFrame, base_xray: dict, pts_search: np.ndarray, pts_eval: np.ndarray,
                            cash_qb_idx: int, qb_board: list[dict], cfg: dict, site: str, min_salary: int,
                            field: dict, contest_size: int, field_n: int, workers: int, fw,
                            min_s: int, max_s: int | None, min_b: int, max_b: int | None,
                            max_te: int, bust_pct: float) -> dict:
    """Build complete Skeletons + Triage + Lanes A/B/C for one Cash QB (reusing field & sims)."""
    xray = analyze_for_cash_qb(df, base_xray, pts_search, pts_eval, cash_qb_idx, bust_pct=bust_pct)

    skeletons = build_chalk_skeletons(
        df, xray, cash_qb_idx, cfg, site, min_salary,
        min_qb_stack=min_s, max_qb_stack=max_s,
        min_bring_back=min_b, max_bring_back=max_b,
        max_te=max_te, n_modal=3,
    )
    m = len(df)
    inc_sk = np.zeros((len(skeletons), m), dtype=np.float32)
    for r, sk in enumerate(skeletons):
        inc_sk[r, sk["player_indices"]] = 1.0
    sk_met, _, _ = ss.score_candidates(
        inc_sk, field, pts_eval, contest_size=contest_size, field_n=field_n, paid_frac=ss.PAID_FRAC, workers=workers, w=fw,
    )
    sk_ov = _field_overlap_metrics(inc_sk, xray["F_bin"])
    proj = _num_col(df, "final_projection")
    fld_own = xray["field_own_pct"]
    for r, sk in enumerate(skeletons):
        idxs = sk["player_indices"]
        sk["sim_metrics"] = {
            "salary": int(df["salary"].iloc[idxs].sum()),
            "proj_sum": round(float(proj[idxs].sum()), 2),
            "own_sum": round(float(fld_own[idxs].sum()), 1),
            "sim_roi": round(float(sk_met["sim_roi"].iat[r]), 2),
            "proxy_ev": round(float(sk_met["proxy_ev"].iat[r]), 4),
            "top1_pct": round(float(sk_met["top1_pct"].iat[r]), 2),
            "cash_pct": round(float(sk_met["cash_pct"].iat[r]), 2),
            "dup_exp": round(float(sk_met["dup_exp"].iat[r]), 2),
            "dup_factor": round(float(sk_met["dup_factor"].iat[r]), 4),
        }
        sk["crowd"] = sk_ov[r]

    triage, triage_tags = build_chalk_triage(df, xray, skeletons, cash_qb_idx, site)
    skel1_idx = skeletons[0]["player_indices"]
    skel1_met = skeletons[0]["sim_metrics"]

    forks = build_cash_qb_fade_forks(
        df, xray, triage, skel1_idx, cash_qb_idx, cfg, site, min_salary,
        field, pts_search, pts_eval, contest_size, field_n, workers,
        fw=fw, min_qb_stack=min_s, max_qb_stack=max_s,
        min_bring_back=min_b, max_bring_back=max_b, max_te=max_te, n_forks=3,
    )
    twists = build_cash_qb_twists(df, xray, cash_qb_idx)
    two_for_twos = build_two_for_two_pivots(
        df, xray, triage_tags, skel1_idx, skel1_met, cash_qb_idx, cfg, site, min_salary,
        field, pts_search, pts_eval, contest_size, field_n, workers,
        fw=fw, min_qb_stack=min_s, max_qb_stack=max_s,
        min_bring_back=min_b, max_bring_back=max_b, max_te=max_te, top_anchors=3,
    )
    bust_board = build_conditional_bust_board(df, xray, cash_qb_idx)
    sel_qb = qb_board[[r["idx"] for r in qb_board].index(cash_qb_idx)]
    lane_rec = build_lane_recommendation(df, cash_qb_idx, skeletons, forks, two_for_twos)

    return {
        "cash_qb_idx": cash_qb_idx,
        "selected_cash_qb": sel_qb,
        "xray": xray,
        "skeletons": skeletons,
        "triage": triage,
        "triage_tags": triage_tags,
        "forks": forks,
        "twists": twists,
        "two_for_twos": two_for_twos,
        "bust_board": bust_board,
        "lane_recommendation": lane_rec,
    }


def _serialize_view(df: pd.DataFrame, cfg: dict, view: dict) -> dict:
    xray = view["xray"]
    tags = view["triage_tags"]
    return {
        "selected_cash_qb": view["selected_cash_qb"],
        "lane_recommendation": view["lane_recommendation"],
        "chalk_skeletons": [
            {
                **{k: v for k, v in sk.items() if k != "player_indices"},
                "roster": _fmt_slot_lineup(df, sk["player_indices"], cfg, xray, tags)[
                    ["roster_slot", "player_id", "player_name", "position", "team", "salary",
                     "final_projection", "field_own", "ffc_own", "win_share", "rs", "tag"]
                ].to_dict(orient="records"),
            }
            for sk in view["skeletons"]
        ],
        "chalk_triage": view["triage"],
        "pivot_lane_a_cash_qb_fades": [
            {
                **{k: v for k, v in fk.items() if k not in ("player_indices", "kept_from_cash", "added_good_chalk", "leverage_pivots")},
                "kept_from_cash": [str(df["player_name"].iat[i]) for i in fk["kept_from_cash"]],
                "added_good_chalk": [str(df["player_name"].iat[i]) for i in fk["added_good_chalk"]],
                "leverage_pivots": [str(df["player_name"].iat[i]) for i in fk["leverage_pivots"]],
                "roster": _fmt_slot_lineup(df, fk["player_indices"], cfg, xray, tags)[
                    ["roster_slot", "player_id", "player_name", "position", "team", "salary",
                     "final_projection", "field_own", "win_share", "tag"]
                ].to_dict(orient="records"),
            }
            for fk in view["forks"]
        ],
        "pivot_lane_b_cash_qb_twists": view["twists"],
        "pivot_lane_b_two_for_two": view["two_for_twos"],
        "pivot_lane_c_cash_qb_bust": view["bust_board"],
    }


def run(site: str, slate_id: str, *, projections_csv: str | None = None, cheat_sheet_csv: str | None = None,
        cash_qb: str | None = None, stack_size: str = "1", bring_back: str = "0", max_te: int = 1,
        bust_pct: float = 25.0, alt_cash_qbs: int | None = None,
        n_sims: int = 5000, field_n: int = 15000, contest_size: int = 10000,
        seed: int = sm.DEFAULT_SEED, field_cache_dir: str | None = None, field_batch: int = 100000,
        workers: int = 4, use_dud: bool = True, out_json: str | None = None) -> dict:
    t_all = time.time()
    timings = {}
    if site not in ("dk", "fd"):
        raise SystemExit("--site must be 'dk' or 'fd'.")

    min_s, max_s, min_b, max_b = _parse_stack_rules(stack_size, bring_back)
    build_rules = {"stack_size": stack_size, "bring_back": bring_back, "max_te": max_te, "bust_pct": bust_pct}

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

    # 2. Run TWO disjoint correlated joint sim batches (search vs. out-of-sample eval)
    t0 = time.time()
    season, week = opt.infer_season_week_from_slate_id(slate_id)
    variance = sm.load_variance()
    dud = sc.load_dud_features(site, slate_id, season, week) if use_dud else \
        pd.DataFrame(columns=["player_id", "dud_rate", "role_security"])
    P = sc.build_sim_pool(fp, variance, dud)
    _, pts_search, _ = sim_joint.simulate_joint(P, site, variance, sim_joint.JointParams(), n_sims=n_sims, seed=seed + 1)
    _, pts_eval, _ = sim_joint.simulate_joint(P, site, variance, sim_joint.JointParams(), n_sims=n_sims, seed=seed + 101)
    timings["sims_2x"] = round(time.time() - t0, 2)

    # 3. Enrich pool, run Cash-QB-independent Field/Sim base X-Ray, and rank Cash QBs
    t0 = time.time()
    df = _attach_context_columns(fp, cs, pts_search, site)
    base_xray = build_field_base(df, field, pts_search)
    cash_qb_idx, qb_board = detect_cash_qbs(df, field_own_pct=base_xray["field_own_pct"], override_name=cash_qb)
    dead_zones = build_dead_zones(df, base_xray)
    timings["xray_base"] = round(time.time() - t0, 2)

    # 4. Build primary Cash-QB view (plus optional top-N alt Cash-QB views for instant UI toggling)
    t0 = time.time()
    n_views = alt_cash_qbs if alt_cash_qbs is not None else (2 if out_json else 1)
    target_qb_idxs = [cash_qb_idx]
    for r in qb_board:
        if len(target_qb_idxs) >= max(1, int(n_views)):
            break
        if r["idx"] not in target_qb_idxs:
            target_qb_idxs.append(r["idx"])

    views = {}
    for q_idx in target_qb_idxs:
        views[q_idx] = _build_view_for_cash_qb(
            df, base_xray, pts_search, pts_eval, q_idx, qb_board, cfg, site, min_salary,
            field, contest_size, field_n, workers, fw, min_s, max_s, min_b, max_b, max_te, bust_pct,
        )
    timings["views"] = round(time.time() - t0, 2)
    timings["total"] = round(time.time() - t_all, 2)

    primary = views[cash_qb_idx]
    print_report(
        site, slate_id, df, cfg, primary["xray"], qb_board, cash_qb_idx, build_rules,
        primary["skeletons"], primary["triage"], primary["triage_tags"],
        primary["forks"], primary["twists"], primary["two_for_twos"],
        primary["bust_board"], dead_zones, timings,
        lane_rec=primary["lane_recommendation"],
    )

    primary_ser = _serialize_view(df, cfg, primary)
    views_by_id = {
        str(df["player_id"].iat[q_idx]): _serialize_view(df, cfg, v)
        for q_idx, v in views.items()
    }
    payload = _json_clean({
        "schema_version": "v1",
        "site": site,
        "slate_id": slate_id,
        "contest_size": contest_size,
        "n_sims": n_sims,
        "eval_mode": "split_sample_oos",
        "field_n": field_n,
        "field_cache": finfo.get("cache", "n/a"),
        "build_rules": build_rules,
        "cash_qb_board": qb_board[:8],
        "default_cash_qb_id": str(df["player_id"].iat[cash_qb_idx]),
        **primary_ser,
        "salary_dead_zones": dead_zones,
        "views_by_cash_qb": views_by_id,
        "timings_s": timings,
    })

    if out_json:
        out_p = Path(out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, indent=2, allow_nan=False))
        print(f"Wrote JSON blueprint ({len(views_by_id)} Cash-QB view(s)) -> {out_p}")
    return payload


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default="dk", choices=["dk", "fd"])
    ap.add_argument("--slate-id", required=True, help="e.g. dk_classic_wk15_main_20Dec2026")
    ap.add_argument("--projections-csv", default=None, help="Optional override path to final_projections CSV")
    ap.add_argument("--cheat-sheet-csv", default=None, help="Optional override path to cheat_sheet CSV")
    ap.add_argument("--cash-qb", default=None, help="Override Cash QB anchor by player name or team (e.g. 'Jordan Love')")
    ap.add_argument("--stack-size", default="1", choices=["1", "2", "1+", "any"],
                    help="QB pass-catcher stack size for Cash/Forks/Swaps (default: 1 = exact QB+1)")
    ap.add_argument("--bring-back", default="0", choices=["0", "1", "1+", "any"],
                    help="Opposing skill bring-backs for Cash/Forks/Swaps (default: 0 = no bring-back)")
    ap.add_argument("--max-te", type=int, default=1, choices=[1, 2],
                    help="Max tight ends allowed (default: 1 = no TE in FLEX)")
    ap.add_argument("--bust-pct", type=float, default=25.0,
                    help="Bottom percentile defining a Cash-QB bust (default: 25.0)")
    ap.add_argument("--alt-cash-qbs", type=int, default=None,
                    help="Number of top Cash QBs to pre-compute in JSON (default: 2 with --out-json, else 1)")
    ap.add_argument("--n-sims", type=int, default=5000, help="Correlated joint sims per split (default 5000)")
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
        stack_size=args.stack_size,
        bring_back=args.bring_back,
        max_te=args.max_te,
        bust_pct=args.bust_pct,
        alt_cash_qbs=args.alt_cash_qbs,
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