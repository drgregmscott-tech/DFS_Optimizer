"""
sim_joint.py -- correlated joint DK-points simulation (players x draws), step 1 of the sims selection layer.

Ported from the unmerged D1 branch (d1-part1-correlated-sims, statline_model.simulate_joint) as a SEPARATE module so
statline_model.py stays byte-identical. Only the rank-preserving marginal remap is kept: one joint pass supplies the
rank structure (shared QB/receiver TDs, team + game + pass-vs-run script shocks, Dirichlet target shares, and
correlated DST), then every player's marginal is remapped so that mean == final_projection exactly, sd == CSV sigma,
and P(pts < 0.5*mean) == dud target. So sims add correlation only; they never contradict the projection pipeline.
No scipy: the gamma quantiles come from a seeded numpy sample. Never touches the global RNG.
"""
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import scoring_rules  # noqa: E402
from statline_model import (  # noqa: E402
    DEFAULT_SEED, _draw_latent, _draw_volume, _draw_yards, _num,
)

_DEF_LABELS = {"DST", "D", "DEF"}
# Copy of cheat_sheet.DEFAULT_POS_DUD_RATE (fallback when cheat_sheet is unavailable).
_POS_DUD = {"QB": 0.066, "RB": 0.206, "WR": 0.225, "TE": 0.277}


@dataclass(frozen=True)
class JointParams:
    share_alpha: float = 6.0      # Dirichlet concentration on per-draw target shares
    team_env_sd: float = 0.14     # log-sd of team-specific efficiency shock
    game_env_sd: float = 0.17     # log-sd of game-level shootout shock shared by both teams
    script_sd: float = 0.16       # log-sd of pass-vs-run game-script shock (+lead -> more rush, -pass)
    rs_tail_beta: float = 0.0     # role-security multiplier on dud target
    dst_opp_beta: float = 0.35    # standardized DST loading on -(opponent offensive env shock)
    dst_script_beta: float = 0.25 # standardized DST loading on +(own-team positive game script)
    ls_k_min: float = 0.25        # location-scale fallback: k bounds
    ls_k_max: float = 2.0
    neg_floor: float = -3.0       # location-scale fallback: no draw may go below this


def load_params(path) -> JointParams:
    if not path:
        return JointParams()
    d = json.loads(Path(path).read_text())
    keys = set(JointParams.__dataclass_fields__)
    return JointParams(**{k: v for k, v in d.items() if k in keys})


def pool_from_final_projections(fp: pd.DataFrame, variance: dict) -> pd.DataFrame:
    """Adapter: final_projections CSV -> the pool `simulate_joint` consumes.

    The final CSV has no engine mu/rate columns, so everything is derived from its own proj_* stat means. Rows with
    final_projection <= 0 become all-zero rows. `variance` is accepted for signature symmetry only."""
    p = fp.reset_index(drop=True).copy()

    def col(c):
        if c in p.columns:
            return pd.to_numeric(p[c], errors="coerce").fillna(0.0).to_numpy(float)
        return np.zeros(len(p))

    final = col("final_projection")
    active = final > 0
    out = pd.DataFrame({
        "player_id": p["player_id"].astype(str),
        "position": p["position"].astype(str),
        "team": p["team"].astype(str),
        "opponent": p["opponent"].astype(str) if "opponent" in p.columns else "",
        "final_projection": final,
        "sigma": col("sigma"),
        "active": active,
    })

    def ratio(num, den):
        den = np.where(den > 1e-9, den, np.nan)
        return np.nan_to_num(num / den, nan=0.0)

    pa, pyd, ptd = col("proj_pass_att"), col("proj_pass_yd"), col("proj_pass_td")
    ra, ryd, rtd = col("proj_rush_att"), col("proj_rush_yd"), col("proj_rush_td")
    tg, rc, cyd, ctd = col("proj_targets"), col("proj_rec"), col("proj_rec_yd"), col("proj_rec_td")
    z = lambda a: np.where(active, a, 0.0)  # noqa: E731
    out["pass_mu"] = z(pa)
    out["pass_yd_rate"] = z(ratio(pyd, pa))
    out["pass_td_rate"] = z(ratio(ptd, pa))
    out["rush_mu"] = z(ra)
    out["rush_yd_rate"] = z(ratio(ryd, ra))
    out["rush_td_rate"] = z(ratio(rtd, ra))
    out["recv_mu"] = z(tg)
    out["recv_yd_rate"] = z(ratio(cyd, tg))
    out["recv_td_rate"] = z(ratio(ctd, tg))
    out["catch_rate"] = np.clip(z(ratio(rc, tg)), 0.0, 1.0)
    out["proj_rec_td"] = z(ctd)
    out["proj_pass_td"] = z(ptd)
    off = active & ~out["position"].isin(_DEF_LABELS).to_numpy()
    rs = pd.Series(np.where(off, ra, 0.0)).groupby(out["team"].to_numpy()).transform("sum").to_numpy()
    out["rush_hist_share"] = np.where(rs > 1e-9, z(ra) / np.where(rs > 1e-9, rs, 1.0), 0.0)
    out["int_rate"] = np.nan
    return out


def _joint_component(rng, n, mu, r, yd_rate, td_rate, cv, latent_sd, env):
    """One (volume, yards, TDs) component with a per-sim efficiency multiplier `env` (array)."""
    latent = _draw_latent(rng, latent_sd, n)
    vol = _draw_volume(rng, mu, r, n)
    yards = _draw_yards(rng, vol * _num(yd_rate) * latent * env, cv)
    p_td = np.clip(np.nan_to_num(_num(td_rate) * latent * env, nan=0.0), 0.0, 0.95)
    tds = rng.binomial(vol.astype(np.int64), p_td).astype(float)
    return vol, yards, tds


def _joint_run(P: pd.DataFrame, site: str, variance: dict, params: JointParams, n: int, seed: int):
    """One full pass. Returns (raw pts float64 [m, n], info dict)."""
    rng = np.random.default_rng(seed)
    m = len(P)
    pos = P["position"].to_numpy(object)
    team = P["team"].to_numpy(object)
    opp = P["opponent"].to_numpy(object)
    active = P["active"].to_numpy(bool)
    is_def = np.array([p in _DEF_LABELS for p in pos])
    is_off = active & ~is_def & np.isin(pos, ("QB", "RB", "WR", "TE"))
    col = lambda c: P[c].to_numpy(float)  # noqa: E731
    pass_mu, rush_mu, recv_mu = col("pass_mu"), col("rush_mu"), col("recv_mu")
    pass_yd, pass_td = col("pass_yd_rate"), col("pass_td_rate")
    rush_yd, rush_td = col("rush_yd_rate"), col("rush_td_rate")
    recv_yd, recv_td, catch = col("recv_yd_rate"), col("recv_td_rate"), col("catch_rate")
    int_rate = col("int_rate")
    rush_share = col("rush_hist_share")

    tcfg = variance.get("team_shock", {})
    shock_scale = _num(tcfg.get("redistribution_shock_scale"), 0.0)
    excl = {tuple(x) for x in tcfg.get("excluded_pairs", [])}
    positions = variance["positions"]

    teams = sorted(set(team[is_off]))
    all_teams = sorted(set(team[active]))
    opp_of = {}
    for t, o in zip(team[active], opp[active]):
        if o and o != "BYE_OR_UNKNOWN":
            opp_of.setdefault(t, o)
    gkey = {t: tuple(sorted((t, opp_of.get(t) or t))) for t in all_teams}
    gsign = {t: (1.0 if t == gkey[t][0] else -1.0) for t in all_teams}
    games = sorted(set(gkey.values()))
    Gz = {g: rng.standard_normal(n) for g in games}
    Mz = {g: rng.standard_normal(n) for g in games}  # game-script/margin shock (+ = g[0] leads)
    Tz = {t: rng.standard_normal(n) for t in all_teams}

    gsd = float(params.game_env_sd)
    tsd = float(params.team_env_sd)
    ssd = float(params.script_sd)
    env_var = gsd ** 2 + tsd ** 2
    env_sd = float(np.sqrt(env_var))
    half = 0.5 * env_var
    pass_script_coef = -0.4 * ssd  # trailing teams throw more; leading teams throw slightly less
    half_pass = 0.5 * (env_var + pass_script_coef ** 2)
    half_rush = 0.5 * (env_var + ssd ** 2)

    ENV = {}
    ENV_PASS = {}
    ENV_RUSH = {}
    Z_OFF = {}
    Z_SCRIPT = {}
    for t in all_teams:
        base_log = gsd * Gz[gkey[t]] + tsd * Tz[t]
        scr = gsign[t] * Mz[gkey[t]]
        ENV[t] = np.exp(base_log - half)
        ENV_PASS[t] = np.exp(base_log + pass_script_coef * scr - half_pass)
        ENV_RUSH[t] = np.exp(base_log + ssd * scr - half_rush)
        Z_OFF[t] = (base_log / env_sd) if env_sd > 1e-9 else np.zeros(n, dtype=float)
        Z_SCRIPT[t] = scr

    cols = scoring_rules.STATLINE_COLUMNS
    pts = np.zeros((m, n), dtype=np.float64)
    info = {"alloc_qb": {}, "td_deficit_teams": [], "env": ENV, "game_key": gkey}

    def score_row(i, draws):
        pts[i] = scoring_rules.score_statline(draws, site)

    def add_fumbles(draws, vpos):
        touches = draws["rush_att"] + draws["rec"]
        fr = float(vpos["fumbles_lost_per_touch"])
        if fr > 0 and touches.any():
            draws["fumbles_lost"] = rng.binomial(touches.astype(np.int64), fr).astype(float)

    for t in teams:
        env_p = ENV_PASS[t]
        env_r = ENV_RUSH[t]
        rows = np.where(is_off & (team == t))[0]
        qb_rows = [i for i in rows if pos[i] == "QB"]
        pass_cfg = tcfg.get("pass")
        rush_cfg = tcfg.get("rush")
        sh_pass = rng.normal(0.0, pass_cfg["residual_sd"], size=n) if (shock_scale > 0 and pass_cfg) else None
        sh_rush = rng.normal(0.0, rush_cfg["residual_sd"], size=n) if (shock_scale > 0 and rush_cfg) else None

        qbp = positions["QB"]["components"]["pass"]
        cand = [i for i in qb_rows if pass_mu[i] > 1e-9]
        alloc = max(cand, key=lambda i: (pass_mu[i], -i)) if cand else None
        recv_rows = [i for i in rows if pos[i] in ("RB", "WR", "TE") and recv_mu[i] > 1e-9]

        # --- passing game: shared attempts A, yards Y, TDs K -------------
        A = Y = K = None
        mu_a = 0.0
        if alloc is not None or recv_rows:
            if alloc is not None:
                mu_a = pass_mu[alloc]
                yr, tr = pass_yd[alloc], pass_td[alloc]
            else:  # virtual QB: no scored passer on this team, receivers still share a pool
                mu_a = float(recv_mu[recv_rows].sum())
                yr = float((recv_mu[recv_rows] * recv_yd[recv_rows]).sum() / mu_a)
                tr = float((recv_mu[recv_rows] * recv_td[recv_rows]).sum() / mu_a)
            mu_draw = mu_a
            if sh_pass is not None:
                c = np.sqrt(qbp["r"] / (qbp["r"] + 1.0))
                mu_draw = mu_a + shock_scale * c * pass_cfg["pass_through_slope"] * sh_pass
            A, Y, K = _joint_component(rng, n, mu_draw, qbp["r"], yr, tr,
                                       qbp["yards_cv"], qbp["latent_sd"], env_p)
            if alloc is not None:
                info["alloc_qb"][t] = int(alloc)

        # --- receivers: Dirichlet shares -> multinomial targets -> yards/TDs
        draws_by_row = {}
        if recv_rows:
            k = len(recv_rows)
            base = recv_mu[recv_rows] / max(mu_a, 1e-9)
            other = max(1.0 - float(base.sum()), 0.05)
            vec = np.concatenate([base, [other]])
            vec = vec / vec.sum()
            alpha = np.maximum(float(params.share_alpha) * vec, 1e-3)
            pi = rng.dirichlet(alpha, size=n)
            pi = np.clip(pi, 0.0, None)
            pi = pi / pi.sum(axis=1, keepdims=True)
            Tm = rng.multinomial(A.astype(np.int64), pi).astype(float)  # [n, k+1]

            ypt = recv_yd[recv_rows]
            tot_t = float(recv_mu[recv_rows].sum())
            ypt_o = float((recv_mu[recv_rows] * ypt).sum() / tot_t)
            tdpt = recv_td[recv_rows]
            tdpt_o = float((recv_mu[recv_rows] * tdpt).sum() / tot_t)
            wr_cv = positions["WR"]["components"]["recv"]["yards_cv"]
            cvs = np.array([positions[pos[i]]["components"]["recv"]["yards_cv"] for i in recv_rows] + [wr_cv])
            shape = 1.0 / np.maximum(cvs, 1e-3) ** 2
            g = rng.gamma(shape[None, :], (1.0 / shape)[None, :], size=(n, k + 1))
            ypt_all = np.concatenate([ypt, [ypt_o]])
            w = Tm * ypt_all[None, :] * g
            wsum = w.sum(axis=1, keepdims=True)
            share_y = np.where(wsum > 1e-12, w / np.where(wsum > 1e-12, wsum, 1.0), 0.0)
            rec_yd = Y[:, None] * share_y

            tdpt_all = np.concatenate([tdpt, [tdpt_o]])
            qw = Tm * tdpt_all[None, :]
            qs = qw.sum(axis=1, keepdims=True)
            q = np.where(qs > 1e-12, qw / np.where(qs > 1e-12, qs, 1.0), 1.0 / (k + 1))
            q = q / q.sum(axis=1, keepdims=True)
            rec_td = rng.multinomial(K.astype(np.int64), q).astype(float)

            for jj, i in enumerate(recv_rows):
                cr = float(np.clip(catch[i], 0.0, 1.0))
                rec = rng.binomial(Tm[:, jj].astype(np.int64), cr).astype(float)
                draws_by_row[i] = {"targets": Tm[:, jj], "rec_yd": rec_yd[:, jj],
                                   "rec_td": rec_td[:, jj], "rec": rec}
            if alloc is not None and float(pass_td[alloc] * pass_mu[alloc]) + 1e-9 < float(
                    (recv_mu[recv_rows] * recv_td[recv_rows]).sum()):
                info["td_deficit_teams"].append(t)

        # --- every offensive row: assemble stat line, rush component ------
        for i in rows:
            p_ = pos[i]
            vpos = positions[p_]
            draws = {c: np.zeros(n, dtype=float) for c in cols}
            if i == alloc:
                draws["pass_att"], draws["pass_yd"], draws["pass_td"] = A, Y, K
                ir = float(np.clip(_num(int_rate[i], vpos.get("int_per_attempt", 0.0)), 0.0, 0.5))
                draws["pass_int"] = rng.binomial(A.astype(np.int64), ir).astype(float)
            elif p_ == "QB" and pass_mu[i] > 1e-9:  # backup QB: independent, same passing env
                comp = vpos["components"]["pass"]
                v, y, td_ = _joint_component(rng, n, pass_mu[i], comp["r"], pass_yd[i], pass_td[i],
                                             comp["yards_cv"], comp["latent_sd"], env_p)
                draws["pass_att"], draws["pass_yd"], draws["pass_td"] = v, y, td_
                ir = float(np.clip(_num(int_rate[i], vpos.get("int_per_attempt", 0.0)), 0.0, 0.5))
                draws["pass_int"] = rng.binomial(v.astype(np.int64), ir).astype(float)
            if rush_mu[i] > 1e-9 and "rush" in vpos["components"]:
                comp = vpos["components"]["rush"]
                mu_r = rush_mu[i]
                if sh_rush is not None and (p_, "rush") not in excl and rush_share[i] > 0:
                    c = np.sqrt(comp["r"] / (comp["r"] + 1.0))
                    mu_r = mu_r + shock_scale * c * rush_cfg["pass_through_slope"] * rush_share[i] * sh_rush
                v, y, td_ = _joint_component(rng, n, mu_r, comp["r"], rush_yd[i], rush_td[i],
                                             comp["yards_cv"], comp["latent_sd"], env_r)
                draws["rush_att"], draws["rush_yd"], draws["rush_td"] = v, y, td_
            if i in draws_by_row:
                for kx, vx in draws_by_row[i].items():
                    draws[kx] = vx
            add_fumbles(draws, vpos)
            score_row(i, draws)

    # --- DST: right-skewed draw correlated with -(opp offense) and +(own script) --
    w_opp = float(params.dst_opp_beta)
    w_scr = float(params.dst_script_beta)
    for i in np.where(active & is_def)[0]:
        mu_d = float(P["final_projection"].iat[i])
        sg = float(P["sigma"].iat[i])
        if not np.isfinite(sg) or sg <= 0:
            sg = 4.5
        z_raw = (rng.gamma(4.0, 1.0, size=n) - 4.0) / 2.0  # mean 0, sd 1, right-skewed
        zo = Z_OFF.get(opp[i])
        zs = Z_SCRIPT.get(team[i])
        wo = w_opp if zo is not None else 0.0
        ws = w_scr if zs is not None else 0.0
        r2 = min(wo * wo + ws * ws, 0.95)
        w_id = float(np.sqrt(max(1.0 - r2, 0.05)))
        z_dst = w_id * z_raw
        if wo and zo is not None:
            z_dst = z_dst - wo * zo
        if ws and zs is not None:
            z_dst = z_dst + ws * zs
        pts[i] = mu_d + sg * z_dst
    return pts, info


def _target_quantiles(mu, sd, d, u, rng):
    """Mixture target marginal at probability points u (numpy only).

    With prob p a dud component Uniform[0, 0.5mu); with prob 1-p, 0.5mu + Gamma(k, theta), k/theta solved so the
    mixture has mean mu and variance sd^2. If infeasible, p <- 0.9p (max 40 steps). The quantiles come from a seeded
    numpy sample of the mixture (size max(20*len(u), 20000)); the caller shifts the mean exactly afterwards.
    Returns (y | None, p_eff)."""
    lo_b = 0.5 * mu
    p = float(d)
    for _ in range(40):
        m1, v1 = 0.25 * mu, (0.5 * mu) ** 2 / 12.0
        m2 = (mu - p * m1) / (1 - p)
        v2 = (sd ** 2 + mu ** 2 - p * (v1 + m1 ** 2)) / (1 - p) - m2 ** 2
        if m2 - lo_b > 1e-6 and v2 > 1e-6:
            break
        p *= 0.9
    else:
        return None, p
    mg, vg = m2 - lo_b, v2
    kk, th = mg ** 2 / vg, vg / mg
    u = np.asarray(u, float)
    ns = int(max(20 * len(u), 20000))
    is_dud = rng.random(ns) < p
    sample = np.where(is_dud, rng.random(ns) * lo_b, lo_b + rng.gamma(kk, th, size=ns))
    y = np.quantile(sample, np.clip(u, 0.0, 1.0))
    return y, p


def _marginal_remap(raw, final, sigma, d_target, pos, active, params: JointParams, seed: int):
    """Rank-preserving marginal remap. raw: float64 [m, n] sim. Returns (pts float64, audit).

    Per eligible row: order = argsort(raw_i, stable); row[order] = y (target quantiles); row += final_i - row.mean().
    Rows the mixture cannot fit use a location-scale fallback (k clipped to [ls_k_min, ls_k_max] and floored so no
    draw goes below neg_floor). DST keeps its mean + sigma*z_dst draw. Every active row is finally shifted
    additively so mean == final_projection to float64 precision.

    Rows with final near 0 and a large sigma (e.g. final 1e-5, sigma 3.0) cannot hit sd = sigma with a
    non-negative mean-preserving mixture. The mixture is infeasible, the LS fallback k is floor-capped, and sim_sd
    ends far below sigma. This is intended: such players are never rostered. The math is unchanged."""
    m, n = raw.shape
    out = np.zeros((m, n), dtype=np.float64)
    u = (np.arange(n) + 0.5) / n
    remap_used = np.zeros(m, bool)
    p_eff = np.full(m, np.nan)
    ls_k = np.full(m, np.nan)
    ls_floor_hit = np.zeros(m, bool)
    for i in range(m):
        if not active[i]:
            continue
        fi = float(final[i])
        row = raw[i]
        if pos[i] in _DEF_LABELS:
            out[i] = row + (fi - row.mean())
            continue
        sg = float(sigma[i])
        di = d_target[i]
        done = False
        if pos[i] in ("QB", "RB", "WR", "TE") and np.isfinite(sg) and sg > 0 and fi > 0 and np.isfinite(di):
            rng_q = np.random.default_rng([int(seed), 11, i])
            y, pe = _target_quantiles(fi, sg, float(di), u, rng_q)
            if y is not None:
                order = np.argsort(row, kind="stable")
                r2 = np.empty(n)
                r2[order] = y
                out[i] = r2 + (fi - r2.mean())
                remap_used[i] = True
                p_eff[i] = pe
                done = True
        if done:
            continue
        rm = float(row.mean())
        rsd = float(row.std(ddof=1))
        if rsd <= 1e-9:
            out[i] = fi
            continue
        tgt = sg if (np.isfinite(sg) and sg > 0) else rsd
        k = float(np.clip(tgt / rsd, params.ls_k_min, params.ls_k_max))
        span = rm - float(row.min())
        if span > 1e-12:
            kf = (fi - float(params.neg_floor)) / span
            if kf < k:
                k = max(kf, 0.0)
                ls_floor_hit[i] = True
        ls_k[i] = k
        r2 = fi + (row - rm) * k
        out[i] = r2 + (fi - r2.mean())
    return out, dict(remap_used=remap_used, p_eff=p_eff, ls_k=ls_k, ls_floor_hit=ls_floor_hit)


def simulate_joint(pool: pd.DataFrame, site: str, variance: dict, params: JointParams = JointParams(),
                   n_sims: int = 600, seed: int = DEFAULT_SEED):
    """Joint (players x sims) DK-points simulation. Returns (player_ids[m], pts[m, n_sims] float32, audit dict).

    `pool` comes from pool_from_final_projections(); optional columns `dud_rate` and `role_security` set the dud
    target d_i = clip(dud_rate*(1+rs_tail_beta*(1-RS/100)), 0, 0.6); rows without a dud rate get the position default.
    Mean = final_projection exactly, sd = CSV sigma, P(<0.5 mean) = d_i."""
    P = pool.reset_index(drop=True)
    m = len(P)
    anchor = pd.to_numeric(P["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
    pos = P["position"].to_numpy(object)
    act = P["active"].to_numpy(bool)

    raw, info = _joint_run(P, site, variance, params, n_sims, seed)
    dud = (pd.to_numeric(P["dud_rate"], errors="coerce").to_numpy(float)
           if "dud_rate" in P.columns else np.full(m, np.nan))
    dud = np.where(np.isfinite(dud), dud, [_POS_DUD.get(p_, np.nan) for p_ in pos])
    rs = (pd.to_numeric(P["role_security"], errors="coerce").to_numpy(float)
          if "role_security" in P.columns else np.full(m, 50.0))
    rs = np.where(np.isfinite(rs), rs, 50.0)
    d_target = np.where(np.isfinite(dud) & act & np.isin(pos, ("QB", "RB", "WR", "TE")),
                        np.clip(dud * (1.0 + params.rs_tail_beta * (1.0 - rs / 100.0)), 0.0, 0.6), np.nan)
    sigma = pd.to_numeric(P["sigma"], errors="coerce").to_numpy(float)
    pts, ra = _marginal_remap(raw, anchor, sigma, d_target, pos, act, params, seed)
    del raw
    mean_err64 = float(np.abs(pts.mean(axis=1) - anchor)[act].max()) if act.any() else 0.0
    audit = {
        "d_target": d_target, "remap_used": ra["remap_used"], "p_eff": ra["p_eff"], "ls_k": ra["ls_k"],
        "ls_floor_hit": ra["ls_floor_hit"], "max_mean_err_float64": mean_err64,
        "alloc_qb": info["alloc_qb"], "td_deficit_teams": sorted(info["td_deficit_teams"]),
        "game_key": info["game_key"], "params": dict(params.__dict__),
        "n_sims": int(n_sims), "seed": int(seed),
    }
    return P["player_id"].to_numpy(object), pts.astype(np.float32), audit