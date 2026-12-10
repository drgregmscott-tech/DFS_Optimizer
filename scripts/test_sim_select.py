"""
Tests for sim_field.py + sim_select.py (sims selection layer, step 2). Reuses the step-1 synthetic 4-team fixture.

Run either way:
    venv/Scripts/python.exe scripts/test_sim_select.py      (plain runner, pytest not required)
    pytest scripts/test_sim_select.py
"""
import json
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import classic_field as cf  # noqa: E402
import optimizer as opt  # noqa: E402
import sim_candidates as sc  # noqa: E402
import sim_field  # noqa: E402
import sim_select as ss  # noqa: E402
import test_sim_candidates as tsc  # noqa: E402

SLATE = tsc.SLATE
FIELD_MIN = 36000  # fixture lineups are far below the real $49.7k floor
_STEP1 = {}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _field_from_sets(sets):
    F = np.array([sorted(s) for s in sets])
    return dict(qb=F[:, 0], rb=F[:, 1:3], wr=F[:, 3:6], te=F[:, 6], flex=F[:, 7], dst=F[:, 8])


def _inc_from_sets(sets, m):
    inc = np.zeros((len(sets), m), dtype=np.float32)
    for r, s in enumerate(sets):
        inc[r, list(s)] = 1
    return inc


def _hand_pts():
    pts = np.ones((11, 4))
    pts[10, 1] = 10.0           # s1
    pts[:, 2] = np.arange(11)   # s2
    pts[0, 3] = 20.0            # s3
    return pts


HAND_FIELD = [set(range(0, 9)), set(range(0, 8)) | {9}, set(range(0, 8)) | {10}, set(range(1, 10)), set(range(0, 9))]
HAND_CANDS = [set(range(0, 9)), set(range(0, 8)) | {10}, {0, 1, 2, 3, 4, 5, 6, 9, 10}]


def _fp_consistent():
    """Fixture with ownership targets that a 9-slot field can match exactly (QB 100, DST 100, RB/WR/TE within slot
    ranges), so the weight fit is feasible."""
    fp = tsc._fixture()
    own = np.zeros(len(fp))
    pos = fp["position"].to_numpy(object)
    act = fp["final_projection"].to_numpy(float) > 0
    own[(pos == "QB") & act] = 25.0
    own[(pos == "DST") & act] = 25.0
    own[(pos == "RB") & act] = 32.0
    own[(pos == "WR") & act] = 330.0 / max(int(((pos == "WR") & act).sum()), 1)
    own[(pos == "TE") & act] = 28.5
    fp["estimated_ownership_pct"] = own
    return fp


def _patched_loader(fp):
    orig = opt.load_final_projections
    opt.load_final_projections = lambda site, slate_id: fp.copy()
    return orig


def _step1_dir():
    """Step-1 candidates for the synthetic fixture, written to a temp dir outside the repo."""
    if "dir" in _STEP1:
        return _STEP1["dir"]
    d = Path(tempfile.mkdtemp(prefix="sim_select_test_"))
    fp = tsc._fixture()
    orig = _patched_loader(fp)
    try:
        rc = sc.main(["--site", "dk", "--slate-id", SLATE, "--n-draws", "20", "--workers", "1", "--seed", "7",
                      "--no-dud-features", "--out-dir", str(d)])
    finally:
        opt.load_final_projections = orig
    assert rc == 0
    _STEP1["dir"] = d
    return d


def _cand_path():
    return _step1_dir() / f"sim_candidates_dk_{SLATE}.csv"


def _run(contest="3max", workers=1, candidates=None, slate=SLATE, fp=None, **kw):
    fp = _fp_consistent() if fp is None else fp
    orig = _patched_loader(fp)
    try:
        return ss.run("dk", slate, candidates or _cand_path(), contest=contest, n_sims=300, field_n=2000,
                      seed=7, workers=workers, use_dud=False,
                      **{"field_min_salary": FIELD_MIN, "field_batch": 20000, **kw})
    finally:
        opt.load_final_projections = orig


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------

def test_1_hand_case_scoring():
    pts = _hand_pts()
    inc = _inc_from_sets(HAND_CANDS, 11)
    m, top1, w = ss.score_candidates(inc, _field_from_sets(HAND_FIELD), pts, contest_size=10, field_n=5, paid_frac=0.4,
                                     chunk=2)
    assert list(m["dup"]) == [2, 1, 0]
    assert list(m["dup_exp"]) == [4.0, 2.0, 0.0]
    assert np.array_equal(top1, np.array([[1, 0, 0, 1], [1, 1, 0, 1], [1, 1, 0, 1]], dtype=bool))
    ind = m.attrs["ind"]
    assert np.array_equal(ind["top10"], top1)
    assert np.array_equal(ind["cash"], np.array([[1, 1, 0, 1], [1, 1, 1, 1], [1, 1, 1, 1]], dtype=bool))
    assert list(m["top1_pct"]) == [50.0, 75.0, 75.0]
    assert list(m["cash_pct"]) == [75.0, 100.0, 100.0]
    assert np.allclose(m["eq1_pct"], [10.0, 25.0, 75.0], atol=1e-12)
    assert np.allclose(w, [0.2, 1 / 3, 1.0], atol=1e-15)


def test_2_dup_penalty_exact():
    pts = _hand_pts()
    inc = _inc_from_sets([HAND_CANDS[0]], 11)
    fillers = [HAND_FIELD[1], HAND_FIELD[2], HAND_FIELD[3]]
    for k in (0, 1, 3):
        field_sets = ([set(HAND_CANDS[0])] * k + fillers + [{2, 3, 4, 5, 6, 7, 8, 9, 10}] * 2)[:5]
        m, _, _ = ss.score_candidates(inc, _field_from_sets(field_sets), pts, contest_size=12.5, field_n=5,
                                      paid_frac=0.4)
        assert int(m["dup"].iat[0]) == k
        t1 = float(m["top1_pct"].iat[0])
        expect = 1.0 / (1.0 + k * 2.5)
        assert abs(float(m["eq1_pct"].iat[0]) - t1 * expect) <= 1e-12, (k, m["eq1_pct"].iat[0], t1 * expect)


def test_3_greedy_order_cap_and_fail():
    S = 6
    top1 = np.array([[1, 1, 1, 0, 0, 0], [1, 1, 1, 1, 0, 0], [0, 0, 0, 0, 1, 1], [0, 0, 0, 0, 0, 1]], dtype=bool)
    eq = np.ones(4)
    metrics = pd.DataFrame({"cand_id": list("ABCD"), "top10_pct": [60.0, 50.0, 40.0, 30.0],
                            "proj_sum": [100.0, 100.0, 100.0, 100.0]})
    sets = {"A": set(range(0, 9)), "B": set(range(20, 29)), "C": set(range(40, 49)),
            "D": set(range(20, 27)) | {60, 61}}  # D shares 7 with B
    p = ss.greedy_select(metrics, top1, eq, sets, 3, 6)
    assert list(p["cand_id"]) == ["B", "C", "A"], list(p["cand_id"])
    assert p.attrs["fail_reason"] is None
    p2 = ss.greedy_select(metrics, top1, eq, sets, 4, 6)
    assert list(p2["cand_id"]) == ["B", "C", "A"]  # D blocked by the 7-shared cap
    assert p2.attrs["fail_reason"]
    p3 = ss.greedy_select(metrics, top1, eq, sets, 4, 7)  # cap raised: D becomes eligible
    assert list(p3["cand_id"])[-1] == "D" and p3.attrs["fail_reason"] is None


def test_3b_max_exposure():
    n, S = 12, 8
    rng = np.random.default_rng(5)
    top1 = rng.random((n, S)) < 0.3
    ids = [f"C{i}" for i in range(n)]
    metrics = pd.DataFrame({"cand_id": ids, "top10_pct": rng.random(n) * 50, "proj_sum": rng.random(n) * 10 + 100})
    # every candidate holds shared player 0 plus 8 mostly-distinct players
    sets = {c: {0} | {100 + 10 * i + k for k in range(8)} for i, c in enumerate(ids)}
    eq = np.ones(n)
    base = ss.greedy_select(metrics, top1, eq, sets, 4, 8)
    same = ss.greedy_select(metrics, top1, eq, sets, 4, 8, max_exposure=None)
    assert list(base["cand_id"]) == list(same["cand_id"])
    assert list(ss.greedy_select(metrics, top1, eq, sets, 4, 8, max_exposure=1.0)["cand_id"]) == list(base["cand_id"])
    # 0.5 with n_pick 4: player 0 allowed in <= 2 picks, so only 2 picks are possible here
    capped = ss.greedy_select(metrics, top1, eq, sets, 4, 8, max_exposure=0.5)
    cnt = {}
    for c in capped["cand_id"]:
        for pid in sets[c]:
            cnt[pid] = cnt.get(pid, 0) + 1
    assert max(cnt.values()) <= 2 and len(capped) == 2 and capped.attrs["fail_reason"]
    # without the shared player the 4 picks fill and each player appears <= 2 times
    sets2 = {c: {200 + (i % 3) * 20 + k for k in range(4)} | {300 + 10 * i + k for k in range(5)} for i, c in enumerate(ids)}
    p = ss.greedy_select(metrics, top1, eq, sets2, 4, 8, max_exposure=0.5)
    cnt = {}
    for c in p["cand_id"]:
        for pid in sets2[c]:
            cnt[pid] = cnt.get(pid, 0) + 1
    assert len(p) == 4 and max(cnt.values()) <= 2, (len(p), max(cnt.values()))


def test_4_field_fork():
    fp = tsc._fixture()
    fp = fp[fp["final_projection"] > 0].reset_index(drop=True)
    pool = pd.DataFrame({"position": fp["position"], "team": fp["team"], "salary": fp["salary"].astype(float),
                         "own": fp["estimated_ownership_pct"]})
    info = {}
    f = sim_field.simulate_field_accum(pool, n=2000, seed=3, iters=4, batch=20000, min_salary=FIELD_MIN,
                                       k_calibrate=True, accumulate=True, info=info)
    F = sim_field.field_matrix(f)
    assert F.shape == (2000, 9) and not info["fallback_fired"]
    uniq = len(np.unique(np.sort(F, axis=1), axis=0))
    assert uniq >= 0.99 * 2000, uniq
    a = sim_field.simulate_field_accum(pool, n=2000, seed=3, iters=4, batch=20000, min_salary=FIELD_MIN,
                                       k_calibrate=False, accumulate=False)
    b = cf.simulate_field(pool, n=2000, seed=3, iters=4, batch=20000, min_salary=FIELD_MIN)
    for k in b:
        assert np.array_equal(a[k], b[k]), k


def test_5_determinism():
    r1 = _run("3max", workers=1)
    r2 = _run("3max", workers=1)
    r3 = _run("3max", workers=2)
    for r in (r2, r3):
        pd.testing.assert_frame_equal(r1["scores"], r["scores"])
        pd.testing.assert_frame_equal(r1["lineups"], r["lineups"])
        pd.testing.assert_frame_equal(r1["picks"], r["picks"])
    assert r1["meta"]["status"] == "ok", r1["meta"]["fail_reasons"]


def test_6_refusals():
    def raises(fn):
        try:
            fn()
        except SystemExit as e:
            assert str(e.code) not in ("0", "None"), e.code
            return
        raise AssertionError("expected SystemExit")

    raises(lambda: _run("cash"))
    fp = tsc._fixture()
    orig = _patched_loader(fp)
    try:
        raises(lambda: ss.run("fd", SLATE, _cand_path(), contest="3max"))
    finally:
        opt.load_final_projections = orig
    sd = _fp_consistent()
    sd["slate_format"] = "showdown"
    raises(lambda: _run("3max", fp=sd))
    # step-1 meta status fail / mismatched slate id
    d = Path(tempfile.mkdtemp(prefix="sim_select_test_bad_"))
    try:
        shutil.copy(_cand_path(), d / _cand_path().name)
        meta = json.loads((_step1_dir() / f"sim_candidates_meta_dk_{SLATE}.json").read_text())
        mp_ = d / f"sim_candidates_meta_dk_{SLATE}.json"
        meta["status"] = "fail"
        mp_.write_text(json.dumps(meta))
        raises(lambda: _run("3max", candidates=d / _cand_path().name))
        meta["status"] = "ok"
        meta["slate_id"] = "dk_classic_wk98_other_01Jan2099"
        mp_.write_text(json.dumps(meta))
        raises(lambda: _run("3max", candidates=d / _cand_path().name))
    finally:
        shutil.rmtree(d, ignore_errors=True)
    # out-dir inside the repo
    inside = Path(__file__).resolve().parent.parent / "_sim_select_should_not_exist"
    raises(lambda: ss.main(["--slate-id", SLATE, "--candidates", str(_cand_path()), "--contest", "3max",
                            "--out-dir", str(inside)]))
    assert not inside.exists()


def test_6b_confirm_sims_does_not_change_picks():
    a = _run("3max")
    b = _run("3max", confirm_sims=100)  # mirrors 10000 -> 2000 in UI runs
    assert list(a["picks"]["cand_id"]) == list(b["picks"]["cand_id"])
    pd.testing.assert_frame_equal(a["lineups"], b["lineups"])
    pd.testing.assert_frame_equal(a["scores"], b["scores"])
    assert "confirm_sims" not in a["meta"] and b["meta"]["confirm_sims"] == 100
    assert a["meta"]["n_sims"] == b["meta"]["n_sims"] == 300
    c = _run("3max", confirm_sims=None)
    assert c["meta"].keys() == a["meta"].keys()
    assert len(a["confirm"]["ind_picks"]["top1"][0]) == 300 and len(b["confirm"]["ind_picks"]["top1"][0]) == 100


def test_7_pick_legality():
    r = _run("3max")
    fp = tsc._fixture()
    config = opt.SITE_CONFIGS["dk"]
    fc, fx = opt.parse_roster_requirements(config["roster_slots"])
    cfg = dict(cap=config["salary_cap"], fixed_counts=fc, flex_count=fx, roster_slots=config["roster_slots"])
    sets = [set(g["player_id"]) for _, g in r["lineups"].groupby("lineup_id", sort=True)]
    assert len(sets) == 3
    assert ss.validate_picks(sets, fp, cfg, 6) == []
    assert r["validation_failures"] == []


def test_7b_pick_legality_min_salary_min_projection():
    r = _run("3max")
    fp = tsc._fixture()
    config = opt.SITE_CONFIGS["dk"]
    fc, fx = opt.parse_roster_requirements(config["roster_slots"])
    cfg = dict(cap=config["salary_cap"], fixed_counts=fc, flex_count=fx, roster_slots=config["roster_slots"])
    sets = [set(g["player_id"]) for _, g in r["lineups"].groupby("lineup_id", sort=True)]
    pdx = fp.set_index("player_id")
    sal = [int(pdx.loc[sorted(s_), "salary"].sum()) for s_ in sets]
    assert ss.validate_picks(sets, fp, cfg, 6, rules={"min_salary": min(sal)}) == []
    f = ss.validate_picks(sets, fp, cfg, 6, rules={"min_salary": max(sal) + 1})
    assert len(f) == len(sets) and all("below min salary" in x[1] for x in f), f
    lo = min(float(pdx.loc[sorted(s_), "final_projection"].min()) for s_ in sets)
    assert ss.validate_picks(sets, fp, cfg, 6, rules={"min_projection": lo}) == []
    f2 = ss.validate_picks(sets, fp, cfg, 6, rules={"min_projection": lo + 0.01})
    assert f2 and all("below min projection" in x[1] for x in f2), f2
    lock = {pid for s_ in sets for pid in s_ if float(pdx.loc[pid, "final_projection"]) < lo + 0.01}
    assert ss.validate_picks(sets, fp, cfg, 6, rules={"min_projection": lo + 0.01, "locked_ids": sorted(lock)}) == []


def _fixture_field(n=2000):
    fp = tsc._fixture()
    fp = fp[fp["final_projection"] > 0].reset_index(drop=True)
    pool = pd.DataFrame({"position": fp["position"], "team": fp["team"], "salary": fp["salary"].astype(float),
                         "own": fp["estimated_ownership_pct"]})
    f = sim_field.simulate_field_accum(pool, n=n, seed=3, iters=4, batch=20000, min_salary=FIELD_MIN,
                                       k_calibrate=True, accumulate=True)
    return sim_field.field_matrix(f), len(fp)


def test_9_fit_reaches_target():
    F, m = _fixture_field()
    rng = np.random.default_rng(1)
    w_true = rng.uniform(0.5, 2.0, len(F))
    o = np.zeros(m)
    for c in range(9):
        o += np.bincount(F[:, c], weights=w_true, minlength=m)
    target = o / w_true.sum() * 100
    w, info = sim_field.fit_field_weights(F, target)
    assert info["max_err_pp"] <= 0.25, info
    assert info["unreachable"] == [] and abs(w.mean() - 1.0) < 1e-9
    assert sim_field.weight_guards(info, len(F)) == []
    w2, _ = sim_field.fit_field_weights(F, target)
    assert np.array_equal(w, w2)  # deterministic


def test_10_guard_g1_infeasible_target():
    F, m = _fixture_field()
    base = np.bincount(F.ravel(), minlength=m) / len(F) * 100
    target = base.copy()
    j = int(np.argmax(base))
    target[j] = 100.0  # one player in every lineup: impossible, so the weights run to the cap
    w, info = sim_field.fit_field_weights(F, target)
    g = sim_field.weight_guards(info, len(F))
    assert info["n_at_cap"] > 0 and info["max_err_pp"] > 2.0, info
    assert any(x.startswith("G1") for x in g), g


def test_11_guard_g2_skewed_target():
    F, m = _fixture_field()
    rng = np.random.default_rng(2)
    share = np.bincount(F.ravel(), minlength=m) / len(F)
    j = int(np.argmin(np.abs(share - 0.10)))
    w_true = np.where((F == j).any(axis=1), 5.0, 0.2)  # lineups holding one ~10%-owned player carry 25x the weight
    o = np.zeros(m)
    for c in range(9):
        o += np.bincount(F[:, c], weights=w_true, minlength=m)
    w, info = sim_field.fit_field_weights(F, o / w_true.sum() * 100)
    g = sim_field.weight_guards(info, len(F))
    assert info["ess"] < 0.5 * len(F), info
    assert any(x.startswith("G2") for x in g), g


def test_12_weighted_scoring_hand_case():
    pts = _hand_pts()
    inc = _inc_from_sets(HAND_CANDS, 11)
    wf = np.array([1.0, 2.0, 1.0, 1.0, 3.0])
    m, top1, eqw = ss.score_candidates(inc, _field_from_sets(HAND_FIELD), pts, contest_size=8, field_n=5,
                                       paid_frac=0.1, chunk=2, w=wf)
    ind = m.attrs["ind"]
    # weighted share of the field scoring more: c0 [0, 1/8, 4/8, 0]; c1 [0, 0, 1/8, 0]; c2 [0, 0, 1/8, 0]
    assert np.array_equal(top1, np.array([[1, 0, 0, 1], [1, 1, 0, 1], [1, 1, 0, 1]], dtype=bool))
    assert np.array_equal(ind["cash"], np.array([[1, 0, 0, 1], [1, 1, 0, 1], [1, 1, 0, 1]], dtype=bool))
    assert list(m["dup"]) == [4.0, 1.0, 0.0]          # weight of identical field lineups: f0+f4, f2, none
    assert np.allclose(m["dup_exp"], [6.4, 1.6, 0.0], atol=1e-12)
    assert np.allclose(eqw, [1 / 7.4, 1 / 2.6, 1.0], atol=1e-12)
    assert np.allclose(m["eq1_pct"], [50 / 7.4, 75 / 2.6, 75.0], atol=1e-10)


def test_8_adaptive_and_fallback():
    fp = tsc._fixture()
    fp = fp[fp["final_projection"] > 0].reset_index(drop=True)
    pool = pd.DataFrame({"position": fp["position"], "team": fp["team"], "salary": fp["salary"].astype(float),
                         "own": fp["estimated_ownership_pct"]})
    info = {}
    sim_field.simulate_field_accum(pool, n=1000, seed=3, iters=3, batch=5000, min_salary=44000, adaptive=True,
                                   min_accept=2500, max_batches=4, info=info)
    assert max(info["batches"]) > 1, info          # one 5000-row batch accepts < 2500: more batches were drawn
    assert min(info["accepted"]) >= 2500, info
    assert not info["fallback_fired"]
    # deterministic: same call, same arrays
    a = sim_field.simulate_field_accum(pool, n=1000, seed=3, iters=3, batch=5000, min_salary=44000, adaptive=True)
    b = sim_field.simulate_field_accum(pool, n=1000, seed=3, iters=3, batch=5000, min_salary=44000, adaptive=True)
    assert all(np.array_equal(a[k], b[k]) for k in a)
    # impossible salary window: fails loudly through run()
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        r = _run("3max", field_min_salary=60000)
    assert r["meta"]["status"] == "fail"
    assert any("field calibration fallback" in x for x in r["meta"]["fail_reasons"])
    assert len(r["picks"]) == 0


def test_13_fallback_is_warning_not_fail():
    import warnings
    with warnings.catch_warnings(record=True) as wl:
        warnings.simplefilter("always")
        r = _run("3max", field_batch=500)
    assert r["meta"]["status"] == "ok", r["meta"].get("fail_reasons")
    assert len(r["picks"]) == 3
    ff = r["meta"]["field_fallback"]
    assert ff["fired"] is True and ff["iteration"] == 0, ff
    assert r["meta"]["warnings"] and ff["message"] in r["meta"]["warnings"]
    assert any(issubclass(w.category, RuntimeWarning) for w in wl)


def test_14_best_iteration_and_iters_cap():
    fp = _fp_consistent()
    field, info = sim_field.build_field(fp, 2000, 9, 20000, min_salary=FIELD_MIN)
    assert len(info["accepted"]) <= 7, info["accepted"]
    assert 0 <= info["best_iteration"] <= 6, info["best_iteration"]
    d = Path(tempfile.mkdtemp(prefix="sim_field_cache_test_"))
    try:
        _, i1 = sim_field.build_field(fp, 2000, 9, 20000, cache_dir=d, min_salary=FIELD_MIN)
        _, i2 = sim_field.build_field(fp, 2000, 9, 20000, cache_dir=d, min_salary=FIELD_MIN)
        assert i1["cache"] == "miss" and i2["cache"] == "hit"
        assert i2["best_iteration"] == i1["best_iteration"]
        assert i2["fallback_fired"] == i1["fallback_fired"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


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
    if "dir" in _STEP1:
        shutil.rmtree(_STEP1["dir"], ignore_errors=True)
    print(f"{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
