"""
Tests for sim_field_showdown.py (B3). Real Showdown projection files from output/.
Plain-script runner: venv/Scripts/python.exe scripts/test_sim_field_showdown.py
"""
import re
import sys
import tempfile
import traceback
import warnings
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import optimizer as opt  # noqa: E402
import sim_field_showdown as sf  # noqa: E402

SLATES = ["dk_showdown_wk14_MIN_NE_10Dec2026", "dk_showdown_wk9_JAX_BAL_05Nov2026",
          "dk_showdown_wk8_CAR_GB_29Oct2026", "dk_showdown_wk5_TB_DAL_08Oct2026"]
N = 3000


def _fp(slate):
    return opt.load_showdown_pool("dk", slate).reset_index(drop=True)


def _build(fp, n=N, seed=3, cache=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return sf.build_field_sd(fp, n, seed, cache)


def test_exact_n_and_legal_on_four_slates():
    for slate in SLATES:
        fp = _fp(slate)
        F, info = _build(fp)
        assert F.shape == (N, 6), (slate, F.shape)
        bad = sf.validate_field_sd(fp, F)
        assert bad == [], (slate, bad)
        s = sf.field_summary_sd(fp, F)
        assert s["n_lineups"] == N and 0.2 < s["unique_fraction"] < 1.0, (slate, s["unique_fraction"])
        assert s["salary_min"] >= sf.MIN_SALARY and s["salary_max"] <= sf.CAP_SALARY
        # every column-0 row is a CPT row; the ownership fit is sane (MAE under 2pp)
        assert s["cpt_own_mae"] < 2.0 and s["flex_own_mae"] < 3.0, (slate, s["cpt_own_mae"], s["flex_own_mae"])


def test_deterministic_per_seed():
    fp = _fp(SLATES[0])
    a, _ = _build(fp, seed=5)
    b, _ = _build(fp, seed=5)
    c, _ = _build(fp, seed=6)
    assert np.array_equal(a, b) and not np.array_equal(a, c)


def test_cache_hit_returns_identical_arrays():
    fp = _fp(SLATES[0])
    with tempfile.TemporaryDirectory() as t:
        a, i1 = _build(fp, cache=t)
        b, i2 = _build(fp, cache=t)
        assert i1["cache"] == "miss" and i2["cache"] == "hit"
        assert np.array_equal(a, b)
        # a different seed is a different key
        _, i3 = _build(fp, seed=9, cache=t)
        assert i3["cache"] == "miss"


def test_no_resampling_with_replacement():
    src = Path(sf.__file__).read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith(("#", '"""')))
    assert not re.search(r"replace\s*=\s*True", code), "sampler must not resample with replacement"
    # accumulation: the first N accepted lineups of a larger accumulation equal the N-lineup field (same stream)
    fp = _fp(SLATES[0])
    small, _ = _build(fp, n=1000, seed=4)
    big, _ = _build(fp, n=2000, seed=4)
    assert np.array_equal(small, big[:1000])


def test_validate_catches_illegal():
    fp = _fp(SLATES[0])
    F, _ = _build(fp, n=200)
    assert sf.validate_field_sd(fp, F) == []
    bad = F.copy()
    bad[0, 1] = bad[0, 0]  # CPT row in a FLEX column
    assert sf.validate_field_sd(fp, bad)
    bad = F.copy()
    pid = fp["player_id"].astype(str).to_numpy()
    flex_of = {p: i for i, p in zip(np.where(fp["roster_role"] == "FLEX")[0], pid[fp["roster_role"] == "FLEX"])}
    bad[1, 1] = flex_of[pid[bad[1, 0]]]  # same player as CPT and FLEX
    assert any("repeats" in x for x in sf.validate_field_sd(fp, bad))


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
