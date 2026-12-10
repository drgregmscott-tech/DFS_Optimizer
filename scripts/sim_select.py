"""
sim_select.py -- sims selection layer, build step 2: contest scoring + lineup selection (DK classic only).

Takes the step-1 candidate pool (sim_candidates.py output) and picks lineups by scoring every candidate against a
simulated ownership field across ~10k joint sims, with duplicates penalized. This selects lineups FROM the sim results;
it does NOT validate the sims. The selection inherits every error in the sim (correlation not yet recalibrated) and in
the ownership model. Results are unproven against real contests; no payout data exists, so the metric is dup-adjusted
top-1% equity, not ROI.

Per sim s: field scores F_s (20k lineups); candidate pct_s = (# field lineups scoring MORE) / field_n;
top1 = pct < 1%, top10 = pct < 10%, cash = pct < paid_frac (reported only). Duplicates: dup = # field lineups identical
to the candidate, dup_exp = dup * contest_size / field_n, equity eq1_s = top1_s / (1 + dup_exp).
Greedy portfolio: pick 1 = best equity; each next pick maximizes the extra equity in sims where no prior pick already
finished top-1%, subject to max shared players <= max_shared. A second independent sim set (confirm) reports the numbers.

Seeds: candidates = seed (step 1), scoring = seed+1, field = seed+2, confirm = seed+3. Never the global RNG.
Writes ONLY under --out-dir, which must be outside the repo. Cash contests are refused (cash keeps the optimizer).
"""
import argparse
import json
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import optimizer as opt  # noqa: E402
import sim_candidates as sc  # noqa: E402
import sim_field  # noqa: E402
import sim_joint  # noqa: E402
import statline_model as sm  # noqa: E402

CONTESTS = {"3max": dict(n_pick=3, size=20000), "20max": dict(n_pick=20, size=50000), "se": dict(n_pick=1, size=10000)}
PAID_FRAC = 0.22
ROSTER_SIZE = 9

WAIVED_CHECKS = [
    "S5 max player ownership error 5.77 pp vs 2.0 bar (Gibbs 28.1% target, ~22% field), waived by the owner on "
    "2026-12-09. Cause: the real salary window cannot reach the top chalk players' ownership; the bound is unchanged.",
    "S8 cold run 10.5 min vs 10 min bar: minor miss, noted.",
]

ASSUMPTIONS = [
    "field ownership = estimated_ownership_pct from final_projections (v2 model), DK only",
    "field = 20k-lineup sample with salary floor $49,700 and the real stack-k mix, ownership/stack calibrated, no "
    "resampling with replacement",
    "duplicates scaled to contest_size (a default placeholder unless --contest-size is given); equity split = "
    "1/(1 + expected dups)",
    "metric = dup-adjusted top-1% equity; no payout data exists, so this is not ROI",
    "sim correlation is not recalibrated (step 3)",
    "candidate pool = step-1 sim candidates plus any extra lineups",
    "RESULTS UNPROVEN AGAINST REAL CONTESTS: selection from sims, not validation of the sims",
]


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

def _meta_path_for(path: Path) -> Path:
    name = re.sub(r"^sim_candidates_", "sim_candidates_meta_", path.name)
    return path.with_name(name.rsplit(".", 1)[0] + ".json")


def load_candidates(path, fp: pd.DataFrame, extra_path=None, *, slate_id=None):
    """Read the step-1 candidate CSV (+ optional optimizer lineups_multi CSV, ids prefixed X_).
    Refuses if the step-1 meta is missing, status != "ok", or its slate id differs from `slate_id`.
    Returns (cands_df, incidence[n_cand, m]) with incidence over `fp` row order."""
    path = Path(path)
    mp_ = _meta_path_for(path)
    if not mp_.exists():
        raise SystemExit(f"step-1 meta not found next to candidates: {mp_}")
    meta = json.loads(mp_.read_text())
    if meta.get("status") != "ok":
        raise SystemExit(f"step-1 candidate pool status is {meta.get('status')!r} ({meta.get('fail_reasons')}); refusing.")
    if slate_id is not None and meta.get("slate_id") != slate_id:
        raise SystemExit(f"candidate pool is for slate {meta.get('slate_id')!r}, not {slate_id!r}; refusing.")
    id_row = {str(p): i for i, p in enumerate(fp["player_id"])}
    sets, rows = [], []
    cand = pd.read_csv(path, dtype=str)
    for cid, s in zip(cand["cand_id"], cand["player_ids"]):
        sets.append(tuple(s.split("|")))
        rows.append(dict(cand_id=cid, source="sim"))
    seen = {tuple(sorted(s)) for s in sets}
    n_extra_dupes = 0
    if extra_path:
        ex = pd.read_csv(extra_path, dtype={"player_id": str, "lineup_id": str})
        for lid, g in ex.groupby("lineup_id", sort=False):
            ids = tuple(g["player_id"].astype(str))
            if tuple(sorted(ids)) in seen:
                n_extra_dupes += 1
                continue
            seen.add(tuple(sorted(ids)))
            sets.append(ids)
            rows.append(dict(cand_id=f"X_{lid}", source="baseline"))
    inc = np.zeros((len(sets), len(fp)), dtype=np.float32)
    for r, ids in enumerate(sets):
        if len(ids) != ROSTER_SIZE:
            raise SystemExit(f"candidate {rows[r]['cand_id']} has {len(ids)} players, expected {ROSTER_SIZE}")
        for i in ids:
            if i not in id_row:
                raise SystemExit(f"candidate {rows[r]['cand_id']} has unknown player_id {i}")
            inc[r, id_row[i]] = 1.0
    fin = pd.to_numeric(fp["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    own = pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0).to_numpy(float)
    sal = pd.to_numeric(fp["salary"], errors="coerce").fillna(0.0).to_numpy(float)
    df = pd.DataFrame(rows)
    df["player_ids"] = ["|".join(sorted(s)) for s in sets]
    df["proj_sum"] = inc @ fin
    df["own_sum"] = inc @ own
    df["salary"] = inc @ sal
    df.attrs["n_extra_duplicates_dropped"] = n_extra_dupes
    df.attrs["step1_rules"] = meta.get("rules") or {}
    return df, inc


def _inc_ids(inc: np.ndarray, roster_size: int = ROSTER_SIZE) -> np.ndarray:
    r, c = np.nonzero(inc > 0)
    counts = np.bincount(r, minlength=inc.shape[0])
    if not (counts == roster_size).all():
        raise ValueError(f"every candidate must have exactly {roster_size} players")
    return c.reshape(inc.shape[0], roster_size)  # row-major nonzero => sorted per row


def dup_counts(incidence_ids: np.ndarray, field_mat: np.ndarray, w=None) -> np.ndarray:
    """Weight (count when w is None) of field lineups whose sorted 9 ids equal each candidate's.
    incidence_ids: [n_cand, 9] row indices."""
    wt = np.ones(len(field_mat)) if w is None else np.asarray(w, float)
    cnt = Counter()
    for key, wi in zip(map(tuple, np.sort(field_mat, axis=1).tolist()), wt):
        cnt[key] += float(wi)
    return np.array([cnt.get(tuple(sorted(r)), 0.0) for r in np.asarray(incidence_ids).tolist()], dtype=np.float64)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def score_candidates(inc, field, pts, *, contest_size, field_n, paid_frac, chunk=250, workers=1, w=None,
                     roster_size=ROSTER_SIZE, field_mat=None):
    """Score every candidate against the field on every sim. inc: [n_cand, m]; pts: [m, S]; field: index dict.
    `w` = optional per-lineup field weights (default all 1): finish percentile = weight of field lineups scoring MORE
    than the candidate / total weight; dup = weight of identical field lineups.
    Returns (metrics_df, top1_ind[n_cand, S] bool, eq_weight[n_cand]); metrics_df.attrs["ind"] holds the top1/top10/cash
    boolean matrices. All sums are done in float64 over exact float32 inputs, so a candidate identical to a field
    lineup scores exactly equal to it (ties are not "above")."""
    F = sim_field.field_matrix(field) if field_mat is None else np.asarray(field_mat)
    N = F.shape[0]
    C = _inc_ids(inc, roster_size)
    n_c, S = C.shape[0], pts.shape[1]
    wt = np.ones(N) if w is None else np.asarray(w, float)
    w_tot = float(wt.sum())
    starts = list(range(0, S, chunk))

    def work(s0):
        p = np.asarray(pts[:, s0:s0 + chunk], dtype=np.float64)
        fs = p[F[:, 0]].copy()
        for col in range(1, F.shape[1]):
            fs += p[F[:, col]]
        order = np.argsort(fs, axis=0, kind="stable")
        fs = np.take_along_axis(fs, order, axis=0)
        cw = np.zeros((N + 1, fs.shape[1]))
        np.cumsum(wt[order], axis=0, out=cw[1:])
        cs = p[C[:, 0]].copy()
        for col in range(1, C.shape[1]):
            cs += p[C[:, col]]
        cg = np.empty(cs.shape, dtype=np.float64)  # weighted fraction of the field scoring MORE than the candidate
        for j in range(cs.shape[1]):
            pos = np.searchsorted(fs[:, j], cs[:, j], side="right")
            cg[:, j] = (w_tot - cw[pos, j]) / w_tot
        return s0, cs, cg

    if workers > 1:
        with ThreadPoolExecutor(workers) as ex:
            parts = list(ex.map(work, starts))
    else:
        parts = [work(s0) for s0 in starts]
    cs_all = np.zeros((n_c, S))
    cg_all = np.zeros((n_c, S), dtype=np.float64)
    for s0, cs, cg in parts:
        cs_all[:, s0:s0 + cs.shape[1]] = cs
        cg_all[:, s0:s0 + cs.shape[1]] = cg
    top1 = cg_all < 0.01
    top10 = cg_all < 0.10
    cash = cg_all < paid_frac
    dup = dup_counts(C, F, wt)
    scale = contest_size / field_n
    dup_exp = dup * scale
    eq_weight = 1.0 / (1.0 + dup_exp)
    out = pd.DataFrame({
        "dup": dup, "dup_exp": dup_exp,
        "top1_pct": top1.mean(axis=1) * 100, "top10_pct": top10.mean(axis=1) * 100,
        "cash_pct": cash.mean(axis=1) * 100,
        "eq1_pct": top1.mean(axis=1) * eq_weight * 100,
        "mean_pts": cs_all.mean(axis=1), "sd_pts": cs_all.std(axis=1, ddof=1),
        "p90_pts": np.percentile(cs_all, 90, axis=1),
    })
    for nm in ("top1", "top10", "cash"):
        p_ = out[f"{nm}_pct"].to_numpy() / 100.0
        out[f"se_{nm}"] = np.sqrt(p_ * (1 - p_) / S) * 100
    out.attrs["ind"] = {"top1": top1, "top10": top10, "cash": cash}
    return out, top1, eq_weight


def paired_diff(a: np.ndarray, b: np.ndarray):
    """Paired difference of two per-sim indicator rows in percentage points and its standard error."""
    d = a.astype(np.float64) - b.astype(np.float64)
    se = d.std(ddof=1) / np.sqrt(len(d)) * 100.0 if len(d) > 1 else float("nan")
    return float(d.mean() * 100.0), float(se)


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------

def greedy_select(metrics: pd.DataFrame, top1_ind: np.ndarray, eq_weight: np.ndarray, cand_sets: dict,
                  n_pick: int, max_shared: int, max_exposure=None) -> pd.DataFrame:
    """Greedy marginal-coverage pick. metrics needs cand_id, top10_pct, proj_sum (row-aligned with top1_ind).
    gain_c = eq_weight_c * mean_s(top1_c,s and not covered_s); ties by (top10 desc, proj_sum desc, cand_id asc).
    Fewer than n_pick eligible candidates sets out.attrs["fail_reason"].
    max_exposure (fraction 0-1, None = off): a player is ineligible once he is in floor(max_exposure * n_pick) picks
    (minimum 1). 1.0 is a no-op."""
    ids = metrics["cand_id"].tolist()
    n, S = top1_ind.shape
    order = sorted(range(n), key=lambda i: (-float(metrics["top10_pct"].iat[i]), -float(metrics["proj_sum"].iat[i]), ids[i]))
    covered = np.zeros(S, dtype=bool)
    picked, rows = [], []
    eligible = np.ones(n, dtype=bool)
    exp_cap = None if max_exposure is None else max(1, int(np.floor(max_exposure * n_pick + 1e-9)))
    exp_count: dict = {}
    while len(picked) < n_pick:
        unc = (top1_ind & ~covered[None, :]).sum(axis=1)
        gain = unc * eq_weight / S
        best = None
        for i in order:
            if not eligible[i]:
                continue
            if best is None or gain[i] > gain[best] + 1e-15:
                best = i
        if best is None:
            break
        shared = max([len(cand_sets[ids[best]] & cand_sets[ids[p]]) for p in picked] or [0])
        rows.append(dict(pick_rank=len(picked) + 1, cand_id=ids[best], gain_eq1_pct=float(gain[best] * 100),
                         max_shared_with_prior_picks=shared, row=best))
        picked.append(best)
        eligible[best] = False
        covered |= top1_ind[best]
        for i in range(n):
            if eligible[i] and len(cand_sets[ids[i]] & cand_sets[ids[best]]) > max_shared:
                eligible[i] = False
        if exp_cap is not None:
            for pid in cand_sets[ids[best]]:
                exp_count[pid] = exp_count.get(pid, 0) + 1
            full = {pid for pid, c in exp_count.items() if c >= exp_cap}
            if full:
                for i in range(n):
                    if eligible[i] and (cand_sets[ids[i]] & full):
                        eligible[i] = False
    out = pd.DataFrame(rows)
    if len(picked) < n_pick:
        exp_txt = "" if exp_cap is None else f", max_exposure={max_exposure}"
        out.attrs["fail_reason"] = (f"only {len(picked)} of {n_pick} picks possible under max_shared={max_shared}"
                                    f"{exp_txt} ({n} candidates)")
    else:
        out.attrs["fail_reason"] = None
    return out


def player_readout(fp, inc, top1_ind, pick_rows, field, field_n, w=None, field_mat=None) -> pd.DataFrame:
    """Per player: top-1% rate when rostered (across candidates x sims), selected-portfolio exposure, field ownership,
    leverage = portfolio exposure - field ownership. Information only."""
    S = top1_ind.shape[1]
    per_cand = top1_ind.sum(axis=1).astype(np.float64)
    n_with = inc.sum(axis=0)
    rate = np.where(n_with > 0, (inc.T @ per_cand) / np.maximum(n_with * S, 1), np.nan) * 100
    exp_ = inc[pick_rows].mean(axis=0) * 100 if len(pick_rows) else np.zeros(inc.shape[1])
    own = pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0).to_numpy(float)
    F = sim_field.field_matrix(field) if field_mat is None else np.asarray(field_mat)
    wt = np.ones(len(F)) if w is None else np.asarray(w, float)
    sim_own = sum(np.bincount(F[:, c], weights=wt, minlength=len(fp)) for c in range(F.shape[1])) / wt.sum() * 100
    return pd.DataFrame({
        "player_id": fp["player_id"].to_numpy(), "player_name": fp["player_name"].to_numpy(),
        "position": fp["position"].to_numpy(), "team": fp["team"].to_numpy(), "salary": fp["salary"].to_numpy(),
        "final_projection": fp["final_projection"].to_numpy(), "field_own_target_pct": own,
        "field_own_sim_pct": sim_own, "n_candidates_with": n_with.astype(int),
        "top1_rate_when_rostered_pct": rate, "portfolio_exposure_pct": exp_,
        "leverage_pp": exp_ - own,
    })


def _lineups_long(picks: pd.DataFrame, cands: pd.DataFrame, metrics: pd.DataFrame, fp: pd.DataFrame, cfg: dict):
    pdx = fp.set_index("player_id", drop=False)
    out = []
    for _, r in picks.iterrows():
        c = cands.iloc[int(r["row"])]
        sel = pdx.loc[c["player_ids"].split("|")].copy().reset_index(drop=True)
        lu = opt.assign_roster_slots(sel, cfg["fixed_counts"], None, None)
        lu = lu.merge(fp[["player_id", "final_projection", "estimated_ownership_pct"]], on="player_id", how="left")
        lu.insert(0, "lineup_id", int(r["pick_rank"]))
        m = metrics.iloc[int(r["row"])]
        lu["pick_rank"] = int(r["pick_rank"])
        lu["cand_id"] = c["cand_id"]
        lu["top1_pct"] = float(m["top1_pct"])
        lu["eq1_pct"] = float(m["eq1_pct"])
        lu["dup_exp"] = float(m["dup_exp"])
        out.append(lu)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def validate_picks(picks_sets: list, fp: pd.DataFrame, cfg: dict, max_shared: int, rules=None) -> list:
    """S4 legality: validate_lineup, validate_stack (QB+1, no bring-back), no skill vs opposing DST, unique, overlap cap.
    `rules` = the step-1 meta rules: min_salary, min_projection (locked ids exempt) and exclude_skill_vs_opp_dst are
    re-checked per pick. rules=None keeps the original checks only."""
    r1 = rules or {}
    min_sal = int(r1.get("min_salary") or 0)
    min_proj = float(r1.get("min_projection") or 0)
    locked = set(r1.get("locked_ids") or [])
    excl_dst = bool(r1.get("exclude_skill_vs_opp_dst", True))
    fails = []
    pdx = fp.set_index("player_id", drop=False)
    for k, ids in enumerate(picks_sets, start=1):
        try:
            sel = pdx.loc[sorted(ids)].copy().reset_index(drop=True)
            lineup = opt.assign_roster_slots(sel, cfg["fixed_counts"], None, None)
            opt.validate_lineup(lineup, cfg["cap"], cfg["roster_slots"])
            qbt = sel.loc[sel["position"] == "QB", "team"].iloc[0]
            opt.validate_stack(lineup, "qb", stack_size=1, stack_positions={"WR", "TE"}, bring_back=False,
                               target_team=qbt)
            if excl_dst:
                dst = sel[sel["position"] == "DST"].iloc[0]
                assert not ((sel["team"] == dst["opponent"]) & (sel["position"] != "DST")).any(), "skill vs opposing DST"
            if min_sal:
                assert int(sel["salary"].sum()) >= min_sal, f"salary {int(sel['salary'].sum())} below min salary {min_sal}"
            if min_proj > 0:
                low = sel[(sel["final_projection"] < min_proj) & ~sel["player_id"].isin(locked)]
                assert low.empty, f"player below min projection {min_proj}: {sorted(low['player_id'])[:3]}"
        except Exception as exc:  # noqa: BLE001
            fails.append((k, str(exc)[:120]))
    keys = [tuple(sorted(s)) for s in picks_sets]
    if len(set(keys)) != len(keys):
        fails.append((0, "duplicate lineups among picks"))
    for i in range(len(picks_sets)):
        for j in range(i):
            if len(set(picks_sets[i]) & set(picks_sets[j])) > max_shared:
                fails.append((i + 1, f"shares more than {max_shared} players with pick {j + 1}"))
    return fails


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _git_head() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _sim_points(P, variance, params, n, seed):
    _, pts, _ = sim_joint.simulate_joint(P, "dk", variance, params, n_sims=n, seed=seed)
    return pts


def cf_min_salary() -> int:
    return int(sim_field.cf.MIN_SALARY)


def run(site, slate_id, candidates, *, contest, contest_size=None, n_sims=10000, field_n=20000,
        seed=sm.DEFAULT_SEED, max_shared=6, extra_lineups=None, workers=4, field_cache_dir=None,
        field_batch=100000, params=sim_joint.JointParams(), use_dud=True,
        field_min_salary=cf_min_salary(), weighted_field=False, n_pick=None, max_exposure=None,
        confirm_sims=None) -> dict:
    """Pure apart from the optional field cache. Returns dict with picks, scores, readout, lineups, meta, confirm."""
    t_all = time.time()
    if contest == "cash":
        raise SystemExit("cash contests are refused: cash keeps the projection optimizer (sims showed no edge there).")
    if contest not in CONTESTS:
        raise SystemExit(f"contest must be one of {sorted(CONTESTS)} (got {contest!r})")
    if site != "dk":
        raise SystemExit("sim_select step 2 is DK classic only (--site dk).")
    config = opt.SITE_CONFIGS[site]
    fixed_counts, flex_count = opt.parse_roster_requirements(config["roster_slots"])
    cfg = dict(cap=config["salary_cap"], fixed_counts=fixed_counts, flex_count=flex_count,
               roster_slots=config["roster_slots"])
    fp = opt.load_final_projections(site, slate_id).reset_index(drop=True)
    if opt.is_showdown_pool(fp):
        raise SystemExit("Showdown slates are not supported in step 2 (DK classic only).")
    fp["player_id"] = fp["player_id"].astype(str)
    n_pick_source = "cli" if n_pick else "contest"
    n_pick = int(n_pick) if n_pick else CONTESTS[contest]["n_pick"]
    if not 1 <= n_pick <= 150:
        raise SystemExit(f"--n-pick must be 1-150 (got {n_pick})")
    size_src = "cli" if contest_size else "default"
    contest_size = int(contest_size or CONTESTS[contest]["size"])

    cands, inc = load_candidates(candidates, fp, extra_lineups, slate_id=slate_id)
    cand_sets = {cid: set(s.split("|")) for cid, s in zip(cands["cand_id"], cands["player_ids"])}
    timings = {}

    t0 = time.time()
    try:
        field, finfo = sim_field.build_field(fp, field_n, seed + 2, field_batch, cache_dir=field_cache_dir,
                                             min_salary=field_min_salary, weighted=weighted_field)
    except RuntimeError as exc:
        meta = {"status": "fail", "fail_reasons": [f"field calibration fallback at iteration 0: {exc}"],
                "git_head": _git_head(), "site": site, "slate_id": slate_id, "contest": contest,
                "field_min_salary": int(field_min_salary), "assumptions": ASSUMPTIONS}
        return {"picks": pd.DataFrame(), "scores": pd.DataFrame(), "readout": pd.DataFrame(),
                "lineups": pd.DataFrame(), "meta": meta, "confirm": {}, "validation_failures": []}
    fw = finfo.get("w")
    fsum_df, fsum = sim_field.field_summary(fp, field, field_n, w=fw)
    fsum["fallback_fired"] = bool(finfo.get("fallback_fired"))
    timings["field"] = time.time() - t0
    pl = fsum_df[fsum_df["kind"] == "player"].assign(
        err=lambda d: (d["field"] - d["target"]).abs(), err_unw=lambda d: (d["field_unweighted"] - d["target"]).abs())
    field_cal = dict(accepted=finfo.get("accepted"), batches=finfo.get("batches"),
                     fallback_iteration=finfo.get("fallback_iteration"),
                     top5_player_errors_weighted_pp=[
                         dict(name=r["name"], target=float(r["target"]), field=float(r["field"]), err=float(r["err"]))
                         for _, r in pl.nlargest(5, "err").iterrows()],
                     top5_player_errors_unweighted_pp=[
                         dict(name=r["name"], target=float(r["target"]), field=float(r["field_unweighted"]),
                              err=float(r["err_unw"])) for _, r in pl.nlargest(5, "err_unw").iterrows()])
    winfo = finfo.get("weights") or {}
    wfail = sim_field.weight_guards(winfo, field_n) if winfo else []
    if wfail:
        timings["total"] = time.time() - t_all
        meta = {"status": "fail", "fail_reasons": wfail, "git_head": _git_head(), "site": site, "slate_id": slate_id,
                "contest": contest, "field_summary": fsum, "field_calibration": field_cal, "field_weights": winfo,
                "field_min_salary": int(field_min_salary), "timings_s": {k_: round(v, 2) for k_, v in timings.items()},
                "assumptions": ASSUMPTIONS}
        return {"picks": pd.DataFrame(), "scores": pd.DataFrame(), "readout": pd.DataFrame(),
                "lineups": pd.DataFrame(), "meta": meta, "confirm": {}, "field_summary_df": fsum_df,
                "validation_failures": []}
    run_warnings = []
    fired = bool(finfo.get("fallback_fired"))
    acc = finfo.get("accepted") or []
    stop_it = finfo.get("fallback_iteration")
    best_it = finfo.get("best_iteration", 0)
    fb_msg = None
    if fired:
        at_stop = acc[stop_it] if (stop_it is not None and 0 <= stop_it < len(acc)) else (acc[-1] if acc else None)
        fb_msg = (f"Field calibration stopped early (iteration {stop_it}, only {at_stop} lineups passed the salary "
                  f"window). The field was built from the best earlier calibration (iteration {best_it}). "
                  f"Field-vs-ownership errors are in the field summary.")
        run_warnings.append(fb_msg)
    field_fallback = dict(fired=fired, iteration=stop_it, best_iteration=best_it,
                          accepted_at_stop=(at_stop if fired else None), message=fb_msg)
    for msg in run_warnings:
        print(f"WARNING: {msg}", file=sys.stderr)

    t0 = time.time()
    season, week = opt.infer_season_week_from_slate_id(slate_id)
    variance = sm.load_variance()
    dud = sc.load_dud_features(site, slate_id, season, week) if use_dud else \
        pd.DataFrame(columns=["player_id", "dud_rate", "role_security"])
    P = sc.build_sim_pool(fp, variance, dud)
    pts = _sim_points(P, variance, params, n_sims, seed + 1)
    timings["sims"] = time.time() - t0

    t0 = time.time()
    metrics, top1_ind, eq_w = score_candidates(inc, field, pts, contest_size=contest_size, field_n=field_n,
                                               paid_frac=PAID_FRAC, workers=workers, w=fw)
    scores = pd.concat([cands.reset_index(drop=True), metrics], axis=1)
    timings["scoring"] = time.time() - t0

    t0 = time.time()
    picks = greedy_select(scores, top1_ind, eq_w, cand_sets, n_pick, max_shared, max_exposure=max_exposure)
    timings["select"] = time.time() - t0
    fail_reasons = []
    if picks.attrs.get("fail_reason"):
        fail_reasons.append(picks.attrs["fail_reason"])
    pick_rows = picks["row"].astype(int).tolist() if len(picks) else []
    pick_sets = [sorted(cand_sets[scores["cand_id"].iat[r]]) for r in pick_rows]
    legal_fails = validate_picks(pick_sets, fp, cfg, max_shared, rules=cands.attrs.get("step1_rules"))
    if legal_fails:
        fail_reasons.append(f"legality failures: {legal_fails[:5]}")

    # ---- confirm on an independent sim set (information only) ----
    t0 = time.time()
    n_conf = int(confirm_sims) if confirm_sims else n_sims  # information-only pass; runs after the picks are fixed
    pts_c = _sim_points(P, variance, params, n_conf, seed + 3)
    base_rows = [i for i, s in enumerate(scores["source"]) if s == "baseline"][:n_pick]
    conf_rows = pick_rows + base_rows
    confirm = {}
    if conf_rows:
        mc, t1c, _ = score_candidates(inc[conf_rows], field, pts_c, contest_size=contest_size, field_n=field_n,
                                      paid_frac=PAID_FRAC, workers=workers, w=fw)
        ind = mc.attrs["ind"]
        k = len(pick_rows)
        cov = lambda a: float(a.any(axis=0).mean() * 100) if len(a) else None  # noqa: E731
        confirm = dict(picks=mc.iloc[:k].reset_index(drop=True), baseline=mc.iloc[k:].reset_index(drop=True),
                       ind_picks={n_: v[:k] for n_, v in ind.items()}, ind_base={n_: v[k:] for n_, v in ind.items()},
                       pick_rows=pick_rows, base_rows=base_rows,
                       coverage_top1_picks_pct=cov(ind["top1"][:k]), coverage_top1_base_pct=cov(ind["top1"][k:]))
        if k and len(base_rows):
            confirm["paired_top1_pick1_vs_base1_pp"], confirm["paired_top1_se"] = paired_diff(
                ind["top1"][0], ind["top1"][k])
    timings["confirm"] = time.time() - t0

    readout = player_readout(fp, inc, top1_ind, pick_rows, field, field_n, w=fw)
    lineups = _lineups_long(picks, cands, metrics, fp, cfg) if len(picks) else pd.DataFrame()
    timings["total"] = time.time() - t_all

    meta = {
        "status": "fail" if fail_reasons else "ok", "fail_reasons": fail_reasons, "git_head": _git_head(),
        "site": site, "slate_id": slate_id, "contest": contest, "n_pick": n_pick, "max_shared": max_shared,
        "n_pick_source": n_pick_source, **({"confirm_sims": n_conf} if confirm_sims else {}), **({"max_exposure": max_exposure} if max_exposure is not None else {}),
        "contest_size": contest_size, "contest_size_source": size_src, "field_n": field_n, "paid_frac": PAID_FRAC,
        "n_sims": n_sims, "seeds": dict(candidate=seed, scoring=seed + 1, field=seed + 2, confirm=seed + 3),
        "n_candidates": {k_: int(v) for k_, v in cands["source"].value_counts().items()},
        "n_extra_duplicates_dropped": int(cands.attrs.get("n_extra_duplicates_dropped", 0)),
        "field_summary": fsum, "field_calibration": field_cal, "field_weights": winfo, "field_min_salary": int(field_min_salary),
        "field_cache": finfo.get("cache", "n/a"),
        "field_fallback": field_fallback, "warnings": run_warnings,
        "timings_s": {k_: round(v, 2) for k_, v in timings.items()},
        "waived_checks": WAIVED_CHECKS, "weighted_field": bool(weighted_field),
        "assumptions": ASSUMPTIONS + (["field reweighted to match ownership (generalized iterative scaling); cap 5x; "
                                       "effective field size reported"] if weighted_field else []) + [f"field salary floor = ${int(field_min_salary):,} (default is the real-contest fit)"],
        "confirm_summary": ({
            "coverage_top1_picks_pct": confirm.get("coverage_top1_picks_pct"),
            "coverage_top1_baseline_pct": confirm.get("coverage_top1_base_pct"),
            "paired_top1_pick1_vs_baseline1_pp": confirm.get("paired_top1_pick1_vs_base1_pp"),
            "paired_top1_se": confirm.get("paired_top1_se"),
        } if confirm else None),
    }
    return {"picks": picks, "scores": scores, "readout": readout, "lineups": lineups, "meta": meta,
            "confirm": confirm, "field_summary_df": fsum_df, "inc": inc, "cands": cands, "fp": fp,
            "validation_failures": legal_fails}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default="dk")
    ap.add_argument("--slate-id", required=True)
    ap.add_argument("--candidates", required=True, help="step-1 sim_candidates_<tag>.csv (meta json beside it)")
    ap.add_argument("--contest", required=True, help="3max | 20max | se (cash is refused)")
    ap.add_argument("--contest-size", type=int, default=None, help="real contest size (default is a placeholder)")
    ap.add_argument("--n-sims", type=int, default=10000)
    ap.add_argument("--field-n", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=sm.DEFAULT_SEED)
    ap.add_argument("--max-shared", type=int, default=6, help="max players two picks may share (CLI default 6)")
    ap.add_argument("--confirm-sims", type=int, default=None,
                    help="sims for the information-only confirm pass (default: same as --n-sims). Picks do not depend on it")
    ap.add_argument("--n-pick", type=int, default=None, help="number of lineups to pick, 1-150 (default: the contest's)")
    ap.add_argument("--max-exposure", type=float, default=None,
                    help="percent 1-100: a player is dropped once in floor(pct/100 * n_pick) picks (default off)")
    ap.add_argument("--extra-lineups", default=None, help="optimizer lineups_multi CSV; ids become X_<lineup_id>")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--field-cache-dir", default=None)
    ap.add_argument("--field-batch", type=int, default=100000)
    ap.add_argument("--weighted-field", action="store_true",
                    help="experimental, default off: reweight the sampled field to match ownership (5x cap; guards G1/G2 "
                         "fail the run if the cap binds or the effective field size collapses)")
    ap.add_argument("--out-dir", required=True, help="must be outside the repo")
    args = ap.parse_args(argv)

    out = Path(args.out_dir).resolve()
    repo = REPO.resolve()
    if out == repo or repo in out.parents:
        raise SystemExit(f"--out-dir {out} is inside the repo {repo}; refusing (output/ is git-tracked).")
    if args.contest == "cash":
        raise SystemExit("cash contests are refused: cash keeps the projection optimizer.")
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(args.field_cache_dir).resolve() if args.field_cache_dir else out / "field_cache"
    if cache == repo or repo in cache.parents:
        raise SystemExit(f"--field-cache-dir {cache} is inside the repo; refusing.")

    res = run(args.site, args.slate_id, args.candidates, contest=args.contest, contest_size=args.contest_size,
              n_sims=args.n_sims, field_n=args.field_n, seed=args.seed, max_shared=args.max_shared,
              extra_lineups=args.extra_lineups, workers=args.workers, field_cache_dir=cache,
              field_batch=args.field_batch, weighted_field=args.weighted_field, n_pick=args.n_pick, confirm_sims=args.confirm_sims,
              max_exposure=(args.max_exposure / 100.0 if args.max_exposure else None))
    tag = f"{args.site}_{args.slate_id}_{args.contest}"
    m = res["meta"]
    (out / f"sim_selection_meta_{tag}.json").write_text(json.dumps(m, indent=2, default=str))
    if m["status"] == "fail" and not len(res["picks"]):
        for msg in m["fail_reasons"]:
            print(f"FAIL: {msg}", file=sys.stderr)
        return 2
    res["lineups"].to_csv(out / f"sim_lineups_{tag}.csv", index=False)
    res["scores"].to_csv(out / f"sim_selection_scores_{tag}.csv", index=False)
    res["readout"].to_csv(out / f"sim_player_readout_{tag}.csv", index=False)
    fs = m["field_summary"]
    print(f"slate {args.slate_id} contest {args.contest} (size {m['contest_size']}, {m['contest_size_source']}) "
          f"picks {len(res['picks'])}/{m['n_pick']} status {m['status']}")
    print(f"field: own MAE {fs['own_mae']:.2f}pp max {fs['own_max_err_pp']:.2f}pp stack-k max {fs['stack_k_max_err_pp']:.2f}pp "
          f"unique {fs['n_unique_lineups']}/{m['field_n']} fallback {fs['fallback_fired']} cache {m['field_cache']}")
    print(f"timings (s): {m['timings_s']}")
    for msg in m["fail_reasons"]:
        print(f"FAIL: {msg}", file=sys.stderr)
    print("NOTE: results unproven against real contests; selection from sims, not validation of the sims.")
    return 2 if m["status"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
