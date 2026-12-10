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
let pass = 0;
for (const [n, r] of checks) { console.log((r ? "PASS " : "FAIL ") + n); if (r) pass++; }
console.log(`${pass}/${checks.length} passed (pattern ${m[1]})`);
process.exit(pass === checks.length ? 0 : 1);
