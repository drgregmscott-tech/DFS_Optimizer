"""
Tests for sim_select_showdown.py (B6). Real wk14 MIN_NE Showdown projections from output/.
Plain-script runner: venv/Scripts/python.exe scripts/test_sim_select_showdown.py
"""
import json
import sys
import tempfile
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import optimizer as opt  # noqa: E402
import sim_candidates_showdown as scs  # noqa: E402
import sim_select_showdown as sss  # noqa: E402

SLATE = "dk_showdown_wk14_MIN_NE_10Dec2026"
JEFF = "00-0036322"
TAG = f"dk_{SLATE}"
_CACHE = {}


def _step1(lock=""):
    """Write a small B5 candidate pool to a temp dir (memoised per lock)."""
    if lock in _CACHE:
        return _CACHE[lock]
    d = Path(tempfile.mkdtemp(prefix="sdsel_test_"))
    res = scs.run("dk", SLATE, n_draws=24, seed=7, workers=1, lock=lock)
    assert res["meta"]["status"] == "ok", res["meta"]["fail_reasons"]
    res["cands"].to_csv(d / f"sim_candidates_{TAG}.csv", index=False)
    (d / f"sim_candidates_meta_{TAG}.json").write_text(json.dumps(res["meta"], default=str))
    _CACHE[lock] = (d / f"sim_candidates_{TAG}.csv", res)
    return _CACHE[lock]


def _select(contest, lock="", **kw):
    path, _ = _step1(lock)
    kw.setdefault("n_sims", 1500)
    kw.setdefault("field_n", 1500)
    kw.setdefault("contest_size", 1500)
    return sss.run("dk", SLATE, path, contest=contest, workers=1, seed=7, **kw)


def test_se_and_3max_legal_and_shape():
    for contest, n in (("se", 1), ("3max", 3)):
        res = _select(contest)
        m = res["meta"]
        assert m["status"] == "ok", m["fail_reasons"]
        assert res["validation_failures"] == [] and len(res["picks"]) == n
        lu = res["lineups"]
        assert len(lu) == 6 * n and lu["lineup_id"].nunique() == n
        assert m["format"] == "showdown" and m["roster_size"] == 6
        for lid, g in lu.groupby("lineup_id"):
            assert g["roster_slot"].iat[0] == "CPT" and (g["roster_role"].iloc[0] == "CPT")
            assert (g["roster_role"] == "CPT").sum() == 1 and (g["roster_role"] == "FLEX").sum() == 5
            assert g["player_id"].is_unique, "a player must never appear on two rows of one lineup"
            assert g["salary"].sum() <= 50000 and g["team"].nunique() == 2
            opt.validate_showdown_lineup(g.reset_index(drop=True), "dk")
            # CPT site_player_id is the CPT row's id (not the FLEX row's)
            fp = scs.load_pool("dk", SLATE)
            cpt = g.iloc[0]
            want = fp[(fp["player_id"] == cpt["player_id"]) & (fp["roster_role"] == "CPT")]["site_player_id"].iat[0]
            assert str(cpt["site_player_id"]).split(".")[0] == str(want).split(".")[0]
        assert m["contest"] == contest and "sd_rules" in m and m["sd_rules"].get("require_cpt_qb") is True
        assert len(m["waived_checks"]) >= 3 and any("0.33x" in w for w in m["waived_checks"])
        assert any("waived by greg 2026-12-10" in w.lower() for w in m["waived_checks"])


def test_default_contest_sizes():
    path, _ = _step1()
    for contest, size in (("se", 6000), ("3max", 9000)):
        res = sss.run("dk", SLATE, path, contest=contest, n_sims=300, workers=1, seed=7)
        m = res["meta"]
        assert m["contest_size"] == size and m["contest_size_source"] == "default" and m["field_n"] == size
        assert m["field_summary"]["n_lineups"] == size
    res = sss.run("dk", SLATE, path, contest="se", n_sims=300, workers=1, seed=7, contest_size=2400)
    assert res["meta"]["contest_size"] == 2400 and res["meta"]["contest_size_source"] == "cli"


def test_refuses_20max_150max_cash_fd_classic():
    path, _ = _step1()
    for c, needle in (("20max", "SE and 3-max only"), ("150max", "SE and 3-max only"), ("cash", "cash contests are refused"),
                      ("bogus", "must be one of")):
        try:
            sss.run("dk", SLATE, path, contest=c, n_sims=100, workers=1)
        except SystemExit as e:
            assert needle in str(e), (c, str(e))
        else:
            raise AssertionError(f"{c} must be refused")
    for site, slate, needle in (("fd", SLATE, "DraftKings only"), ("dk", "dk_classic_wk12_main_26Nov2026", "not a DK Showdown")):
        try:
            sss.run(site, slate, path, contest="se", n_sims=100, workers=1)
        except SystemExit as e:
            assert needle in str(e), (site, str(e))
        else:
            raise AssertionError(f"{site}/{slate} must be refused")
    try:
        sss.main(["--slate-id", SLATE, "--candidates", str(path), "--contest", "20max", "--out-dir",
                  tempfile.gettempdir() + "/sdsel_x"])
    except SystemExit as e:
        assert "SE and 3-max only" in str(e)
    else:
        raise AssertionError("main must refuse 20max")


def test_candidate_meta_checks():
    path, res = _step1()
    fp = scs.load_pool("dk", SLATE)
    d = Path(tempfile.mkdtemp(prefix="sdsel_bad_"))
    cp = d / path.name
    cp.write_bytes(path.read_bytes())
    for mutate, needle in ((None, "step-1 meta not found"),
                           (lambda m: m.update(status="fail", fail_reasons=["x"]), "status"),
                           (lambda m: m.update(format="classic"), "not a Showdown pool"),
                           (lambda m: m.update(slate_id="other"), "is for slate")):
        mp = d / f"sim_candidates_meta_{TAG}.json"
        if mutate is None:
            if mp.exists():
                mp.unlink()
        else:
            m = dict(res["meta"])
            mutate(m)
            mp.write_text(json.dumps(m, default=str))
        try:
            sss.load_candidates_sd(cp, fp, slate_id=SLATE)
        except SystemExit as e:
            assert needle in str(e), (needle, str(e))
        else:
            raise AssertionError(f"{needle} must be refused")


def test_incidence_is_row_space_6_rows():
    path, _ = _step1()
    fp = scs.load_pool("dk", SLATE)
    cands, inc, _ = sss.load_candidates_sd(path, fp, slate_id=SLATE)
    assert inc.shape == (len(cands), len(fp)) and (inc.sum(axis=1) == 6).all()
    role = fp["roster_role"].to_numpy()
    assert ((inc * (role == "CPT")).sum(axis=1) == 1).all() and ((inc * (role == "FLEX")).sum(axis=1) == 5).all()
    # a CPT-X candidate and a FLEX-X candidate are different incidence rows even with the same player set
    pid = fp["player_id"].to_numpy()
    for r in range(len(cands)):
        assert len(set(pid[inc[r] > 0])) == 6, "a player appears on two rows of one candidate"


def test_locked_cpt_survives_selection():
    res = _select("3max", lock=f"{JEFF}:CPT")
    assert res["meta"]["status"] == "ok", res["meta"]["fail_reasons"]
    lu = res["lineups"]
    assert (lu[lu["roster_slot"] == "CPT"]["player_id"] == JEFF).all()
    # a pick that dropped the lock must be reported by the legality check
    fp = scs.load_pool("dk", SLATE)
    rules = res["meta"]["sd_rules"]
    bad = [fp[fp["player_id"].isin(res["cands"]["player_ids"].iat[0].split("|"))][opt.ROW_KEY_COL].tolist()[:6]]
    fails = sss.validate_picks_sd(bad, fp, rules, 5)
    assert fails, "an arbitrary 6-row set must fail legality"


def test_validate_min_salary_min_projection():
    res = _select("3max")
    fp = scs.load_pool("dk", SLATE)
    rules = dict(res["meta"]["sd_rules"])
    # the actual picked row keys
    pk = res["scores"].set_index("cand_id").loc[res["picks"]["cand_id"], "row_keys"].str.split("|").tolist()
    pdx = fp.set_index(opt.ROW_KEY_COL)
    sal = [int(pdx.loc[k, "salary"].sum()) for k in pk]
    assert sss.validate_picks_sd(pk, fp, {**rules, "min_salary": min(sal)}, 5) == []
    f = sss.validate_picks_sd(pk, fp, {**rules, "min_salary": max(sal) + 1}, 5)
    assert f and all("below min salary" in x[1] for x in f), f
    lo = min(float(pdx.loc[k, "final_projection"].min()) for k in pk)
    assert sss.validate_picks_sd(pk, fp, {**rules, "min_projection": lo}, 5) == []
    f2 = sss.validate_picks_sd(pk, fp, {**rules, "min_projection": lo + 0.01}, 5)
    assert f2 and all("below min projection" in x[1] for x in f2), f2


def test_extra_lineups_baseline_and_dedupe():
    path, res1 = _step1()
    fp = scs.load_pool("dk", SLATE)
    mean = res1["cands"][res1["cands"]["cand_id"] == "MEAN"]["row_keys"].iat[0].split("|")
    other = res1["cands"]["row_keys"].iat[len(res1["cands"]) // 2].split("|")
    rows = []
    for lid, keys in (("a", mean), ("b", other)):
        for k in keys:
            p, r = k.split("::")
            rows.append(dict(lineup_id=lid, player_id=p, roster_role=r))
    ex = Path(tempfile.mkdtemp(prefix="sdsel_ex_")) / "extra.csv"
    pd.DataFrame(rows).to_csv(ex, index=False)
    cands, inc, _ = sss.load_candidates_sd(path, fp, ex, slate_id=SLATE)
    # both lineups already exist in the pool -> both dropped as duplicates
    assert cands.attrs["n_extra_duplicates_dropped"] == 2 and (cands["source"] == "sim").all()


def test_extra_lineups_without_roster_role_ignored():
    path, _ = _step1()
    fp = scs.load_pool("dk", SLATE)
    ex = Path(tempfile.mkdtemp(prefix="sdsel_ex2_")) / "extra.csv"
    pd.DataFrame([dict(lineup_id="a", player_id="x", roster_slot="QB")]).to_csv(ex, index=False)
    cands, inc, _ = sss.load_candidates_sd(path, fp, ex, slate_id=SLATE)
    assert (cands["source"] == "sim").all() and cands.attrs["n_extra_duplicates_dropped"] == 0


def test_write_and_export_roundtrip():
    path, _ = _step1()
    out = Path(tempfile.mkdtemp(prefix="sdsel_out_"))
    rc = sss.main(["--slate-id", SLATE, "--candidates", str(path), "--contest", "se", "--contest-size", "1500",
                   "--n-sims", "800", "--workers", "1", "--out-dir", str(out)])
    assert rc == 0
    tag = f"{TAG}_se"
    for f in (f"sim_selection_meta_{tag}.json", f"sim_lineups_{tag}.csv", f"sim_selection_scores_{tag}.csv",
              f"sim_player_readout_{tag}.csv"):
        assert (out / f).exists(), f
    lin = pd.read_csv(out / f"sim_lineups_{tag}.csv", dtype={"player_id": str})
    assert len(lin) == 6 and "roster_role" in lin.columns
    ro = pd.read_csv(out / f"sim_player_readout_{tag}.csv")
    assert {"row_key", "roster_role"} <= set(ro.columns) and ro["row_key"].is_unique


def test_f8_functional_parity_with_classic():
    """F8 (addendum 2026-12-10): status ok, pick count, 3-max distinct/overlap/legal, MEAN + >1 sim candidate. No outcome bar."""
    fp = scs.load_pool("dk", SLATE)
    for contest, n in (("se", 1), ("3max", 3)):
        res = _select(contest)
        m, picks, sc = res["meta"], res["picks"], res["scores"]
        assert m["status"] == "ok", m["fail_reasons"]
        assert len(picks) == n == m["n_pick"], (len(picks), n)
        keys = [sc["row_keys"].iat[int(r)].split("|") for r in picks["row"]]
        assert len({tuple(sorted(k)) for k in keys}) == n, "picks must be distinct"
        pids = [set(x.split("::")[0] for x in k) for k in keys]
        for i in range(n):
            for j in range(i):
                assert len(pids[i] & pids[j]) <= m["max_shared"]
        assert sss.validate_picks_sd(keys, fp, m["sd_rules"], m["max_shared"]) == [], "P3 legality"
        ids = list(sc["cand_id"])
        n_mean = sum(1 for c in ids if c == "MEAN")
        n_sim = sum(1 for c in ids if c != "MEAN" and not str(c).startswith("X_"))
        assert n_mean == 1 and n_sim > 1, (n_mean, n_sim)
        print(f"F8 {contest}: status={m['status']} picks={len(picks)}/{n} distinct=True max_shared<={m['max_shared']} "
              f"legal=True candidates={len(ids)} (MEAN={n_mean}, sim={n_sim}) n_candidates_by_source={m['n_candidates']}")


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
