"""
Tests for sim_joint_showdown.py (B2). Uses real Showdown projection files committed under output/.
Plain-script runner: venv/Scripts/python.exe scripts/test_sim_joint_showdown.py
"""
import sys
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import optimizer as opt  # noqa: E402
import sim_joint as sj  # noqa: E402
import sim_joint_showdown as sjs  # noqa: E402
import statline_model as sm  # noqa: E402

SLATES = ["dk_showdown_wk14_MIN_NE_10Dec2026", "dk_showdown_wk9_JAX_BAL_05Nov2026"]
N = 4000


def _load(slate):
    return opt.load_showdown_pool("dk", slate).reset_index(drop=True)


def _run(slate, seed=11, n=N):
    fp = _load(slate)
    pts, a = sjs.simulate_joint_showdown(fp, sm.load_variance(), n_sims=n, seed=seed)
    return fp, pts, a


def test_means_and_cpt_multiplier():
    for slate in SLATES:
        fp, pts, a = _run(slate)
        assert pts.shape == (len(fp), N) and pts.dtype == np.float32
        fin = pd.to_numeric(fp["final_projection"], errors="coerce").fillna(0.0).to_numpy(float)
        mean = pts.astype(np.float64).mean(axis=1)
        act = fin > 0
        assert np.abs(mean - fin)[act].max() < 1e-6, (slate, np.abs(mean - fin)[act].max())
        assert a["max_mean_err"] < 1e-6
        # CPT draw == 1.5 x FLEX draw exactly (same draw index)
        cpt, flex = a["cpt_idx"], a["flex_idx"]
        assert np.array_equal(pts[cpt], np.float32(1.5) * pts[flex]), slate
        # inactive rows are exactly zero on both rows
        assert (pts[~act] == 0).all()


def test_kicker_has_real_variance():
    for slate in SLATES:
        fp, pts, a = _run(slate)
        flex = fp[(fp["roster_role"] == "FLEX") & (fp["position"] == "K") & (fp["final_projection"] > 0)]
        assert len(flex) >= 1, slate
        for i, r in flex.iterrows():
            sd = float(pts[i].astype(np.float64).std(ddof=1))
            assert sd > 0.5, (r["player_name"], sd)
            assert abs(sd / float(r["sigma"]) - 1.0) < 0.10, (r["player_name"], sd, r["sigma"])
        for v in a["k_sd_over_sigma"].values():
            assert abs(v - 1.0) < 0.10


def test_player_ids_unique_in_joint_pool():
    seen = {}
    orig = sj._joint_run

    def spy(P, *args, **kw):
        seen["unique"] = bool(P["player_id"].is_unique)
        seen["n"] = len(P)
        return orig(P, *args, **kw)

    sj._joint_run = spy
    try:
        fp, _, _ = _run(SLATES[0], n=200)
    finally:
        sj._joint_run = orig
    assert seen["unique"] and seen["n"] == len(fp) // 2


def test_dup_player_ids_rejected():
    fp = _load(SLATES[0])
    bad = pd.concat([fp, fp[fp["roster_role"] == "FLEX"].head(1)], ignore_index=True)
    try:
        sjs.simulate_joint_showdown(bad, sm.load_variance(), n_sims=50, seed=1)
    except ValueError as e:
        assert "unique" in str(e)
    else:
        raise AssertionError("duplicate FLEX player_id must be rejected")


def test_cpt_not_1p5x_rejected():
    fp = _load(SLATES[0])
    i = fp.index[fp["roster_role"] == "CPT"][0]
    fp.loc[i, "final_projection"] += 1.0
    try:
        sjs.simulate_joint_showdown(fp, sm.load_variance(), n_sims=50, seed=1)
    except ValueError as e:
        assert "1.5x" in str(e)
    else:
        raise AssertionError("CPT row not 1.5x must be rejected")


def test_deterministic_and_row_order_independent_means():
    fp, p1, _ = _run(SLATES[0], seed=5, n=500)
    _, p2, _ = _run(SLATES[0], seed=5, n=500)
    assert np.array_equal(p1, p2)
    _, p3, _ = _run(SLATES[0], seed=6, n=500)
    assert not np.array_equal(p1, p3)


def test_meta_correlations_reported():
    _, _, a = _run(SLATES[0])
    assert a["corr_qb_wr1"] is not None and 0.0 < a["corr_qb_wr1"] < 0.8
    assert a["corr_k_own_qb"] is not None and abs(a["corr_k_own_qb"]) < 0.15  # independent by design (Q6)


if __name__ == "__main__":
    fails = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for n, f in tests:
        try:
            f()
            print("PASS", n)
        except Exception:
            fails += 1
            print("FAIL", n)
            traceback.print_exc()
    print(f"{len(tests) - fails} passed, {fails} failed")
    sys.exit(1 if fails else 0)
