"""
sim_field_showdown.py -- simulated DK Showdown field for the sims selection layer (B3).

A FORK of showdown_field.simulate_field (showdown_field.py is NOT edited; analysis/showdown_own/* imports it), the same
way sim_field.py forked classic_field.py. Each simulated entry = 1 CPT + 5 distinct FLEX, cap $50,000, salary floor
(default $48,500), both teams present. Draw weights are tuned (iterative proportional fitting) so accepted lineups
reproduce the CPT and FLEX ownership targets.

Two defects of the original are fixed here:
  1. the original ends by resampling the accepted lineups with replacement, which inflates duplicates;
  2. it keeps a single final batch, which on real slates accepted only 2.0-4.5k lineups (< a 5.9-8.9k field).
The fork accumulates batches at the best weights until `field_n` lineups are accepted and keeps the first `field_n`
(no resampling), and gives up after 5 consecutive empty batches.

Everything is in ROW space of the Showdown final_projections frame: F[N, 6] holds row indices into `fp`; column 0 is
the CPT row, columns 1-5 are FLEX rows. Field ownership comes from estimated_ownership_pct (DK only).
"""
import hashlib
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import sim_joint_showdown as sjs  # noqa: E402

CAP_SALARY = 50000
MIN_SALARY = 48500
N_FLEX = 5
MAX_EMPTY_BATCHES = 5


def _draw(wc, wf, n, rng):
    m = len(wc)
    cpt = rng.choice(m, size=n, p=wc / wc.sum())
    keys = np.log(wf)[None, :] + rng.gumbel(size=(n, m))
    keys[np.arange(n), cpt] = -np.inf  # a player cannot be CPT and FLEX
    flex = np.argpartition(-keys, N_FLEX, axis=1)[:, :N_FLEX]
    return cpt, flex


def _accept(cpt, flex, sal_c, sal_f, tid, min_salary):
    tot = sal_c[cpt] + sal_f[flex].sum(axis=1)
    # both teams are required: a lineup is illegal only if the CPT and all five FLEX share one team
    same = (tid[flex] == tid[cpt][:, None]).all(axis=1)
    return (tot <= CAP_SALARY) & (tot >= min_salary) & ~same


def _team_k(cpt, flex, tid):
    """Players on the CPT's team in the lineup, CPT included (1..5)."""
    return np.clip((tid[flex] == tid[cpt][:, None]).sum(axis=1) + 1, 1, 5)


def simulate_field_sd(sal_c, sal_f, team, cpt_own, flex_own, n=6000, seed=0, iters=10, batch=150000,
                      split_target=None, min_salary=MIN_SALARY, info=None):
    """Player-space sampler. sal_c/sal_f: CPT and FLEX salary per player; team: label per player; cpt_own/flex_own: %
    ownership (CPT sums ~100, FLEX ~500). Returns (cpt_idx[n], flex_idx[n, 5], w or None): player indices of exactly n
    accepted lineups (no resampling). w is only returned with split_target (per-lineup weights for the team split)."""
    rng = np.random.default_rng(seed)
    sal_c = np.asarray(sal_c, float)
    sal_f = np.asarray(sal_f, float)
    tid = pd.factorize(np.asarray(team))[0]
    m = len(sal_f)
    tc = np.maximum(np.asarray(cpt_own, float), 1e-4) / 100.0
    tf = np.maximum(np.asarray(flex_own, float), 1e-4) / 100.0
    wc, wf = tc.copy(), tf.copy()
    best = (np.inf, wc.copy(), wf.copy(), 0)
    ratio_best = None
    if info is not None:
        info.update(fallback_fired=False, fallback_iteration=None, best_iteration=0, accepted=[], batches=[])
    for it in range(iters + 1):
        cpt, flex = _draw(wc, wf, batch, rng)
        ok = _accept(cpt, flex, sal_c, sal_f, tid, min_salary)
        if info is not None:
            info["accepted"].append(int(ok.sum()))
        if ok.sum() < 2000:  # weights drifted to an (almost) infeasible corner: stop, use best so far
            warnings.warn(f"sim_field_showdown: only {int(ok.sum())} of {batch} lineups passed the salary window at "
                          f"iteration {it} (< 2000): calibration stopped; field built from best-so-far weights of "
                          f"iteration {best[3]}.", RuntimeWarning, stacklevel=2)
            if info is not None:
                info["fallback_fired"] = True
                info["fallback_iteration"] = int(it)
            break
        cpt, flex = cpt[ok], flex[ok]
        w = np.ones(len(cpt))
        ratio = None
        if split_target is not None:
            k = _team_k(cpt, flex, tid)
            share = np.bincount(k, minlength=6)[1:6] / len(k)
            ratio = np.where(share > 0, np.asarray(split_target, float) / np.maximum(share, 1e-9), 0.0)
            w = ratio[k - 1]
        obs_c = np.bincount(cpt, weights=w, minlength=m) / w.sum()
        obs_f = np.bincount(flex.ravel(), weights=np.repeat(w, N_FLEX), minlength=m) / w.sum()
        err = np.abs(obs_c - tc).sum() + np.abs(obs_f - tf).sum() / N_FLEX
        if err < best[0]:
            best = (err, wc.copy(), wf.copy(), it)
            ratio_best = ratio
        if it == iters:
            break
        wc = wc * np.clip(tc / np.maximum(obs_c, 1e-4), 0.5, 2.0) ** 0.6
        wf = wf * np.clip(tf / np.maximum(obs_f, 1e-4), 0.5, 2.0) ** 0.6
    _, wc, wf, best_it = best
    if info is not None:
        info["best_iteration"] = int(best_it)
    parts_c, parts_f, got, empty, nb = [], [], 0, 0, 0
    while got < n:
        if empty >= MAX_EMPTY_BATCHES:
            raise RuntimeError("sim_field_showdown: 5 consecutive batches accepted no lineups (salary window "
                               "infeasible for these weights); field cannot be built")
        cpt, flex = _draw(wc, wf, batch, rng)
        ok = _accept(cpt, flex, sal_c, sal_f, tid, min_salary)
        nb += 1
        if not ok.any():
            empty += 1
            continue
        empty = 0
        parts_c.append(cpt[ok])
        parts_f.append(flex[ok])
        got += int(ok.sum())
    cpt = np.concatenate(parts_c)[:n]
    flex = np.concatenate(parts_f)[:n]
    wts = None
    if split_target is not None and ratio_best is not None:
        wts = ratio_best[_team_k(cpt, flex, tid) - 1]
    if info is not None:
        info["final_batches"] = int(nb)
        info["final_accepted_total"] = int(got)
    return cpt, flex, wts


def _cache_key(fp: pd.DataFrame, n, seed, flags: dict) -> str:
    h = hashlib.sha256()
    cols = ["_row_key" if "_row_key" in fp.columns else "player_id", "roster_role", "team", "salary",
            "estimated_ownership_pct"]
    for c in cols:
        h.update(c.encode())
        h.update(fp[c].astype(str).str.cat(sep="|").encode())
    h.update(json.dumps(dict(n=int(n), seed=int(seed), **flags), sort_keys=True, default=str).encode())
    h.update(hashlib.sha256(Path(__file__).read_bytes()).digest())
    return h.hexdigest()


def build_field_sd(fp: pd.DataFrame, field_n: int, seed: int, cache_dir=None, min_salary: int = MIN_SALARY,
                   split_target=None, batch: int = 150000, iters: int = 10):
    """Showdown field from our ownership. Returns (F[field_n, 6] int row indices into fp.reset_index(drop=True),
    info). Column 0 = CPT row, columns 1-5 = FLEX rows. Cached as field_sd_<sha12>.npz in cache_dir."""
    fp = fp.reset_index(drop=True)
    flags = dict(min_salary=int(min_salary), batch=int(batch), iters=int(iters),
                 split_target=None if split_target is None else [float(x) for x in split_target])
    key = _cache_key(fp, field_n, seed, flags)
    path = Path(cache_dir) / f"field_sd_{key[:12]}.npz" if cache_dir else None
    if path is not None and path.exists():
        with np.load(path, allow_pickle=False) as z:
            F = z["F"]
            info = json.loads(str(z["info"]))
            w = z["w"] if len(z["w"]) else None
        info.update(cache="hit", cache_file=str(path), w=w)
        return F, info
    flex_idx, cpt_idx = sjs.split_rows(fp)
    sal_c = pd.to_numeric(fp["salary"], errors="coerce").to_numpy(float)[cpt_idx]
    sal_f = pd.to_numeric(fp["salary"], errors="coerce").to_numpy(float)[flex_idx]
    own = pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0).to_numpy(float)
    team = fp["team"].astype(str).to_numpy()[flex_idx]
    info = {}
    cpt_p, flex_p, w = simulate_field_sd(sal_c, sal_f, team, own[cpt_idx], own[flex_idx], n=field_n, seed=seed,
                                         iters=iters, batch=batch, split_target=split_target,
                                         min_salary=min_salary, info=info)
    F = np.column_stack([cpt_idx[cpt_p], flex_idx[flex_p]]).astype(np.int64)
    info["w"] = None
    info_json = {k: v for k, v in info.items() if k != "w"}
    info_json.update(cache="miss", field_n=int(field_n), seed=int(seed), min_salary=int(min_salary))
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, F=F, info=np.array(json.dumps(info_json, default=str)),
                            w=(w if w is not None else np.zeros(0)))
        info_json["cache_file"] = str(path)
    info_json["w"] = w
    return F, info_json


def field_summary_sd(fp: pd.DataFrame, F: np.ndarray, w=None) -> dict:
    """Field vs the ownership targets (pp) and shape numbers. Unweighted unless w is given."""
    fp = fp.reset_index(drop=True)
    F = np.asarray(F)
    N, m = len(F), len(fp)
    wt = np.ones(N) if w is None else np.asarray(w, float)
    tot_w = float(wt.sum())
    own = pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0).to_numpy(float)
    fin = pd.to_numeric(fp["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    role = fp["roster_role"].astype(str).to_numpy()
    sal = pd.to_numeric(fp["salary"], errors="coerce").fillna(0.0).to_numpy(float)
    team = fp["team"].astype(str).to_numpy()
    cpt_sim = np.bincount(F[:, 0], weights=wt, minlength=m) / tot_w * 100
    flex_sim = sum(np.bincount(F[:, c], weights=wt, minlength=m) for c in range(1, 6)) / tot_w * 100
    cm = (role == "CPT") & (own > 0) & (fin > 0)
    fm = (role == "FLEX") & (own > 0) & (fin > 0)
    ce, fe = np.abs(cpt_sim - own)[cm], np.abs(flex_sim - own)[fm]
    # CPT-team split: lineups with k = 1..5 players (CPT included) from the CPT's team
    k = np.clip((team[F[:, 1:]] == team[F[:, 0]][:, None]).sum(axis=1) + 1, 1, 5)
    split = np.bincount(k, weights=wt, minlength=6)[1:6] / tot_w
    # target split implied by the ownership vectors (players-per-team share of roster spots is not a lineup split, so
    # only the simulated split is reported; the real split comes from contest results in the B4 report)
    keys = [tuple(sorted(r)) for r in F.tolist()]
    cnt = {}
    for kk, ww in zip(keys, wt):
        cnt[kk] = cnt.get(kk, 0.0) + float(ww)
    top = max(cnt.values()) / tot_w
    tot_sal = sal[F].sum(axis=1)
    return {
        "n_lineups": int(N),
        "cpt_own_mae": float(ce.mean()) if len(ce) else None, "cpt_own_max_err_pp": float(ce.max()) if len(ce) else None,
        "flex_own_mae": float(fe.mean()) if len(fe) else None, "flex_own_max_err_pp": float(fe.max()) if len(fe) else None,
        "cpt_team_split": {str(i + 1): float(v) for i, v in enumerate(split)},
        "unique_fraction": float(len(cnt) / N), "n_unique_lineups": int(len(cnt)),
        "top_lineup_share": float(top),
        "salary_q10": float(np.percentile(tot_sal, 10)), "salary_q50": float(np.percentile(tot_sal, 50)),
        "salary_q90": float(np.percentile(tot_sal, 90)), "salary_min": float(tot_sal.min()),
        "salary_max": float(tot_sal.max()),
    }


def validate_field_sd(fp: pd.DataFrame, F: np.ndarray, min_salary: int = MIN_SALARY) -> list:
    """Legality of every field lineup. Returns a list of problems (empty = all legal)."""
    fp = fp.reset_index(drop=True)
    F = np.asarray(F)
    role = fp["roster_role"].astype(str).to_numpy()
    pid = fp["player_id"].astype(str).to_numpy()
    sal = pd.to_numeric(fp["salary"], errors="coerce").to_numpy(float)
    team = fp["team"].astype(str).to_numpy()
    bad = []
    if F.ndim != 2 or F.shape[1] != 6:
        return [f"field shape {F.shape}, expected [N, 6]"]
    if not (role[F[:, 0]] == "CPT").all():
        bad.append("column 0 is not always a CPT row")
    if not (role[F[:, 1:]] == "FLEX").all():
        bad.append("columns 1-5 are not always FLEX rows")
    p = pid[F]
    srt = np.sort(p, axis=1)
    if (srt[:, 1:] == srt[:, :-1]).any():
        bad.append("a lineup repeats a player")
    tot = sal[F].sum(axis=1)
    if (tot > CAP_SALARY).any():
        bad.append(f"{int((tot > CAP_SALARY).sum())} lineups over the cap")
    if (tot < min_salary).any():
        bad.append(f"{int((tot < min_salary).sum())} lineups under the salary floor")
    t = team[F]
    if (t == t[:, :1]).all(axis=1).any():
        bad.append("a lineup has players from one team only")
    return bad
