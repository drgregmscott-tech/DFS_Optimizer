"""
sim_field.py -- simulated DK classic field for the sims selection layer (step 2).

A FORK of classic_field.simulate_field (classic_field.py is not edited): main's sampler ends by resampling the accepted
lineups with replacement, which on wk14 gave ~5.5k unique of 20k and would corrupt the duplicate penalty. The fork adds
D1 Part 1's opt-in k_calibrate + accumulate (from the unmerged branch d1-part1-correlated-sims), and keeps everything else
identical. Field ownership comes from the slate's estimated_ownership_pct (DK only; FD has no real ownership).
Also holds build_field (cached once per slate), field_matrix and field_summary.
"""
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import classic_field as cf  # noqa: E402
from classic_field import (  # noqa: E402,F401
    CAP_SALARY, DEFENSE_POSITION_LABELS, MIN_SALARY, N_RB, N_WR, STACK_K_PROBS, _topk_distinct,
)


def _gumbel_pick(w, rng, exclude=None):
    """Single weighted draw per row via the Gumbel max trick: same RNG consumption and result as
    classic_field._topk_distinct(w, 1, rng, exclude)[:, 0], but argmax instead of a full sort."""
    if exclude is not None:
        w = np.where(exclude, 0.0, w)
    g = np.log(np.maximum(w, 1e-12)) + rng.gumbel(size=w.shape)
    return np.argmax(g, axis=1)


def simulate_field_accum(pool: pd.DataFrame, n=20000, seed=0, iters=15, batch=100000,
                         min_salary=MIN_SALARY, k_calibrate=True, accumulate=True, info=None,
                         adaptive=False, min_accept=2500, max_batches=4, early_stop_pp=1.0):
    """pool needs columns: position, team, salary, own (target ownership %).
    Returns a dict of index arrays {qb, rb[n,2], wr[n,3], te, flex, dst} into
    `pool`'s row order, for n accepted lineups.

    FORK of classic_field.simulate_field (unchanged on main since e6ef707d) with D1 Part 1's opt-in fix D-c:
      k_calibrate: also iterate the per-lineup k probabilities with the same damped ratio rule as the ownership
        weights so the stack-k mix survives the salary filter.
      accumulate: after calibration, draw batches at the best weights until n lineups are accepted and keep the
        first n (NO resampling with replacement, so no duplicate-inflated field).
      info: optional dict filled with {"fallback_fired": bool, "fallback_iteration": int|None, "accepted": [...],
        "batches": [...]}.
      adaptive (default off): each calibration iteration draws `batch`-sized batches (kept rows only) until at least
        `min_accept` lineups are accepted or `max_batches` batches were drawn; IPF/k-calibration run on all of them.
        If fewer than 2000 are accepted after max_batches the fallback flag is set (loud warning, never silent) and
        calibration stops. Early stop: once max player error <= early_stop_pp AND stack-k max error <= early_stop_pp
        (percentage points) the best weights go straight to accumulate. The rng is consumed sequentially, so the
        result is deterministic.
    With k_calibrate=False, accumulate=False and the same batch it reproduces classic_field.simulate_field exactly.

    Each lineup's QB-teammate count is drawn directly from STACK_K_PROBS (the
    real per-lineup distribution), then that many of the lineup's 7 skill
    slots are randomly chosen to draw from the QB's own teammates only; the
    rest draw unboosted. See module docstring point 2."""
    rng = np.random.default_rng(seed)
    pos = pool.position.to_numpy(dtype=object)
    team = pool.team.to_numpy(dtype=object)
    sal = pool.salary.to_numpy(float)
    own = np.maximum(pool.own.to_numpy(float), 1e-4) / 100.0
    m = len(pool)
    # 2026-09-23 fix: "DST" is DK's own label -- FD's real defense position
    # value is "D" (optimizer.py's SITE_CONFIGS["fd"]["defense_position_values"],
    # confirmed against a real FD export). A literal `pos == "DST"` match left
    # idx["DST"] empty for every FD pool, so wDST.sum() was 0 and
    # rng.choice(0, ...) crashed with "a must be a positive integer" -- FD
    # never got past this line. DEFENSE_POSITION_LABELS (optimizer.py, Session
    # 1.3) is this codebase's existing single source of truth for every real
    # defense label across both sites; used here instead of hardcoding one.
    idx = {p: np.where(pos == p)[0] for p in ("QB", "RB", "WR", "TE")}
    idx["DST"] = np.where(np.isin(pos, list(DEFENSE_POSITION_LABELS)))[0]
    skill_idx = np.where(np.isin(pos, ("RB", "WR", "TE")))[0]

    wQB = own[idx["QB"]].copy()
    wRB = own[idx["RB"]].copy()
    wWR = own[idx["WR"]].copy()
    wTE = own[idx["TE"]].copy()
    wFLEX = own[skill_idx].copy()
    wDST = own[idx["DST"]].copy()
    kp = STACK_K_PROBS.copy()
    best = (np.inf, wRB.copy(), wWR.copy(), wTE.copy(), wFLEX.copy(), wQB.copy(), wDST.copy(), kp.copy())
    best_it = 0
    if info is not None:
        info.update(fallback_fired=False, fallback_iteration=None, best_iteration=0, accepted=[], batches=[])

    def _slot_weight(is_hot, cand_idx, base_w, qb_team):
        """base_w broadcast to [batch, len(cand_idx)]. A hot slot draws only from the QB's
        own teammates among cand_idx; a cold slot draws only from NON-teammates -- each with
        a fallback to the unrestricted pool if that row has none available (e.g. already
        picked, or the pool here has only/none of the QB's team). Without the cold-slot
        exclusion, non-hot slots still incidentally pick the QB's (often above-average-owned)
        teammates at their natural rate, double-counting correlation on top of the hot slots
        and overshooting the target k -- confirmed 2026-10-28 (stack>=2 landed at ~52% vs the
        ~38% STACK_K_PROBS implies, before this exclusion was added)."""
        team_match = team[cand_idx][None, :] == qb_team[:, None]
        base = np.broadcast_to(base_w[None, :], team_match.shape)
        teammate_only = np.where(team_match, base, 0.0)
        non_teammate_only = np.where(team_match, 0.0, base)
        hot_weight = np.where(teammate_only.sum(axis=1, keepdims=True) > 0, teammate_only, base)
        cold_weight = np.where(non_teammate_only.sum(axis=1, keepdims=True) > 0, non_teammate_only, base)
        return np.where(is_hot[:, None], hot_weight, cold_weight)

    def _draw_batch(wQB, wRB, wWR, wTE, wFLEX, wDST):
        qb_local = rng.choice(len(idx["QB"]), size=batch, p=wQB / wQB.sum())
        qb = idx["QB"][qb_local]
        qb_team = team[qb]

        # draw this lineup's teammate count k, then pick which k of the 7 skill slots
        # (RB,RB,WR,WR,WR,TE,FLEX) are "hot" (uniformly at random among the 7)
        k = rng.choice(len(STACK_K_PROBS), size=batch, p=(kp / kp.sum() if k_calibrate else STACK_K_PROBS))
        hot_noise = rng.standard_normal((batch, 7))
        order = np.argsort(-hot_noise, axis=1)
        rank = np.empty_like(order)
        rows = np.arange(batch)[:, None]
        rank[rows, order] = np.arange(7)[None, :]
        hot = rank < k[:, None]

        rb_picks, excl_rb = [], np.zeros((batch, len(idx["RB"])), dtype=bool)
        for s in range(N_RB):
            w = _slot_weight(hot[:, s], idx["RB"], wRB, qb_team)
            pick_local = _gumbel_pick(w, rng, exclude=excl_rb)
            rb_picks.append(idx["RB"][pick_local])
            excl_rb[np.arange(batch), pick_local] = True
        rb = np.stack(rb_picks, axis=1)

        wr_picks, excl_wr = [], np.zeros((batch, len(idx["WR"])), dtype=bool)
        for s in range(N_WR):
            w = _slot_weight(hot[:, N_RB + s], idx["WR"], wWR, qb_team)
            pick_local = _gumbel_pick(w, rng, exclude=excl_wr)
            wr_picks.append(idx["WR"][pick_local])
            excl_wr[np.arange(batch), pick_local] = True
        wr = np.stack(wr_picks, axis=1)

        w = _slot_weight(hot[:, N_RB + N_WR], idx["TE"], wTE, qb_team)
        te = idx["TE"][_gumbel_pick(w, rng)]

        picked = np.concatenate([rb, wr, te[:, None]], axis=1)  # [batch, 6] global indices
        excl_flex = (skill_idx[None, :] == picked[:, :, None]).any(axis=1)
        w = _slot_weight(hot[:, N_RB + N_WR + 1], skill_idx, wFLEX, qb_team)
        flex = skill_idx[_gumbel_pick(w, rng, exclude=excl_flex)]

        dst_local = rng.choice(len(idx["DST"]), size=batch, p=wDST / wDST.sum())
        dst = idx["DST"][dst_local]
        return qb, rb, wr, te, flex, dst

    for it in range(iters + 1):
        if adaptive:
            parts_it, got, nb = [], 0, 0
            while nb < max_batches and got < min_accept:
                b = _draw_batch(wQB, wRB, wWR, wTE, wFLEX, wDST)
                tot = sal[b[0]] + sal[b[1]].sum(axis=1) + sal[b[2]].sum(axis=1) + sal[b[3]] + sal[b[4]] + sal[b[5]]
                okb = (tot <= CAP_SALARY) & (tot >= min_salary)
                parts_it.append(tuple(a[okb] for a in b))
                got += int(okb.sum())
                nb += 1
            qb, rb, wr, te, flex, dst = (np.concatenate([q[i] for q in parts_it]) for i in range(6))
            ok = np.ones(len(qb), dtype=bool)
            if info is not None:
                info["accepted"].append(int(got))
                info["batches"].append(int(nb))
            if got < 2000:
                import warnings
                warnings.warn(f"sim_field.simulate_field_accum: only {got} lineups accepted after {nb} batches at "
                              f"iteration {it} (< 2000): calibration stopped at iteration {it}; field built from "
                              f"best-so-far weights of iteration {best_it}.",
                              RuntimeWarning, stacklevel=2)
                if info is not None:
                    info["fallback_fired"] = True
                    info["fallback_iteration"] = int(it)
                w = np.ones(len(qb))
                break
        else:
            qb, rb, wr, te, flex, dst = _draw_batch(wQB, wRB, wWR, wTE, wFLEX, wDST)
            tot = sal[qb] + sal[rb].sum(axis=1) + sal[wr].sum(axis=1) + sal[te] + sal[flex] + sal[dst]
            ok = (tot <= CAP_SALARY) & (tot >= min_salary)
            if info is not None:
                info["accepted"].append(int(ok.sum()))
        if not adaptive and ok.sum() < 2000:  # weights drifted to an (almost) infeasible corner: go back to the best so far
            import warnings
            warnings.warn(f"sim_field.simulate_field_accum: only {int(ok.sum())} of {batch} lineups passed the salary "
                          f"window at iteration {it} (< 2000): calibration stopped at iteration {it}; field built "
                          f"from best-so-far weights of iteration {best_it}.", RuntimeWarning, stacklevel=2)
            if info is not None:
                info["fallback_fired"] = True
                info["fallback_iteration"] = int(it)
            wRB, wWR, wTE, wFLEX = (a.copy() for a in best[1:5])
            qb, rb, wr, te, flex, dst = _draw_batch(wQB, wRB, wWR, wTE, wFLEX, wDST)
            tot = sal[qb] + sal[rb].sum(axis=1) + sal[wr].sum(axis=1) + sal[te] + sal[flex] + sal[dst]
            ok = (tot <= CAP_SALARY) & (tot >= min_salary)
            qb, rb, wr, te, flex, dst = qb[ok], rb[ok], wr[ok], te[ok], flex[ok], dst[ok]
            w = np.ones(len(qb))
            break

        qb, rb, wr, te, flex, dst = qb[ok], rb[ok], wr[ok], te[ok], flex[ok], dst[ok]
        w = np.ones(len(qb))

        def obs_marginal(*groups):
            c = np.zeros(m)
            for g in groups:
                g = np.atleast_2d(g.T).T
                for col in range(g.shape[1]):
                    c += np.bincount(g[:, col], weights=w, minlength=m)
            return c / w.sum()

        obs_qb = obs_marginal(qb)[idx["QB"]]
        obs_dst = obs_marginal(dst)[idx["DST"]]
        # total exposure per skill player = dedicated-slot appearances + flex appearances
        obs_skill = obs_marginal(rb, wr, te[:, None], flex[:, None])
        obs_rb, obs_wr, obs_te = obs_skill[idx["RB"]], obs_skill[idx["WR"]], obs_skill[idx["TE"]]
        obs_flex_pool = obs_skill[skill_idx]

        target_skill = np.zeros(m)
        target_skill[idx["RB"]] = own[idx["RB"]]
        target_skill[idx["WR"]] = own[idx["WR"]]
        target_skill[idx["TE"]] = own[idx["TE"]]
        err = (np.abs(obs_qb - own[idx["QB"]]).sum() + np.abs(obs_dst - own[idx["DST"]]).sum()
               + np.abs(obs_skill[skill_idx] - target_skill[skill_idx]).sum())
        if err < best[0]:
            best_it = it
            best = (err, wRB.copy(), wWR.copy(), wTE.copy(), wFLEX.copy(), wQB.copy(), wDST.copy(), kp.copy())
        if adaptive:
            skill_all = np.concatenate([rb, wr, te[:, None], flex[:, None]], axis=1)
            kk = np.minimum((team[skill_all] == team[qb][:, None]).sum(axis=1), 4)
            obs_k = np.bincount(kk, minlength=5) / len(kk)
            pl_err = max(float(np.abs(obs_qb - own[idx["QB"]]).max()), float(np.abs(obs_dst - own[idx["DST"]]).max()),
                         float(np.abs(obs_skill[skill_idx] - target_skill[skill_idx]).max())) * 100
            k_err = float(np.abs(obs_k - STACK_K_PROBS).max()) * 100
            if pl_err <= early_stop_pp and k_err <= early_stop_pp:
                break
        if it == iters:
            break

        if k_calibrate:
            skill_all = np.concatenate([rb, wr, te[:, None], flex[:, None]], axis=1)
            kk = np.minimum((team[skill_all] == team[qb][:, None]).sum(axis=1), 4)
            obs_k = np.bincount(kk, minlength=5) / len(kk)
            kp = kp * np.clip(STACK_K_PROBS / np.maximum(obs_k, 1e-4), 0.5, 2.0) ** 0.6
        wQB = wQB * np.clip(own[idx["QB"]] / np.maximum(obs_qb, 1e-4), 0.5, 2.0) ** 0.6
        wDST = wDST * np.clip(own[idx["DST"]] / np.maximum(obs_dst, 1e-4), 0.5, 2.0) ** 0.6
        skill_ratio = np.clip(target_skill / np.maximum(obs_skill, 1e-4), 0.5, 2.0) ** 0.6
        wRB = wRB * skill_ratio[idx["RB"]]
        wWR = wWR * skill_ratio[idx["WR"]]
        wTE = wTE * skill_ratio[idx["TE"]]
        wFLEX = wFLEX * skill_ratio[skill_idx]

    if info is not None:
        info["best_iteration"] = int(best_it)
    if accumulate:
        _, wRB, wWR, wTE, wFLEX, wQB, wDST, kp = best
        parts, got, empty = [], 0, 0
        while got < n:
            if empty >= 5:
                raise RuntimeError("simulate_field_accum: 5 consecutive batches accepted no lineups (salary window "
                                   "infeasible for these weights); field cannot be built")
            b = _draw_batch(wQB, wRB, wWR, wTE, wFLEX, wDST)
            tot = sal[b[0]] + sal[b[1]].sum(axis=1) + sal[b[2]].sum(axis=1) + sal[b[3]] + sal[b[4]] + sal[b[5]]
            ok = (tot <= CAP_SALARY) & (tot >= min_salary)
            parts.append(tuple(a[ok] for a in b))
            got += int(ok.sum())
            empty = empty + 1 if int(ok.sum()) == 0 else 0
        qb, rb, wr, te, flex, dst = (np.concatenate([q[i] for q in parts])[:n] for i in range(6))
        return dict(qb=qb, rb=rb, wr=wr, te=te, flex=flex, dst=dst)
    sel = rng.choice(len(qb), size=n, replace=True, p=w / w.sum())
    return dict(qb=qb[sel], rb=rb[sel], wr=wr[sel], te=te[sel], flex=flex[sel], dst=dst[sel])


def fit_field_weights(field_mat, target_own, w_cap=5.0, tol_pp=0.25, max_iter=500):
    """Generalized iterative scaling of per-lineup weights so the weighted ownership of the accepted field matches
    `target_own` (percent, indexed by player row; 0 = not fitted). Every lineup has exactly 9 players. Players with
    target > 0 and no field appearance are `unreachable`. Deterministic, no RNG.
    Returns (w[N], info) with info = {iters, max_err_pp, mae_pp, max_w, min_w, n_at_cap, ess, unreachable}."""
    F = np.asarray(field_mat)
    N, C = F.shape
    m = len(target_own)
    tgt = np.asarray(target_own, float)
    appear = np.bincount(F.ravel(), minlength=m)
    fitted = (tgt > 0) & (appear > 0)
    unreachable = [int(i) for i in np.where((tgt > 0) & (appear == 0))[0]]
    w = np.ones(N)

    def own_of(w_):
        o = np.zeros(m)
        for c in range(C):
            o += np.bincount(F[:, c], weights=w_, minlength=m)
        return o / w_.sum() * 100.0

    it = 0
    o = own_of(w)
    while True:
        err = np.abs(o - tgt)[fitted]
        if len(err) == 0 or err.max() <= tol_pp or it >= max_iter:
            break
        ratio = np.ones(m)
        ratio[fitted] = tgt[fitted] / np.maximum(o[fitted], 1e-9)
        logr = np.log(ratio)
        step = np.zeros(N)
        for c in range(C):
            step += logr[F[:, c]]
        w = w * np.exp(step / C)
        w = w / w.mean()
        w = np.clip(w, 1.0 / w_cap, w_cap)
        it += 1
        o = own_of(w)
    err = np.abs(o - tgt)[fitted]
    at_cap = int(((w >= w_cap - 1e-9) | (w <= 1.0 / w_cap + 1e-9)).sum())
    info = dict(iters=int(it), max_err_pp=float(err.max()) if len(err) else 0.0,
                mae_pp=float(err.mean()) if len(err) else 0.0, max_w=float(w.max()), min_w=float(w.min()),
                n_at_cap=at_cap, ess=float(w.sum() ** 2 / (w ** 2).sum()), unreachable=unreachable)
    return w, info


def weight_guards(info, field_n):
    """G1: cap binding while the target is not reached (> 2.0 pp). G2: effective sample size < 0.5 * field_n.
    Returns a list of failure strings (empty = ok)."""
    out = []
    if info["n_at_cap"] > 0 and info["max_err_pp"] > 2.0:
        out.append(f"G1: weight cap binding ({info['n_at_cap']} lineups at cap) with max ownership error "
                   f"{info['max_err_pp']:.2f} pp > 2.0")
    if info["ess"] < 0.5 * field_n:
        out.append(f"G2: effective field size {info['ess']:.0f} < 0.5 x field_n ({field_n})")
    return out


def field_cache_key(fpool: pd.DataFrame, n: int, seed: int, batch: int, flags: dict) -> str:
    h = hashlib.sha256()
    for col in ("player_id", "position", "team"):
        h.update("|".join(map(str, fpool[col])).encode())
        h.update(b"#")
    h.update(np.ascontiguousarray(fpool["salary"].to_numpy(float)).tobytes())
    h.update(np.ascontiguousarray(fpool["own"].to_numpy(float)).tobytes())
    h.update(json.dumps([int(n), int(seed), int(batch), sorted(flags.items()),
                         [float(x) for x in STACK_K_PROBS], int(MIN_SALARY)]).encode())
    h.update(hashlib.sha256(Path(__file__).read_bytes()).digest())
    return h.hexdigest()


def build_field(fp: pd.DataFrame, field_n: int, seed: int, batch: int = 100000, *, k_calibrate: bool = True,
                accumulate: bool = True, cache_dir=None, min_salary: int = MIN_SALARY, adaptive: bool = True,
                w_cap: float = 5.0, weighted: bool = False, early_stop_pp: float | None = None,
                iters: int | None = None):
    """Field from our ownership. Depends only on ownership, salary, team, seed, batch and flags, so it is cached once per
    slate as field_<sha12>.npz in cache_dir (field AND fitted lineup weights). The sampler only needs a rough calibration
    (early_stop_pp, iters); fit_field_weights then matches the weighted ownership to the target.
    weighted=False (default): plain adaptive sampler (iters 6, early stop 1.0 pp), no lineup weights (info["w"] is None).
    weighted=True (opt-in, experimental): rough sampler (iters 8, early stop 3.0 pp) + fit_field_weights; on wk14 the 5x
    cap binds (guard G1), see sim_select --weighted-field.
    Returns (field index dict into fp rows, info dict); info["w"] holds the lineup weights (or None)."""
    if iters is None:
        iters = 8 if weighted else 6
    if early_stop_pp is None:
        early_stop_pp = 3.0 if weighted else 1.0
    own = pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0).to_numpy(float)
    fin = pd.to_numeric(fp["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    sel = np.where((own > 0) & (fin > 0))[0]
    fpool = pd.DataFrame({"player_id": fp["player_id"].astype(str).to_numpy()[sel],
                          "position": fp["position"].to_numpy()[sel], "team": fp["team"].to_numpy()[sel],
                          "salary": fp["salary"].to_numpy(float)[sel], "own": own[sel]})
    flags = dict(k_calibrate=bool(k_calibrate), accumulate=bool(accumulate), min_salary=int(min_salary),
                 adaptive=bool(adaptive), w_cap=float(w_cap), early_stop_pp=float(early_stop_pp), iters=int(iters),
                 weights=("gis_v1" if weighted else "none"))
    key = field_cache_key(fpool, field_n, seed, batch, flags)
    path = Path(cache_dir) / f"field_{key[:12]}.npz" if cache_dir else None
    keys = ("qb", "rb", "wr", "te", "flex", "dst")
    if path is not None and path.exists():
        z = np.load(path, allow_pickle=False)
        idx = {k: z[k] for k in keys}
        fi = int(z["fallback_iteration"])
        bi = int(z["best_iteration"]) if "best_iteration" in z.files else 0
        info = dict(fallback_fired=bool(z["fallback_fired"]), fallback_iteration=(fi if fi >= 0 else None),
                    best_iteration=bi,
                    accepted=[int(x) for x in z["accepted"]], batches=[int(x) for x in z["batches"]],
                    cache="hit", cache_file=str(path), w=(z["w"] if len(z["w"]) else None),
                    weights=json.loads(str(z["weights_json"])))
    else:
        info = {}
        idx = simulate_field_accum(fpool[["position", "team", "salary", "own"]], n=field_n, seed=seed, batch=batch,
                                   min_salary=min_salary, k_calibrate=k_calibrate, accumulate=accumulate, info=info,
                                   adaptive=adaptive, iters=iters, early_stop_pp=early_stop_pp)
        info["cache"] = "miss"
        tgt_full = np.zeros(len(fp))
        tgt_full[sel] = own[sel]
        F0 = np.column_stack([sel[idx["qb"]], sel[idx["rb"]], sel[idx["wr"]], sel[idx["te"]], sel[idx["flex"]],
                              sel[idx["dst"]]])
        if weighted:
            info["w"], info["weights"] = fit_field_weights(F0, tgt_full, w_cap=w_cap)
        else:
            info["w"], info["weights"] = None, {}
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            np.savez(path, **idx, fallback_fired=np.array(bool(info.get("fallback_fired"))),
                     accepted=np.array(info.get("accepted", []), dtype=np.int64),
                     batches=np.array(info.get("batches", []), dtype=np.int64),
                     best_iteration=np.array(int(info.get("best_iteration", 0))),
                     fallback_iteration=np.array(-1 if info.get("fallback_iteration") is None
                                                 else info["fallback_iteration"]),
                     w=(info["w"] if info["w"] is not None else np.zeros(0)),
                     weights_json=np.array(json.dumps(info["weights"])))
            info["cache_file"] = str(path)
    return {k: sel[v] for k, v in idx.items()}, info


def field_matrix(field) -> np.ndarray:
    return np.column_stack([field["qb"], field["rb"], field["wr"], field["te"], field["flex"], field["dst"]])


def field_summary(fp: pd.DataFrame, field, field_n: int, w=None):
    """Weighted (w given) or plain summary of the field vs the ownership targets. The returned dict is for the weighted
    field when w is given, and also carries the unweighted numbers (prefix unweighted_)."""
    F = field_matrix(field)
    m = len(fp)
    own = pd.to_numeric(fp["estimated_ownership_pct"], errors="coerce").fillna(0.0).to_numpy(float)
    fin = pd.to_numeric(fp["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    team = fp["team"].to_numpy(object)
    sel = (own > 0) & (fin > 0)
    qb_t = team[field["qb"]]
    skill = np.column_stack([field["rb"], field["wr"], field["te"], field["flex"]])
    kk = (team[skill] == qb_t[:, None]).sum(axis=1)

    def stats(wt):
        wt = np.ones(len(F)) if wt is None else np.asarray(wt, float)
        tot = wt.sum()
        cnt = np.zeros(m)
        for c in range(F.shape[1]):
            cnt += np.bincount(F[:, c], weights=wt, minlength=m)
        cnt = cnt / tot * 100.0
        kd = [float(wt[kk == i].sum() / tot) for i in range(4)] + [float(wt[kk >= 4].sum() / tot)]
        return cnt, kd

    cnt_w, kd_w = stats(w)
    cnt_u, kd_u = stats(None)
    rows = []
    for i in np.where(sel)[0]:
        rows.append(dict(kind="player", key=fp["player_id"].iat[i], name=fp["player_name"].iat[i],
                         target=own[i], field=cnt_w[i], field_unweighted=cnt_u[i]))
    for i, (a, b, c_) in enumerate(zip(STACK_K_PROBS, kd_w, kd_u)):
        rows.append(dict(kind="stack_k", key=f"k={i}{'+' if i == 4 else ''}", name="", target=a * 100, field=b * 100,
                         field_unweighted=c_ * 100))
    sal = fp["salary"].to_numpy(float)[F].sum(axis=1)
    for nm, v in (("mean", sal.mean()), ("p10", np.percentile(sal, 10)), ("p50", np.percentile(sal, 50)),
                  ("min", sal.min()), ("max", sal.max())):
        rows.append(dict(kind="salary", key=nm, name="", target=np.nan, field=float(v), field_unweighted=float(v)))
    n_unique = int(len(np.unique(np.sort(F, axis=1), axis=0)))
    d = dict(own_mae=float(np.mean(np.abs(cnt_w[sel] - own[sel]))),
             own_max_err_pp=float(np.max(np.abs(cnt_w[sel] - own[sel]))),
             stack_k_max_err_pp=float(max(abs(a - b) for a, b in zip(STACK_K_PROBS, kd_w)) * 100),
             unweighted_own_mae=float(np.mean(np.abs(cnt_u[sel] - own[sel]))),
             unweighted_own_max_err_pp=float(np.max(np.abs(cnt_u[sel] - own[sel]))),
             unweighted_stack_k_max_err_pp=float(max(abs(a - b) for a, b in zip(STACK_K_PROBS, kd_u)) * 100),
             mean_salary=float(sal.mean()), n_unique_lineups=n_unique, field_n=int(field_n),
             unique_frac=n_unique / field_n)
    return pd.DataFrame(rows), d
