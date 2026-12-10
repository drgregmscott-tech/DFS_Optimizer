// Checks the Worker's lock/exclude regex (extracted from optimizer_api.js) on long id lists.
const fs = require("fs"), path = require("path");
const src = fs.readFileSync(path.join(__dirname, "../cloudflare_worker/optimizer_api/optimizer_api.js"), "utf8");
const m = src.match(/exclude: (\/\^\[A-Za-z0-9_\.,:-\]\{1,\d+\}\$\/)/);
if (!m) { console.error("exclude pattern not found"); process.exit(2); }
const re = new RegExp(m[1].slice(1, -1));
const ids = [];
for (let i = 0; i < 560; i++) ids.push("00-" + String(39139 + i).padStart(7, "0"));
for (let i = 0; i < 40; i++) ids.push("DST_T" + String(i).padStart(2, "0"));
const checks = [
  ["600 real-looking ids pass", re.test(ids.join(",")) && ids.join(",").length > 5000],
  ["space fails", !re.test("00-0039139, 00-0039140")],
  ["semicolon fails", !re.test("00-0039139;00-0039140")],
  ["dollar fails", !re.test("00-0039139$(x)")],
  ["11000 chars fails", !re.test("a".repeat(11000))],
  ["10000 chars passes", re.test("a".repeat(10000))],
];

// Behavioral: run the Worker's real error-branch code on sample values.
const bm = src.match(/if \(!simPatterns\[key\]\.test\(v\)\) \{\r?\n([\s\S]*?)\r?\n      \}\r?\n      params\[key\] = v;/);
if (!bm) { console.error("error branch not found"); process.exit(2); }
const run = new Function("key", "v", "json", bm[1]);
const J = (b, st) => b.error;
const msgOf = (key, v) => run(key, v, J);
const realList = ids.join(",");
const m1 = msgOf("exclude", "a".repeat(11000));
const m2 = msgOf("exclude", "00-0039139, 00-0039140");
const m3 = msgOf("lock", "a".repeat(10001));
checks.push(["too-long exclude message", /too long \(11000 chars, max 10000\)/.test(m1) && !/only letters/.test(m1)]);
checks.push(["bad-char exclude message names the space", /character " " not allowed/.test(m2)]);
checks.push(["too-long lock message", /^lock list too long \(10001 chars/.test(m3)]);
checks.push(["6774-char real-style list passes regex", (() => { const l = realList.padEnd(6774, "x"); return l.length === 6774 && re.test(l); })()]);
checks.push(["ping carries build marker", /action === "ping"\) return json\(\{ ok: true, build: "sims-showdown-v1" \}\)/.test(src)]);
let pass = 0;
for (const [n, r] of checks) { console.log((r ? "PASS " : "FAIL ") + n); if (r) pass++; }
console.log(`${pass}/${checks.length} passed (pattern ${m[1]})`);
process.exit(pass === checks.length ? 0 : 1);
