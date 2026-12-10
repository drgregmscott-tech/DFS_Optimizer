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
rc, o = _validate(_rd(CL_SLATE, "20max", site="fd"))
checks.append(("classic non-dk site message unchanged", rc == 1 and "Sim builds are DraftKings classic only (site must be dk)." in
               subprocess.run([sys.executable, "-c", _code], env=dict(os.environ, EVENT_JSON=json.dumps(_rd(CL_SLATE, "20max", site="fd")), RUN_ID="42"), capture_output=True, text=True).stdout))
rc, o = _validate(_rd(CL_SLATE, "10max"))
checks.append(("classic bad contest rejected", rc == 1 and "contest must be 3max, 20max or se." in o.get("error_msg", "")))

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
rc, o5 = _validate({"inputs": dict(slate_id=SD_SLATE, contest="se", sd=o["sd"])})
checks.append(("showdown workflow_dispatch sd string round-trips", rc == 0 and o5.get("sd") == o["sd"] and o5.get("pkey") == o.get("pkey")))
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
checks.append(("showdown + FD rejected (no ownership)", rc == 1 and "FanDuel has no ownership data" in o7.get("error_msg", "")))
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
rc, o7 = _validate({"inputs": dict(slate_id=SD_SLATE, contest="se", sd="bogus=1")})
checks.append(("unknown sd key rejected", rc == 1 and "unknown sd rule" in o7.get("error_msg", "")))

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
               and 'python3 scripts/sim_select.py "${a2[@]}" || true' in src))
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
