"""
Tests for sim_ui_export.py (front-end adapter). Plain-script runner: venv/Scripts/python.exe scripts/test_sim_ui_export.py
"""
import json
import sys
import tempfile
import traceback
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sim_select  # noqa: E402
import sim_ui_export as ex  # noqa: E402

REAL_COLS = ["lineup_id", "roster_slot", "player_id", "player_name", "position", "team", "salary", "projection",
             "value", "opponent", "site_player_id"]
SLOTS = ["QB", "RB", "RB", "WR", "WR", "WR", "TE", "FLEX", "DST"]


def _fixture(d, tag="dk_s_20max", n_pick=3, salary=5500, status="ok"):
    rows = []
    for L in range(1, n_pick + 1):
        for i, s in enumerate(SLOTS):
            rows.append(dict(lineup_id=L, roster_slot=s, player_id=f"p{L}{i}", player_name=f"N{L}{i}", position=s,
                             team="AAA", salary=salary, projection=20.0 + i, opponent="BBB", site_player_id=str(1000 + i),
                             sigma=5.0, final_projection=20.0 + i, pick_rank=L, cand_id=f"C{L}", top1_pct=2.0,
                             eq1_pct=1.5, dup_exp=0.1))
    pd.DataFrame(rows).drop(columns=["value"], errors="ignore").to_csv(Path(d) / f"sim_lineups_{tag}.csv", index=False)
    pd.DataFrame([dict(player_id="p11", player_name="N11", leverage_pp=1.0)]).to_csv(
        Path(d) / f"sim_player_readout_{tag}.csv", index=False)
    meta = dict(status=status, fail_reasons=["boom"] if status == "fail" else [], assumptions=["a1", "a2"],
                contest="20max")
    (Path(d) / f"sim_selection_meta_{tag}.json").write_text(json.dumps(meta))
    return tag


def test_contract():
    with tempfile.TemporaryDirectory() as t:
        out, dest = Path(t) / "o", Path(t) / "d"
        out.mkdir()
        tag = _fixture(out)
        p = ex.export(out, tag, "rid1", dest)
        df = pd.read_csv(p["csv"])
        assert list(df.columns[:len(REAL_COLS)]) == REAL_COLS, list(df.columns)
        assert len(df) == 27 and df.groupby("lineup_id")["salary"].sum().max() <= 50000
        assert abs(df["value"].iat[0] - round(df["projection"].iat[0] / 5.5, 2)) < 1e-9
        assert {"pick_rank", "top1_pct", "eq1_pct", "dup_exp", "cand_id"} <= set(df.columns)
        m = json.loads(p["meta"].read_text())
        assert m["caveat"] == "Unproven against real contests" and m["waived_checks"] == sim_select.WAIVED_CHECKS
        assert m["assumptions"] == ["a1", "a2"] and m["request_id"] == "rid1"
        assert p["readout"].exists()


def test_fail_writes_only_error():
    with tempfile.TemporaryDirectory() as t:
        out, dest = Path(t) / "o", Path(t) / "d"
        out.mkdir()
        tag = _fixture(out, status="fail")
        p = ex.export(out, tag, "rid2", dest)
        assert list(p) == ["error"] and "boom" in p["error"].read_text()
        assert sorted(x.name for x in dest.iterdir()) == ["rid2.error.txt"]


def test_missing_meta_and_overcap():
    with tempfile.TemporaryDirectory() as t:
        out, dest = Path(t) / "o", Path(t) / "d"
        out.mkdir()
        p = ex.export(out, "nope", "rid3", dest)
        assert "error" in p
        tag = _fixture(out, salary=6000)  # 54,000 per lineup
        p = ex.export(out, tag, "rid4", dest)
        assert "error" in p and "cap" in p["error"].read_text()
        assert not (dest / "rid4.csv").exists()


def test_fallback_meta_passthrough():
    with tempfile.TemporaryDirectory() as t:
        out, dest = Path(t) / "o", Path(t) / "d"
        out.mkdir()
        tag = _fixture(out)
        mp = out / f"sim_selection_meta_{tag}.json"
        m = json.loads(mp.read_text())
        ff = dict(fired=True, iteration=3, best_iteration=1, accepted_at_stop=1500, message="stopped early")
        m["field_fallback"], m["warnings"] = ff, ["stopped early"]
        mp.write_text(json.dumps(m))
        p = ex.export(out, tag, "rid5", dest)
        um = json.loads((dest / "rid5.meta.json").read_text())
        assert um["field_fallback"] == ff and um["warnings"] == ["stopped early"]
        assert p["csv"].exists()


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
