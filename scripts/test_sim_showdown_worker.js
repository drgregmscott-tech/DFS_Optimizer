// Drives the Worker's Showdown sim dispatch (handleDispatchSims -> handleDispatchSimsShowdown) with a stubbed fetch.
// The Worker is an ES module, so the source is loaded into a vm context with "export default" turned into an assignment.
const fs = require("fs"), path = require("path"), vm = require("vm");
const src = fs.readFileSync(path.join(__dirname, "../cloudflare_worker/optimizer_api/optimizer_api.js"), "utf8");
const code = src.replace("export default", "globalThis.__worker =");
let calls = [];
let ghStatus = 204;
const ctx = vm.createContext({
  Response, URL, URLSearchParams, crypto, console, TextEncoder, JSON,
  fetch: async (u, init) => { calls.push({ u, init }); return { status: ghStatus, text: async () => "stub-body" }; },
});
vm.runInContext(code, ctx);
const worker = ctx.__worker;
const ENV = { GH_DISPATCH_TOKEN: "t", GITHUB_OWNER: "o", GITHUB_REPO: "r", API_TOKEN: "x" };
const SD = "dk_showdown_wk14_MIN_NE_10Dec2026";

async function call(params, env = ENV) {
  calls = [];
  const url = new URL("https://w.example/?" + new URLSearchParams({ action: "dispatch_sims", ...params }).toString());
  const resp = await vm.runInContext("handleDispatchSims", ctx)(url, env);
  return { status: resp.status, body: await resp.json(), calls: calls.slice() };
}
const base = { site: "dk", slate_id: SD, contest: "se" };
const checks = [];
const ok = (n, r) => checks.push([n, !!r]);

(async () => {
  let r = await call(base);
  ok("good showdown input dispatches (200)", r.status === 200 && r.body.request_id && r.calls.length === 1);
  const sent = JSON.parse(r.calls[0].init.body);
  ok("event type run_sims_request", sent.event_type === "run_sims_request");
  ok("params.format = showdown", sent.client_payload.params.format === "showdown" && sent.client_payload.slate_id === SD);
  ok("contest forwarded", sent.client_payload.params.contest === "se");

  r = await call({ ...base, contest: "3max", lock: "00-0036322:CPT", exclude: "00-0036322:FLEX", contest_size: "4000", seed: "5",
                   sd_require_cpt_qb: "true", sd_stack_cap: "2", sd_cheap_tier_range: "600:1000", sd_exclude_cpt_positions: "DST,K",
                   sd_qb_partner_bonus: "0.75", sd_allow_skill_vs_opp_dst: "false" });
  const p = JSON.parse(r.calls[0].init.body).client_payload.params;
  ok("3max with locks, size, seed and sd_* all forwarded", r.status === 200 && p.contest === "3max" && p.lock === "00-0036322:CPT" &&
     p.exclude === "00-0036322:FLEX" && p.contest_size === "4000" && p.seed === "5" && p.sd_require_cpt_qb === "true" &&
     p.sd_stack_cap === "2" && p.sd_cheap_tier_range === "600:1000" && p.sd_exclude_cpt_positions === "DST,K" &&
     p.sd_qb_partner_bonus === "0.75" && p.sd_allow_skill_vs_opp_dst === "false");

  r = await call({ ...base, site: "fd" });
  ok("FD rejected 400 with ownership reason", r.status === 400 && /FanDuel has no ownership data/.test(r.body.error) && r.calls.length === 0);
  for (const c of ["20max", "150max", "cash", "bogus"]) {
    r = await call({ ...base, contest: c });
    ok(`contest ${c} rejected 400`, r.status === 400 && /se and 3max only/.test(r.body.error) && r.calls.length === 0);
  }
  r = await call({ ...base, stack_size: "1" });
  ok("stack_size rejected 400", r.status === 400 && /stack size does not apply to Showdown/.test(r.body.error) && r.calls.length === 0);
  r = await call({ ...base, stack_size: "" });
  ok("empty stack_size is ignored", r.status === 200);

  const bad = [["sd_require_cpt_qb", "yes"], ["sd_cheap_tier_penalty", "-1"], ["sd_stack_cap", "9"], ["sd_stack_cap_penalty", "1.2345"],
               ["sd_qb_partner_bonus", "abc"], ["sd_k_cpt_penalty", "100"], ["sd_heavy_side_cpt_penalty", "1e3"],
               ["sd_cheap_tier_range", "1000:600"], ["sd_cheap_tier_range", "600-1000"], ["sd_exclude_cpt_positions", "DEF"],
               ["sd_exclude_cpt_positions", "DST,"], ["sd_allow_skill_vs_opp_dst", "maybe"]];
  for (const [k, v] of bad) {
    r = await call({ ...base, [k]: v });
    ok(`bad ${k}=${v} rejected 400 naming the key`, r.status === 400 && r.body.error.includes(k) && r.calls.length === 0);
  }
  const good = [["sd_require_cpt_qb", "false"], ["sd_cheap_tier_penalty", "12.345"], ["sd_stack_cap", "0"], ["sd_stack_cap_penalty", "0"],
                ["sd_k_cpt_penalty", "1.0"], ["sd_heavy_side_cpt_penalty", "1.25"], ["sd_exclude_cpt_positions", "QB,RB,WR,TE,K,DST"]];
  for (const [k, v] of good) {
    r = await call({ ...base, [k]: v });
    ok(`good ${k}=${v} accepted`, r.status === 200);
  }

  r = await call({ ...base, lock: "a".repeat(10001) });
  ok("too-long lock message", r.status === 400 && /^lock list too long \(10001 chars/.test(r.body.error));
  r = await call({ ...base, exclude: "00-0039139, 00-0039140" });
  ok("bad-char exclude message names the space", r.status === 400 && /character " " not allowed/.test(r.body.error));
  r = await call({ ...base, exclude: "a".repeat(10000) });
  ok("10000-char exclude passes", r.status === 200);
  r = await call({ ...base, contest_size: "12x" });
  ok("bad contest_size rejected", r.status === 400 && /contest_size/.test(r.body.error));
  r = await call({ ...base, slate_id: "dk_showdown_" + "x".repeat(60) });
  ok("over-long showdown slate id rejected", r.status === 400);
  r = await call(base, { ...ENV, GH_DISPATCH_TOKEN: undefined });
  ok("missing secrets -> 500", r.status === 500);
  ghStatus = 422;
  r = await call(base);
  ok("GitHub failure -> 502", r.status === 502 && /GitHub dispatch failed \(status 422\)/.test(r.body.error));
  ghStatus = 204;

  // Classic slates still go through the classic handler, byte-for-byte same behavior
  r = await call({ site: "dk", slate_id: "dk_classic_wk14_main_13Dec2026", contest: "20max", stack_size: "1" });
  const pc = JSON.parse(r.calls[0].init.body).client_payload.params;
  ok("classic dispatch unchanged (stack_size forwarded, no format key)", r.status === 200 && pc.stack_size === "1" && pc.format === undefined);
  r = await call({ site: "dk", slate_id: "dk_classic_wk14_main_13Dec2026", contest: "10max" });
  ok("classic bad-contest message lists all six contests", r.status === 400 && r.body.error === "contest must be 3max, 20max, se, 3x, 5x, or 10x.");
  r = await call({ site: "fd", slate_id: "fd_classic_wk14_main_13Dec2026", contest: "se" });
  ok("FD multiplier rejected", (await call({ site: "fd", slate_id: "fd_classic_wk14_main_13Dec2026", contest: "3x" })).body.error.startsWith("FanDuel sims support GPP contests only"));
  ok("FD Showdown rejected", (await call({ site: "fd", slate_id: "fd_showdown_x", contest: "se" })).body.error.startsWith("FanDuel Showdown sims are not supported"));
  ok("unknown site rejected", (await call({ site: "zz", slate_id: "dk_classic_wk14_main_13Dec2026", contest: "se" })).status === 400);

  // ---- build-panel keys (n_lineups, max_exposure, uniqueness, min_salary, min_projection, allow_skill_vs_opp_dst) ----
  const CL = { site: "dk", slate_id: "dk_classic_wk14_main_13Dec2026", contest: "20max" };
  for (const [fmt, bs] of [["classic", CL], ["showdown", base]]) {
    for (const v of ["0", "151", "abc", "-1", "1.5", ""]) {
      r = await call({ ...bs, n_lineups: v });
      if (v === "") ok(`${fmt} blank n_lineups is ignored (contest default)`, r.status === 200 && JSON.parse(r.calls[0].init.body).client_payload.params.n_lineups === undefined);
      else ok(`${fmt} n_lineups=${v} rejected 400`, r.status === 400 && /n_lineups/.test(r.body.error) && r.calls.length === 0);
    }
    r = await call({ ...bs, n_lineups: "20" });
    ok(`${fmt} n_lineups=20 passes`, r.status === 200);
    for (const [k, bads, goods] of [["max_exposure", ["0", "101", "x", "5.5"], ["1", "100"]],
                                    ["min_salary", ["50001", "123456", "x"], ["0", "49000"]],
                                    ["min_projection", ["12.555", "1000", "x"], ["0", "7.5"]]]) {
      for (const v of bads) { r = await call({ ...bs, [k]: v }); ok(`${fmt} bad ${k}=${v} rejected 400`, r.status === 400 && r.body.error.includes(k) && r.calls.length === 0); }
      for (const v of goods) { r = await call({ ...bs, [k]: v }); ok(`${fmt} good ${k}=${v} accepted`, r.status === 200); }
    }
  }
  r = await call({ ...CL, uniqueness: "8" }); ok("classic uniqueness 8 ok", r.status === 200);
  r = await call({ ...CL, uniqueness: "9" }); ok("classic uniqueness 9 rejected", r.status === 400 && /uniqueness/.test(r.body.error));
  r = await call({ ...base, uniqueness: "5" }); ok("showdown uniqueness 5 ok", r.status === 200);
  r = await call({ ...base, uniqueness: "6" }); ok("showdown uniqueness 6 rejected", r.status === 400 && /uniqueness/.test(r.body.error));
  r = await call({ ...CL, allow_skill_vs_opp_dst: "maybe" }); ok("classic allow_skill_vs_opp_dst=maybe rejected", r.status === 400);
  r = await call({ ...CL, allow_skill_vs_opp_dst: "true" });
  ok("classic allow_skill_vs_opp_dst=true forwarded", r.status === 200 && JSON.parse(r.calls[0].init.body).client_payload.params.allow_skill_vs_opp_dst === "true");
  r = await call({ ...CL, n_lineups: "20", max_exposure: "100", uniqueness: "1", min_salary: "49000", min_projection: "0", randomization: "5", lambda: "0", team_caps: "MIN:2" });
  const ps = JSON.parse(r.calls[0].init.body).client_payload.params;
  ok("screenshot state forwards n_lineups/max_exposure/uniqueness/min_salary only; randomization/lambda/team caps are not sent",
     r.status === 200 && ps.n_lineups === "20" && ps.max_exposure === "100" && ps.uniqueness === "1" && ps.min_salary === "49000" &&
     ps.randomization === undefined && ps.lambda === undefined && ps.team_caps === undefined && ps.max_team_players === undefined);

  // the diff to existing functions is exactly one added line in handleDispatchSims
  const hook = src.match(/return handleDispatchSimsShowdown\(url, env, slateId\)/g) || [];
  ok("hook line present once in handleDispatchSims", hook.length === 1);

  let pass = 0;
  for (const [n, rr] of checks) { console.log((rr ? "PASS " : "FAIL ") + n); if (rr) pass++; }
  console.log(`${pass}/${checks.length} passed`);
  process.exit(pass === checks.length ? 0 : 1);
})();
