"""
Tests for sim_candidates_showdown.py (B5). Real wk14 MIN_NE Showdown projections from output/.
Plain-script runner: venv/Scripts/python.exe scripts/test_sim_candidates_showdown.py
"""
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import optimizer as opt  # noqa: E402
import sim_candidates_showdown as scs  # noqa: E402

SLATE = "dk_showdown_wk14_MIN_NE_10Dec2026"
ND = 30
JEFF = "00-0036322"  # Justin Jefferson


def _run(**kw):
    return scs.run("dk", SLATE, n_draws=ND, seed=7, workers=1, **kw)


def _rows(res):
    return [c.split("|") for c in res["cands"]["row_keys"]]


def test_default_run_clean():
    res = _run()
    m, c = res["meta"], res["cands"]
    assert m["status"] == "ok", m["fail_reasons"]
    assert m["n_validation_failures"] == 0 and res["validation_failures"] == []
    assert m["n_infeasible_draws"] <= 0.01 * ND
    assert m["format"] == "showdown" and "stack_mode" in m["rules"]
    assert c["cand_id"].iat[0] == "MEAN" and len(c) >= 2
    keys = [tuple(sorted(r)) for r in _rows(res)]
    assert len(set(keys)) == len(keys), "candidates must be unique on the sorted row-key tuple"
    for r in _rows(res):
        assert len(r) == 6 and sum(k.endswith("::CPT") for k in r) == 1
    # the rules actually used are recorded in the meta
    assert m["rules"]["exclude_cpt_positions"] == ["DST"] and m["rules"]["require_cpt_qb"] is True


def test_hard_rules_hold_for_every_candidate():
    res = _run()
    fp = scs.load_pool("dk", SLATE).set_index(opt.ROW_KEY_COL)
    for r in _rows(res):
        sel = fp.loc[r]
        cpt = sel[sel["roster_role"] == "CPT"].iloc[0]
        assert cpt["position"] != "DST"
        if cpt["position"] in ("WR", "TE"):
            assert ((sel["roster_role"] == "FLEX") & (sel["position"] == "QB") & (sel["team"] == cpt["team"])).any()
        d = sel[sel["position"] == "DST"]
        for _, x in d.iterrows():
            assert not ((sel["team"] == x["opponent"]) & (sel["position"] != "DST")).any()
        assert sel["salary"].sum() <= 50000 and sel["team"].nunique() == 2


def test_lock_cpt_role():
    res = _run(lock=f"{JEFF}:CPT")
    assert res["meta"]["status"] == "ok", res["meta"]["fail_reasons"]
    assert all(f"{JEFF}::CPT" in r for r in _rows(res)), "100% of candidates must have the locked CPT"
    assert res["meta"]["rules"]["lock_roles"] == {JEFF: "CPT"}


def test_lock_flex_role():
    res = _run(lock=f"{JEFF}:FLEX")
    assert res["meta"]["status"] == "ok", res["meta"]["fail_reasons"]
    assert all(f"{JEFF}::FLEX" in r and f"{JEFF}::CPT" not in r for r in _rows(res))


def test_exclude_cpt_role_only():
    res = _run(exclude=f"{JEFF}:CPT")
    assert res["meta"]["status"] == "ok", res["meta"]["fail_reasons"]
    assert all(f"{JEFF}::CPT" not in r for r in _rows(res)), "0% of candidates may have the excluded CPT row"
    assert any(f"{JEFF}::FLEX" in r for r in _rows(res)), "his FLEX row is still available"


def test_exclude_whole_player():
    res = _run(exclude=JEFF)
    assert all(not any(k.startswith(JEFF + "::") for k in r) for r in _rows(res))


def test_lock_and_exclude_same_player():
    # bare exclude + lock: refused up front
    try:
        _run(lock=f"{JEFF}:CPT", exclude=JEFF)
    except SystemExit as e:
        assert "both lock and exclude" in str(e)
    else:
        raise AssertionError("same player in lock and bare exclude must be refused")
    # lock CPT + exclude his FLEX row is consistent and works
    res = _run(lock=f"{JEFF}:CPT", exclude=f"{JEFF}:FLEX")
    assert res["meta"]["status"] == "ok", res["meta"]["fail_reasons"]
    assert all(f"{JEFF}::CPT" in r for r in _rows(res))
    # lock CPT + exclude that same CPT row: the lock cannot be met -> loud failure, not a silent lineup
    res = _run(lock=f"{JEFF}:CPT", exclude=f"{JEFF}:CPT")
    assert res["meta"]["status"] == "fail" and len(res["cands"]) == 0


def test_refusals():
    base = ["--slate-id", SLATE, "--out-dir", tempfile.gettempdir() + "/sdcand_refuse"]
    for flag in ("--stack-size", "--stack-mode", "--stack-positions", "--bring-back", "--stack-search"):
        try:
            scs.main(base + ([flag, "1"] if flag != "--bring-back" else [flag]))
        except SystemExit as e:
            assert "Classic stacking flag" in str(e), (flag, str(e))
        else:
            raise AssertionError(f"{flag} must be refused")
    for argv, needle in [(["--site", "fd", "--slate-id", SLATE, "--out-dir", base[-1]], "DraftKings only"),
                         (["--slate-id", "dk_classic_wk12_main_26Nov2026", "--out-dir", base[-1]], "not a DK Showdown"),
                         (["--slate-id", SLATE, "--out-dir", str(Path(__file__).resolve().parent.parent / "x_sd")],
                          "inside the repo")]:
        try:
            scs.main(argv)
        except SystemExit as e:
            assert needle in str(e), (argv, str(e))
        else:
            raise AssertionError(f"{argv} must be refused")


def test_rules_override_recorded():
    r = scs.rules_dict(qb_partner_bonus=0.0, exclude_cpt_positions=("DST", "K"), cheap_tier_range=(500, 900))
    assert r["qb_partner_bonus"] == 0.0 and r["exclude_cpt_positions"] == ("DST", "K")
    assert r["cheap_tier_range"] == (500.0, 900.0)
    kw = scs.solver_kwargs(r)
    assert kw["exclude_cpt_positions"] == {"DST", "K"} and kw["stack_cap"] == 2
    try:
        scs.rules_dict(bogus=1)
    except KeyError:
        pass
    else:
        raise AssertionError("unknown rule must raise")


def test_min_salary_flag():
    base = _run()
    sal = dict(zip(scs.load_pool("dk", SLATE)[opt.ROW_KEY_COL], scs.load_pool("dk", SLATE)["salary"]))
    floor = 49500
    res = _run(min_salary=floor)
    assert res["meta"]["n_validation_failures"] == 0
    for ks in _rows(res):
        assert sum(sal[k] for k in ks) >= floor, ks
    assert res["meta"]["rules"]["min_salary"] == floor
    assert "min_salary" not in base["meta"]["rules"]


def test_min_projection_flag():
    pool = scs.load_pool("dk", SLATE)
    proj = dict(zip(pool[opt.ROW_KEY_COL], pool["final_projection"]))
    floor = float(pool.loc[pool["final_projection"] > 0, "final_projection"].quantile(0.4))
    res = _run(min_projection=floor)
    assert res["meta"]["n_validation_failures"] == 0
    for ks in _rows(res):
        assert all(proj[k] >= floor for k in ks), ks
    assert res["meta"]["rules"]["min_projection"] == floor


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
