# PLAN: sims selection layer, build step 2 (contest scoring + lineup selection), 2026-12-09

Local plan doc. Do not commit. Planner: Opus. Builder: Sonnet. Reviewer: Opus. Branch `feature/sims-selection-step1`,
on top of e4449ef0.

**Owner premise (verbatim):** "Yeah....we can proceed with Step 2 but honestly I'm a little cautious about what we're doing
with it. This isn't a validate the sims are good thing, right? This is more about how we make lineups from the sim results,
correct?"

**Answer the plan is built on:** yes. Step 2 takes the step-1 candidate pool and picks lineups by scoring each one against a
simulated field built from our ownership, across ~10k joint sims, with duplicates penalized. **Caveat that must ship in
the output meta:** the selection inherits every error in the sim (correlation not yet recalibrated, step 3) and in the
ownership model. The output is unproven against real results. The before/after comparison reports numbers only, never
a profit verdict.

---

## 0. Pass criteria (numeric, up front; the reviewer checks only these)

| ID | Check | Pass bar |
|---|---|---|
| S1 | Isolation | `git diff --stat e4449ef0..HEAD` lists only new files: `scripts/sim_field.py`, `scripts/sim_select.py`, `scripts/test_sim_select.py`. 0 lines changed in any existing file (step-1 files included). |
| S2 | Tests | `venv/Scripts/python.exe scripts/test_sim_select.py` runs every test and passes it. Step-1 tests still pass too (`scripts/test_sim_candidates.py`). |
| S3 | Determinism | Two runs on wk14 DK main with the same args and seed, one at `--workers 1` and one at `--workers 4` (field cache cold for both): the sha256 of `sim_lineups_*.csv` and `sim_selection_scores_*.csv` are identical. |
| S4 | Legality | Every emitted lineup passes `opt.validate_lineup`, `opt.validate_stack(... stack_size=1, bring_back=False ...)` and the no-skill-vs-opposing-DST rule. No two emitted lineups are identical. Max shared players between any two picks <= `--max-shared` (default 6). |
| S5 | Field calibration (on the meta `field_summary` from the wk14 run) | Ownership MAE <= 0.5 pp; max player error <= 2.0 pp; stack-k max error <= 2.0 pp; `fallback_fired == false`; unique field lineups >= 99% of field_n. |
| S6 | Scoring correctness | Unit test: on a hand-built 3-candidate / 5-field-lineup / 4-sim case, the top-1%/top-10%/cash indicators and dup counts equal the hand-computed values exactly. |
| S7 | Dup penalty | Unit test: a candidate identical to k field lineups gets equity exactly 1/(1 + k*scale) of the same candidate with k=0 (scale = contest_size / field_n). |
| S8 | Runtime (wk14 DK main, 20max defaults, 4 workers, clean machine) | Cold run (field not cached) <= 10 min wall clock; warm run (field cached) <= 4 min. Both measured from meta `timings_s.total` and reported. Step-1 candidate generation is excluded (it is a separate run). |
| S9 | Meta completeness | `sim_selection_meta_*.json` has every key in section 4 and `status` in {"ok", "fail"}. |
| S10 | Before/after report | The numbers table in section 6 is produced for wk14. No row may contain a profit or "better/worse" verdict. |
| S11 | Hygiene | No writes under `output/`, `data/` or `analysis/`. `git status --porcelain output data` is empty after all runs, including the baseline build. No FC data. |

**Stop rule.** If any check misses its bar, the builder reports the measured number and stops. No widening and no
retuning in the same round. A miss on S5 or S8 is reported, not worked around.

---

## 1. Decisions (each with its reason)

| # | Decision | Reason |
|---|---|---|
| E1 | Three new files: `scripts/sim_field.py`, `scripts/sim_select.py`, `scripts/test_sim_select.py`. No existing file is edited. | Opt-in by construction: the default pipeline, presets, `classic_field.py` (still used by backtests) and the step-1 files stay byte-identical. |
| E2 | The field comes from a **fork** of `classic_field.simulate_field` in `sim_field.py`, with D1's opt-in `k_calibrate` + `accumulate` + `info`. It imports `_topk_distinct`, `STACK_K_PROBS`, `MIN_SALARY`, `CAP_SALARY`, `N_RB`, `N_WR` from `classic_field`. | Main's sampler (classic_field.py:78-225, unchanged since D1's base e6ef707d) ends by **resampling with replacement**. D1 measured 5,421 unique out of 20k at batch 200k, with stack-k off by 2.4 pp. Artificial duplicates would corrupt the duplicate penalty, which is the core of this step. D1's fix measured own MAE 0.12 pp, max 1.82 pp, stack-k 0.31 pp, and 19,995/20,000 unique (DESIGN_FIXES §2 D-c). The fork is copied, not edited in place, per E1. |
| E3 | Field ownership source = `estimated_ownership_pct` from the slate's `final_projections` CSV (the live v2 model). Field pool = rows with final_projection > 0 AND ownership > 0. | This is the owner's production ownership. Nothing else exists for DK pre-lock. FD has no real ownership (CLAUDE.md), hence DK only. |
| E4 | Field sample `field_n = 20,000`. `--contest-size` is the real contest size, used to scale duplicates and finish thresholds (section 3). Defaults: 3max 20,000; 20max 50,000; se 10,000. All are flagged as assumptions in the meta and overridable. | A 20k sample estimates percentiles well. Real duplicate counts scale with real contest size. The defaults are placeholders the owner should overwrite per contest. |
| E5 | Scoring sims: 10,000 joint sims from `sim_joint.simulate_joint`, seed = `--seed + 1`, **independent** of the step-1 candidate draws (seed). Confirm sims: a second 10,000-sim set at `--seed + 3`, used only for the reported numbers. | Handoff/GAP §Q: 10k is the sweet spot. Picking and reporting on the same sims inflates the picks (winner's curse). D1's confirm-set design. |
| E6 | Contest types are `3max`, `20max` and `se`. `cash` is refused with a message ("cash keeps the projection optimizer"). | Owner Q&A in the handoff: sims build GPP lineups; cash stays on the current optimizer. |
| E7 | Metric = **dup-adjusted top-1% equity**, with ties broken by top-10% rate and then projection. Cash% and top-10% are reported for every candidate. | There is no payout data (gap #6), so true ROI is impossible. Top-1% is where GPP value concentrates and where correlation matters. D1 already showed sims add nothing for cash-rate selection. |
| E8 | Portfolio selection: greedy on marginal coverage. Pick 1 = best equity. Each next pick maximizes the extra dup-adjusted top-1% equity it adds in sims where no prior pick already finished top-1%. Subject to max shared players <= `--max-shared` (default 6, i.e. uniqueness 3, matching the live preset). n_pick = 1 (se), 3 (3max), 20 (20max). | Standard sim-portfolio method. Diversity comes from correlation in the sims, not from independent noise (gap #7). The overlap cap mirrors the uniqueness=3 the owner already uses. |
| E9 | The candidate pool = the step-1 `sim_candidates_*.csv`, read via `--candidates`, plus optional `--extra-lineups <csv>` (any optimizer `lineups_multi` file), with ids prefixed `X_`. Refuse if step-1 meta `status != "ok"` or its slate id differs. | Decouples step 1 and step 2 (no 3-min regeneration per selection run). Lets the current optimizer's lineups compete on the same sims, which is also what the before/after needs. |
| E10 | `--out-dir` is required and must be outside the repo. The field cache lives in `--field-cache-dir` (default `<out-dir>/field_cache`). | `output/` is tracked and auto-committed (step-1 decision D11). |
| E11 | DK classic only. FD slates and showdown pools exit with a clear message. | E3. Showdown comes after classic per the handoff. |
| E12 | Per-player readout: for each player, top-1% rate when rostered (across candidate × sims) and leverage = selected-portfolio exposure − field ownership. | The handoff's "side output worth surfacing". Information only; the UI comes later. |

---

## 2. D1 reuse (verified against main; D1 branch `d1-part1-correlated-sims` @ 6864a7b5, read with `git show`)

| Piece | D1 source | Status on main | Use |
|---|---|---|---|
| `simulate_field` + k_calibrate/accumulate/info | `classic_field.py` diff vs e6ef707d (hunks at :78, :117, :146, :186, :230, :247) | main `classic_field.py` is identical to e6ef707d (`git diff --stat e6ef707d main` is empty) | Fork into `sim_field.simulate_field_accum` (E2) |
| `field_cache_key`, `build_field` | sim_select.py:351-391 | n/a (new) | Port. The cache key hashes `sim_field.py` instead of `classic_field.py`. Batch default 100,000. |
| `field_matrix`, `field_summary` | sim_select.py:394-424 | uses `cf.STACK_K_PROBS`, which still exists | Port as is |
| `score_candidates` | sim_select.py:431-470 | n/a | Port, then add dup counts and dup-adjusted top-1% equity, and per-sim top-1% indicator rows for the greedy pick |
| `paired_vs` | sim_select.py:473-477 | n/a | Port. Used in the before/after (paired diff vs baseline lineup #1) |
| `select` | sim_select.py:484-540 | n/a | **Do not reuse.** It ranks by top-10% with a static overlap filter and has a cash/SE MEAN gate. Replace with E8's greedy marginal-coverage select. |
| confirm stage | sim_select.py `main` (seed+3) | n/a | Re-implement on the confirm sims (E5) |
| `--extra-lineups` parsing | sim_select.py ~776-786 | `lineups_multi` files on main hold one row per player with `lineup_id`, `player_id` | Port; verify columns against a real `output/lineups_multi_dk_*_shared.csv` |
| `load_dud_features`, `build_pool`, calibration, `simulate_joint` | — | — | Already in step 1 (`sim_candidates.py`, `sim_joint.py`). Import, don't duplicate. |

D1 caution carried over: D1 found MEAN beat every candidate on cash/SE (DESIGN_FIXES §4). That is why E6/E7 target GPP
top-1% and do not claim a cash edge.

---

## 3. Scoring and selection (exact rules)

For each sim s (scoring set):
- **Field scores:** `F_s` = sum of the 9 players' points for each of the 20k field lineups, sorted ascending.
- **Candidate score:** `c_s` = the candidate's sum.
- **Finish percentile:** `pct_s = (# field lineups with score > c_s) / field_n`.
- **Rate indicators:**
  - `top1_s = pct_s < 0.01`
  - `top10_s = pct_s < 0.10`
  - `cash_s = pct_s < paid_frac`, where paid_frac is 0.22 for every GPP type, as in D1. It is reported only.
- **Duplicates:** `dup` = number of field lineups whose sorted 9 ids equal the candidate's (computed once, not per sim).
  `dup_exp = dup * contest_size / field_n` is the expected number of identical entries in the real contest.
- **Equity:** `eq1_s = top1_s / (1 + dup_exp)`. If you share the top-1% spot with k identical lineups you split it, so
  dividing by 1 + expected dups is the standard tie-split penalty.
- **Candidate metrics:** the means over s of `top1`, `top10`, `cash` and `eq1`, plus `dup`, `dup_exp`, mean/sd/p90 of
  points, `proj_sum`, `own_sum`, and binomial SEs.

**Greedy portfolio pick (E8).** `covered_s = False` for all s. Each step:
1. For each eligible candidate, compute `gain = mean_s(eq1_s * (not covered_s))`.
2. Eligible means not already picked and shares at most `max_shared` players with every pick.
3. Pick the argmax, breaking ties by (top10 desc, proj_sum desc, cand_id asc).
4. Set `covered_s |= top1_s` for the pick.

Stop at n_pick, or when no eligible candidate is left. Fewer than n_pick picks gives `status = "fail"` with the reason.

**Confirm set.** Re-score the picks and the baseline lineups on the confirm sims, with the same field. Report rates and
paired diffs vs the baseline. This is information only; nothing is re-selected on it.

---

## 4. Files, API, outputs

**`scripts/sim_field.py`**
- `simulate_field_accum(pool, n=20000, seed=0, iters=15, batch=100000, min_salary=cf.MIN_SALARY, k_calibrate=True, accumulate=True, info=None) -> dict`
- `build_field(fp, field_n, seed, batch, cache_dir) -> (field_idx_into_fp_rows, info)`
- `field_matrix(field) -> ndarray[n, 9]`
- `field_summary(fp, field, field_n) -> (DataFrame, dict)`

**`scripts/sim_select.py`**
- `load_candidates(path, fp, extra_path=None) -> (cands_df, incidence[n_cand, m])`. Refuses on bad step-1 meta.
- `dup_counts(incidence_ids, field_mat) -> ndarray`
- `score_candidates(inc, field, pts, *, contest_size, field_n, paid_frac, chunk=500) -> (metrics_df, top1_ind[n_cand, S] bool, eq_weight[n_cand])`
- `greedy_select(metrics, top1_ind, eq_weight, cand_sets, n_pick, max_shared) -> picks_df`
- `player_readout(...)`
- `run(site, slate_id, candidates, *, contest, contest_size=None, n_sims=10000, field_n=20000, seed=20103, max_shared=6, extra_lineups=None, workers=4, field_cache_dir=None) -> dict` (pure)
- `main(argv=None) -> int`

`workers` is used only for the joint sims and chunked scoring. Results must not depend on it (S3).

**Outputs** under `--out-dir`, with tag = `{site}_{slate_id}_{contest}`:
- `sim_lineups_{tag}.csv`: long format, one row per player. Columns mirror the optimizer's `lineups_multi` file (lineup_id,
  roster_slot via `opt.assign_roster_slots`, player_id, site_player_id, player_name, position, team, salary,
  final_projection, estimated_ownership_pct) plus lineup-level `pick_rank`, `cand_id`, `top1_pct`, `eq1_pct`, `dup_exp`.
- `sim_selection_scores_{tag}.csv`: every candidate with its metrics.
- `sim_player_readout_{tag}.csv`
- `sim_selection_meta_{tag}.json`. Keys:
  - `status`, `fail_reasons`, `git_head`;
  - `contest`, `n_pick`, `max_shared`, `contest_size`, `contest_size_source` ("default"/"cli"), `field_n`, `paid_frac`;
  - `n_sims`, `seeds` (candidate, scoring, field, confirm);
  - `n_candidates` (by source), `field_summary` dict, `field_cache` ("hit"/"miss");
  - `timings_s` (field, sims, scoring, select, confirm, total);
  - **`assumptions`**, a list of plain strings:
    - field ownership = `estimated_ownership_pct` (v2 model), DK only;
    - field = 20k sample with salary floor $49,700 and real stack-k mix, calibrated, no resampling;
    - duplicates scaled to contest_size; equity split = 1/(1 + expected dups);
    - metric = top-1% equity, no payout data, not ROI;
    - sim correlation is not recalibrated (step 3);
    - candidate pool = step-1 sims plus any extra lineups;
    - **results unproven against real contests**.

---

## 5. Tests (`scripts/test_sim_select.py`, plain-python runnable like step 1; whole file < 90 s)

1. Hand case for S6 (3 candidates, 5 field lineups, 4 sims): exact indicators, percentiles, dup counts.
2. Dup penalty for S7: equity ratio is exact for k = 0, 1, 3 at scale 2.5.
3. Greedy: with constructed indicator rows, picks match the hand-computed coverage order. The overlap cap blocks a
   7-shared candidate at max_shared=6. Short of candidates gives `status="fail"`.
4. Field fork on the step-1 synthetic fixture (n=2,000): `accumulate=True` gives n unique-row arrays with no resampling
   (unique >= 99%). Default `k_calibrate=False, accumulate=False` reproduces `classic_field.simulate_field` index arrays
   exactly for the same seed (fork fidelity).
5. Determinism: `run()` on the fixture twice gives identical outputs; workers 1 vs 2 also identical.
6. Refusals: cash contest, FD site, showdown pool, step-1 meta `status="fail"`, mismatched slate id, and an out-dir inside
   the repo each raise or exit non-zero with a message.
7. Legality of the fixture picks (S4 rules).

---

## 6. Before/after on wk14 DK main (builder runs this; scratch only)

**Baseline (current optimizer).** No wk14 pool exists in `output/` yet (slate locks 12/13). Build one in-process from a
scratch script:
- Import `optimizer`, monkeypatch `opt._multi_lineups_path` to return a scratchpad path, then call `opt.main()` with
  `sys.argv = ["optimizer.py", "--site", "dk", "--slate-id", "dk_classic_wk14_main_13Dec2026", "--preset",
  "se3max_pool", "--stack-size", "1", "--seed", "20103"]`. This is the owner's validated pool preset at QB+1.
- Afterwards, `git status --porcelain output` must be empty (S11). Delete any stray file and report it.

**Sim selection.**
1. Step 1: `sim_candidates.py --n-draws 600`.
2. Step 2: `sim_select.py --contest 20max --extra-lineups <baseline csv>`.
3. Step 2 again with `--contest 3max`.

**Report table (numbers only).** Columns: sim picks (20) vs baseline top-20 (optimizer order). For 3max: 3 vs 3.

| Measure | How |
|---|---|
| Top-1%, top-10%, cash rate | Mean per lineup, on the **confirm** sims |
| Portfolio top-1% coverage | P(at least one lineup top-1%), confirm sims |
| Paired diff, pick #1 vs baseline lineup #1 | Top-1% in pp, with paired SE |
| Projection | Mean projection per lineup |
| Ownership | Mean summed ownership per lineup |
| Duplicates | Mean expected dups |
| Exposure | Top-10 player exposures for each set |
| Stacks | Stack-team mix |
| Overlap | Overlap between the two sets (lineups in common) |
| Source | How many sim picks came from baseline `X_` lineups vs step-1 candidates |

---

## 7. Runtime target and estimate
Target (S8): cold <= 10 min, warm <= 4 min.

Planner measurements on wk14 DK main, 2026-12-09, venv. Another job was running at the same time, so these are an upper
bound:
- `sim_joint.simulate_joint` at 10,000 sims took **15.4 s**.
- Main's `classic_field.simulate_field` (batch 200k, default) took **357 s**. It produced only **5,487 unique of 20,000**
  lineups, which confirms E2's duplicate-inflation problem on main's sampler.

Estimate for a cold run:
- forked field (batch 100k, D1 measured ~229 s): 4-6 min;
- 2 × 10k sims: ~31 s;
- scoring: about 1 min;
- greedy pick: under 10 s.

That is about 6-8 min cold and about 2 min warm, inside the S8 bars. If the field build alone goes past 8 min, S8 will
miss. Report it and stop; do not drop the batch size.

## 8. Out of scope
Payout capture/ROI (step 5); correlation recalibration (step 3); UI/preset wiring; FD; showdown; any edit to an existing
file. Commit on the feature branch only when the coordinator says so. Never push to main.

---

## S5 fix (step 2, cycle 2 of 3). Planner decision 2026-12-09

**Status.** The builder's first step-2 attempt stopped on S5. That attempt counts as **cycle 1**; this fix is **cycle 2**.
One cycle remains after this one.

**Facts.**
- `fallback_fired=true`. Acceptance fell from 3,853 to 1,901 per 100k batch, and calibration stopped at iteration 8.
- Max player ownership error was 4.83 pp. The bar is 2.0 and is **not widened**.
- Passing: MAE 0.15 pp, stack-k 0.41 pp, 20,000/20,000 unique, S8 (cold 4m37s, warm 48s).

**Decision: (a) adaptive batches per iteration, plus a loud fail guard and an early stop.**

**Rejected: a flat larger batch.** 300k is about 3x the per-iteration cost and would push the cold run to roughly 12+ min,
which breaks S8.

**Rejected: lowering the $49,700 salary floor.** That floor was fit to 134 real DK contests (classic_field.py docstring).
Moving it changes the field model to pass a test.

**Rejected: (b) alone.** A guard by itself only fails more clearly. It doesn't fix anything.

### Spec (in `scripts/sim_field.py` only)
1. New keyword arguments on `simulate_field_accum`: `adaptive=False, min_accept=2500, max_batches=4, early_stop_pp=1.0`.
   - All defaults are off, so test 4's fork-fidelity check (flags off equals `classic_field.simulate_field`) still holds.
   - `build_field` passes `adaptive=True`.
2. Each calibration iteration (when `adaptive`):
   - Draw 100k batches and keep only accepted rows.
   - Stop drawing once the concatenated accepted count is >= `min_accept` or `max_batches` batches have been drawn.
   - IPF and k-calibration then run on all accepted rows from that iteration.
   - `info` records `accepted[it]` and `batches[it]`.
   - The rng is consumed sequentially, so the result stays deterministic (S3).
3. Fallback guard:
   - If accepted < 2,000 after `max_batches`, set `fallback_fired=True` and emit a warning, as today.
   - `build_field` then sets the selection meta to `status="fail"`, with the reason `field calibration fallback at iteration
     N`.
   - `sim_select.main` exits 2 and writes no `sim_lineups_*` file.
   - The fallback is never silent.
4. Early stop: after computing errors, if max player error <= `early_stop_pp` (1.0) AND stack-k max error <= 1.0 pp, keep
   the best weights and go to accumulate.
5. Accumulate stage: unchanged.

### Note on `field_min_salary`
The builder's optional `field_min_salary` keyword on `run()` is accepted as a **test-only hook**.
- Its default must be `cf.MIN_SALARY` (49,700).
- It is not exposed on the CLI.
- Its value is written to the meta `assumptions`.
- Reviewer check: it is never passed on the wk14 runs.

### Checks this cycle (bars unchanged)
- **S5:** re-measure on wk14 20max. Also report per-iteration `accepted`/`batches` and the top-5 players by ownership
  error.
- **S8:** cold must be <= 10 min. Planner estimate is ~7-9 min: about 14 s per 100k batch × ~25-35 batches calibrating +
  ~10 accumulating. Warm must be <= 4 min.
- **S3** and **S10:** run them, since they were not run last cycle.
- **New test 8:** on the fixture, a forced low-acceptance case (a tight `field_min_salary` passed through the test hook)
  shows `batches > 1` and keeps accepted >= `min_accept`. A case that cannot be satisfied sets `fallback_fired` and makes
  `run()` return `status="fail"`.

### Stop rule
If S5 or S8 still misses, the builder reports the numbers (including the top-5 player errors) and stops. The cause is then
the field model itself, for example a chalk player whose ownership can't be reached under the salary window. That goes
back to the planner as cycle 3. It is not retuned in place.

---

## Cycle 3 spec (step 2, FINAL cycle): weighted field

Owner premise (verbatim, unchanged): "Yeah....we can proceed with Step 2 but honestly I'm a little cautious about what we're
doing with it. This isn't a validate the sims are good thing, right? This is more about how we make lineups from the sim
results, correct?"

Why: the sampler can't reach Gibbs's 28.1% under the salary window (cycle 2: 22.4%). That under-owns the top chalk piece,
which gives Gibbs lineups fake leverage in the top-1% equity. Fix: keep the accepted 20k field (no resampling) and weight the
lineups so weighted ownership matches the target.

### Files
- **Change:** `scripts/sim_field.py`, `scripts/sim_select.py`, `scripts/test_sim_select.py` (all still untracked).
- **Unchanged:** every existing tracked file, including the step-1 `sim_joint.py`, `sim_candidates.py` and
  `test_sim_candidates.py`.

### Weight fit: `sim_field.fit_field_weights(field_mat, target_own, w_cap=5.0, tol_pp=0.25, max_iter=500)`
Generalized iterative scaling. Every lineup has exactly 9 players (C=9).

Setup:
- Players with target > 0 and at least 1 field appearance are fitted.
- Players with target > 0 and 0 appearances are listed as `unreachable`.

Loop:
1. Start with w = 1.
2. Compute weighted ownership `o_p = sum_l w_l·[p in l] / sum_l w_l × 100` (DST/QB/skill alike; a player is in a lineup at
   most once).
3. Update `w_l *= prod_{p in l} (target_p / o_p)^(1/9)`.
4. Renormalize to mean 1.
5. Clip to `[1/w_cap, w_cap]`.

Stop when the max |o_p − target_p| is <= 0.25 pp or the loop reaches 500 iterations. Deterministic, no RNG.

Returns `(w, info)`, where info is `{iters, max_err_pp, mae_pp, max_w, min_w, n_at_cap, ess, unreachable}` and
`ess = (sum w)^2 / sum w^2`.

**Hard guards.** If either trips, the step stops: status `"fail"`, exit 2, no `sim_lineups_*` file.
- **G1:** `n_at_cap > 0` at exit while the max error is > 2.0 pp. The 5x cap is binding and the target is not reached.
- **G2:** `ess < 0.5 × field_n`.

### Sampler speed (for S8)
`build_field` calls `simulate_field_accum(adaptive=True, early_stop_pp=3.0, iters=8)`. The weights fix the residual, so the
sampler only needs a rough calibration. The cache stores `w` together with the field.

### Weighted scoring (`sim_select`)
- **Finish percentile per sim:** sort field scores, take cumulative weights, then
  `pct = sum of w over field lineups scoring > c / sum w`.
- **Rate indicators:** top1/top10/cash use the same cut-offs as before, applied to the weighted pct.
- **Duplicates:** `dup_w = sum of w over field lineups identical to the candidate`; `dup_exp = dup_w × contest_size /
  field_n`.
- **Equity and greedy pick:** unchanged.
- **Meta:** add `field_weights` (the info dict) and an `assumptions` line: "field reweighted to match ownership; cap 5x;
  ESS reported".

### Pass criteria (bars unchanged; any miss → report numbers, stop, no commit, no widening)
- **S5:** measured on the WEIGHTED field: max player error <= 2.0 pp, MAE <= 0.5 pp, stack-k max error <= 2.0 pp. Also
  report ESS, max_w, n_at_cap and the top-5 player errors before and after weighting.
- **S8:** wk14 20max, 4 workers: cold <= 10 min, warm <= 4 min, from meta `timings_s.total`.
- **S3:** two cold-cache runs with the same seed, `--workers 1` vs `--workers 4`. The sha256 of `sim_lineups_*.csv` and
  `sim_selection_scores_*.csv` must be identical.
- **S10:** the before/after table from section 6. Numbers only, no verdict words.
- **S11:** `git status --porcelain output data analysis` is empty after all runs, including the baseline build.
- **S1, S2, S4, S9:** as before. New tests:
  - GIS reaches <= 0.25 pp on a feasible fixture;
  - a forced-infeasible target trips G1;
  - a skewed target trips G2;
  - a hand-computed weighted percentile/dup case is exact.

### Commit (only if everything passes)
One commit on `feature/sims-selection-step1` with the three step-2 files. Message: "sims step 2: contest-scored lineup
selection with weighted field (opt-in, DK classic GPP)", then a blank line, then the Co-Authored-By line for the attribution
in force for the committing session. Do not push or merge. Do not commit the plans, the handoff or any run output.
