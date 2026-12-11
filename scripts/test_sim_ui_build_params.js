// N9: the Sim (GPP) build params the UI sends. Loads functions out of dfs_optimizer_frontend/index.html into a vm with a
// stubbed DOM and a stubbed fetch (no browser needed). Also proves the standard dispatch path is byte-identical to origin/main.
const fs = require("fs"), path = require("path"), vm = require("vm"), cp = require("child_process");
const file = path.join(__dirname, "../dfs_optimizer_frontend/index.html");
const cur = fs.readFileSync(file, "utf8").replace(/\r\n/g, "\n");
let base = null;
try {
  base = cp.execFileSync("git", ["show", "origin/main:dfs_optimizer_frontend/index.html"], { cwd: __dirname, encoding: "utf8", maxBuffer: 1 << 28 }).replace(/\r\n/g, "\n");
} catch (e) { /* no origin/main available: the byte-identical checks are skipped and reported */ }

function grab(src, name) { // text of `function name(...) { ... }` by brace matching
  const i = src.indexOf("function " + name + "(");
  if (i < 0) throw new Error("function not found: " + name);
  let d = 0, j = src.indexOf("{", i), k = j;
  for (; k < src.length; k++) { if (src[k] === "{") d++; else if (src[k] === "}") { d--; if (d === 0) break; } }
  return src.slice(i, k + 1);
}
const checks = [];
const ok = (n, r) => checks.push([n, !!r]);

function makeCtx(controls, opts) {
  const els = {};
  const el = (id) => els[id] || (els[id] = { value: "", checked: false, style: {}, disabled: false, textContent: "" });
  Object.entries(controls).forEach(([id, v]) => { const e = el(id); if (typeof v === "boolean") e.checked = v; else e.value = String(v); });
  const per = () => ({ dk: {}, fd: {} });
  const empty = () => new Proxy({}, { get: (t, k) => (k in t ? t[k] : undefined) });
  const state = { activeSite: "dk", locked: { dk: opts.locked || {}, fd: {} }, excluded: { dk: opts.excluded || {}, fd: {} },
                  pool: { dk: { players: opts.players || [] } }, thumbs: per(), stackTeamSelection: per(), stackGameSelection: per(),
                  playerExposure: per(), minTeamFloors: per(), maxTeamCaps: per(), maxGameCaps: per(), groupPlayers: per(), data: {} };
  const ctx = vm.createContext({ document: { getElementById: el }, state, console, Math, parseInt, parseFloat, isNaN, String, Object, JSON, Date,
    URLSearchParams, Number, Array, getClientId: () => "cid", poolIsShowdown: () => !!opts.showdown, setSolveStatus: () => {},
    escapeHtml: (x) => x, exKey: (x) => x, updateControlsVisibility: () => {}, SITE_CONFIG: { dk: { label: "DraftKings", cap: 50000 }, fd: { label: "FanDuel", cap: 60000 } } });
  return ctx;
}
const SCREENSHOT = { slateSelect: "x|dk_classic_wk14_main_13Dec2026", simContest: "20max", simContestSize: "", ctrlStackMode: "qb", ctrlStackSize: "1",
  ctrlNLineups: "20", ctrlMaxExposure: "100", ctrlUniqueness: "1", ctrlRandomization: "5", ctrlMinSalary: "49000", ctrlMinProjection: "0",
  ctrlLambda: "0", ctrlAllowSkillVsOppDst: false };
const SIMFNS = ["simIsShowdown", "isSimMultiplier", "buildSimParams", "buildSimSdParams", "buildSimBuildParams"];
function load(ctx, src) { SIMFNS.forEach((n) => vm.runInContext(grab(src, n), ctx)); }
function sim(controls, opts = {}) {
  const ctx = makeCtx({ ...SCREENSHOT, ...controls }, opts);
  load(ctx, cur);
  return vm.runInContext("buildSimParams()", ctx);
}

// screenshot state (Classic)
let p = sim({});
ok("screenshot: n_lineups=20", p.n_lineups === "20");
ok("screenshot: min_salary=49000", p.min_salary === "49000");
ok("screenshot: uniqueness=1", p.uniqueness === "1");
ok("screenshot: max_exposure=100 (percent)", p.max_exposure === "100");
ok("screenshot: min_projection 0 is not sent", p.min_projection === undefined);
ok("screenshot: skill-vs-DST unchecked sends false", p.allow_skill_vs_opp_dst === "false");
ok("screenshot: Randomization / Lambda / team caps are never sent",
   !("randomization" in p) && !("lambda" in p) && !("max_team_players" in p) && !("min_team_players" in p) && !Object.keys(p).some((k) => /rand|lambda|team/i.test(k)));
ok("screenshot: contest/stack/slate unchanged", p.contest === "20max" && p.stack_size === "1" && p.slate_id === "dk_classic_wk14_main_13Dec2026" && p.site === "dk");
ok("screenshot: no error flag", p.__sdError === undefined);
// blank # Lineups -> not sent
p = sim({ ctrlNLineups: "" });
ok("blank # Lineups is not sent (contest default)", p.n_lineups === undefined && p.__sdError === undefined);
// bounds and checkbox
ok("# Lineups 151 blocked", /# Lineups/.test(sim({ ctrlNLineups: "151" }).__sdError || ""));
ok("# Lineups 0 blocked", /# Lineups/.test(sim({ ctrlNLineups: "0" }).__sdError || ""));
ok("Classic uniqueness 9 blocked", /Uniqueness/.test(sim({ ctrlUniqueness: "9" }).__sdError || ""));
ok("Classic uniqueness 0 sent", sim({ ctrlUniqueness: "0" }).uniqueness === "0");
ok("min projection 7.5 sent, checked skill-vs-DST sent true", (() => { const q = sim({ ctrlMinProjection: "7.5", ctrlAllowSkillVsOppDst: true }); return q.min_projection === "7.5" && q.allow_skill_vs_opp_dst === "true"; })());
ok("max exposure 35 sent as 35", sim({ ctrlMaxExposure: "35" }).max_exposure === "35");
ok("min salary 0 not sent", sim({ ctrlMinSalary: "0" }).min_salary === undefined);

// Showdown
const SD = { slateSelect: "x|dk_showdown_wk14_MIN_NE_10Dec2026", simContest: "se", ctrlSdRequireCptQb: true, ctrlAllowSkillVsOppDst: false,
  ctrlSdCheapTierPenalty: "1", ctrlSdStackCapPenalty: "0", ctrlSdQbPartnerBonus: "0.75", ctrlSdKCptPenalty: "1", ctrlSdHeavySideCptPenalty: "1.25",
  ctrlSdStackCap: "2", ctrlSdCheapTierRange: "600:1000", ctrlSdExcludeCptPositions: "DST", ctrlMinSalary: "48500" };
p = sim(SD, { showdown: true });
ok("showdown: n_lineups=20, uniqueness=1, max_exposure=100, min_salary=48500", p.n_lineups === "20" && p.uniqueness === "1" && p.max_exposure === "100" && p.min_salary === "48500");
ok("showdown: sd_* rules still sent, no stack_size, no plain allow_skill key", p.sd_stack_cap === "2" && p.sd_allow_skill_vs_opp_dst === "false" && p.stack_size === undefined && p.allow_skill_vs_opp_dst === undefined);
ok("showdown uniqueness 6 blocked, 5 ok", /Uniqueness/.test(sim({ ...SD, ctrlUniqueness: "6" }, { showdown: true }).__sdError || "") && sim({ ...SD, ctrlUniqueness: "5" }, { showdown: true }).uniqueness === "5");

// GPP scoring vs multiplier params (Classic)
p = sim({ simScoreMode: "payout", simContestSize: "5000" });
ok("classic GPP: score_mode=payout and contest_size sent, no target_pct/stack_mode", p.score_mode === "payout" && p.contest_size === "5000" && p.target_pct === undefined && p.stack_mode === undefined);
p = sim({ simContest: "5x", simTargetPct: "17.5", simContestSize: "5000", simScoreMode: "payout" });
ok("classic 5x: target_pct=0.175, no score_mode/contest_size, stack_size still sent", p.contest === "5x" && p.target_pct === "0.175" && p.score_mode === undefined && p.contest_size === undefined && p.stack_size === "1");
p = sim({ simContest: "3x", ctrlStackMode: "none" });
ok("classic 3x with Stack Mode None: stack_mode=none, no stack_size, no target_pct when blank", p.stack_mode === "none" && p.stack_size === undefined && p.target_pct === undefined);
p = sim({ ...SD, simScoreMode: "payout", simContestSize: "500" }, { showdown: true });
ok("showdown: no score_mode/target_pct/stack_mode, contest_size still sent", p.score_mode === undefined && p.target_pct === undefined && p.stack_mode === undefined && p.contest_size === "500");

// Standard dispatch path: byte-identical to origin/main
if (base) {
  for (const fn of ["buildDispatchParams", "confirmWithRealSolver", "workerUrl"]) ok(`standard path: ${fn} source identical to origin/main`, grab(cur, fn) === grab(base, fn));
  const stdState = (showdown, locked) => ({ showdown, locked });
  const run = (src, controls, o) => {
    const ctx = makeCtx({ ...SCREENSHOT, ...controls }, o);
    vm.runInContext(grab(src, "buildDispatchParams"), ctx);
    return JSON.stringify(vm.runInContext("buildDispatchParams()", ctx));
  };
  const states = [["classic default", {}, {}],
                  ["classic with lock/exclude", { ctrlNLineups: "100", ctrlMaxExposure: "35", ctrlUniqueness: "3" }, { locked: { a1: true }, excluded: { b2: true } }],
                  ["showdown", SD, { showdown: true }]];
  for (const [name, c, o] of states) {
    let a, b;
    try { a = run(cur, c, o); b = run(base, c, o); } catch (e) { a = "ERR " + e.message; b = "ERR2"; console.log("  stub error:", e.message); }
    ok(`standard dispatch params byte-identical (${name})`, a === b && !a.startsWith("ERR"));
  }
} else {
  console.log("NOTE: origin/main not available; byte-identical standard-path checks skipped");
}

// fetch-stub: the dispatch URL a screenshot-state sim build would call
(async () => {
  const urls = [];
  const ctx = makeCtx({ ...SCREENSHOT, settingsWorkerUrl: "https://w.example", settingsWorkerToken: "t" }, {});
  ctx.fetch = (u) => { urls.push(u); return new Promise(() => {}); };
  ctx.simBlockedReason = () => ""; ctx.state.pollTimer = null;
  ["simIsShowdown", "isSimMultiplier", "buildSimParams", "buildSimSdParams", "buildSimBuildParams", "workerUrl", "confirmWithSims"].forEach((n) => vm.runInContext(grab(cur, n), ctx));
  vm.runInContext("confirmWithSims()", ctx);
  const u = new URL(urls[0]);
  ok("stubbed fetch URL: action=dispatch_sims with n_lineups=20 min_salary=49000 uniqueness=1 max_exposure=100",
     u.searchParams.get("action") === "dispatch_sims" && u.searchParams.get("n_lineups") === "20" && u.searchParams.get("min_salary") === "49000" &&
     u.searchParams.get("uniqueness") === "1" && u.searchParams.get("max_exposure") === "100" && !u.searchParams.has("randomization") && !u.searchParams.has("lambda"));
  let pass = 0;
  for (const [n, r] of checks) { console.log((r ? "PASS " : "FAIL ") + n); if (r) pass++; }
  console.log(`${pass}/${checks.length} passed`);
  process.exit(pass === checks.length ? 0 : 1);
})();
