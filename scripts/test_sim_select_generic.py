"""
Tests for the additive roster_size / field_mat kwargs in sim_select.py (B1 of the Showdown sims build).
Plain-script runner: venv/Scripts/python.exe scripts/test_sim_select_generic.py
"""
import sys
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sim_field  # noqa: E402
import sim_select as ss  # noqa: E402

KW = dict(contest_size=1000, field_n=40, paid_frac=0.22)


def _classic_case(seed=0):
    rng = np.random.default_rng(seed)
    m, S, N, n_c = 30, 50, 40, 6
    pts = rng.normal(10, 4, size=(m, S)).astype(np.float32)
    F = np.stack([rng.choice(m, 9, replace=False) for _ in range(N)])
    cand = np.stack([rng.choice(m, 9, replace=False) for _ in range(n_c)])
    cand[0] = F[3]  # one candidate identical to a field lineup
    inc = np.zeros((n_c, m), dtype=np.float32)
    for r, c in enumerate(cand):
        inc[r, c] = 1.0
    field = dict(qb=F[:, 0], rb=F[:, 1:3], wr=F[:, 3:6], te=F[:, 6], flex=F[:, 7], dst=F[:, 8])
    return inc, field, F, pts


def _same(a, b):
    assert list(a.columns) == list(b.columns)
    for c in a.columns:
        assert np.array_equal(a[c].to_numpy(), b[c].to_numpy(), equal_nan=True), c
    for k in ("top1", "top10", "cash"):
        assert np.array_equal(a.attrs["ind"][k], b.attrs["ind"][k]), k


def test_default_equals_explicit_roster_size_9():
    inc, field, F, pts = _classic_case()
    assert np.array_equal(sim_field.field_matrix(field), F)
    a, ta, wa = ss.score_candidates(inc, field, pts, **KW)
    b, tb, wb = ss.score_candidates(inc, field, pts, roster_size=9, **KW)
    c, tc, wc = ss.score_candidates(inc, None, pts, roster_size=9, field_mat=F, **KW)
    _same(a, b)
    _same(a, c)
    assert np.array_equal(ta, tb) and np.array_equal(ta, tc) and np.array_equal(wa, wb) and np.array_equal(wa, wc)
    # the identical-to-field candidate has at least one duplicate
    assert a["dup"].iat[0] >= 1


def test_inc_ids_roster_size():
    inc = np.zeros((2, 8), dtype=np.float32)
    inc[0, [0, 2, 3, 5, 6, 7]] = 1
    inc[1, [1, 2, 3, 4, 5, 6]] = 1
    out = ss._inc_ids(inc, 6)
    assert out.shape == (2, 6) and out[0].tolist() == [0, 2, 3, 5, 6, 7]
    try:
        ss._inc_ids(inc)  # default 9 still enforced
    except ValueError as e:
        assert "9" in str(e)
    else:
        raise AssertionError("default roster size must stay 9")


def test_six_slot_hand_computed():
    # 8 "rows", 4 sims. Field of 2 lineups, 2 candidates. Scores are integers so everything is exact.
    pts = np.array([
        [10, 10, 10, 10],   # r0
        [5, 5, 5, 5],       # r1
        [1, 1, 1, 1],       # r2
        [1, 1, 1, 1],       # r3
        [1, 1, 1, 1],       # r4
        [1, 1, 1, 1],       # r5
        [20, 0, 0, 0],      # r6 (big only in sim 0)
        [0, 0, 0, 0],       # r7
    ], dtype=np.float32)
    Fm = np.array([[0, 1, 2, 3, 4, 5],     # score 10+5+4 = 19 every sim
                   [7, 2, 3, 4, 5, 1]])    # 0+1+1+1+1+5 = 9 every sim
    inc = np.zeros((2, 8), dtype=np.float32)
    inc[0, [6, 1, 2, 3, 4, 5]] = 1  # sim0: 20+5+4=29 (beats both), else 9 (ties lineup 2, below lineup 1)
    inc[1, [0, 1, 2, 3, 4, 5]] = 1  # == field lineup 0 exactly: 19 every sim
    out, top1, eqw = ss.score_candidates(inc, None, pts, contest_size=2, field_n=2, paid_frac=0.5,
                                         roster_size=6, field_mat=Fm)
    # cand 0: sim0 -> 0 field lineups score MORE (frac 0) ; sims1-3 -> 9: lineup0 (19) is more -> 1/2
    # cand 1: ties with lineup0 (not "above"), beats lineup1 -> frac 0 in every sim
    ind_top10 = out.attrs["ind"]["top10"]
    assert ind_top10[0].tolist() == [True, False, False, False]
    assert ind_top10[1].tolist() == [True, True, True, True]
    assert out["dup"].tolist() == [0.0, 1.0]
    # dup_exp = dup * contest_size / field_n = dup * 1
    assert out["dup_exp"].tolist() == [0.0, 1.0]
    assert np.allclose(eqw, [1.0, 0.5])
    assert out["mean_pts"].tolist() == [14.0, 19.0]
    # top1 requires pct < 1%: with N=2 field lineups, "0 above" is the only way
    assert top1[0].tolist() == [True, False, False, False] and top1[1].all()


def test_player_readout_field_mat():
    inc, field, F, pts = _classic_case(1)
    m = inc.shape[1]
    fp = pd.DataFrame({"player_id": [str(i) for i in range(m)], "player_name": "n", "position": "WR", "team": "T",
                       "salary": 5000, "final_projection": 10.0, "estimated_ownership_pct": 5.0})
    top1 = np.zeros((inc.shape[0], 5), dtype=bool)
    a = ss.player_readout(fp, inc, top1, [0], field, 40)
    b = ss.player_readout(fp, inc, top1, [0], None, 40, field_mat=F)
    pd.testing.assert_frame_equal(a, b)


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
