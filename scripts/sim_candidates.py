"""
sim_candidates.py -- sims selection layer, build step 1: sim-draw candidate lineups (DK classic only).

Opt-in tool; nothing in the production optimizer calls it. Pipeline:
  (a) sim_joint.simulate_joint -> (players x draws) DK points, correlated (shared QB/receiver TDs, team + game shocks),
      with every player's marginal pinned to final_projection (mean) and CSV sigma (sd).
  (b) one real ILP optimum (optimizer.solve_lineup) per draw, objective = final + lam*(draw - final), with the
      structural rules (QB+stack_size or unstacked via --stack-mode none, no bring-back by default, no skill vs
      opposing DST) passed explicitly. The MEAN lineup (objective = final_projection) is always included.
  (c) validate every candidate, write candidates + per-player readout + meta json under --out-dir.

Output is a candidate POOL, not a play-ready lineup set: step 2 (contest scoring) ranks it. No exposure caps, no
uniqueness, no ownership penalty here; those belong to the selection step.
Writes ONLY under --out-dir, which must be outside the repo (output/ is git-tracked). Reads output/final_projections_*.
"""
import argparse
import dataclasses
import json
import multiprocessing as mp
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import optimizer as opt  # noqa: E402
import sim_joint  # noqa: E402
import statline_model as sm  # noqa: E402

DEFAULT_CAND_LAMBDAS = (1.0, 0.5, 0.25)
DEFAULT_WORKERS = 4
DEFAULT_N_DRAWS = 600
MAX_INFEASIBLE_FRAC = 0.01


@dataclass(frozen=True)
class CandRules:
    stack_mode: str = "qb"
    stack_size: int = opt.DEFAULT_STACK_SIZE
    stack_positions: frozenset = frozenset(opt.DEFAULT_STACK_POSITIONS.split(","))
    bring_back: bool = False
    exclude_skill_vs_opp_dst: bool = opt.DEFAULT_EXCLUDE_SKILL_VS_OPP_DST
    min_salary: int = 0
    min_projection: float = 0.0  # pool filter (locked ids exempt), same rule as optimizer decision #34
    locked_ids: frozenset = frozenset()
    # "any": ONE ILP per draw where the stack team is free (see _any_team_stack_constraints); exact, equals the max over
    # per-team optima. "all": one ILP per eligible team per draw (audit flag). bring_back forces "all".
    stack_search: str = "any"


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

def load_dud_features(site: str, slate_id: str, season, week) -> pd.DataFrame:
    """dud_rate and role_security per player via the cheat sheet's own internals. Returns an empty frame if the
    inputs are unavailable (the caller then uses position defaults and records dud_source='position')."""
    empty = pd.DataFrame(columns=["player_id", "dud_rate", "role_security"])
    if season is None or week is None:
        print("NOTE: season/week not resolvable from slate id; position-default dud rates.", file=sys.stderr)
        return empty
    try:
        import cheat_sheet as cs
        df_full = cs.read_final_projections(site, slate_id)
        df = df_full[df_full["final_projection"] > 0].copy()
        tit = df.drop_duplicates("team").set_index("team")["implied_total"].to_dict()
        scored = [cs.score_position_group(g, tit) for pos, g in df.groupby("position") if pos in cs.TOP_N_BY_POSITION]
        sd = pd.concat(scored, ignore_index=True)
        snaps = cs.load_snap_recent(season, week)
        gl = cs.load_game_log(season, week, snaps)
        out = cs.compute_role_security(sd, df, snaps, gl)
        return out[["player_id", "_dud_rate", "_rs"]].rename(
            columns={"_dud_rate": "dud_rate", "_rs": "role_security"})
    except Exception as exc:  # noqa: BLE001
        print(f"NOTE: dud/role-security features unavailable ({type(exc).__name__}: {exc}); position defaults.",
              file=sys.stderr)
        return empty


def build_sim_pool(fp: pd.DataFrame, variance: dict, dud: pd.DataFrame) -> pd.DataFrame:
    P = sim_joint.pool_from_final_projections(fp, variance)
    if len(dud):
        d = dud.copy()
        d["player_id"] = d["player_id"].astype(str)
        P = P.merge(d.drop_duplicates("player_id"), on="player_id", how="left")
    for c in ("dud_rate", "role_security"):
        if c not in P.columns:
            P[c] = np.nan
    try:
        import cheat_sheet as cs
        defaults = dict(cs.DEFAULT_POS_DUD_RATE)
    except Exception:  # noqa: BLE001
        defaults = dict(sim_joint._POS_DUD)
    P["dud_rate"] = pd.to_numeric(P["dud_rate"], errors="coerce")
    has = P["dud_rate"].notna()
    P["dud_source"] = np.where(has, "player", "position")
    P["dud_rate"] = np.where(has, P["dud_rate"], P["position"].map(defaults))
    return P


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

_W = {}


ANY_TEAM = "__ANY_TEAM__"
_ORIG_ADD_STACK = None
_ANY_ELIGIBLE = frozenset()


def _any_team_stack_constraints(prob, x, players, stack_mode, *args, **kw):
    """Wrapper around opt.add_stack_constraints. For any target_team other than ANY_TEAM it delegates with identical
    arguments. For ANY_TEAM (qb mode only) it encodes "exactly one QB from an eligible team E, and that team has at
    least stack_size partners": exactly the lineups legal for some team in E, so the optimum equals the max over
    per-team optima. Bring-back is not encoded (the caller falls back to "all" for that)."""
    if kw.get("target_team") != ANY_TEAM:
        return _ORIG_ADD_STACK(prob, x, players, stack_mode, *args, **kw)
    if stack_mode != "qb":
        raise RuntimeError("ANY_TEAM stack is only defined for stack_mode='qb'")
    if kw.get("bring_back"):
        raise RuntimeError("ANY_TEAM stack does not encode bring_back")
    if ((kw.get("dog_stack_size") and kw.get("dog_teams")) or kw.get("mini_stack_type") is not None
            or kw.get("target_game") is not None or kw.get("bring_back_games")):
        raise ValueError("ANY_TEAM stack does not support dog stacks, mini stacks, target_game or bring_back_games "
                         "(game_stack_min_players is ignored, as in the original qb mode)")
    import pulp
    stack_size = kw.get("stack_size", opt.DEFAULT_STACK_SIZE)
    positions = kw.get("stack_positions") or set()
    E = _ANY_ELIGIBLE
    team = players["team"].to_numpy(object)
    pos = players["position"].to_numpy(object)
    pid = players["player_id"].to_numpy(object)
    qb_e = []
    for t_, p_, i_ in zip(team, pos, pid):
        if p_ == "QB" and i_ in x:
            if t_ in E:
                qb_e.append(i_)
            else:
                prob += x[i_] == 0, f"any_qb_off_{len(prob.constraints)}"
    if not qb_e:
        raise RuntimeError("ANY_TEAM stack impossible: no eligible QB in the candidate pool")
    prob += pulp.lpSum(x[i] for i in qb_e) == 1, "any_stack_one_qb"
    for k, t in enumerate(sorted(E)):
        qbs_t = [i for t_, p_, i in zip(team, pos, pid) if t_ == t and p_ == "QB" and i in x]
        part_t = [i for t_, p_, i in zip(team, pos, pid) if t_ == t and p_ in positions and i in x]
        if not qbs_t:
            continue
        prob += (pulp.lpSum(x[i] for i in part_t) >= stack_size * pulp.lpSum(x[i] for i in qbs_t),
                 f"any_stack_partners_{k}")


def _install_any_team_patch(eligible_teams):
    """Idempotent: points opt.add_stack_constraints at the wrapper and records the eligible team set.
    Process-global; not thread-safe. Callers must pair it with _uninstall_any_team_patch (generate_candidates does
    so in finally)."""
    global _ORIG_ADD_STACK, _ANY_ELIGIBLE
    if opt.add_stack_constraints is not _any_team_stack_constraints:
        _ORIG_ADD_STACK = opt.add_stack_constraints
        opt.add_stack_constraints = _any_team_stack_constraints
    _ANY_ELIGIBLE = frozenset(c["target_team"] for c in eligible_teams if c["target_team"])


def _uninstall_any_team_patch():
    """Restore the original opt.add_stack_constraints and clear the eligible set."""
    global _ORIG_ADD_STACK, _ANY_ELIGIBLE
    if _ORIG_ADD_STACK is not None:
        opt.add_stack_constraints = _ORIG_ADD_STACK
    _ORIG_ADD_STACK = None
    _ANY_ELIGIBLE = frozenset()


def _init_worker(players, ids, cand_pts, eligible, mode, cfg, rules, lams, final):
    mpt = cfg.get("max_per_team")  # FanDuel: at most 4 players per team (defense included) -> >= 3 distinct teams
    _W.update(players=players, ids=ids, cand_pts=cand_pts, eligible=eligible, mode=mode, cfg=cfg,
              rules=rules, lams=lams, final=final,
              max_team_players=({t: int(mpt) for t in players["team"].unique()} if mpt else None))
    if mode == "qb" and rules.stack_search == "any":
        _install_any_team_patch(eligible)


def make_lams(n: int, cand_lambdas) -> np.ndarray:
    """Split n draws evenly (in contiguous blocks) across the lambda values."""
    L = len(cand_lambdas)
    lv = np.asarray(cand_lambdas, float)
    return lv[np.minimum((np.arange(n) * L) // max(n, 1), L - 1)]


def eligible_stack_teams(players: pd.DataFrame, rules: CandRules) -> list:
    """Every viable QB team (QB + partner present), lock and bring-back aware, ranked by implied total."""
    if rules.stack_mode != "qb":
        return [{"target_team": None, "target_game": None}]
    cands, _, _ = opt.resolve_stack_candidates(
        players, "qb", set(rules.stack_positions), [], [], None, 999, "auto",
        bring_back=rules.bring_back,
        locked_player_ids=(set(rules.locked_ids) if rules.locked_ids else None))
    return cands


def _proj_for(j):
    """Objective for draw j: final + lam*(draw - final); lam == 1 uses the raw draw. j < 0 -> None (MEAN)."""
    W = _W
    if j < 0:
        return None
    draw = W["cand_pts"][:, j].astype(np.float64)
    lam = float(W["lams"][j])
    if lam == 1.0:
        return pd.Series(draw, index=W["ids"])
    fin = W["final"]
    return pd.Series(fin + lam * (draw - fin), index=W["ids"])


def _solve_one(proj, cand):
    W = _W
    cfg, rules = W["cfg"], W["rules"]
    return opt.solve_lineup(
        W["players"], cfg["cap"], cfg["fixed_counts"], cfg["flex_count"],
        previous_lineups=None, uniqueness=0, optimization_projection=proj,
        stack_mode=W["mode"], stack_size=rules.stack_size, stack_positions=set(rules.stack_positions),
        bring_back=rules.bring_back, target_team=cand["target_team"], target_game=None,
        locked_player_ids=(set(rules.locked_ids) if rules.locked_ids else None),
        lam=0.0, own_penalty=0.0, min_salary=rules.min_salary, min_total_ownership=0.0,
        exclude_skill_vs_opp_dst=rules.exclude_skill_vs_opp_dst,
        max_team_players=W["max_team_players"])


def _teams_for_draw():
    W = _W
    if W["mode"] == "qb" and W["rules"].stack_search == "any":
        return [{"target_team": ANY_TEAM, "target_game": None}]
    return W["eligible"]


def _solve_draw(j):
    """Best legal optimum on draw j (one any-team solve, or the best over eligible teams in "all" mode).
    Deterministic; no randomness."""
    W = _W
    proj = _proj_for(j)
    teams = _teams_for_draw()
    tried = "ANY" if teams[0]["target_team"] == ANY_TEAM else "|".join(str(c["target_team"]) for c in teams)
    best, reason = None, None
    for cand in teams:
        try:
            sel = _solve_one(proj, cand)
        except RuntimeError as e:
            reason = str(e)[:120]
            continue
        if proj is not None:
            obj = float(proj.reindex(sel["player_id"]).sum())
        else:
            obj = float(sel["final_projection"].sum())
        if best is None or obj > best[0] + 1e-9:
            best = (obj, sel, cand)
    if best is None:
        return j, None, None, None, None, reason, tried
    obj, sel, cand = best
    team = cand["target_team"]
    if not team or team == ANY_TEAM:
        qb = sel[sel["position"] == "QB"]
        team = qb["team"].iloc[0] if len(qb) else ""
    return j, tuple(sorted(sel["player_id"])), obj, team or "", int(sel["salary"].sum()), None, tried


def generate_candidates(players, ids, cand_pts, *, rules: CandRules, cfg: dict, cand_lambdas=DEFAULT_CAND_LAMBDAS,
                        workers: int = 1) -> dict:
    """Candidates = MEAN (always present) + the ILP optimum of final + lam*(draw-final) for each draw, with the n
    draws split evenly over cand_lambdas. The stack team is free per solve (rules.stack_search="any") or the best of
    one solve per eligible team ("all"). `players` rows align with `ids` and cand_pts rows.
    Returns {"rows", "mean_row", "infeasible", "stack_cands", "draw_keys", "seconds"}."""
    if rules.stack_search not in ("any", "all"):
        raise ValueError(f"stack_search must be any|all, got {rules.stack_search!r}")
    eff, eff_reason = rules.stack_search, None
    if eff == "any" and rules.bring_back:
        eff, eff_reason = "all", "bring_back is not encoded in the any-team model"
        rules = dataclasses.replace(rules, stack_search="all")
    mode = "qb" if rules.stack_mode == "qb" else "none"
    eligible = eligible_stack_teams(players, rules)
    n = cand_pts.shape[1]
    lams = make_lams(n, cand_lambdas)
    final = players["final_projection"].to_numpy(float)
    t0 = time.time()
    init = (players, ids, cand_pts, eligible, mode, cfg, rules, lams, final)
    # MEAN first, in the parent (objective = final_projection, same stack model as the draws).
    try:
        _init_worker(*init)
        mean_r = _solve_draw(-1)
        t_mean = time.time() - t0
        if workers > 1:
            with mp.get_context("spawn").Pool(workers, initializer=_init_worker, initargs=init) as pool:
                res = pool.map(_solve_draw, list(range(n)), chunksize=8)
        else:
            res = [_solve_draw(j) for j in range(n)]
    finally:
        _uninstall_any_team_patch()
    by_j = {r[0]: r for r in res}
    by_j[-1] = mean_r
    infeasible = [(j, by_j[j][5]) for j in range(n) if by_j[j][1] is None]
    mean_key = mean_r[1]
    mean_hits = 0
    rows, seen, draw_keys = [], {}, []
    for j in range(n):
        r = by_j[j]
        if r[1] is None:
            continue
        key = r[1]
        draw_keys.append(key)
        if mean_key is not None and key == mean_key:
            mean_hits += 1  # this draw's optimum IS the MEAN lineup: counted on MEAN, not a second candidate
            continue
        if key in seen:
            rows[seen[key]]["sim_opt_count"] += 1
            continue
        seen[key] = len(rows)
        rows.append(dict(draw_j=j, ids=key, salary=r[4], stack_team=r[3], sim_opt_count=1, draw_obj=r[2],
                         lam=float(lams[j]), stack_teams_tried=r[6]))
    mean_row = None
    if mean_key is not None:
        mean_row = dict(draw_j=-1, ids=mean_key, salary=mean_r[4], stack_team=mean_r[3], sim_opt_count=mean_hits,
                        draw_obj=mean_r[2], lam=0.0, stack_teams_tried=mean_r[6])
    return {"rows": rows, "mean_row": mean_row, "infeasible": infeasible, "stack_cands": eligible,
            "draw_keys": draw_keys, "seconds": time.time() - t0, "mean_seconds": t_mean,
            "stack_search_effective": eff, "stack_search_reason": eff_reason}


def validate_candidates(cands: pd.DataFrame, players: pd.DataFrame, cfg: dict, rules: CandRules) -> list:
    """Structural re-check of every candidate. Returns [(cand_id, reason)] for failures (empty = all good)."""
    fails = []
    pdx = players.set_index("player_id", drop=False)
    for _, r in cands.iterrows():
        cid = r["cand_id"]
        try:
            sel = pdx.loc[r["player_ids"].split("|")].copy()
            lineup = opt.assign_roster_slots(sel.reset_index(drop=True), cfg["fixed_counts"], None, None)
            opt.validate_lineup(lineup, cfg["cap"], cfg["roster_slots"])
            if rules.stack_mode == "qb":
                qbt = sel.loc[sel["position"] == "QB", "team"].iloc[0]
                opt.validate_stack(lineup, "qb", stack_size=rules.stack_size,
                                   stack_positions=set(rules.stack_positions),
                                   bring_back=rules.bring_back, target_team=qbt)
            if rules.exclude_skill_vs_opp_dst:
                is_def = sel["position"].isin(opt.DEFENSE_POSITION_LABELS)
                dst = sel[is_def].iloc[0]
                assert not ((sel["team"] == dst["opponent"]) & ~is_def).any(), \
                    "skill player vs own DST opponent"
            if cfg.get("max_per_team"):
                assert int(sel["team"].value_counts().max()) <= int(cfg["max_per_team"]), \
                    f"more than {cfg['max_per_team']} players from one team"
            if rules.locked_ids:
                missing = set(rules.locked_ids) - set(sel["player_id"])
                assert not missing, f"locked ids missing: {sorted(missing)}"
            assert int(sel["salary"].sum()) >= rules.min_salary, "below min salary"
            if rules.min_projection > 0:
                low = sel[(sel["final_projection"] < rules.min_projection)
                          & ~sel["player_id"].isin(set(rules.locked_ids))]
                assert low.empty, f"player below min projection: {sorted(low['player_id'])[:3]}"
        except Exception as exc:  # noqa: BLE001
            fails.append((cid, str(exc)[:120]))
    return fails


CAND_COLUMNS = ["cand_id", "lam", "draw_j", "player_ids", "player_names", "salary", "stack_team", "sim_opt_count",
                "draw_obj", "proj_sum", "own_sum", "stack_teams_tried"]
_DK_MIN_BY_POS = {"QB": 1, "RB": 2, "WR": 3, "TE": 1, "DST": 1}


def pool_shortage_reason(players: pd.DataFrame, n_excluded: int):
    """Plain-language reason if the remaining pool cannot fill a DK classic lineup (1 QB, 2 RB, 3 WR, 1 TE,
    1 FLEX from RB/WR/TE, 1 DST); None if the position counts are enough."""
    have = {p: int((players["position"].isin(opt.DEFENSE_POSITION_LABELS) if p == "DST"
                    else players["position"] == p).sum()) for p in _DK_MIN_BY_POS}
    short = [f"{p} (have {have[p]}, need {need})" for p, need in _DK_MIN_BY_POS.items() if have[p] < need]
    if not short and have["RB"] + have["WR"] + have["TE"] < 7:
        short = [f"RB/WR/TE for FLEX (have {have['RB'] + have['WR'] + have['TE']}, need 7)"]
    if not short:
        return None
    return (f"no feasible lineups: only {len(players)} players remain after {n_excluded} exclusions; too few "
            f"eligible players at " + ", ".join(short) + ". Remove some exclusions.")


def player_readout(cands, players, pts, id_row, *, pool=None, audit=None, draw_keys=None) -> pd.DataFrame:
    """Per-player sim distribution + candidate-pool exposure. `pts` is the full sim matrix, `id_row` maps
    player_id -> row of `pts` (and of `pool`/`audit` arrays)."""
    rows = np.array([id_row[str(p)] for p in players["player_id"]])
    sub = pts[rows].astype(np.float64)
    out = pd.DataFrame({
        "player_id": players["player_id"].to_numpy(),
        "player_name": players["player_name"].to_numpy(),
        "position": players["position"].to_numpy(),
        "team": players["team"].to_numpy(),
        "salary": players["salary"].to_numpy(),
        "final_projection": players["final_projection"].to_numpy(),
        "sigma": pd.to_numeric(players["sigma"], errors="coerce").to_numpy() if "sigma" in players.columns else np.nan,
        "sim_mean": sub.mean(axis=1),
        "sim_sd": sub.std(axis=1, ddof=1),
        "sim_p10": np.percentile(sub, 10, axis=1),
        "sim_p90": np.percentile(sub, 90, axis=1),
    })
    if audit is not None:
        out["d_target"] = audit["d_target"][rows]
        out["p_eff"] = audit["p_eff"][rows]
        out["remap_used"] = audit["remap_used"][rows]
    if pool is not None:
        out["dud_source"] = pool["dud_source"].to_numpy()[rows]
    sets = [set(s.split("|")) for s in cands["player_ids"]] if "player_ids" in cands.columns else []
    n_c = max(len(sets), 1)
    pid = out["player_id"].astype(str)
    out["cand_exposure_pct"] = [100.0 * sum(1 for s in sets if p in s) / n_c for p in pid]
    if draw_keys is not None:
        n_d = max(len(draw_keys), 1)
        out["draw_win_pct"] = [100.0 * sum(1 for k in draw_keys if p in k) / n_d for p in pid]
    return out


# ---------------------------------------------------------------------------
# Optional corr readout (report only)
# ---------------------------------------------------------------------------

def _role_rows(P: pd.DataFrame, audit: dict) -> dict:
    out = {}
    pos = P["position"].to_numpy(object)
    act = P["active"].to_numpy(bool)
    recv = P["recv_mu"].to_numpy(float)
    rush = P["rush_mu"].to_numpy(float)
    teams = P["team"].to_numpy(object)
    for t, qi in audit["alloc_qb"].items():
        idx = np.where((teams == t) & act)[0]
        r = {"QB": qi}
        wr = sorted([i for i in idx if pos[i] == "WR"], key=lambda i: (-recv[i], i))
        te = sorted([i for i in idx if pos[i] == "TE"], key=lambda i: (-recv[i], i))
        rb = sorted([i for i in idx if pos[i] == "RB"], key=lambda i: (-(rush[i] + recv[i]), i))
        for k in range(3):
            if len(wr) > k:
                r[f"WR{k + 1}"] = wr[k]
        if te:
            r["TE1"] = te[0]
        if rb:
            r["RB1"] = rb[0]
        out[t] = r
    return out


def measure_t2(pts: np.ndarray, P: pd.DataFrame, audit: dict) -> dict:
    """T2 = mean over teams of within-team corr across draws (Fisher z), QB vs role. Report only."""
    rr = _role_rows(P, audit)
    opp_of = {t: P.loc[P["team"] == t, "opponent"].iloc[0] for t in rr}
    res = {}
    for name in ("WR1", "WR2", "WR3", "TE1", "RB1", "oQB"):
        zs = []
        for t, r in rr.items():
            if name == "oQB":
                o = opp_of[t]
                if o not in rr:
                    continue
                a, b = pts[r["QB"]], pts[rr[o]["QB"]]
            elif name in r:
                a, b = pts[r["QB"]], pts[r[name]]
            else:
                continue
            if a.std() > 1e-9 and b.std() > 1e-9:
                zs.append(np.arctanh(np.clip(np.corrcoef(a, b)[0, 1], -0.999, 0.999)))
        res[name] = {"T2": float(np.tanh(np.mean(zs))) if zs else None, "n_teams": len(zs)}
    return res


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def run(site, slate_id, *, n_draws=DEFAULT_N_DRAWS, seed=sm.DEFAULT_SEED, cand_lambdas=DEFAULT_CAND_LAMBDAS,
        rules=CandRules(), params=sim_joint.JointParams(), workers=DEFAULT_WORKERS, use_dud=True,
        excluded_ids=frozenset()) -> dict:
    """Pure (no file I/O). Returns dict with cands, readout, validation_failures, infeasible, audit summary, meta."""
    if site not in ("dk", "fd"):
        raise SystemExit("sim_candidates step 1 supports DK and FD classic only (--site dk|fd).")
    t_start = time.time()
    config = opt.SITE_CONFIGS[site]
    fixed_counts, flex_count = opt.parse_roster_requirements(config["roster_slots"])
    cfg = dict(cap=config["salary_cap"], fixed_counts=fixed_counts, flex_count=flex_count,
               roster_slots=config["roster_slots"], max_per_team=(4 if site == "fd" else None))
    variance = sm.load_variance()
    fp = opt.load_final_projections(site, slate_id).reset_index(drop=True)
    if opt.is_showdown_pool(fp):
        raise SystemExit("Showdown slates are not supported in step 1 (classic only).")
    fp["player_id"] = fp["player_id"].astype(str)

    season, week = opt.infer_season_week_from_slate_id(slate_id)
    dud = load_dud_features(site, slate_id, season, week) if use_dud else \
        pd.DataFrame(columns=["player_id", "dud_rate", "role_security"])
    P = build_sim_pool(fp, variance, dud)

    t0 = time.time()
    ids, pts, audit = sim_joint.simulate_joint(P, site, variance, params, n_sims=n_draws, seed=seed)
    t_sim = time.time() - t0
    id_row = {str(pid): i for i, pid in enumerate(ids)}

    excluded = {str(x) for x in excluded_ids}
    keep = (fp["final_projection"] > 0) & ~fp["player_id"].isin(excluded)
    if rules.min_projection > 0:
        keep &= (fp["final_projection"] >= rules.min_projection) | fp["player_id"].isin(set(rules.locked_ids))
    players = fp[keep].reset_index(drop=True)
    pl_ids = players["player_id"].to_numpy(object)
    pl_rows = np.array([id_row[p] for p in pl_ids])
    missing_lock = set(rules.locked_ids) - set(pl_ids)
    if missing_lock:
        raise SystemExit(f"locked ids not in the playable pool: {sorted(missing_lock)}")

    gen = generate_candidates(players, pl_ids, pts[pl_rows], rules=rules, cfg=cfg, cand_lambdas=cand_lambdas,
                              workers=workers)
    name_of = dict(zip(fp["player_id"], fp["player_name"]))
    fin_of = dict(zip(fp["player_id"], fp["final_projection"]))
    own_of = (dict(zip(fp["player_id"], pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0)))
              if "estimated_ownership_pct" in fp.columns else {})

    def rec(cid, r):
        return dict(cand_id=cid, lam=r["lam"], draw_j=r["draw_j"], player_ids="|".join(r["ids"]),
                    player_names="|".join(str(name_of.get(i, i)) for i in r["ids"]), salary=r["salary"],
                    stack_team=r["stack_team"], sim_opt_count=r["sim_opt_count"], draw_obj=round(r["draw_obj"], 6),
                    proj_sum=round(sum(fin_of[i] for i in r["ids"]), 6),
                    own_sum=round(sum(own_of.get(i, 0.0) for i in r["ids"]), 4),
                    stack_teams_tried=r.get("stack_teams_tried", ""))

    recs = [rec(f"C{n_:04d}", r) for n_, r in enumerate(gen["rows"], start=1)]
    mean_recs = [rec("MEAN", gen["mean_row"])] if gen["mean_row"] else []
    body = pd.DataFrame(recs)
    if len(body):
        body = body.sort_values("proj_sum", ascending=False, kind="stable")
    cands = pd.concat([pd.DataFrame(mean_recs), body], ignore_index=True)
    if cands.empty:  # nothing feasible: keep the expected columns so every downstream step is safe
        cands = pd.DataFrame(columns=CAND_COLUMNS)

    fails = validate_candidates(cands, players, cfg, rules)
    readout = player_readout(cands, players, pts, id_row, pool=P, audit=audit, draw_keys=gen["draw_keys"])

    act_off = P["active"].to_numpy(bool) & P["position"].isin(["QB", "RB", "WR", "TE"]).to_numpy()
    pts64 = pts.astype(np.float64)
    # Only rows with final >= 10 enter the sd/sigma median (near-zero-final rows are intentionally infeasible, see
    # sim_joint._marginal_remap docstring).
    ratio = {}
    for pos_ in ("QB", "RB", "WR", "TE"):
        sel = readout[(readout["position"] == pos_) & (readout["final_projection"] >= 10)
                      & (readout["sigma"] > 0)]
        ratio[pos_] = float(np.median(sel["sim_sd"] / sel["sigma"])) if len(sel) else None
    neg_rows = int(((pts64 < -3.0).mean(axis=1) > 0.05)[act_off].sum())
    audit_summary = {
        "max_mean_err_float64": audit["max_mean_err_float64"],
        "rows_on_ls_fallback": int((act_off & ~audit["remap_used"]).sum()),
        "rows_with_gt5pct_draws_below_-3": neg_rows,
        "median_sim_sd_over_sigma": ratio,
        "td_deficit_teams": audit["td_deficit_teams"],
        "dud_source_counts": {k: int(v) for k, v in P.loc[act_off, "dud_source"].value_counts().items()},
    }
    try:
        t2 = measure_t2(pts64, P, audit)
    except Exception as exc:  # noqa: BLE001
        t2 = {"error": f"{type(exc).__name__}: {exc}"}
    meta = {
        "site": site, "slate_id": slate_id, "season": season, "week": week, "n_draws": int(n_draws),
        "seed": int(seed), "cand_lambdas": list(cand_lambdas), "workers": workers,
        "rules": {"stack_mode": rules.stack_mode, "stack_size": rules.stack_size,
                  "stack_positions": sorted(rules.stack_positions), "bring_back": rules.bring_back,
                  "stack_search": rules.stack_search, "exclude_skill_vs_opp_dst": rules.exclude_skill_vs_opp_dst,
                  "min_salary": rules.min_salary, "locked_ids": sorted(rules.locked_ids),
                  **({"min_projection": rules.min_projection} if rules.min_projection > 0 else {}),
                  "excluded_ids": sorted(excluded)},
        "params": dict(params.__dict__), "use_dud_features": use_dud,
        "n_unique_candidates": int(len(cands)), "n_infeasible_draws": len(gen["infeasible"]),
        "n_validation_failures": len(fails),
        "mean_hits": int(gen["mean_row"]["sim_opt_count"]) if gen["mean_row"] else 0,
        "n_eligible_teams": len(gen["stack_cands"]),
        "eligible_stack_teams": [c["target_team"] for c in gen["stack_cands"]],
        "stack_search": rules.stack_search,
        "stack_search_effective": gen["stack_search_effective"],
        "stack_search_reason": gen["stack_search_reason"],
        "mean_solve_s": round(gen["mean_seconds"], 2),
        "n_distinct_stack_teams_used": int(cands["stack_team"].nunique()) if len(cands) else 0,
        "timings_s": {"sim": round(t_sim, 2), "candidate_solve": round(gen["seconds"], 2),
                      "total": round(time.time() - t_start, 2)},
        "sim_audit": audit_summary, "corr_t2_readout": t2,
    }
    fail_reasons = []
    shortage = pool_shortage_reason(players, len(excluded))
    if shortage:
        fail_reasons.append(shortage)
    elif cands.empty:
        fail_reasons.append(f"no feasible lineups: all {n_draws} draws were infeasible under the lock/exclude/"
                            f"stack settings ({len(players)} players remain). Loosen the locks, exclusions or stack.")
    if shortage or cands.empty:
        pass  # the infeasible-draw count below would only repeat the same cause
    elif len(gen["infeasible"]) > MAX_INFEASIBLE_FRAC * n_draws:
        fail_reasons.append(f"{len(gen['infeasible'])} infeasible draws (> {MAX_INFEASIBLE_FRAC:.0%} of {n_draws})")
    if fails:
        fail_reasons.append(f"{len(fails)} validation failures, first 5: {fails[:5]}")
    meta["status"] = "fail" if fail_reasons else "ok"
    meta["fail_reasons"] = fail_reasons
    return {"cands": cands, "readout": readout, "validation_failures": fails, "infeasible": gen["infeasible"],
            "meta": meta, "audit": audit, "draw_keys": gen["draw_keys"]}


def _git_head() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _csv_ids(s):
    return frozenset(x.strip() for x in str(s or "").split(",") if x.strip())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default="dk")
    ap.add_argument("--slate-id", required=True)
    ap.add_argument("--n-draws", type=int, default=DEFAULT_N_DRAWS)
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument("--seed", type=int, default=sm.DEFAULT_SEED)
    ap.add_argument("--cand-lambda", "--cand-lambdas", dest="cand_lambda",
                    default=",".join(str(x) for x in DEFAULT_CAND_LAMBDAS),
                    help="comma list: objective = final + lam*(draw-final); draws split evenly. MEAN always added.")
    ap.add_argument("--stack-mode", choices=["qb", "none"], default="qb",
                    help="qb (default, GPPs/5x/10x) or none (unstacked, optional for 3x multipliers)")
    ap.add_argument("--stack-size", type=int, default=opt.DEFAULT_STACK_SIZE)
    ap.add_argument("--stack-positions", default=opt.DEFAULT_STACK_POSITIONS)
    ap.add_argument("--bring-back", action="store_true", help="force a bring-back (default off: QB+1 no bring-back)")
    ap.add_argument("--stack-search", choices=["any", "all"], default="any",
                    help="any: one free-team ILP per draw (default); all: one ILP per eligible team (audit; "
                         "forced when --bring-back)")
    ap.add_argument("--min-salary", type=int, default=0)
    ap.add_argument("--min-projection", type=float, default=0.0,
                    help="drop players projected below this before the candidate solves (locked ids exempt)")
    ap.add_argument("--allow-skill-vs-opp-dst", action="store_true",
                    help="allow skill players against the lineup's own DST (default: excluded)")
    ap.add_argument("--lock-ids", default="", help="comma list of player_ids in every candidate")
    ap.add_argument("--exclude-ids", default="", help="comma list of player_ids in no candidate")
    ap.add_argument("--params", default=None, help="JSON of JointParams overrides")
    ap.add_argument("--no-dud-features", action="store_true")
    ap.add_argument("--out-dir", required=True, help="must be outside the repo")
    args = ap.parse_args(argv)

    out = Path(args.out_dir).resolve()
    repo = REPO.resolve()
    if out == repo or repo in out.parents:
        raise SystemExit(f"--out-dir {out} is inside the repo {repo}; refusing (output/ is git-tracked).")
    if args.site not in ("dk", "fd"):
        raise SystemExit("sim_candidates step 1 supports DK and FD classic only (--site dk|fd).")
    if "showdown" in args.slate_id.lower():
        raise SystemExit("Showdown slates are not supported in step 1 (classic only).")
    if args.stack_mode == "none" and args.bring_back:
        raise SystemExit("--bring-back requires --stack-mode qb.")
    out.mkdir(parents=True, exist_ok=True)

    lams = tuple(float(x) for x in str(args.cand_lambda).split(",") if x.strip())
    rules = CandRules(stack_mode=args.stack_mode, stack_size=args.stack_size,
                      stack_positions=_csv_ids(args.stack_positions),
                      bring_back=bool(args.bring_back), stack_search=args.stack_search, min_salary=args.min_salary,
                      min_projection=args.min_projection,
                      exclude_skill_vs_opp_dst=(False if args.allow_skill_vs_opp_dst else opt.DEFAULT_EXCLUDE_SKILL_VS_OPP_DST),
                      locked_ids=_csv_ids(args.lock_ids))
    res = run(args.site, args.slate_id, n_draws=args.n_draws, seed=args.seed, cand_lambdas=lams, rules=rules,
              params=sim_joint.load_params(args.params), workers=args.workers, use_dud=not args.no_dud_features,
              excluded_ids=_csv_ids(args.exclude_ids))

    tag = f"{args.site}_{args.slate_id}"
    cands, readout, meta = res["cands"], res["readout"], res["meta"]
    meta["git_head"] = _git_head()
    cands.to_csv(out / f"sim_candidates_{tag}.csv", index=False)
    readout.to_csv(out / f"sim_player_readout_{tag}.csv", index=False)
    (out / f"sim_candidates_meta_{tag}.json").write_text(json.dumps(meta, indent=2, default=str))

    n_inf = len(res["infeasible"])
    fails = res["validation_failures"]
    sa = meta["sim_audit"]
    print(f"slate {args.slate_id}  draws {args.n_draws}  seed {args.seed}  lambdas {lams}  stack {args.stack_mode}")
    print(f"unique candidates (incl MEAN): {len(cands)}  MEAN hits: {meta['mean_hits']}  "
          f"infeasible draws: {n_inf}  validation failures: {len(fails)}")
    print(f"sim max mean err: {sa['max_mean_err_float64']:.2e}  median sd/sigma: {sa['median_sim_sd_over_sigma']}")
    print(f"timings (s): {meta['timings_s']}")
    print(f"wrote 3 files under {out}")
    for msg in meta["fail_reasons"]:
        print(f"FAIL: {msg}", file=sys.stderr)
    bad = meta["status"] == "fail"
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main())