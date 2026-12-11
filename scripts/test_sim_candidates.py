"""
Tests for sim_joint.py + sim_candidates.py (sims selection layer, step 1). Synthetic 4-team / 2-game pool.

Run either way:
    venv/Scripts/python.exe scripts/test_sim_candidates.py      (plain runner, pytest not required)
    pytest scripts/test_sim_candidates.py
"""
import sys
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import optimizer as opt  # noqa: E402
import sim_candidates as sc  # noqa: E402
import sim_joint as sj  # noqa: E402
import statline_model as sm  # noqa: E402

SLATE = "dk_classic_wk99_synthetic_01Jan2099"
_CACHE = {}


def _fixture() -> pd.DataFrame:
    """4 teams / 2 games (A@B, C@D). Each team: QB, 2 RB, 3 WR, 1 TE, DST. Plus one inactive WR (final 0)."""
    games = [("A", "B"), ("C", "D")]
    opp = {}
    for a, b in games:
        opp[a], opp[b] = b, a
    rows = []
    n = 0

    def add(pos, team, sal, **kw):
        nonlocal n
        n += 1
        rows.append(dict(player_id=f"p{n:03d}", player_name=f"{pos}_{team}_{n}", position=pos, team=team,
                         opponent=opp[team], salary=sal, **kw))

    for ti, t in enumerate("ABCD"):
        bump = 1.0 + 0.06 * (3 - ti)
        add("QB", t, 5600 + 400 * (3 - ti), proj_pass_att=34 * bump, proj_pass_yd=250 * bump, proj_pass_td=1.7 * bump,
            proj_rush_att=3.0, proj_rush_yd=15.0, proj_rush_td=0.15)
        for k, (car, sal) in enumerate([(16, 6200), (6, 4300)]):
            add("RB", t, sal - 150 * ti, proj_rush_att=car * bump, proj_rush_yd=car * 4.3 * bump,
                proj_rush_td=0.07 * car / 3 * bump, proj_targets=3.5 - k, proj_rec=2.6 - k,
                proj_rec_yd=(20 - 6 * k) * bump, proj_rec_td=0.12)
        for k, (tg, sal) in enumerate([(9, 7600), (6.5, 5300), (4.5, 3700)]):
            add("WR", t, sal - 200 * ti, proj_targets=tg * bump, proj_rec=tg * 0.65 * bump,
                proj_rec_yd=tg * 0.65 * 12.5 * bump, proj_rec_td=0.07 * tg * bump)
        add("TE", t, 4200 - 100 * ti, proj_targets=5.5 * bump, proj_rec=3.7 * bump, proj_rec_yd=40 * bump,
            proj_rec_td=0.35)
        add("DST", t, 2500 + 150 * ti, final_projection=6.0 + 0.5 * ti, sigma=4.5)
    add("WR", "A", 3000, proj_targets=0.0)  # inactive: final 0
    df = pd.DataFrame(rows)
    for c in ("proj_pass_att", "proj_pass_yd", "proj_pass_td", "proj_rush_att", "proj_rush_yd", "proj_rush_td",
              "proj_targets", "proj_rec", "proj_rec_yd", "proj_rec_td"):
        if c not in df.columns:
            df[c] = 0.0
        df[c] = df[c].fillna(0.0)

    fin = (0.04 * df["proj_pass_yd"] + 4 * df["proj_pass_td"] + 0.1 * (df["proj_rush_yd"] + df["proj_rec_yd"])
           + 6 * (df["proj_rush_td"] + df["proj_rec_td"]) + df["proj_rec"])
    if "final_projection" in df.columns:
        df["final_projection"] = df["final_projection"].fillna(fin)
    else:
        df["final_projection"] = fin
    df.loc[df["player_id"] == df["player_id"].iloc[-1], "final_projection"] = 0.0
    df["sigma"] = np.where(df["position"] == "QB", 7.0, np.where(df["position"] == "DST", 4.5, 0.7 * df["final_projection"]))
    df["estimated_ownership_pct"] = np.where(df["final_projection"] > 0, 8.0, 0.0)
    df["site_player_id"] = df["player_id"]
    df["implied_total"] = df["team"].map({"A": 26.0, "B": 22.0, "C": 24.5, "D": 20.5})
    df["over_under"] = 47.5
    return df


def _setup():
    if "S" in _CACHE:
        return _CACHE["S"]
    fp = _fixture()
    variance = sm.load_variance()
    P = sc.build_sim_pool(fp, variance, pd.DataFrame(columns=["player_id", "dud_rate", "role_security"]))
    ids, pts, audit = sj.simulate_joint(P, "dk", variance, sj.JointParams(), n_sims=4000, seed=11)
    config = opt.SITE_CONFIGS["dk"]
    fixed_counts, flex_count = opt.parse_roster_requirements(config["roster_slots"])
    cfg = dict(cap=config["salary_cap"], fixed_counts=fixed_counts, flex_count=flex_count,
               roster_slots=config["roster_slots"])
    _CACHE["S"] = (fp, variance, P, ids, pts, audit, cfg)
    return _CACHE["S"]


def _gen(rules=None, n=20, lams=sc.DEFAULT_CAND_LAMBDAS, workers=1, excluded=()):
    fp, variance, P, ids, pts, audit, cfg = _setup()
    rules = rules or sc.CandRules()
    ids_n, pts_n, _ = sj.simulate_joint(P, "dk", variance, sj.JointParams(), n_sims=n, seed=5)
    id_row = {str(p): i for i, p in enumerate(ids_n)}
    players = fp[(fp["final_projection"] > 0) & ~fp["player_id"].isin(list(excluded))].reset_index(drop=True)
    pl_ids = players["player_id"].to_numpy(object)
    pl_rows = np.array([id_row[p] for p in pl_ids])
    gen = sc.generate_candidates(players, pl_ids, pts_n[pl_rows], rules=rules, cfg=cfg, cand_lambdas=lams,
                                 workers=workers)
    gen["pts"] = pts_n[pl_rows]
    gen["lams"] = sc.make_lams(n, lams)
    return players, cfg, rules, gen


def _cands_frame(gen):
    recs = [dict(cand_id=f"C{i:04d}", player_ids="|".join(r["ids"])) for i, r in enumerate(gen["rows"], 1)]
    if gen["mean_row"]:
        recs.insert(0, dict(cand_id="MEAN", player_ids="|".join(gen["mean_row"]["ids"])))
    return pd.DataFrame(recs)


# ---------------------------------------------------------------------------

def test_1_determinism_and_seed():
    fp, variance, P, ids, pts, audit, cfg = _setup()
    _, pts2, _ = sj.simulate_joint(P, "dk", variance, sj.JointParams(), n_sims=4000, seed=11)
    assert np.array_equal(pts, pts2)
    _, pts3, _ = sj.simulate_joint(P, "dk", variance, sj.JointParams(), n_sims=4000, seed=12)
    assert not np.array_equal(pts, pts3)


def test_2_mean_preservation():
    fp, variance, P, ids, pts, audit, cfg = _setup()
    act = P["active"].to_numpy(bool)
    m = pts.astype(np.float64).mean(axis=1)
    fin = P["final_projection"].to_numpy(float)
    assert np.abs(m - fin)[act].max() <= 1e-4
    assert audit["max_mean_err_float64"] <= 1e-6
    assert np.all(pts[~act] == 0.0)


def _check_dispersion(sigma_mult):
    fp, variance, P, ids, pts, audit, cfg = _setup()
    P2 = P.copy()
    off = P2["position"].isin(["RB", "WR", "TE"])
    P2.loc[off, "sigma"] = sigma_mult * P2.loc[off, "final_projection"]  # QB sigma stays as the fixture sets it
    _, pts2, audit2 = sj.simulate_joint(P2, "dk", variance, sj.JointParams(), n_sims=4000, seed=11)
    used = audit2["remap_used"]
    assert used.sum() >= 10
    assert (used & (P2["position"] == "QB").to_numpy()).any(), "no QB row in remapped set"
    p64 = pts2.astype(np.float64)
    fin = P2["final_projection"].to_numpy(float)
    sg = P2["sigma"].to_numpy(float)
    r = p64.std(axis=1, ddof=1)[used] / sg[used]
    assert r.min() >= 0.9 and r.max() <= 1.1, (sigma_mult, r.min(), r.max())
    d_sim = (p64 < 0.5 * fin[:, None]).mean(axis=1)
    gap_p = float(np.abs(d_sim - audit2["p_eff"])[used].max())
    if sigma_mult <= 0.7:
        # cycle-1 bar; measured 0.004. MC SE of a proportion at n=4000 is <= 0.008, so 0.03 is about 4 SE.
        assert gap_p <= 0.03, (sigma_mult, gap_p)
        return dict(sd_min=float(r.min()), sd_max=float(r.max()), gap_p=gap_p, gap_ref=None)
    # Shift-aware reference, independent of the sim's RNG: fresh stream, 200k-point u-grid.
    u = (np.arange(200_000) + 0.5) / 200_000
    gap_ref = 0.0
    for i in np.where(used)[0]:
        y, _ = sj._target_quantiles(fin[i], sg[i], float(audit2["d_target"][i]), u, np.random.default_rng([12345, int(i)]))
        y = y + (fin[i] - y.mean())
        ref = float((y < 0.5 * fin[i]).mean())
        gap_ref = max(gap_ref, abs(d_sim[i] - ref))
    # Independent reference: the gap is the sum of the sim's own target-quantile sampling error (20x n sample) and the
    # proportion error at n=4000; combined SE ~0.008-0.01, so 0.03 is ~3 SE (measured 0.025).
    assert gap_ref <= 0.03, (sigma_mult, gap_ref)
    # The exact additive mean shift on gamma rows with shape k<1 moves dud mass away from p_eff. Measured 0.034 on this
    # fixture; 0.06 leaves ~1.75x headroom plus MC noise. A larger gap would mean the remap changed, not noise.
    assert gap_p <= 0.06, (sigma_mult, gap_p)
    return dict(sd_min=float(r.min()), sd_max=float(r.max()), gap_p=gap_p, gap_ref=gap_ref)


def test_3_dispersion_and_dud():
    for m in (0.7, 0.9):
        print("  test3", m, _check_dispersion(m))


def test_4_qb_wr_correlation():
    fp, variance, P, ids, pts, audit, cfg = _setup()
    pos = P["position"].to_numpy(object)
    team = P["team"].to_numpy(object)
    act = P["active"].to_numpy(bool)
    cs = []
    for t in "ABCD":
        qb = np.where((team == t) & (pos == "QB"))[0][0]
        wrs = [i for i in np.where((team == t) & (pos == "WR") & act)[0]]
        top = max(wrs, key=lambda i: P["recv_mu"].iat[i])
        cs.append(np.corrcoef(pts[qb].astype(np.float64), pts[top].astype(np.float64))[0, 1])
    assert np.mean(cs) > 0.1, cs


def test_5_target_quantiles():
    u = (np.arange(4000) + 0.5) / 4000
    y, p = sj._target_quantiles(15.0, 7.0, 0.2, u, np.random.default_rng(1))
    assert y is not None and abs(p - 0.2) < 1e-12
    assert abs(y.mean() - 15.0) / 15.0 < 0.01, y.mean()
    assert abs(y.std(ddof=1) - 7.0) / 7.0 < 0.03, y.std(ddof=1)
    y2, p2 = sj._target_quantiles(15.0, 1.0, 0.2, u, np.random.default_rng(1))  # infeasible at d=0.2
    assert p2 < 0.2


def test_6_generate_candidates_valid_and_counts():
    players, cfg, rules, gen = _gen(n=20)
    assert gen["mean_row"] is not None
    cands = _cands_frame(gen)
    assert sc.validate_candidates(cands, players, cfg, rules) == []
    # MEAN equals an independent exhaustive loop over every QB team in the data (not gen["stack_cands"]).
    best, per_team = None, []
    for t in sorted(players.loc[players["position"] == "QB", "team"].unique()):
        sel = opt.solve_lineup(
            players, cfg["cap"], cfg["fixed_counts"], cfg["flex_count"], previous_lineups=None, uniqueness=0,
            optimization_projection=None, stack_mode="qb", stack_size=rules.stack_size,
            stack_positions=set(rules.stack_positions), bring_back=rules.bring_back,
            target_team=t, target_game=None, lam=0.0, own_penalty=0.0, min_salary=0,
            min_total_ownership=0.0, exclude_skill_vs_opp_dst=True)
        obj = float(sel["final_projection"].sum())
        per_team.append(obj)
        if best is None or obj > best[0] + 1e-9:
            best = (obj, tuple(sorted(sel["player_id"])))
    assert best[1] == gen["mean_row"]["ids"]
    assert gen["mean_row"]["draw_obj"] >= max(per_team) - 1e-9
    total = sum(r["sim_opt_count"] for r in gen["rows"]) + gen["mean_row"]["sim_opt_count"] + len(gen["infeasible"])
    assert total == 20, total


def test_7_rules_respected():
    players, cfg, rules, gen = _gen(sc.CandRules(), n=12)
    pos = dict(zip(players["player_id"], players["position"]))
    team = dict(zip(players["player_id"], players["team"]))

    def n_partners(ids):
        qbt = [team[i] for i in ids if pos[i] == "QB"][0]
        return sum(1 for i in ids if team[i] == qbt and pos[i] in ("WR", "TE"))

    allc = [r["ids"] for r in gen["rows"]] + [gen["mean_row"]["ids"]]
    assert all(n_partners(i) >= 1 for i in allc)
    _, _, _, gen2 = _gen(sc.CandRules(stack_size=2), n=12)
    allc2 = [r["ids"] for r in gen2["rows"]] + [gen2["mean_row"]["ids"]]
    assert all(n_partners(i) >= 2 for i in allc2)
    # lock / exclude
    wr = players[(players["position"] == "WR") & (players["salary"] == 5300)].iloc[0]["player_id"]
    ex = players[(players["position"] == "RB") & (players["salary"] == 6200)].iloc[0]["player_id"]
    pl3, cfg3, rules3, gen3 = _gen(sc.CandRules(locked_ids=frozenset([wr])), n=12, excluded=(ex,))
    allc3 = [r["ids"] for r in gen3["rows"]] + [gen3["mean_row"]["ids"]]
    assert all(wr in i for i in allc3)
    assert all(ex not in i for i in allc3)


def test_8_zero_lambda_all_mean():
    for mode in ("any", "all"):
        players, cfg, rules, gen = _gen(sc.CandRules(stack_search=mode), n=10, lams=(0.0,))
        assert gen["rows"] == [], mode
        assert len(gen["infeasible"]) == 0, mode
        assert gen["mean_row"]["sim_opt_count"] + len(gen["infeasible"]) == 10, mode


def _synthetic_run(workers):
    fp = _fixture()
    orig = opt.load_final_projections
    opt.load_final_projections = lambda site, slate_id: fp.copy()
    try:
        return sc.run("dk", SLATE, n_draws=10, seed=7, workers=workers, use_dud=False)
    finally:
        opt.load_final_projections = orig


def test_9_determinism_across_workers():
    a = _synthetic_run(1)["cands"]
    b = _synthetic_run(2)["cands"]
    pd.testing.assert_frame_equal(a, b)


def _synthetic_run_rules(rules):
    fp = _fixture()
    orig = opt.load_final_projections
    opt.load_final_projections = lambda site, slate_id: fp.copy()
    try:
        return fp, sc.run("dk", SLATE, n_draws=10, seed=7, workers=1, use_dud=False, rules=rules)
    finally:
        opt.load_final_projections = orig


def test_13_min_projection_flag():
    fp, base = _synthetic_run_rules(sc.CandRules())
    proj = dict(zip(fp["player_id"].astype(str), fp["final_projection"]))
    floor = 7.5
    fp2, res = _synthetic_run_rules(sc.CandRules(min_projection=floor))
    assert not res["validation_failures"], res["validation_failures"][:3]
    for pl in res["cands"]["player_ids"]:
        assert all(proj[i] >= floor for i in pl.split("|")), pl
    assert any(v < floor and v > 0 for v in proj.values())  # the filter had something to remove
    assert res["meta"]["rules"]["min_projection"] == floor
    assert "min_projection" not in base["meta"]["rules"]  # default: meta unchanged


def test_14_allow_skill_vs_opp_dst_flag():
    _, res = _synthetic_run_rules(sc.CandRules(exclude_skill_vs_opp_dst=False))
    assert not res["validation_failures"]
    assert res["meta"]["rules"]["exclude_skill_vs_opp_dst"] is False
    _, res0 = _synthetic_run_rules(sc.CandRules())
    assert res0["meta"]["rules"]["exclude_skill_vs_opp_dst"] is True


def _draw_obj(gen, players, j, ids):
    fin = players.set_index("player_id")["final_projection"].astype(float)
    d = pd.Series(gen["pts"][:, j].astype(np.float64), index=players["player_id"])
    lam = float(gen["lams"][j])
    return float((fin + lam * (d - fin)).reindex(list(ids)).sum())


def test_10_any_equals_all():
    n = 20
    pl, cfg, _, g_any = _gen(sc.CandRules(stack_search="any"), n=n)
    _, _, _, g_all = _gen(sc.CandRules(stack_search="all"), n=n)
    assert [j for j, _ in g_any["infeasible"]] == [j for j, _ in g_all["infeasible"]]
    assert abs(g_any["mean_row"]["draw_obj"] - g_all["mean_row"]["draw_obj"]) <= 1e-6
    feas = [j for j in range(n) if j not in {k for k, _ in g_any["infeasible"]}]
    assert len(g_any["draw_keys"]) == len(g_all["draw_keys"]) == len(feas)
    for j, ka, kl in zip(feas, g_any["draw_keys"], g_all["draw_keys"]):
        oa, ol = _draw_obj(g_any, pl, j, ka), _draw_obj(g_all, pl, j, kl)
        assert abs(oa - ol) <= 1e-6, (j, oa, ol)  # equal lineups or exact ties


def _solve_team(players, cfg, rules, target, **extra):
    return opt.solve_lineup(
        players, cfg["cap"], cfg["fixed_counts"], cfg["flex_count"], previous_lineups=None, uniqueness=0,
        optimization_projection=None, stack_mode="qb", stack_size=rules.stack_size,
        stack_positions=set(rules.stack_positions), bring_back=False, target_team=target, target_game=None,
        lam=0.0, own_penalty=0.0, min_salary=0, min_total_ownership=0.0, exclude_skill_vs_opp_dst=True, **extra)


def test_11_patch_delegates():
    fp, variance, P, ids, pts, audit, cfg = _setup()
    players = fp[fp["final_projection"] > 0].reset_index(drop=True)
    rules = sc.CandRules()
    teams = ["A", "B", "C", "D"]
    sc._uninstall_any_team_patch()
    orig = opt.add_stack_constraints
    try:
        before = {t: _solve_team(players, cfg, rules, t) for t in teams}
        elig = sc.eligible_stack_teams(players, rules)
        sc._install_any_team_patch(elig)
        assert opt.add_stack_constraints is sc._any_team_stack_constraints
        sc._install_any_team_patch(elig)  # idempotent
        assert sc._ORIG_ADD_STACK is orig
        after = {t: _solve_team(players, cfg, rules, t) for t in teams}
        qbteam = lambda sel: sel.loc[sel["position"] == "QB", "team"].iloc[0]  # noqa: E731
        for t in teams:
            assert tuple(sorted(before[t]["player_id"])) == tuple(sorted(after[t]["player_id"])), t
            assert abs(before[t]["final_projection"].sum() - after[t]["final_projection"].sum()) <= 1e-9, t
            assert qbteam(after[t]) == t, t
        anyr = _solve_team(players, cfg, rules, sc.ANY_TEAM)
        assert tuple(sorted(after["D"]["player_id"])) != tuple(sorted(anyr["player_id"]))
        any_obj = anyr["final_projection"].sum()
        assert all(any_obj >= after[t]["final_projection"].sum() - 1e-9 for t in teams)
    finally:
        sc._uninstall_any_team_patch()
    assert opt.add_stack_constraints is orig


def test_12_any_rejects_unsupported():
    fp, variance, P, ids, pts, audit, cfg = _setup()
    players = fp[fp["final_projection"] > 0].reset_index(drop=True)
    rules = sc.CandRules()
    try:
        sc._install_any_team_patch(sc.eligible_stack_teams(players, rules))
        try:
            _solve_team(players, cfg, rules, sc.ANY_TEAM, dog_stack_size=2, dog_teams=frozenset({"A"}))
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError for dog stack in ANY mode")
    finally:
        sc._uninstall_any_team_patch()


def test_13_all_infeasible_fails_cleanly():
    """Excluding nearly everyone leaves no feasible lineup: no exception, status fail, readable reason."""
    fp = _fixture()
    keep = set(fp.sort_values("final_projection", ascending=False).head(5)["player_id"].astype(str))
    excl = frozenset(set(fp["player_id"].astype(str)) - keep)
    orig = opt.load_final_projections
    opt.load_final_projections = lambda site, slate_id: fp.copy()
    try:
        res = sc.run("dk", SLATE, n_draws=10, seed=7, workers=1, use_dud=False, excluded_ids=excl)
    finally:
        opt.load_final_projections = orig
    assert res["meta"]["status"] == "fail"
    reasons = " ".join(res["meta"]["fail_reasons"])
    assert "no feasible lineups" in reasons and "too few" in reasons, reasons
    assert len(res["cands"]) == 0 and list(res["cands"].columns) == sc.CAND_COLUMNS
    assert len(res["readout"]) == len(fp[(fp["final_projection"] > 0) & fp["player_id"].astype(str).isin(keep)])


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed, failed = 0, 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
            passed += 1
        except Exception:  # noqa: BLE001
            print(f"FAIL {name}")
            traceback.print_exc()
            failed += 1
    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
