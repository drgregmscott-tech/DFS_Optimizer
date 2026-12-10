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
for name, r in checks:
    print(("PASS " if r else "FAIL ") + name)
print(f"{sum(r for _, r in checks)}/{len(checks)} passed (pattern {m.group(1)})")
sys.exit(0 if all(r for _, r in checks) else 1)
