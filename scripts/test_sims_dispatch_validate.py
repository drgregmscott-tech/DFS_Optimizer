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
for name, r in checks:
    print(("PASS " if r else "FAIL ") + name)
print(f"{sum(r for _, r in checks)}/{len(checks)} passed (pattern {m.group(1)})")
sys.exit(0 if all(r for _, r in checks) else 1)
