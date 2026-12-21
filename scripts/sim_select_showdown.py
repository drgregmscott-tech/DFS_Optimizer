"""
sim_select_showdown.py -- sims selection layer, build step B6: contest scoring + lineup selection for DK SHOWDOWN.

Showdown counterpart of sim_select.py (which stays Classic-only; its generic parts are reused through the additive
roster_size / field_mat kwargs). Takes the B5 candidate pool (sim_candidates_showdown.py output) and picks lineups by
scoring every candidate against a simulated Showdown ownership field (sim_field_showdown) across ~10k joint sims
(sim_joint_showdown: CPT row = 1.5 x FLEX row), with duplicates penalized. This selects lineups FROM the sim results;
it does NOT validate the sims. Results are unproven against real contests; no payout data exists, so the metric is
dup-adjusted top-1% equity, not ROI.

Everything is in ROW space (CPT row and FLEX row of a player are different rows): incidence over the rows of the
Showdown final_projections frame, 6 rows per lineup, field F[N, 6] of row indices. Overlap between picks is measured on
PLAYER ids, so the same six players with a different captain count as fully overlapping.

Contests: SE and 3-max only (owner decision Q3); 20max/150max and cash are refused. Default contest size when blank:
SE 6,000 and 3-max 9,000 (Q4). The field has `field_n` = contest size lineups unless --field-n is given.
Seeds: candidates = seed (B5), scoring = seed+1, field = seed+2, confirm = seed+3. Never the global RNG.
Writes ONLY under --out-dir, which must be outside the repo.
"""
import argparse
import json
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import optimizer as opt  # noqa: E402
import sim_candidates_showdown as scs  # noqa: E402
import sim_field_showdown as sfs  # noqa: E402
import sim_joint  # noqa: E402
import sim_joint_showdown as sjs  # noqa: E402
import sim_select as ss  # noqa: E402
import statline_model as sm  # noqa: E402

CONTESTS_SD = {"3max": dict(n_pick=3, size=9000), "se": dict(n_pick=1, size=6000)}
ROSTER_SIZE_SD = 6
PAID_FRAC = ss.PAID_FRAC
DEFAULT_MAX_SHARED_SD = 5  # player-id overlap cap between picks (6-man lineups): picks must differ by >= 1 player

# Showdown-native SE / 3-max 15%-rake payout curve (sum of width * mult == 0.850; 22.5% paid).
# Format: (upper_rank_frac, payout_mult, dup_chop_weight)
SD_GPP_PAYOUT_TIERS = [
    (0.001, 95.0,   1.00),  # 0.0% - 0.1%   -> 0.095 (full dup chop)
    (0.005, 28.0,   0.60),  # 0.1% - 0.5%   -> 0.112
    (0.010, 14.0,   0.30),  # 0.5% - 1.0%   -> 0.070
    (0.030,  6.0,   0.00),  # 1.0% - 3.0%   -> 0.120
    (0.070,  3.5,   0.00),  # 3.0% - 7.0%   -> 0.140
    (0.130,  2.3,   0.00),  # 7.0% - 13.0%  -> 0.138
    (0.225,  1.842, 0.00),  # 13.0% - 22.5% -> 0.175 (min-cash ~1.84x)
]


def score_showdown_payout_ev(
    metrics: pd.DataFrame,
    inc: np.ndarray,
    F: np.ndarray,
    pts: np.ndarray,
    *,
    chunk: int = 400,
) -> pd.DataFrame:
    """Recompute sim_ev, sim_roi, proxy_ev, and cash_pct on `metrics` using Showdown-native
    SD_GPP_PAYOUT_TIERS (15% rake, 22.5% paid) instead of Classic GPP_PAYOUT_TIERS."""
    out = metrics.copy()
    if len(inc) == 0:
        return out
    K = inc.shape[0]
    N, C = F.shape
    S = pts.shape[1]
    upper = np.array([t[0] for t in SD_GPP_PAYOUT_TIERS], dtype=np.float64)
    n_tiers = len(SD_GPP_PAYOUT_TIERS)
    tier_hits = np.zeros((K, n_tiers), dtype=np.float64)
    cash_hits = np.zeros(K, dtype=np.float64)
    inc64 = np.asarray(inc, dtype=np.float64)

    for s0 in range(0, S, chunk):
        s1 = min(S, s0 + chunk)
        p = np.asarray(pts[:, s0:s1], dtype=np.float64)
        fs = p[F[:, 0]].copy()
        for col in range(1, C):
            fs += p[F[:, col]]
        fs.sort(axis=0)
        cs = inc64 @ p  # [K, bs]
        # Finish = fraction of the field ranked ahead, ties split at the midpoint. Showdown fields
        # carry many exact duplicates: counting ties as "ahead" or "behind" biases every lineup's
        # expected return (field-average 0.90x / 0.82x instead of the curve's 0.85x on NE@KC wk15).
        frac = np.empty_like(cs)
        for j in range(s1 - s0):
            lo = np.searchsorted(fs[:, j], cs[:, j], side="left")
            hi = np.searchsorted(fs[:, j], cs[:, j], side="right")
            frac[:, j] = ((N - hi) + 0.5 * (hi - lo)) / N
        tier_of = np.searchsorted(upper, frac, side="right")  # index of first tier whose upper > frac
        cash_hits += (tier_of < n_tiers).sum(axis=1)
        for ti in range(n_tiers):
            tier_hits[:, ti] += (tier_of == ti).sum(axis=1)

    tier_probs = tier_hits / float(S)
    dup_exp = pd.to_numeric(out["dup_exp"], errors="coerce").fillna(0.0).to_numpy(float)
    exp_ret = np.zeros(K, dtype=np.float64)
    for ti, (_, mult, chop_w) in enumerate(SD_GPP_PAYOUT_TIERS):
        eff_mult = mult / (1.0 + chop_w * np.maximum(dup_exp, 0.0)) if chop_w > 0 else mult
        exp_ret += tier_probs[:, ti] * eff_mult

    sim_ev = exp_ret - 1.0
    out["sim_ev"] = np.round(sim_ev, 4)
    out["sim_roi"] = np.round(sim_ev * 100.0, 2)
    out["proxy_ev"] = np.round(exp_ret, 4)
    out["cash_pct"] = np.round((cash_hits / float(S)) * 100.0, 2)
    return out

# Known gaps, from B4 (field_vs_real, 22 real DK Showdown fields, 2026-12-10). Shown in the UI like Classic's waived list.
KNOWN_GAPS_SD = [
    "Field top-lineup share ~0.33x real on 21/22 DK Showdown slates (analysis/sims_showdown/RESULTS.md); duplicates under-counted for chalk lineups. Waived by Greg 2026-12-10.",
    "Sim field salary use is about $500 below real fields (median $49,200 vs $49,700); the $48,500 floor was fit on "
    "Wk1-2 only.",
    "Our Showdown ownership under-owns the chalk (top-5 CPT -3.4 pp, FLEX -6.1 pp on the logged slates), and the field "
    "inherits it.",
    "Kickers are coupled to own-team offensive scoring (v2, rho=0.28); correlation parameters still come from Classic and are not refit for single games.",
]

ASSUMPTIONS_SD = [
    "field ownership = estimated_ownership_pct from final_projections (CPT and FLEX rows, v2 model), DK only",
    "field = Showdown lineups (1 CPT + 5 FLEX, cap $50,000, both teams), ownership-calibrated, accumulated batches, "
    "no resampling with replacement; salary floor $48,500",
    "duplicates scaled to contest_size (default SE 6,000 / 3-max 9,000 unless --contest-size is given); equity split = "
    "1/(1 + expected dups)",
    "metric = dup-adjusted top-1% equity; sim_roi/cash_pct use an assumed Showdown 15%-rake curve (22.5% paid), not real payout data",
    "CPT points = exactly 1.5 x the same player's FLEX draw; kickers are right-skewed draws coupled to own-team offense (rho 0.28)",
    "stacking = the sd-* rules only (no QB+N stack, no bring-back); the rule values used are listed in the meta",
    "sim correlation is the Classic fit, not recalibrated for single games",
    "candidate pool = step-1 sim candidates plus any extra lineups",
    "RESULTS UNPROVEN AGAINST REAL CONTESTS: selection from sims, not validation of the sims",
]


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

def load_candidates_sd(path, fp: pd.DataFrame, extra_path=None, *, slate_id=None):
    """Read the B5 candidate CSV (+ optional lineups CSV, ids prefixed X_). Refuses if the step-1 meta is missing,
    status != ok, not a showdown meta, or its slate id differs. Returns (cands_df, incidence[n_cand, len(fp)], meta1)
    with incidence over `fp` row order (6 ones per candidate)."""
    path = Path(path)
    mp_ = ss._meta_path_for(path)
    if not mp_.exists():
        raise SystemExit(f"step-1 meta not found next to candidates: {mp_}")
    meta1 = json.loads(mp_.read_text())
    if meta1.get("status") != "ok":
        raise SystemExit(f"step-1 candidate pool status is {meta1.get('status')!r} ({meta1.get('fail_reasons')}); refusing.")
    if meta1.get("format") != "showdown":
        raise SystemExit("step-1 candidate pool is not a Showdown pool (meta format != showdown); refusing.")
    if slate_id is not None and meta1.get("slate_id") != slate_id:
        raise SystemExit(f"candidate pool is for slate {meta1.get('slate_id')!r}, not {slate_id!r}; refusing.")
    row_of = {k: i for i, k in enumerate(fp[opt.ROW_KEY_COL])}
    sets, rows = [], []
    cand = pd.read_csv(path, dtype=str)
    for cid, s in zip(cand["cand_id"], cand["row_keys"]):
        sets.append(tuple(s.split("|")))
        rows.append(dict(cand_id=cid, source="sim"))
    seen = {tuple(sorted(s)) for s in sets}
    n_extra_dupes = 0
    if extra_path:
        ex = pd.read_csv(extra_path, dtype={"player_id": str, "lineup_id": str})
        if not {"lineup_id", "player_id", "roster_role"} <= set(ex.columns):
            print(f"NOTE: --extra-lineups {extra_path} has no lineup_id/player_id/roster_role columns "
                  f"(not a Showdown lineups file); baseline lineups ignored.", file=sys.stderr)
            ex = None
        for lid, g in (ex.groupby("lineup_id", sort=False) if ex is not None else []):
            roles = [{"MVP": "CPT", "CAPTAIN": "CPT"}.get(str(r).upper(), str(r).upper()) for r in g["roster_role"]]
            ks = tuple(f"{p}::{r}" for p, r in zip(g["player_id"].astype(str), roles))
            if tuple(sorted(ks)) in seen:
                n_extra_dupes += 1
                continue
            seen.add(tuple(sorted(ks)))
            sets.append(ks)
            rows.append(dict(cand_id=f"X_{lid}", source="baseline"))
    inc = np.zeros((len(sets), len(fp)), dtype=np.float32)
    for r, ks in enumerate(sets):
        if len(ks) != ROSTER_SIZE_SD or len(set(ks)) != ROSTER_SIZE_SD:
            raise SystemExit(f"candidate {rows[r]['cand_id']} has {len(ks)} rows, expected {ROSTER_SIZE_SD} distinct")
        for k in ks:
            if k not in row_of:
                raise SystemExit(f"candidate {rows[r]['cand_id']} has unknown row key {k}")
            inc[r, row_of[k]] = 1.0
    fin = pd.to_numeric(fp["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    own = pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0).to_numpy(float)
    sal = pd.to_numeric(fp["salary"], errors="coerce").fillna(0.0).to_numpy(float)
    df = pd.DataFrame(rows)
    df["row_keys"] = ["|".join(sorted(s)) for s in sets]
    df["player_ids"] = ["|".join(sorted(k.split("::")[0] for k in s)) for s in sets]
    df["proj_sum"] = inc @ fin
    df["own_sum"] = inc @ own
    df["salary"] = inc @ sal
    df.attrs["n_extra_duplicates_dropped"] = n_extra_dupes
    return df, inc, meta1


# ---------------------------------------------------------------------------
# Legality + lineups
# ---------------------------------------------------------------------------

def validate_picks_sd(picks_rowkeys: list, fp: pd.DataFrame, rules: dict, max_shared: int) -> list:
    """Legality of every pick: validate_showdown_lineup, the hard rules sent (require-CPT-QB, CPT position excludes, no
    skill vs opposing DST), locks (incl role), excludes (incl role), unique lineups, player-overlap cap."""
    r1 = rules or {}
    lock_ids = set(r1.get("locked_ids") or [])
    lock_roles = dict(r1.get("lock_roles") or {})
    ex_ids = set(r1.get("excluded_ids") or [])
    ex_rr = {k: set(v) for k, v in (r1.get("excluded_row_roles") or {}).items()}
    excl_cpt = set(r1.get("exclude_cpt_positions") or [])
    min_sal = int(r1.get("min_salary") or 0)
    min_proj = float(r1.get("min_projection") or 0)
    fails = []
    pdx = fp.set_index(opt.ROW_KEY_COL, drop=False)
    for k, keys in enumerate(picks_rowkeys, start=1):
        try:
            sel = pdx.loc[sorted(keys)].copy().reset_index(drop=True)
            lineup = opt.assign_showdown_roster_slots(sel, "dk")
            opt.validate_showdown_lineup(lineup, "dk")
            cpt = sel[sel["roster_role"] == "CPT"].iloc[0]
            if r1.get("require_cpt_qb") and cpt["position"] in ("WR", "TE"):
                assert ((sel["roster_role"] == "FLEX") & (sel["position"] == "QB")
                        & (sel["team"] == cpt["team"])).any(), "WR/TE captain without own-team QB"
            assert cpt["position"] not in excl_cpt, f"CPT position {cpt['position']} excluded"
            if min_sal:
                assert int(sel["salary"].sum()) >= min_sal, f"salary {int(sel['salary'].sum())} below min salary {min_sal}"
            if min_proj > 0:
                low = sel[(sel["final_projection"] < min_proj) & ~sel["player_id"].isin(lock_ids)]
                assert low.empty, f"row below min projection {min_proj}: {sorted(low['player_id'])[:3]}"
            if r1.get("exclude_skill_vs_opp_dst"):
                dpos = opt.DEFENSE_POSITION_LABELS
                for _, d in sel[sel["position"].isin(dpos)].iterrows():
                    assert not ((sel["team"] == d["opponent"]) & ~sel["position"].isin(dpos)).any(), \
                        "skill player vs opposing DST"
            for pid in lock_ids:
                rows = sel[sel["player_id"] == pid]
                assert len(rows), f"locked {pid} missing"
                want = scs.ROLE_ALIAS.get(lock_roles.get(pid, ""), None)
                if want:
                    assert (rows["roster_role"] == want).any(), f"locked {pid} not at {want}"
            assert not (set(sel["player_id"]) & ex_ids), "excluded player in lineup"
            for pid, roles in ex_rr.items():
                bad = {scs.ROLE_ALIAS.get(x, x) for x in roles}
                assert not ((sel["player_id"] == pid) & sel["roster_role"].isin(bad)).any(), f"excluded row {pid}"
        except Exception as exc:  # noqa: BLE001
            fails.append((k, str(exc)[:120]))
    keys_ = [tuple(sorted(s)) for s in picks_rowkeys]
    if len(set(keys_)) != len(keys_):
        fails.append((0, "duplicate lineups among picks"))
    pids = [set(k.split("::")[0] for k in s) for s in picks_rowkeys]
    for i in range(len(pids)):
        for j in range(i):
            if len(pids[i] & pids[j]) > max_shared:
                fails.append((i + 1, f"shares more than {max_shared} players with pick {j + 1}"))
    return fails


def _lineups_long_sd(picks: pd.DataFrame, cands: pd.DataFrame, metrics: pd.DataFrame, fp: pd.DataFrame,
                     *, contest: str = None) -> pd.DataFrame:
    """One row per lineup slot (6 per pick), CPT first. Rows are looked up by _row_key, never by player_id."""
    pdx = fp.set_index(opt.ROW_KEY_COL, drop=False)
    own_of = {(p, r): o for p, r, o in zip(fp["player_id"], fp["roster_role"],
                                           pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0))}
    out = []
    for _, r in picks.iterrows():
        c = cands.iloc[int(r["row"])]
        sel = pdx.loc[c["row_keys"].split("|")].copy().reset_index(drop=True)
        lu = opt.assign_showdown_roster_slots(sel, "dk")
        lu["final_projection"] = lu["projection"]
        lu["estimated_ownership_pct"] = [own_of[(p, ro)] for p, ro in zip(lu["player_id"], lu["roster_role"])]
        lu.insert(0, "lineup_id", int(r["pick_rank"]))
        m = metrics.iloc[int(r["row"])]
        lu["pick_rank"] = int(r["pick_rank"])
        lu["cand_id"] = c["cand_id"]
        lu["top1_pct"] = float(m["top1_pct"])
        lu["eq1_pct"] = float(m["eq1_pct"])
        lu["dup_exp"] = float(m["dup_exp"])
        lu["contest_type"] = contest or ""
        lu["source"] = "opt" if str(c["source"]) == "baseline" else "sim"
        lu["proxy_ev"] = round(float(m["proxy_ev"]), 4)
        lu["sim_ev"] = round(float(m["sim_ev"]), 4)
        lu["sim_roi"] = round(float(m["sim_roi"]), 2)
        lu["cash_pct"] = round(float(m["cash_pct"]), 2)
        lu["dup_factor"] = round(float(m["dup_factor"]), 4)
        lu["sim_mean"] = round(float(m["mean_pts"]), 2)
        out.append(lu)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def player_readout_sd(fp, inc, top1_ind, pick_rows, F, field_n) -> pd.DataFrame:
    ro = ss.player_readout(fp, inc, top1_ind, pick_rows, None, field_n, field_mat=F)
    ro.insert(1, "roster_role", fp["roster_role"].to_numpy())
    ro.insert(0, "row_key", fp[opt.ROW_KEY_COL].to_numpy())
    return ro


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def run(site, slate_id, candidates, *, contest, contest_size=None, field_n=None, n_sims=10000, seed=sm.DEFAULT_SEED,
        max_shared=DEFAULT_MAX_SHARED_SD, extra_lineups=None, workers=4, field_cache_dir=None,
        params=sim_joint.JointParams(), field_min_salary=sfs.MIN_SALARY, field_batch=150000, n_pick=None, max_exposure=None) -> dict:
    """Pure apart from the optional field cache. Returns dict with picks, scores, readout, lineups, meta, confirm."""
    t_all = time.time()
    if contest == "cash":
        raise SystemExit("cash contests are refused: cash keeps the projection optimizer (sims showed no edge there).")
    if contest in ("20max", "150max"):
        raise SystemExit(f"{contest} is not supported for Showdown sims: Showdown sims cover SE and 3-max only.")
    if contest not in CONTESTS_SD:
        raise SystemExit(f"contest must be one of {sorted(CONTESTS_SD)} for Showdown (got {contest!r})")
    if site != "dk":
        raise SystemExit("Showdown sims are DraftKings only (--site dk): FanDuel has no ownership data.")
    fp = scs.load_pool(site, slate_id)
    n_pick_source = "cli" if n_pick else "contest"
    n_pick = int(n_pick) if n_pick else CONTESTS_SD[contest]["n_pick"]
    if not 1 <= n_pick <= 150:
        raise SystemExit(f"--n-pick must be 1-150 (got {n_pick})")
    size_src = "cli" if contest_size else "default"
    contest_size = int(contest_size or CONTESTS_SD[contest]["size"])
    field_n = int(field_n or contest_size)

    cands, inc, meta1 = load_candidates_sd(candidates, fp, extra_lineups, slate_id=slate_id)
    cand_sets = {cid: set(s.split("|")) for cid, s in zip(cands["cand_id"], cands["player_ids"])}
    rules1 = meta1.get("rules") or {}
    timings = {}

    t0 = time.time()
    caught = []
    with warnings.catch_warnings(record=True) as wl:
        warnings.simplefilter("always", RuntimeWarning)
        try:
            F, finfo = sfs.build_field_sd(fp, field_n, seed + 2, field_cache_dir, min_salary=field_min_salary,
                                          batch=field_batch)
        except RuntimeError as exc:
            meta = {"status": "fail", "fail_reasons": [f"field could not be built: {exc}"], "site": site,
                    "slate_id": slate_id, "format": "showdown", "contest": contest, "assumptions": ASSUMPTIONS_SD}
            return {"picks": pd.DataFrame(), "scores": pd.DataFrame(), "readout": pd.DataFrame(),
                    "lineups": pd.DataFrame(), "meta": meta, "confirm": {}, "validation_failures": []}
        caught = [str(w.message) for w in wl if issubclass(w.category, RuntimeWarning)]
    bad_field = sfs.validate_field_sd(fp, F, field_min_salary)
    fsum = sfs.field_summary_sd(fp, F)
    timings["field"] = time.time() - t0
    fired = bool(finfo.get("fallback_fired"))
    run_warnings = []
    if fired:
        run_warnings.append(f"Field calibration stopped early (iteration {finfo.get('fallback_iteration')}); the field "
                            f"was built from the best earlier calibration (iteration {finfo.get('best_iteration')}). "
                            f"Field-vs-ownership errors are in the field summary.")
    for msg in run_warnings:
        print(f"WARNING: {msg}", file=sys.stderr)
    fsum["fallback_fired"] = fired
    fsum["field_n"] = int(field_n)
    field_fallback = dict(fired=fired, iteration=finfo.get("fallback_iteration"),
                          best_iteration=finfo.get("best_iteration"), message=(run_warnings[0] if fired else None))
    if bad_field:
        meta = {"status": "fail", "fail_reasons": [f"field legality failures: {bad_field}"], "site": site,
                "slate_id": slate_id, "format": "showdown", "contest": contest, "field_summary": fsum,
                "assumptions": ASSUMPTIONS_SD}
        return {"picks": pd.DataFrame(), "scores": pd.DataFrame(), "readout": pd.DataFrame(),
                "lineups": pd.DataFrame(), "meta": meta, "confirm": {}, "field_summary": fsum,
                "validation_failures": []}

    t0 = time.time()
    variance = sm.load_variance()
    pts, saudit = sjs.simulate_joint_showdown(fp, variance, params, n_sims=n_sims, seed=seed + 1)
    timings["sims"] = time.time() - t0

    t0 = time.time()
    metrics, top1_ind, eq_w = ss.score_candidates(inc, None, pts, contest_size=contest_size, field_n=field_n,
                                                  paid_frac=PAID_FRAC, workers=workers, roster_size=ROSTER_SIZE_SD,
                                                  field_mat=F)
    metrics = score_showdown_payout_ev(metrics, inc, F, pts)
    scores = pd.concat([cands.reset_index(drop=True), metrics], axis=1)
    timings["scoring"] = time.time() - t0

    t0 = time.time()
    picks = ss.greedy_select(scores, top1_ind, eq_w, cand_sets, n_pick, max_shared, max_exposure=max_exposure)
    timings["select"] = time.time() - t0
    fail_reasons = []
    if picks.attrs.get("fail_reason"):
        fail_reasons.append(picks.attrs["fail_reason"])
    pick_rows = picks["row"].astype(int).tolist() if len(picks) else []
    pick_keys = [scores["row_keys"].iat[r].split("|") for r in pick_rows]
    legal_fails = validate_picks_sd(pick_keys, fp, rules1, max_shared)
    if legal_fails:
        fail_reasons.append(f"legality failures: {legal_fails[:5]}")

    t0 = time.time()
    pts_c, _ = sjs.simulate_joint_showdown(fp, variance, params, n_sims=n_sims, seed=seed + 3)
    base_rows = [i for i, s in enumerate(scores["source"]) if s == "baseline"][:n_pick]
    conf_rows = pick_rows + base_rows
    confirm = {}
    if conf_rows:
        mc, _, _ = ss.score_candidates(inc[conf_rows], None, pts_c, contest_size=contest_size, field_n=field_n,
                                       paid_frac=PAID_FRAC, workers=workers, roster_size=ROSTER_SIZE_SD, field_mat=F)
        mc = score_showdown_payout_ev(mc, inc[conf_rows], F, pts_c)
        ind = mc.attrs["ind"]
        k = len(pick_rows)
        cov = lambda a: float(a.any(axis=0).mean() * 100) if len(a) else None  # noqa: E731
        confirm = dict(picks=mc.iloc[:k].reset_index(drop=True), baseline=mc.iloc[k:].reset_index(drop=True),
                       ind_picks={n_: v[:k] for n_, v in ind.items()}, ind_base={n_: v[k:] for n_, v in ind.items()},
                       pick_rows=pick_rows, base_rows=base_rows,
                       coverage_top1_picks_pct=cov(ind["top1"][:k]), coverage_top1_base_pct=cov(ind["top1"][k:]))
        if k and len(base_rows):
            confirm["paired_top1_pick1_vs_base1_pp"], confirm["paired_top1_se"] = ss.paired_diff(
                ind["top1"][0], ind["top1"][k])
    timings["confirm"] = time.time() - t0

    readout = player_readout_sd(fp, inc, top1_ind, pick_rows, F, field_n)
    lineups = _lineups_long_sd(picks, scores, metrics, fp, contest=contest) if len(picks) else pd.DataFrame()
    timings["total"] = time.time() - t_all

    pick_cpt = [next(k.split("::")[0] for k in ks if k.endswith("::CPT")) for ks in pick_keys]
    pos_of = dict(zip(fp["player_id"], fp["position"]))
    meta = {
        "status": "fail" if fail_reasons else "ok", "fail_reasons": fail_reasons, "git_head": ss._git_head(),
        "site": site, "slate_id": slate_id, "format": "showdown", "roster_size": ROSTER_SIZE_SD, "contest": contest,
        "n_pick": n_pick, "n_pick_source": n_pick_source, "max_shared": max_shared,
        **({"max_exposure": max_exposure} if max_exposure is not None else {}), "contest_size": contest_size, "contest_size_source": size_src,
        "field_n": field_n, "paid_frac": PAID_FRAC, "n_sims": n_sims,
        "seeds": dict(candidate=seed, scoring=seed + 1, field=seed + 2, confirm=seed + 3),
        "n_candidates": {k_: int(v) for k_, v in cands["source"].value_counts().items()},
        "n_extra_duplicates_dropped": int(cands.attrs.get("n_extra_duplicates_dropped", 0)),
        "sd_rules": rules1, "field_summary": fsum, "field_min_salary": int(field_min_salary),
        "field_cache": finfo.get("cache", "n/a"), "field_fallback": field_fallback, "warnings": run_warnings,
        "timings_s": {k_: round(v, 2) for k_, v in timings.items()},
        "waived_checks": KNOWN_GAPS_SD, "assumptions": ASSUMPTIONS_SD
        + [f"field salary floor = ${int(field_min_salary):,}"],
        "sim_audit": {k_: saudit[k_] for k_ in ("max_mean_err", "corr_k_own_qb", "corr_qb_wr1", "k_model")},
        "pick_cpt_positions": [pos_of.get(p, "?") for p in pick_cpt],
        "confirm_summary": ({
            "coverage_top1_picks_pct": confirm.get("coverage_top1_picks_pct"),
            "coverage_top1_baseline_pct": confirm.get("coverage_top1_base_pct"),
            "paired_top1_pick1_vs_baseline1_pp": confirm.get("paired_top1_pick1_vs_base1_pp"),
            "paired_top1_se": confirm.get("paired_top1_se"),
        } if confirm else None),
    }
    return {"picks": picks, "scores": scores, "readout": readout, "lineups": lineups, "meta": meta,
            "confirm": confirm, "inc": inc, "cands": cands, "fp": fp, "F": F, "validation_failures": legal_fails}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default="dk")
    ap.add_argument("--slate-id", required=True)
    ap.add_argument("--candidates", required=True, help="B5 sim_candidates_<tag>.csv (meta json beside it)")
    ap.add_argument("--contest", required=True, help="3max | se (20max, 150max and cash are refused)")
    ap.add_argument("--contest-size", type=int, default=None, help="real contest size (default SE 6000, 3max 9000)")
    ap.add_argument("--field-n", type=int, default=None, help="simulated field size (default = contest size)")
    ap.add_argument("--n-sims", type=int, default=10000)
    ap.add_argument("--seed", type=int, default=sm.DEFAULT_SEED)
    ap.add_argument("--max-shared", type=int, default=DEFAULT_MAX_SHARED_SD)
    ap.add_argument("--n-pick", type=int, default=None, help="number of lineups to pick, 1-150 (default: the contest's)")
    ap.add_argument("--max-exposure", type=float, default=None,
                    help="percent 1-100: a player is dropped once in floor(pct/100 * n_pick) picks (default off)")
    ap.add_argument("--extra-lineups", default=None, help="Showdown lineups CSV (lineup_id, player_id, roster_role)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--field-cache-dir", default=None)
    ap.add_argument("--out-dir", required=True, help="must be outside the repo")
    args = ap.parse_args(argv)

    out = Path(args.out_dir).resolve()
    repo = REPO.resolve()
    if out == repo or repo in out.parents:
        raise SystemExit(f"--out-dir {out} is inside the repo {repo}; refusing (output/ is git-tracked).")
    if args.contest == "cash":
        raise SystemExit("cash contests are refused: cash keeps the projection optimizer.")
    if args.contest in ("20max", "150max"):
        raise SystemExit(f"{args.contest} is not supported for Showdown sims: Showdown sims cover SE and 3-max only.")
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(args.field_cache_dir).resolve() if args.field_cache_dir else out / "field_cache"
    if cache == repo or repo in cache.parents:
        raise SystemExit(f"--field-cache-dir {cache} is inside the repo; refusing.")

    res = run(args.site, args.slate_id, args.candidates, contest=args.contest, contest_size=args.contest_size,
              field_n=args.field_n, n_sims=args.n_sims, seed=args.seed, max_shared=args.max_shared,
              extra_lineups=args.extra_lineups, workers=args.workers, field_cache_dir=cache,
              n_pick=args.n_pick, max_exposure=(args.max_exposure / 100.0 if args.max_exposure else None))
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
    print(f"field: CPT own MAE {fs['cpt_own_mae']:.2f}pp FLEX own MAE {fs['flex_own_mae']:.2f}pp "
          f"unique {fs['n_unique_lineups']}/{fs['n_lineups']} top-lineup share {fs['top_lineup_share']*100:.2f}% "
          f"fallback {fs['fallback_fired']} cache {m['field_cache']}")
    print(f"pick CPT positions: {m['pick_cpt_positions']}")
    print(f"timings (s): {m['timings_s']}")
    for msg in m["fail_reasons"]:
        print(f"FAIL: {msg}", file=sys.stderr)
    print("NOTE: results unproven against real contests; selection from sims, not validation of the sims.")
    return 2 if m["status"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
