# PLAN: sims field-step fix (20max cold run fails at iteration 15, and is slow)

Source: Opus planner report (read-only pass), saved verbatim in substance by the owner's session.

## Root cause (measured)
1. Acceptance collapses because calibration keeps raising weights it can never satisfy. `simulate_field_accum` (scripts/sim_field.py ~lines 227-238) multiplies each weight by up to 1.52x per iteration with no cap on total growth. Targets outside the $49,700-$50,000 window keep getting pushed. Studs reach ~5.7x (Gibbs) and ~4.9x (a $9,400 player). The share of a 100k batch passing the window falls every iteration: 3.85, 3.47, 3.25, 3.05, 2.94, 2.60, 2.23, 2.07, 1.76, 1.56, 1.30, 1.13, 0.95, 0.79, 0.66, 0.57%.
2. Iterations 7-15 never beat iteration 6 (L1 error 0.918). The early stop (`pl_err <= 1.0`, line ~222) cannot fire because the Gibbs gap (~5.8 pp, waived) is structural. All 16 iterations always run.
3. Iteration 15 sits on a knife edge: 2,286 accepted locally, 1,844 on the GitHub Linux runner. The fallback then fails the run (sim_select.py ~lines 413-422).
4. The fallback field is usable: `accumulate` (sim_field.py ~line 241) already builds from best-so-far weights. The failure is a policy choice.
5. actions/cache saves only on success, so every new request starts cold and fails again.

## Where the time goes
- One 100k batch: ~12.5 s locally (argsort), ~10 s with argmax, ~8.2 s on the runner.
- Calibration uses 34 batches; the 20k field build uses 9 more.
- Field step: ~530-580 s locally before the change; ~4.6 min to the fallback plus ~2.6 min to fail on GitHub.
- "A minute or two" was the warm path only (58 s with a cached field). Cold step 2 was always ~9-10.5 min locally.
- The page hint (dfs_optimizer_frontend/index.html ~lines 2258 and 6136) says the first build takes ~20 min.
- Step 1 is not the problem: 35 s on the runner, 73 s locally (confirmed).

## Recommended fix
1. Cap calibration at iteration 6: in `build_field` (sim_field.py ~line 341) change the unweighted default `iters` from 15 to 6. Weighted path stays at 8.
2. Make the adaptive fallback a loud warning, not a failure:
   - Track the iteration index of `best`; set `info["best_iteration"]`.
   - Warning text: "...calibration stopped at iteration N; field built from best-so-far weights of iteration M."
   - Save `best_iteration` in the field npz; read it back on a cache hit.
   - sim_select.py: replace the fail block (~lines 413-422) with status "ok". Always write `meta["field_fallback"] = {fired, iteration, best_iteration, accepted_at_stop, message}` (fired false when nothing happened). Add `meta["warnings"]` (list) and print `WARNING: ...` to stderr.
   - The genuinely empty field (RuntimeError ~lines 382-387) stays a hard fail.
   - Line ~404 becomes `if wfail:` so G1/G2 fail the weighted path whether or not the fallback fired.
3. Argmax instead of full sort (same RNG consumption, ~20% faster): add `_gumbel_pick(w, rng, exclude=None)` returning `argmax(log(max(w,1e-12)) + rng.gumbel(size=w.shape))` in sim_field.py; use it in place of `_topk_distinct(...)[:,0]` at ~lines 117, 125, 131, 136. Do NOT edit classic_field.py. test_4 must still pass.
4. Page (dfs_optimizer_frontend/index.html):
   - In `renderSimPanel` (~line 6171): if `meta.field_fallback.fired`, add a bold `sim-banner` line: "Field calibration stopped early (iteration N, only X lineups passed the salary window). The field was built from the best earlier calibration (iteration M). Field-vs-ownership errors are listed below." Render every `meta.warnings` entry.
   - Change the hint text at ~lines 2258 and 6136 to: "First sim build for a slate takes ~5 min; later builds on unchanged projections ~2 min."
   - Worker (optimizer_api.js ~line 888) and sim_ui_export.py (~line 75) pass meta through; no change needed.
5. No workflow change. The field cache key already hashes sim_field.py.

Gives up: iterations 7-15 cannot improve ownership fit on slates where they might. On wk14 they never beat iteration 6. A fallback field is now served with a warning rather than refused.

## Runtime targets
- Cold (field cache miss): field step <= 3.5 min locally, <= 2.5 min on the runner; whole GitHub run <= 6 min.
- Warm (field cache hit): sim_select total <= 75 s; whole GitHub run <= 2.5 min (<= 3.5 min if lock/exclude changed).

## Files
- scripts/sim_field.py: iters default, best_iteration, fallback message, `_gumbel_pick`, npz field.
- scripts/sim_select.py: fallback becomes warning + meta; line ~404 `if wfail:`.
- dfs_optimizer_frontend/index.html: fallback banner; two time hints.
- scripts/test_sim_select.py, scripts/test_sim_ui_export.py: tests below.

## Tests
- New `test_13_fallback_is_warning_not_fail` (test_sim_select.py): `_run("3max", field_batch=500)` under `warnings.catch_warnings(record=True)`. Assert status "ok", 3 picks, `meta["field_fallback"]["fired"]` True with iteration 0, `meta["warnings"]` non-empty, a RuntimeWarning raised.
- New `test_14_best_iteration_and_iters_cap`: `build_field` on the fixture, no cache_dir. Assert `len(info["accepted"]) <= 7`, `0 <= info["best_iteration"] <= 6`. Then a cache round-trip in `tempfile.mkdtemp()`: best_iteration and fallback_fired survive a cache hit.
- Keep test_8 (impossible $60,000 window still fails with "field calibration fallback" in fail_reasons).
- Keep test_4 (regression for `_gumbel_pick`).
- New `test_fallback_meta_passthrough` (test_sim_ui_export.py): status ok + `field_fallback.fired=True` fixture writes `{rid}.meta.json` carrying `field_fallback` and `warnings` unchanged.

## Local verification (SP = C:/Users/gmsco/AppData/Local/Temp/claude/s/540537748825/scratchpad; never output/)
1. `venv/Scripts/python.exe scripts/test_sim_select.py` and `venv/Scripts/python.exe scripts/test_sim_ui_export.py` — all pass.
2. Cold: `venv/Scripts/python.exe scripts/sim_select.py --site dk --slate-id dk_classic_wk14_main_13Dec2026 --candidates $SP/s1/sim_candidates_dk_dk_classic_wk14_main_13Dec2026.csv --contest 20max --workers 4 --out-dir $SP/fix_cold --field-cache-dir $SP/fix_fc` — record timings and field line.
3. Warm: same command, `--out-dir $SP/fix_warm`, same `--field-cache-dir`. Expect cache hit.
4. Forced fallback: same command with `--field-batch 500 --out-dir $SP/fix_fb --field-cache-dir $SP/fix_fb_fc`. Expect status ok, WARNING on stderr, `field_fallback.fired` true. Then `venv/Scripts/python.exe scripts/sim_ui_export.py --s2-dir $SP/fix_fb --tag dk_dk_classic_wk14_main_13Dec2026_20max --request-id fbtest --dest-dir $SP/fix_fb_ui --s1-dir $SP/s1` and confirm `field_fallback` in fbtest.meta.json.
5. After review and merge: dispatch "Run Sims (On-Demand)" for the same slate, 20max, twice (cold then warm).

## Acceptance criteria
- A1: both test files pass; test_4 still proves equality with `cf.simulate_field`.
- A2: local cold 20max exits 0, status ok, 20 picks, `field_fallback.fired` false, `len(accepted)` <= 7, `timings_s.field` <= 210.
- A3: field quality no worse than the old field: own MAE <= 0.16 pp, max error <= 6.5 pp, stack-k max <= 2.5 pp, >= 19,900 unique lineups, mean salary between $49,820 and $49,880.
- A4: warm run reports cache "hit", `timings_s.field` < 1, `timings_s.total` <= 75.
- A5: forced-fallback run exits 0, prints WARNING, has `meta.field_fallback` (fired, iteration, best_iteration, accepted_at_stop, message) and non-empty `meta.warnings`; UI meta carries both; page shows the banner.
- A6: $60,000 impossible window still fails; weighted G1/G2 failure still fails when the fallback fired.
- A7: page hints no longer say 20 min. No profit or ROI claim anywhere.
- A8: on GitHub, first dispatch succeeds in <= 6 min wall-clock; second shows a field cache hit in <= 3.5 min.
