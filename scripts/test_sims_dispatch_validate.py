"""Checks the lock/exclude id pattern in run_sims_dispatch.yml accepts long real-looking lists."""
import re, sys, pathlib

yml = pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/run_sims_dispatch.yml"
m = re.search(r're\.fullmatch\(r"(\[A-Za-z0-9_\.,:-\]\{1,\d+\})", v\)', yml.read_text(encoding="utf-8"))
assert m, "ids() pattern not found in workflow"
pat = re.compile(m.group(1))
ok = lambda v: bool(pat.fullmatch(v))

ids = [f"00-{39139 + i:07d}" for i in range(560)] + [f"DST_T{i:02d}" for i in range(40)]
long_list = ",".join(ids)
checks = [
    ("600 real-looking ids pass", ok(long_list) and len(long_list) > 5000),
    ("space fails", not ok("00-0039139, 00-0039140")),
    ("semicolon fails", not ok("00-0039139;00-0039140")),
    ("dollar fails", not ok("00-0039139$(x)")),
    ("11000 chars fails", not ok("a" * 11000)),
    ("10000 chars passes", ok("a" * 10000)),
]

# Behavioral: replay the ids() error branch from the workflow text.
src = yml.read_text(encoding="utf-8")
assert 'bad(f"{k} list too long ({len(v)} chars, max 10000)")' in src, "too-long message missing"
assert "character {m.group(0)!r} not allowed" in src, "bad-char message missing"
def msg(k, v):
    if re.fullmatch(r"[A-Za-z0-9_.,:-]{1,10000}", v): return None
    if len(v) > 10000: return f"{k} list too long ({len(v)} chars, max 10000)"
    m = re.search(r"[^A-Za-z0-9_.,:-]", v)
    return f"invalid {k}: character {m.group(0)!r} not allowed" if m else f"invalid {k}"
checks += [
    ("6774-char list passes", msg("exclude", "a" * 6774) is None),
    ("11000 chars -> too long", "too long (11000 chars, max 10000)" in (msg("exclude", "a" * 11000) or "")),
    ("space -> bad character", "character ' ' not allowed" in (msg("exclude", "a, b") or "")),
]

# ---------------------------------------------------------------------------------------------------------------------
# Showdown extension (B9): replay the workflow's REAL validate heredoc (extracted from the yml text) with synthetic events.
# ---------------------------------------------------------------------------------------------------------------------
import hashlib, json, os, shutil, subprocess, textwrap

_hd = re.search(r"python3 - <<'PYEOF' >> \"\$GITHUB_OUTPUT\"\n(.*?)\n\s*PYEOF\n", src, re.S)
assert _hd, "validate heredoc not found"
_code = textwrap.dedent(_hd.group(1))


def _validate(event):
    env = dict(os.environ, EVENT_JSON=json.dumps(event), RUN_ID="42")
    r = subprocess.run([sys.executable, "-c", _code], env=env, capture_output=True, text=True)
    out = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    return r.returncode, out


def _rd(slate, contest="se", site="dk", **params):
    return {"client_payload": {"request_id": "rid1", "site": site, "slate_id": slate,
                                "params": dict(contest=contest, **params)}}


SD_SLATE = "dk_showdown_wk14_MIN_NE_10Dec2026"
CL_SLATE = "dk_classic_wk14_main_13Dec2026"
GOOD_SD = dict(sd_require_cpt_qb="true", sd_cheap_tier_penalty="1.0", sd_stack_cap="2", sd_stack_cap_penalty="0.0",
               sd_qb_partner_bonus="0.75", sd_exclude_cpt_positions="DST", sd_k_cpt_penalty="1.0",
               sd_heavy_side_cpt_penalty="1.25", sd_cheap_tier_range="600:1000", sd_allow_skill_vs_opp_dst="false")

rc, o = _validate(_rd(CL_SLATE, "20max", stack_size="1", seed="7", lock="a", exclude="b"))
checks.append(("classic input still validates, format=classic", rc == 0 and o.get("format") == "classic" and o.get("sd") == ""))
_want = hashlib.sha256(json.dumps(["1", "7", "a", "b"]).encode()).hexdigest()[:16]
checks.append(("classic pkey formula unchanged", o.get("pkey") == _want))
rc, o2 = _validate(_rd(CL_SLATE, "20max", stack_size="1", seed="7", lock="a", exclude="b", sd_stack_cap="2"))
checks.append(("classic ignores sd_* keys (same pkey)", rc == 0 and o2.get("pkey") == _want and o2.get("sd") == ""))
rc, o = _validate(_rd(CL_SLATE, "20max", site="zz"))
checks.append(("unknown site rejected", rc == 1 and "site must be dk or fd" in o.get("error_msg", "")))
rc, o = _validate(_rd("fd_classic_wk14_main_13Dec2026", "20max", site="fd"))
checks.append(("FD classic 20max accepted, site=fd, isolated pkey", rc == 0 and o.get("site") == "fd" and o.get("pkey") not in (None, "", _want)))
rc, o = _validate(_rd("fd_classic_wk14_main_13Dec2026", "3x", site="fd"))
checks.append(("FD multiplier rejected", rc == 1 and "FanDuel sims support se, 3max and 20max only" in o.get("error_msg", "")))
rc, o = _validate(_rd("fd_classic_wk14_main_13Dec2026", "se", site="fd", min_salary="60001"))
checks.append(("FD min_salary above 60000 rejected", rc == 1 and "cannot exceed 60000" in o.get("error_msg", "")))
rc, o = _validate(_rd("fd_classic_wk14_main_13Dec2026", "se", site="fd", min_salary="59500"))
checks.append(("FD min_salary 59500 accepted", rc == 0))
rc, o = _validate(_rd(CL_SLATE, "10max"))
checks.append(("classic bad contest rejected", rc == 1 and "contest must be 3max, 20max, se, 3x, 5x, or 10x." in o.get("error_msg", "")))

# multiplier / GPP scoring keys (classic)
rc, o = _validate(_rd(CL_SLATE, "5x", stack_size="1", seed="7", lock="a", exclude="b", target_pct="0.175"))
checks.append(("classic 5x accepted, target_pct passed, default-stack pkey unchanged", rc == 0 and o.get("contest") == "5x" and o.get("target_pct") == "0.175" and o.get("pkey") == _want))
rc, o = _validate(_rd(CL_SLATE, "3x", stack_size="1", seed="7", lock="a", exclude="b", stack_mode="none"))
checks.append(("classic stack_mode=none changes pkey (unstacked candidates)", rc == 0 and o.get("stack_mode") == "none" and o.get("pkey") != _want))
rc, o = _validate(_rd(CL_SLATE, "se", score_mode="payout"))
checks.append(("classic score_mode=payout passed", rc == 0 and o.get("score_mode") == "payout"))
rc, o = _validate(_rd(CL_SLATE, "se", score_mode="bogus"))
checks.append(("classic bad score_mode rejected", rc == 1))
rc, o = _validate(_rd("dk_showdown_wk14_MIN_NE_10Dec2026", "5x"))
checks.append(("showdown multiplier rejected", rc == 1 and "Showdown sims support se and 3max only." in o.get("error_msg", "")))

rc, o = _validate(_rd(SD_SLATE, "se", **GOOD_SD))
checks.append(("showdown good input ok, format=showdown", rc == 0 and o.get("format") == "showdown" and o.get("contest") == "se"))
checks.append(("showdown sd canonical string sorted k=v;k=v", o.get("sd", "").startswith("allow_skill_vs_opp_dst=false;cheap_tier_penalty=1.0;")
               and o["sd"].count(";") == 9))
rc, o3 = _validate(_rd(SD_SLATE, "3max", **GOOD_SD))
checks.append(("showdown 3max ok", rc == 0 and o3.get("contest") == "3max"))
_h = hashlib.sha256(json.dumps(["showdown", o["sd"], "", "", ""]).encode()).hexdigest()[:16]
checks.append(("showdown pkey hashes [showdown, sd, seed, lock, exclude]", o.get("pkey") == _h))
rc, o4 = _validate(_rd(SD_SLATE, "se", **dict(GOOD_SD, sd_k_cpt_penalty="2.0")))
checks.append(("showdown pkey changes with sd", rc == 0 and o4.get("pkey") != o.get("pkey")))
_opts_sd = ";".join("sd_" + kv for kv in o["sd"].split(";"))
rc, o5 = _validate({"inputs": dict(slate_id=SD_SLATE, contest="se", opts=_opts_sd)})
checks.append(("showdown workflow_dispatch opts (sd_ keys) round-trips", rc == 0 and o5.get("sd") == o["sd"] and o5.get("pkey") == o.get("pkey")))
rc, o6 = _validate(_rd(SD_SLATE, "se"))
checks.append(("showdown with no sd rules ok (script defaults)", rc == 0 and o6.get("sd") == ""))

for contest in ("20max", "150max", "cash"):
    rc, o7 = _validate(_rd(SD_SLATE, contest))
    checks.append((f"showdown {contest} rejected", rc == 1 and o7.get("error_msg", "")))
rc, o7 = _validate(_rd(SD_SLATE, "20max"))
checks.append(("showdown 20max message", "Showdown sims support se and 3max only." in o7.get("error_msg", "")))
rc, o7 = _validate(_rd(SD_SLATE, "se", stack_size="1"))
checks.append(("showdown + stack_size rejected", rc == 1 and "stack size does not apply to Showdown" in o7.get("error_msg", "")))
rc, o7 = _validate(_rd(SD_SLATE, "se", site="fd"))
checks.append(("showdown + FD rejected", rc == 1 and "Showdown sims are DraftKings only" in o7.get("error_msg", "")))
rc, o7 = _validate(_rd("dk_showdown_" + "x" * 60, "se"))
checks.append(("showdown over-long slate id rejected", rc == 1))
rc, o7 = _validate(_rd(SD_SLATE, "se", lock="00-0036322:CPT", exclude="00-0036322:FLEX"))
checks.append(("showdown role-suffixed lock/exclude pass the unchanged ids() pattern", rc == 0 and o7.get("lock") == "00-0036322:CPT"))
rc, o7 = _validate(_rd(SD_SLATE, "se", lock="a b"))
checks.append(("showdown lock still uses the honest bad-character message", rc == 1 and "character ' ' not allowed" in o7.get("error_msg", "")))

# every sd rule: accepts a good value, rejects a bad one
_rules = [("require_cpt_qb", ["true", "false"], ["yes", "1", ""]),
          ("cheap_tier_penalty", ["0", "1.5", "12.345"], ["-1", "1.2345", "abc", "123"]),
          ("stack_cap_penalty", ["0", "0.75"], ["1e3", "x"]),
          ("qb_partner_bonus", ["0.75", "2"], ["-0.5", "100"]),
          ("k_cpt_penalty", ["1.0"], ["one"]),
          ("heavy_side_cpt_penalty", ["1.25"], ["1.25.1"]),
          ("stack_cap", ["0", "2", "5"], ["6", "-1", "10", "x"]),
          ("cheap_tier_range", ["600:1000", "0:99999"], ["1000:600", "600:600", "600-1000", "600:", "1:123456"]),
          ("exclude_cpt_positions", ["DST", "K,DST", "QB,RB,WR,TE,K,DST"], ["DEF", "DST,", "DST;K", "QB,RB,WR,TE,K,DST,QB"]),
          ("allow_skill_vs_opp_dst", ["true", "false"], ["maybe", "0"])]
for key, goods, bads in _rules:
    ok_good = all(_validate(_rd(SD_SLATE, "se", **{"sd_" + key: g}))[0] == 0 for g in goods)
    # an empty value is treated as "not sent" (script default), so it is only a reject case when non-empty
    ok_bad = all(_validate(_rd(SD_SLATE, "se", **{"sd_" + key: b}))[0] == (1 if b != "" else 0) for b in bads)
    checks.append((f"sd rule {key}: good accepted, bad rejected", ok_good and ok_bad))
rc, o7 = _validate({"inputs": dict(slate_id=SD_SLATE, contest="se", opts="bogus=1")})
checks.append(("unknown opts key rejected", rc == 1 and "unknown opts key" in o7.get("error_msg", "")))
rc, o7 = _validate({"inputs": dict(slate_id=SD_SLATE, contest="se", opts="sd_bogus=1")})
checks.append(("unknown sd_ opts key rejected (sd_bogus)", rc == 1 and "unknown sd rule" in o7.get("error_msg", "")))
rc, o7 = _validate({"inputs": dict(slate_id=CL_SLATE, contest="20max", opts="sd_bogus=1")})
checks.append(("unknown sd_ opts key rejected on classic too", rc == 1 and "unknown sd rule" in o7.get("error_msg", "")))

# ---- build-panel keys (n_lineups, max_exposure, uniqueness, min_salary, min_projection, allow_skill_vs_opp_dst) ----
_bk = [("n_lineups", ["1", "20", "99", "150"], ["0", "151", "abc", "-1", "1.5", "200"]),
       ("max_exposure", ["1", "50", "100"], ["0", "101", "x", "5.5"]),
       ("uniqueness", ["0", "1", "8"], ["9", "-1", "a"]),
       ("min_salary", ["0", "49000", "50000"], ["50001", "123456", "x", "-5"]),
       ("min_projection", ["0", "5", "12.5", "12.55"], ["12.555", "-1", "1000", "x"]),
       ("allow_skill_vs_opp_dst", ["true", "false"], ["maybe", "0"])]
for key, goods, bads in _bk:
    ok_good = all(_validate(_rd(CL_SLATE, "20max", **{key: g}))[0] == 0 for g in goods)
    ok_bad = all(_validate(_rd(CL_SLATE, "20max", **{key: b_}))[0] == 1 for b_ in bads)
    checks.append((f"classic build key {key}: good accepted, bad rejected", ok_good and ok_bad))
rc, o8 = _validate(_rd(SD_SLATE, "se", uniqueness="5"))
rc2, _o = _validate(_rd(SD_SLATE, "se", uniqueness="6"))
rc3, _o3 = _validate(_rd(CL_SLATE, "20max", uniqueness="8"))
checks.append(("uniqueness range: showdown 0-5, classic 0-8", rc == 0 and rc2 == 1 and rc3 == 0))
rc, o8 = _validate(_rd(CL_SLATE, "20max", n_lineups="20", max_exposure="100", uniqueness="1", min_salary="49000"))
checks.append(("classic screenshot state: outputs emitted", rc == 0 and o8.get("n_lineups") == "20" and o8.get("max_exposure") == "100"
               and o8.get("min_salary") == "49000" and o8.get("max_shared") == "8"))
rc, o8s = _validate(_rd(SD_SLATE, "se", n_lineups="20", uniqueness="1", min_salary="48500"))
checks.append(("showdown uniqueness 1 -> max_shared 5", rc == 0 and o8s.get("max_shared") == "5" and o8s.get("n_lineups") == "20"))
rc, o9 = _validate(_rd(CL_SLATE, "20max", stack_size="1", seed="7", lock="a", exclude="b", n_lineups="20", max_exposure="100", uniqueness="1"))
checks.append(("classic pkey unchanged by n_lineups/max_exposure/uniqueness (step-2-only keys)", o9.get("pkey") == _want))
rc, o9b = _validate(_rd(CL_SLATE, "20max", stack_size="1", seed="7", lock="a", exclude="b", min_salary="49000"))
_want2 = hashlib.sha256(json.dumps(["1", "7", "a", "b", "min_salary=49000"]).encode()).hexdigest()[:16]
checks.append(("classic pkey gains min_salary (step-1 key)", o9b.get("pkey") == _want2 and _want2 != _want))
rc, o9m = _validate(_rd(CL_SLATE, "20max", stack_size="1", seed="7", lock="a", exclude="b", min_salary="500"))
rc, o9n = _validate(_rd(CL_SLATE, "20max", stack_size="1", seed="7", lock="a", exclude="b", min_projection="500"))
checks.append(("classic pkey: min_salary=500 and min_projection=500 do not collide", o9m.get("pkey") and o9n.get("pkey") and o9m["pkey"] != o9n["pkey"]))
rc, o9c = _validate(_rd(CL_SLATE, "20max", stack_size="1", seed="7", lock="a", exclude="b", allow_skill_vs_opp_dst="true"))
checks.append(("classic pkey changes with allow_skill_vs_opp_dst=true", rc == 0 and o9c.get("pkey") not in (_want, _want2) and o9c.get("allow_dst") == "true"))
rc, o9d = _validate({"inputs": dict(slate_id=CL_SLATE, contest="20max", opts="n_lineups=20;min_salary=49000;uniqueness=1")})
checks.append(("workflow_dispatch opts carries classic build keys", rc == 0 and o9d.get("n_lineups") == "20" and o9d.get("min_salary") == "49000" and o9d.get("max_shared") == "8"))
rc, o9e = _validate({"inputs": dict(slate_id=CL_SLATE, contest="20max", opts="n_lineups=0")})
checks.append(("workflow_dispatch opts bad value rejected", rc == 1))
rc, o9f = _validate(_rd(SD_SLATE, "se", **GOOD_SD))
rc2, o9g = _validate(_rd(SD_SLATE, "se", min_salary="48500", **GOOD_SD))
checks.append(("showdown pkey changes with min_salary", rc == 0 and rc2 == 0 and o9f.get("pkey") != o9g.get("pkey")))
rc, o9h = _validate(_rd(CL_SLATE, "20max"))
checks.append(("blank build keys emit empty outputs (contest default pick count)", rc == 0 and o9h.get("n_lineups") == "" and o9h.get("max_shared") == ""))

# workflow hygiene
_runs = []
_in_run, _ind = False, 0
for ln in src.split("\n"):
    st = ln.strip()
    if _in_run:
        if st and (len(ln) - len(ln.lstrip())) <= _ind:
            _in_run = False
        else:
            _runs.append(ln)
            continue
    if st.startswith("run: |"):
        _in_run, _ind = True, len(ln) - len(ln.lstrip())
checks.append(("no ${{ }} expressions inside run: bodies", not any("${{" in ln for ln in _runs) and len(_runs) > 40))
checks.append(("workflow_dispatch has at most 10 inputs", len(re.findall(r"^      [a-z_]+:\n        description:", src, re.M)) <= 10))
checks.append(("showdown run branch calls the showdown scripts", "sim_candidates_showdown.py" in src and "sim_select_showdown.py" in src))
checks.append(("classic cache steps gated on format == classic", src.count("steps.in.outputs.format == 'classic'") == 2
               and src.count("steps.in.outputs.format == 'showdown'") == 2))
checks.append(("classic run commands still present verbatim", 'python3 scripts/sim_candidates.py "${a1[@]}" || exit 1' in src
               # Phase 3 (2026-12-21): step 2's silent `|| true` became real exit-code capture.
               and 'python3 scripts/sim_select.py "${a2[@]}" || S2_RC=$?' in src))
_al = shutil.which("actionlint")
if _al:
    _r = subprocess.run([_al, str(yml)], capture_output=True, text=True)
    checks.append(("actionlint clean", _r.returncode == 0))
else:
    print("NOTE: actionlint not installed; skipped")

checks = [(n_, bool(r_)) for n_, r_ in checks]

for name, r in checks:
    print(("PASS " if r else "FAIL ") + name)
print(f"{sum(r for _, r in checks)}/{len(checks)} passed (pattern {m.group(1)})")
sys.exit(0 if all(r for _, r in checks) else 1)
