"""
sim_candidates_showdown.py -- sims selection layer, build step B5: sim-draw candidate lineups for DK SHOWDOWN slates.

Showdown counterpart of sim_candidates.py (that module stays Classic-only and untouched). Pipeline:
  (a) sim_joint_showdown.simulate_joint_showdown -> (rows x draws) DK points; CPT row = 1.5 x the FLEX row draw.
  (b) one real ILP optimum (optimizer.solve_showdown_lineup) per draw, objective = final + lam*(draw - final) per ROW
      (indexed by _row_key), with the sd-* construction rules passed EXPLICITLY on every build (never read from a
      preset). The MEAN lineup (objective = final_projection) is always included.
  (c) validate every candidate (validate_showdown_lineup + the hard rules sent + locks + excludes), write candidates,
      per-row readout and meta json under --out-dir.

Stacking: Showdown has no QB+N mechanism; only the sd-* rules apply. Classic stack flags (--stack-size, --stack-mode,
--stack-positions, --bring-back, --stack-search) are refused. Contests: any; the contest limit (se, 3max) is enforced
in step 2. DraftKings only. A candidate is identified by its sorted tuple of row keys (player_id::ROLE), so
CPT-Jefferson and FLEX-Jefferson lineups are different entries.
Writes ONLY under --out-dir, which must be outside the repo.
"""
import argparse
import json
import multiprocessing as mp
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import optimizer as opt  # noqa: E402
import sim_candidates as sc  # noqa: E402  (generic helpers only: make_lams, constants)
import sim_joint  # noqa: E402
import sim_joint_showdown as sjs  # noqa: E402
import statline_model as sm  # noqa: E402

DEFAULT_CAND_LAMBDAS = sc.DEFAULT_CAND_LAMBDAS
DEFAULT_WORKERS = sc.DEFAULT_WORKERS
DEFAULT_N_DRAWS = sc.DEFAULT_N_DRAWS
MAX_INFEASIBLE_FRAC = sc.MAX_INFEASIBLE_FRAC

# The sd-* values used when a build does not send one: the showdown_se bundle (owner decision Q2: the UI values are
# sent on every real build; these are the fallbacks for a direct CLI run). The values used are recorded in the meta.
SD_DEFAULTS = dict(
    require_cpt_qb=True, cheap_tier_penalty=1.0, cheap_tier_range=(600.0, 1000.0), stack_cap=2,
    stack_cap_penalty=0.0, qb_partner_bonus=0.75, exclude_cpt_positions=("DST",), k_cpt_penalty=1.0,
    heavy_side_cpt_penalty=1.25, exclude_skill_vs_opp_dst=True,
)
ROLE_ALIAS = {"CPT": "CPT", "MVP": "CPT", "CAPTAIN": "CPT", "FLEX": "FLEX"}
_W = {}


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def rules_dict(**over) -> dict:
    """SD_DEFAULTS overridden by `over` (None values keep the default). Normalised to plain JSON-able types."""
    r = dict(SD_DEFAULTS)
    for k, v in over.items():
        if k not in r:
            raise KeyError(f"unknown sd rule {k!r}")
        if v is not None:
            r[k] = v
    r["cheap_tier_range"] = (float(r["cheap_tier_range"][0]), float(r["cheap_tier_range"][1]))
    r["exclude_cpt_positions"] = tuple(sorted({str(p).strip().upper() for p in (r["exclude_cpt_positions"] or ())
                                               if str(p).strip()}))
    r["require_cpt_qb"] = bool(r["require_cpt_qb"])
    r["exclude_skill_vs_opp_dst"] = bool(r["exclude_skill_vs_opp_dst"])
    return r


def solver_kwargs(r: dict) -> dict:
    return dict(require_cpt_qb=r["require_cpt_qb"], cheap_tier_penalty=float(r["cheap_tier_penalty"]),
                cheap_tier_range=tuple(r["cheap_tier_range"]),
                stack_cap=(None if r["stack_cap"] is None else int(r["stack_cap"])),
                stack_cap_penalty=float(r["stack_cap_penalty"]), qb_partner_bonus=float(r["qb_partner_bonus"]),
                exclude_cpt_positions=(set(r["exclude_cpt_positions"]) or None),
                k_cpt_penalty=float(r["k_cpt_penalty"]),
                heavy_side_cpt_penalty=float(r["heavy_side_cpt_penalty"]),
                exclude_skill_vs_opp_dst=bool(r["exclude_skill_vs_opp_dst"]),
                min_salary=int(r.get("min_salary", 0) or 0))


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

def _init_worker(players, rkeys, cand_pts, lams, final, rules, lock_ids, lock_roles):
    _W.update(players=players, rkeys=rkeys, cand_pts=cand_pts, lams=lams, final=final, rules=rules,
              lock_ids=lock_ids, lock_roles=lock_roles)


def _proj_for(j):
    """Objective for draw j: final + lam*(draw - final) per row; lam == 1 uses the raw draw. j < 0 -> None (MEAN)."""
    W = _W
    if j < 0:
        return None
    draw = W["cand_pts"][:, j].astype(np.float64)
    lam = float(W["lams"][j])
    if lam == 1.0:
        return pd.Series(draw, index=W["rkeys"])
    fin = W["final"]
    return pd.Series(fin + lam * (draw - fin), index=W["rkeys"])


def _solve_draw(j):
    W = _W
    proj = _proj_for(j)
    try:
        sel = opt.solve_showdown_lineup(
            W["players"], "dk", optimization_projection=proj,
            locked_player_ids=(set(W["lock_ids"]) or None), locked_role_map=dict(W["lock_roles"]) or None,
            lam=0.0, **solver_kwargs(W["rules"]))
    except RuntimeError as e:
        return j, None, None, None, str(e)[:120]
    keys = tuple(sorted(sel[opt.ROW_KEY_COL]))
    if proj is not None:
        obj = float(proj.reindex(keys).sum())
    else:
        obj = float(sel["final_projection"].sum())
    return j, keys, obj, int(sel["salary"].sum()), None


def generate_candidates(players, rkeys, cand_pts, *, rules: dict, lock_ids=frozenset(), lock_roles=None,
                        cand_lambdas=DEFAULT_CAND_LAMBDAS, workers: int = 1) -> dict:
    """MEAN (always present) + the ILP optimum of final + lam*(draw-final) for each draw (draws split evenly over
    cand_lambdas). `players` rows align with `rkeys` and cand_pts rows. Deduped on the sorted tuple of row keys."""
    n = cand_pts.shape[1]
    lams = sc.make_lams(n, cand_lambdas)
    final = players["final_projection"].to_numpy(float)
    lock_roles = dict(lock_roles or {})
    t0 = time.time()
    init = (players, rkeys, cand_pts, lams, final, rules, frozenset(lock_ids), lock_roles)
    _init_worker(*init)
    mean_r = _solve_draw(-1)
    t_mean = time.time() - t0
    if workers > 1:
        with mp.get_context("spawn").Pool(workers, initializer=_init_worker, initargs=init) as pool:
            res = pool.map(_solve_draw, list(range(n)), chunksize=8)
    else:
        res = [_solve_draw(j) for j in range(n)]
    by_j = {r[0]: r for r in res}
    infeasible = [(j, by_j[j][4]) for j in range(n) if by_j[j][1] is None]
    mean_key = mean_r[1]
    mean_hits, rows, seen, draw_keys = 0, [], {}, []
    for j in range(n):
        r = by_j[j]
        if r[1] is None:
            continue
        key = r[1]
        draw_keys.append(key)
        if mean_key is not None and key == mean_key:
            mean_hits += 1
            continue
        if key in seen:
            rows[seen[key]]["sim_opt_count"] += 1
            continue
        seen[key] = len(rows)
        rows.append(dict(draw_j=j, keys=key, salary=r[3], sim_opt_count=1, draw_obj=r[2], lam=float(lams[j])))
    mean_row = None
    if mean_key is not None:
        mean_row = dict(draw_j=-1, keys=mean_key, salary=mean_r[3], sim_opt_count=mean_hits, draw_obj=mean_r[2],
                        lam=0.0)
    return {"rows": rows, "mean_row": mean_row, "infeasible": infeasible, "draw_keys": draw_keys,
            "seconds": time.time() - t0, "mean_seconds": t_mean}


def validate_candidates_sd(cands: pd.DataFrame, players: pd.DataFrame, rules: dict, lock_ids=frozenset(),
                           lock_roles=None, excluded_ids=frozenset(), excluded_row_roles=None) -> list:
    """Structural re-check of every candidate. Returns [(cand_id, reason)] (empty = all good)."""
    fails = []
    pdx = players.set_index(opt.ROW_KEY_COL, drop=False)
    lock_roles = lock_roles or {}
    excluded_row_roles = excluded_row_roles or {}
    for _, r in cands.iterrows():
        cid = r["cand_id"]
        try:
            keys = r["row_keys"].split("|")
            sel = pdx.loc[keys].copy().reset_index(drop=True)
            lineup = opt.assign_showdown_roster_slots(sel, "dk")
            opt.validate_showdown_lineup(lineup, "dk")
            cpt = sel[sel["roster_role"] == "CPT"].iloc[0]
            if rules["require_cpt_qb"] and cpt["position"] in ("WR", "TE"):
                assert ((sel["roster_role"] == "FLEX") & (sel["position"] == "QB")
                        & (sel["team"] == cpt["team"])).any(), "WR/TE captain without own-team QB"
            assert cpt["position"] not in set(rules["exclude_cpt_positions"]), f"CPT position {cpt['position']} excluded"
            assert int(sel["salary"].sum()) >= int(rules.get("min_salary", 0) or 0), "below min salary"
            mp = float(rules.get("min_projection", 0) or 0)
            if mp > 0:
                low = sel[(sel["final_projection"] < mp) & ~sel["player_id"].isin(set(lock_ids))]
                assert low.empty, f"row below min projection: {sorted(low['player_id'])[:3]}"
            if rules["exclude_skill_vs_opp_dst"]:
                for _, d in sel[sel["position"].isin(opt.DEFENSE_POSITION_LABELS)].iterrows():
                    assert not ((sel["team"] == d["opponent"]) & ~sel["position"].isin(opt.DEFENSE_POSITION_LABELS)).any(), \
                        "skill player vs opposing DST"
            for pid in lock_ids:
                rows = sel[sel["player_id"] == pid]
                assert len(rows), f"locked {pid} missing"
                want = ROLE_ALIAS.get(lock_roles.get(pid, ""), None)
                if want:
                    assert (rows["roster_role"] == want).any(), f"locked {pid} not at {want}"
            assert not (set(sel["player_id"]) & set(excluded_ids)), "excluded player in lineup"
            for pid, roles in excluded_row_roles.items():
                bad = {ROLE_ALIAS.get(x, x) for x in roles}
                assert not ((sel["player_id"] == pid) & sel["roster_role"].isin(bad)).any(), f"excluded row {pid} present"
        except Exception as exc:  # noqa: BLE001
            fails.append((cid, str(exc)[:120]))
    return fails


def player_readout_sd(cands, players, pts_rows, fp_row_of_key) -> pd.DataFrame:
    """Per ROW sim distribution + candidate-pool exposure."""
    rows = np.array([fp_row_of_key[k] for k in players[opt.ROW_KEY_COL]])
    sub = pts_rows[rows].astype(np.float64)
    out = pd.DataFrame({
        "row_key": players[opt.ROW_KEY_COL].to_numpy(), "player_id": players["player_id"].to_numpy(),
        "player_name": players["player_name"].to_numpy(), "roster_role": players["roster_role"].to_numpy(),
        "position": players["position"].to_numpy(), "team": players["team"].to_numpy(),
        "salary": players["salary"].to_numpy(), "final_projection": players["final_projection"].to_numpy(),
        "sigma": pd.to_numeric(players["sigma"], errors="coerce").to_numpy() if "sigma" in players.columns else np.nan,
        "sim_mean": sub.mean(axis=1), "sim_sd": sub.std(axis=1, ddof=1),
        "sim_p10": np.percentile(sub, 10, axis=1), "sim_p90": np.percentile(sub, 90, axis=1),
    })
    sets = [set(s.split("|")) for s in cands["row_keys"]]
    n_c = max(len(sets), 1)
    out["cand_exposure_pct"] = [100.0 * sum(1 for s in sets if k in s) / n_c for k in out["row_key"]]
    return out


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def load_pool(site: str, slate_id: str) -> pd.DataFrame:
    if site != "dk":
        raise SystemExit("Showdown sims are DraftKings only (--site dk): FanDuel has no ownership data.")
    if not str(slate_id).startswith("dk_showdown_"):
        raise SystemExit(f"slate {slate_id!r} is not a DK Showdown slate; use sim_candidates.py for Classic.")
    fp = opt.load_final_projections(site, slate_id)
    if not opt.is_showdown_pool(fp):
        raise SystemExit(f"slate {slate_id!r}: final_projections file is not a Showdown pool (slate_format).")
    fp = opt.load_showdown_pool(site, slate_id).reset_index(drop=True)
    fp["player_id"] = fp["player_id"].astype(str)
    return fp


def run(site, slate_id, *, n_draws=DEFAULT_N_DRAWS, seed=sm.DEFAULT_SEED, cand_lambdas=DEFAULT_CAND_LAMBDAS,
        rules=None, params=sim_joint.JointParams(), workers=DEFAULT_WORKERS, lock="", exclude="", min_salary=0, min_projection=0.0) -> dict:
    """Pure (no file I/O). `lock`/`exclude` are the same comma specs as the optimizer's --lock/--exclude, with
    optional ':CPT'/':FLEX' role suffixes."""
    t_start = time.time()
    rules = rules_dict() if rules is None else rules_dict(**rules)
    if min_salary and int(min_salary) > 0:
        rules["min_salary"] = int(min_salary)
    if min_projection and float(min_projection) > 0:
        rules["min_projection"] = float(min_projection)
    fp = load_pool(site, slate_id)
    variance = sm.load_variance()
    lock_ids, lock_roles = opt.parse_lock_spec(lock)
    ex_ids, ex_row_roles = opt.parse_exclude_spec(exclude)
    both = lock_ids & ex_ids
    if both:
        raise SystemExit(f"player(s) {sorted(both)} are in both lock and exclude")

    t0 = time.time()
    pts_rows, audit = sjs.simulate_joint_showdown(fp, variance, params, n_sims=n_draws, seed=seed)
    t_sim = time.time() - t0
    fp_row_of_key = {k: i for i, k in enumerate(fp[opt.ROW_KEY_COL])}

    players = fp[~fp["player_id"].isin(ex_ids)]
    players = opt.drop_excluded_rows(players, ex_row_roles)
    players = players[players["final_projection"] > 0]
    if min_projection and float(min_projection) > 0:
        players = players[(players["final_projection"] >= float(min_projection)) | players["player_id"].isin(lock_ids)]
    players = players.reset_index(drop=True)
    missing_lock = set(lock_ids) - set(players["player_id"])
    if missing_lock:
        raise SystemExit(f"locked ids not in the playable pool: {sorted(missing_lock)}")
    rkeys = players[opt.ROW_KEY_COL].to_numpy(object)
    rows = np.array([fp_row_of_key[k] for k in rkeys])

    gen = generate_candidates(players, rkeys, pts_rows[rows], rules=rules, lock_ids=lock_ids, lock_roles=lock_roles,
                              cand_lambdas=cand_lambdas, workers=workers)
    pk = players.set_index(opt.ROW_KEY_COL, drop=False)
    own_of = pd.to_numeric(pk["estimated_ownership_pct"], errors="coerce").fillna(0.0)

    def rec(cid, r):
        ks = list(r["keys"])
        sel = pk.loc[ks]
        cpt = sel[sel["roster_role"] == "CPT"].iloc[0]
        return dict(cand_id=cid, lam=r["lam"], draw_j=r["draw_j"], row_keys="|".join(ks),
                    player_ids="|".join(sel["player_id"]),
                    player_names="|".join(f"{n}({'C' if ro == 'CPT' else 'F'})"
                                          for n, ro in zip(sel["player_name"], sel["roster_role"])),
                    cpt_player_id=cpt["player_id"], cpt_position=cpt["position"], cpt_team=cpt["team"],
                    salary=r["salary"], sim_opt_count=r["sim_opt_count"], draw_obj=round(r["draw_obj"], 6),
                    proj_sum=round(float(sel["final_projection"].sum()), 6),
                    own_sum=round(float(own_of.loc[ks].sum()), 4))

    recs = [rec(f"C{n_:04d}", r) for n_, r in enumerate(gen["rows"], start=1)]
    mean_recs = [rec("MEAN", gen["mean_row"])] if gen["mean_row"] else []
    body = pd.DataFrame(recs)
    if len(body):
        body = body.sort_values("proj_sum", ascending=False, kind="stable")
    cands = pd.concat([pd.DataFrame(mean_recs), body], ignore_index=True)
    if not len(cands):
        cands = pd.DataFrame(columns=["cand_id", "lam", "draw_j", "row_keys", "player_ids", "player_names",
                                      "cpt_player_id", "cpt_position", "cpt_team", "salary", "sim_opt_count",
                                      "draw_obj", "proj_sum", "own_sum"])

    fails = validate_candidates_sd(cands, players, rules, lock_ids, lock_roles, ex_ids, ex_row_roles)
    readout = player_readout_sd(cands, players, pts_rows, fp_row_of_key)
    cpt_mix = cands["cpt_position"].value_counts().to_dict() if len(cands) else {}
    meta = {
        "site": site, "slate_id": slate_id, "format": "showdown", "n_draws": int(n_draws), "seed": int(seed),
        "cand_lambdas": list(cand_lambdas), "workers": workers,
        "rules": {**{k: (list(v) if isinstance(v, tuple) else v) for k, v in rules.items()},
                  "locked_ids": sorted(lock_ids), "lock_roles": dict(lock_roles),
                  "excluded_ids": sorted(ex_ids), "excluded_row_roles": {k: sorted(v) for k, v in ex_row_roles.items()},
                  "stack_mode": "none (Showdown: sd-* rules only)"},
        "params": dict(params.__dict__),
        "n_unique_candidates": int(len(cands)), "n_infeasible_draws": len(gen["infeasible"]),
        "n_validation_failures": len(fails),
        "mean_hits": int(gen["mean_row"]["sim_opt_count"]) if gen["mean_row"] else 0,
        "n_eligible_teams": int(fp["team"].nunique()),
        "mean_solve_s": round(gen["mean_seconds"], 2), "cand_cpt_position_mix": {k: int(v) for k, v in cpt_mix.items()},
        "timings_s": {"sim": round(t_sim, 2), "candidate_solve": round(gen["seconds"], 2),
                      "total": round(time.time() - t_start, 2)},
        "sim_audit": {k: audit[k] for k in ("max_mean_err", "n_kickers_drawn", "k_sd_over_sigma", "td_deficit_teams",
                                            "k_model", "dud_source", "corr_k_own_qb", "corr_qb_wr1")},
    }
    fail_reasons = []
    if len(gen["infeasible"]) > MAX_INFEASIBLE_FRAC * n_draws:
        fail_reasons.append(f"{len(gen['infeasible'])} infeasible draws (> {MAX_INFEASIBLE_FRAC:.0%} of {n_draws}): "
                            f"{gen['infeasible'][0][1] if gen['infeasible'] else ''}")
    if fails:
        fail_reasons.append(f"{len(fails)} validation failures, first 5: {fails[:5]}")
    if gen["mean_row"] is None:
        fail_reasons.append("the MEAN lineup was infeasible under these locks/excludes/rules")
    meta["status"] = "fail" if fail_reasons else "ok"
    meta["fail_reasons"] = fail_reasons
    return {"cands": cands, "readout": readout, "validation_failures": fails, "infeasible": gen["infeasible"],
            "meta": meta, "draw_keys": gen["draw_keys"]}


def _git_head() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _bool(s):
    s = str(s).strip().lower()
    if s not in ("true", "false"):
        raise argparse.ArgumentTypeError("expected true or false")
    return s == "true"


def _range(s):
    lo, hi = str(s).split(":")
    lo, hi = float(lo), float(hi)
    if not lo < hi:
        raise argparse.ArgumentTypeError("range must be LOW:HIGH with LOW < HIGH")
    return (lo, hi)


REFUSED_FLAGS = ("--stack-size", "--stack-mode", "--stack-positions", "--bring-back", "--stack-search")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for f in REFUSED_FLAGS:
        if any(a == f or a.startswith(f + "=") for a in argv):
            raise SystemExit(f"{f} is a Classic stacking flag and does not apply to Showdown; stacking comes only "
                             f"from the sd-* rules.")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default="dk")
    ap.add_argument("--slate-id", required=True)
    ap.add_argument("--n-draws", type=int, default=DEFAULT_N_DRAWS)
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument("--seed", type=int, default=sm.DEFAULT_SEED)
    ap.add_argument("--cand-lambda", "--cand-lambdas", dest="cand_lambda",
                    default=",".join(str(x) for x in DEFAULT_CAND_LAMBDAS))
    ap.add_argument("--lock", default="", help="player ids, optional :CPT / :FLEX suffix (e.g. 00-001:CPT)")
    ap.add_argument("--exclude", default="", help="player ids, optional :CPT / :FLEX suffix")
    ap.add_argument("--sd-require-cpt-qb", type=_bool, default=None)
    ap.add_argument("--sd-cheap-tier-penalty", type=float, default=None)
    ap.add_argument("--sd-cheap-tier-range", type=_range, default=None)
    ap.add_argument("--sd-stack-cap", type=int, default=None)
    ap.add_argument("--sd-stack-cap-penalty", type=float, default=None)
    ap.add_argument("--sd-qb-partner-bonus", type=float, default=None)
    ap.add_argument("--sd-exclude-cpt-positions", default=None, help="comma list; empty string = none")
    ap.add_argument("--sd-k-cpt-penalty", type=float, default=None)
    ap.add_argument("--sd-heavy-side-cpt-penalty", type=float, default=None)
    ap.add_argument("--min-salary", type=int, default=0, help="lineup salary floor in the candidate ILP (default none)")
    ap.add_argument("--min-projection", type=float, default=0.0,
                    help="drop rows projected below this before the solves (locked ids exempt)")
    ap.add_argument("--allow-skill-vs-opp-dst", action="store_true")
    ap.add_argument("--params", default=None, help="JSON of JointParams overrides")
    ap.add_argument("--out-dir", required=True, help="must be outside the repo")
    args = ap.parse_args(argv)

    out = Path(args.out_dir).resolve()
    repo = REPO.resolve()
    if out == repo or repo in out.parents:
        raise SystemExit(f"--out-dir {out} is inside the repo {repo}; refusing (output/ is git-tracked).")
    if args.site != "dk":
        raise SystemExit("Showdown sims are DraftKings only (--site dk): FanDuel has no ownership data.")
    out.mkdir(parents=True, exist_ok=True)
    lams = tuple(float(x) for x in str(args.cand_lambda).split(",") if x.strip())
    over = dict(require_cpt_qb=args.sd_require_cpt_qb, cheap_tier_penalty=args.sd_cheap_tier_penalty,
                cheap_tier_range=args.sd_cheap_tier_range, stack_cap=args.sd_stack_cap,
                stack_cap_penalty=args.sd_stack_cap_penalty, qb_partner_bonus=args.sd_qb_partner_bonus,
                k_cpt_penalty=args.sd_k_cpt_penalty, heavy_side_cpt_penalty=args.sd_heavy_side_cpt_penalty)
    if args.sd_exclude_cpt_positions is not None:
        over["exclude_cpt_positions"] = tuple(p for p in args.sd_exclude_cpt_positions.split(",") if p.strip())
    if args.allow_skill_vs_opp_dst:
        over["exclude_skill_vs_opp_dst"] = False
    res = run(args.site, args.slate_id, n_draws=args.n_draws, seed=args.seed, cand_lambdas=lams, rules=over,
              params=sim_joint.load_params(args.params), workers=args.workers, lock=args.lock, exclude=args.exclude,
              min_salary=args.min_salary, min_projection=args.min_projection)
    tag = f"{args.site}_{args.slate_id}"
    cands, readout, meta = res["cands"], res["readout"], res["meta"]
    meta["git_head"] = _git_head()
    cands.to_csv(out / f"sim_candidates_{tag}.csv", index=False)
    readout.to_csv(out / f"sim_player_readout_{tag}.csv", index=False)
    (out / f"sim_candidates_meta_{tag}.json").write_text(json.dumps(meta, indent=2, default=str))
    print(f"slate {args.slate_id}  draws {args.n_draws}  seed {args.seed}  lambdas {lams}")
    print(f"unique candidates (incl MEAN): {len(cands)}  MEAN hits: {meta['mean_hits']}  "
          f"infeasible draws: {meta['n_infeasible_draws']}  validation failures: {meta['n_validation_failures']}")
    print(f"CPT position mix of candidates: {meta['cand_cpt_position_mix']}")
    print(f"timings (s): {meta['timings_s']}")
    for msg in meta["fail_reasons"]:
        print(f"FAIL: {msg}", file=sys.stderr)
    return 2 if meta["status"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
