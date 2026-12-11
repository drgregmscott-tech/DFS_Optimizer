# PLAN: sims selection layer, build step 1 (sim-draw candidates), 2026-12-09

Local plan doc. Do not commit. Written by the planner for the Sonnet builder; the Opus reviewer checks against section 7.

**Governing premise (owner, verbatim):** "Decision already made: we are building a sim-based lineup-selection layer as a
separate opt-in mode, with no validation test program first. I'm losing money on the year with the current system, so the
status quo isn't a safe baseline. Start with the handoff's 'First step': plan build step 1 (sim-draw candidates) in detail,
check the unmerged D1 branch for reusable parts, then build on a branch."

Step 1 goal (handoff build order #1): every candidate lineup is the ILP optimum on one joint sim draw. Output is a
candidate pool plus a per-player readout. It is NOT a play-ready pool on its own; step 2 (contest scoring) ranks it.

---

## 0. Decisions (made by the planner, with reasons)

| # | Decision | Reason |
|---|---|---|
| D1 | Branch `feature/sims-selection-step1` off `main` (HEAD 722ea6dc). Do NOT branch from or merge the D1 branch. | D1 branch is 753 commits behind main; `statline_model.py`/`optimizer.py`/`cheat_sheet.py` all moved since. Copy code, don't merge. |
| D2 | New module `scripts/sim_joint.py` holds the joint sim. `statline_model.py` is NOT edited. | Zero diff to the production projection engine. Handoff asked "leave `simulate` unchanged"; a separate file makes that provable by `git diff`. |
| D3 | New CLI/library `scripts/sim_candidates.py`. `optimizer.py`, `classic_field.py`, `showdown_field.py`, presets, frontend, worker: untouched. Opt-in = running this script. | Off-path is byte-identical by construction (no existing file changes). A UI "Sim" preset waits for step 2, because step-1 output is not play-ready. |
| D4 | Port only the `marginal="remap"` path. Drop `marginal="scale"`, the bust two-pass, and `bust_p`. | DESIGN_FIXES.md (D1 branch) rejected scale/busts: over-dispersed, divergent bust fit. Remap keeps mean = final_projection exactly and sd = CSV sigma, so sims add correlation only and never contradict the projection pipeline. |
| D5 | Replace `scipy.stats.gamma.ppf` in `_target_quantiles` with numpy: sample the mixture (size `max(20*n, 20000)`, rng seeded `[seed, 11, row]`), take `np.quantile(sample, u)`. | scipy is not in `requirements.txt` and not installed in `venv` (verified). Adding a dependency risks GH Actions / pipeline. Mean is shifted exactly afterwards; sd error from sampling is <1%. |
| D6 | Joint params frozen as dataclass defaults: `share_alpha=6.0, team_env_sd=0.04, game_env_sd=0.24`. Optional `--params <json>` override. | This is D1's v2 fit (`.claude/worktrees/d1-part1-correlated-sims-004031/analysis/d1_part1_sims/joint_params_wk10_v2.json`), also used in `analysis/d1_reassess_2026-11-18/REASSESS.md:330`. Known miss (WR avg ~0.30 vs 0.338; RB1 too high). Recalibration is step 3, not step 1. |
| D7 | Candidate objective `final + lam*(draw - final)`, default `--cand-lambda 1.0,0.5,0.25` split evenly across draws; MEAN lineup (lam=0) always included. | D1 tested only cash/SE (MEAN won); GPP/top-1% is untested and is exactly where full-draw (lam=1) correlated optima matter. 0.1 dropped: near-copies of MEAN are what the current optimizer already supplies. Step 2 does the ranking. |
| D8 | Defaults `--n-draws 600`, `--workers 4`, `--seed 20103` (`statline_model.DEFAULT_SEED`). Sim matrix size = n_draws (scoring sims are step 2). | Measured: one `solve_lineup` ~0.22 s on wk14 DK main; 5 stack candidates/draw -> ~1.1 s/draw -> 600 draws ~11 min single, ~3 min at 4 workers. |
| D9 | Structural rules only, passed explicitly: stack mode `qb`, `stack_size=opt.DEFAULT_STACK_SIZE` (=1), `stack_positions` from `opt.DEFAULT_STACK_POSITIONS` ("WR,TE"), `bring_back=False`, stack pool `opt.DEFAULT_STACK_CANDIDATE_POOL` (5), `exclude_skill_vs_opp_dst=True`, min salary 0, optional lock/exclude ids. All CLI-overridable (`--stack-size`, `--stack-positions`, `--bring-back`, `--stack-pool`, `--min-salary`, `--lock-ids`, `--exclude-ids`). NO exposure caps, uniqueness, own_penalty, lambda, cl-*/C-terms, randomization. | Guardrail: QB+1 no bring-back is the default and a setting, never silently overridden (D1's `_solve_one` hard-coded `stack_size=1, bring_back=False`, which must become parameters). Diversity and ownership belong to step-2 selection; the soft terms are mean-objective heuristics with no defined meaning on a draw objective. |
| D10 | DK classic only. `--site fd` and showdown slates exit with a clear message. | D1 only validated DK. Handoff: showdown after classic. FD sim columns unverified. |
| D11 | `--out-dir` is REQUIRED and must be outside the repo (refuse otherwise, D1's rule). Nothing written to `output/`. | `output/` is git-tracked and automated jobs commit/push it. Step 2/UI decides the permanent location. |
| D12 | Dud targets: port D1 `load_dud_features` (cheat_sheet role security), fall back to `cheat_sheet.DEFAULT_POS_DUD_RATE`, record `dud_source`. `--no-dud-features` skips it. | Verified the cheat_sheet API still exists on main (`compute_role_security` :562 emits `_dud_rate`/`_rs`). Season/week from `opt.infer_season_week_from_slate_id` (:2627), no extra CLI args. |
| D13 | Infeasible draws are logged and skipped; exit non-zero if >1% of draws infeasible or any candidate fails validation. | D1 rule; protects against silent rule bugs. |
| D14 | Tests in `scripts/test_sim_candidates.py`, pytest-compatible AND runnable as `venv/Scripts/python.exe scripts/test_sim_candidates.py` via a `__main__` runner. | pytest is not installed in `venv` (verified); existing tests (`scripts/test_*.py`) use pytest style. Don't add deps. |
| D15 | Per-player readout = sim mean/sd/p10/p90 + candidate-pool exposure. Top-1% rate / leverage readout is step 2. | Top-1% needs contest scoring vs a field. Exposure readout serves the "no crazy exposures / nobody stuck at 0%" guardrail now. |

---

## 1. D1 branch findings

- Handoff names `claude/d1-part1-correlated-sims-004031`: **stale, empty.** It points at e6ef707d, already in main (`git log main..` is empty).
- Real code: **local-only branch `d1-part1-correlated-sims`** (not on origin), commits 948d8f33 + 6864a7b5 (2026-11-18), checked out in
  worktree `.claude/worktrees/d1-part1-correlated-sims-004031/` with untracked `analysis/d1_part1_sims/{calib_targets.json,
  calib_targets.py, joint_params_wk10*.json, calibration_grid.csv}`. Base e6ef707d.
- Builder reads code with `git show d1-part1-correlated-sims:<path>`. Line numbers below are on that branch.

**Reuse (copy, then adapt):**
| What | Branch file:lines | Adaptation |
|---|---|---|
| `JointParams` | scripts/statline_model.py:3379-3392 | Drop `bust_scale`, `marginal` (remap only); defaults per D6 |
| `pool_from_final_projections` | statline_model.py:3395-3447 | as is |
| `_joint_component` | statline_model.py:3450-3459 | import `_draw_latent/_draw_volume/_draw_yards/_num` from `statline_model` (verified present on main :436/:445/:473/:416) |
| `_joint_run` | statline_model.py:3462-3641 | remove `bust_p`/`bust` (3481-3484, 3559-3562, 3617-3618) |
| `_JOINT_POS_DUD`, `_target_quantiles`, `_marginal_remap` | statline_model.py:3645-3723 | numpy quantiles per D5 (`_target_quantiles` gains `rng` arg) |
| `simulate_joint` (remap branch) | statline_model.py:3726-3776 | drop 3778-3827 (scale path) |
| `load_dud_features`, `build_pool` | scripts/sim_select.py:58-94 | as is |
| `make_lams`, worker init, `_proj_for`, `_solve_one`, `_solve_draw`, `generate_candidates` | sim_select.py:238-344 | `_solve_one` takes a `CandRules` (D9) instead of hard-coded stack args; pass `locked_player_ids`, `min_salary` |
| candidate validity block | sim_select.py ~770-800 (in `main`) | becomes `validate_candidates()`; use `rules.stack_size`/`bring_back`, not literal 1/False |
| `role_rows` + `measure_corr` | sim_select.py:101-163 | optional: one QB-WR1/TE1/RB1/oQB T2 readout in meta json (report, not gate) |

**Exclude:** `classic_field.py` changes (accumulate/k_calibrate, step 2); `build_field`, `field_cache_key`, `score_candidates`,
`select`, `paired_vs`, confirm stage, `--extra-lineups` (step 2); `run_calibration`/grid (step 3); `marginal="scale"` + busts
(rejected); `check_simulate_unchanged`/`check_field_default_unchanged` (pinned to e6ef707d; moot since we touch neither file);
`legal_swap_improvement` (D1 self-check, not needed). Never copy anything from `analysis/` that is FC-derived (calib_targets is
nflverse-derived, but it is not needed for step 1 anyway).

---

## 2. Verified vs stale handoff claims (checked against main 722ea6dc)

Verified: `statline_model.simulate` at :3390, `DEFAULT_SIMS=4000` :370, `DEFAULT_SEED=20103` :371; `classic_field.simulate_field` :78;
`showdown_field.simulate_field` :28; optimizer `--randomization-pct` :5114, `--lambda` :5401 (default 0); `DEFAULT_STACK_SIZE = 1`
optimizer.py:400; all classic GPP presets `stack-size: 1`. Classic builds go through `main()` (:5062) -> `build_multi_lineup` (:3298)
-> per-lineup `solve_lineup` (:2241) over `resolve_stack_candidates` (:2822) candidates, objective = `randomize_projections` (:1791)
noise; UI builds hit the same path with `--request-id`. Showdown: `build_multi_showdown_lineup` (:4695).

Stale/wrong: (1) the D1 branch name (see section 1). (2) "RB1 overstated by ~0.10": measured T2 0.176-0.188 vs target 0.051,
i.e. ~0.13. (3) Not stated in handoff but load-bearing: scipy and pytest are not installed. (4) Note: `mme_gpp` preset has
`bring-back: true`; owner overrides via CLI, so the sim default is bring_back False regardless of preset.

---

## 3. Files

| File | Action |
|---|---|
| `scripts/sim_joint.py` | NEW, ~330 lines: joint sim (section 4) |
| `scripts/sim_candidates.py` | NEW, ~400 lines: pool, candidates, validation, outputs, CLI |
| `scripts/test_sim_candidates.py` | NEW: tests (section 6) |
| everything else | unchanged. Do not commit this plan file or any run output. |

## 4. `scripts/sim_joint.py` API

```python
@dataclass(frozen=True)
class JointParams:
    share_alpha: float = 6.0; team_env_sd: float = 0.04; game_env_sd: float = 0.24
    rs_tail_beta: float = 0.0; dst_opp_beta: float = 0.0
    ls_k_min: float = 0.25; ls_k_max: float = 2.0; neg_floor: float = -3.0

def pool_from_final_projections(fp: pd.DataFrame, variance: dict) -> pd.DataFrame
def _joint_component(rng, n, mu, r, yd_rate, td_rate, cv, latent_sd, env) -> (vol, yards, tds)
def _joint_run(P, site, variance, params, n, seed) -> (raw float64 [m,n], info)
def _target_quantiles(mu, sd, d, u, rng) -> (y | None, p_eff)        # numpy only
def _marginal_remap(raw, final, sigma, d_target, pos, active, params, seed) -> (pts float64, audit)
def simulate_joint(pool, site, variance, params=JointParams(), n_sims=600, seed=20103)
    -> (player_ids ndarray[m], pts float32 [m, n_sims], audit dict)
def load_params(path: str | None) -> JointParams
```
Audit keys: `max_mean_err_float64`, `remap_used`, `p_eff`, `d_target`, `ls_k`, `ls_floor_hit`, `alloc_qb`, `td_deficit_teams`,
`game_key`, `params`, `n_sims`, `seed`. Never touch the global RNG.

## 5. `scripts/sim_candidates.py` data flow and API

```python
@dataclass(frozen=True)
class CandRules:
    stack_mode: str = "qb"; stack_size: int = opt.DEFAULT_STACK_SIZE
    stack_positions: frozenset = frozenset(opt.DEFAULT_STACK_POSITIONS.split(","))
    bring_back: bool = False; stack_pool: int = opt.DEFAULT_STACK_CANDIDATE_POOL
    exclude_skill_vs_opp_dst: bool = opt.DEFAULT_EXCLUDE_SKILL_VS_OPP_DST
    min_salary: int = 0; locked_ids: frozenset = frozenset()

def load_dud_features(site, slate_id, season, week) -> pd.DataFrame
def build_sim_pool(fp, variance, dud) -> pd.DataFrame
def make_lams(n, cand_lambdas) -> np.ndarray
def generate_candidates(players, ids, cand_pts, *, rules, cfg, cand_lambdas, workers) -> dict
    # {"rows", "mean_row", "infeasible", "stack_cands", "seconds"}
def validate_candidates(cands: pd.DataFrame, players, cfg, rules) -> list[tuple[str, str]]
def player_readout(cands, players, pts, id_row) -> pd.DataFrame
def run(site, slate_id, *, n_draws=600, seed=20103, cand_lambdas=(1.0,0.5,0.25), rules=CandRules(),
        params=JointParams(), workers=4, use_dud=True, excluded_ids=frozenset()) -> dict   # pure, no file I/O
def main(argv=None) -> int     # argparse, writes files, guarded by if __name__ == "__main__"
```
Flow in `run`:
1. `config = opt.SITE_CONFIGS["dk"]`; `fixed_counts, flex_count = opt.parse_roster_requirements(config["roster_slots"])`;
   `cfg = {cap, fixed_counts, flex_count}`; `fp = opt.load_final_projections(site, slate_id).reset_index(drop=True)`;
   refuse showdown (`opt.is_showdown_pool(fp)`).
2. `season, week = opt.infer_season_week_from_slate_id(slate_id)`; dud features (D12); `P = build_sim_pool(...)`.
3. `ids, pts, audit = sim_joint.simulate_joint(P, "dk", sm.load_variance(), params, n_sims=n_draws, seed=seed)`.
4. `players = fp[(final_projection > 0) & ~player_id.isin(excluded_ids)]`; align rows via `id_row`.
5. `generate_candidates` (spawn pool, `chunksize=8`); MEAN = solve with `optimization_projection=None`; dedupe by sorted id tuple,
   `sim_opt_count` accumulates; draws whose optimum equals MEAN count on MEAN.
6. `validate_candidates`: `opt.assign_roster_slots`, `opt.validate_lineup`, `opt.validate_stack(lineup, "qb",
   stack_size=rules.stack_size, stack_positions=rules.stack_positions, bring_back=rules.bring_back, target_team=<QB team>)`,
   no skill vs opposing DST when the rule is on, locked ids present.

Outputs under `--out-dir` (tag = `{site}_{slate_id}`):
- `sim_candidates_{tag}.csv`: `cand_id` (MEAN, C0001..), `lam`, `draw_j`, `player_ids` (sorted, `|`), `player_names`, `salary`,
  `stack_team`, `sim_opt_count`, `draw_obj`, `proj_sum`, `own_sum` (`estimated_ownership_pct` sum, readout only). Rows sorted
  MEAN first, then `proj_sum` desc (interim order until step 2).
- `sim_player_readout_{tag}.csv`: id, name, pos, team, salary, final_projection, sigma, sim_mean, sim_sd, sim_p10, sim_p90,
  d_target, p_eff, remap_used, dud_source, `cand_exposure_pct` (share of unique candidates incl. MEAN), `draw_win_pct`
  (share of draws whose optimum included him).
- `sim_candidates_meta_{tag}.json`: git HEAD, params, rules, lambdas, seed, n_draws, n_unique, n_infeasible, timings,
  sim audit summary (max mean err, rows on LS fallback, rows with >5% draws < -3), optional T2 corr readout.
Console: one summary block + exit code (0 ok, 2 validation/infeasible failure).

## 6. Tests (`scripts/test_sim_candidates.py`, synthetic pool, whole file < 60 s)

Fixture: 4 teams / 2 games, each team QB, 2 RB, 3 WR, 1 TE, DST; salaries so the $50k cap binds; `proj_*` stat columns and
`sigma` filled consistently; real `data/statline_variance.json`.
1. `simulate_joint` same seed -> `np.array_equal`; different seed -> not equal.
2. Mean preservation: active rows `|mean - final| <= 1e-4` (float32), audit `max_mean_err_float64 <= 1e-6`; inactive rows all 0.
3. Dispersion: remapped rows, n=4000, `sim_sd/sigma` in [0.9, 1.1]; `P(pts < 0.5*final)` within 0.03 of `p_eff`.
4. Correlation: same-team QB vs top WR corr > 0.1 (n=4000).
5. `_target_quantiles(15, 7, 0.2, u, rng)`: mean within 1%, sd within 3%; an infeasible case returns `p_eff < d`.
6. `generate_candidates` (workers=1, 20 draws): MEAN present and equals `solve_lineup(..., optimization_projection=None)`
   with the same rules; every candidate passes `validate_candidates`; `sum(sim_opt_count over C*) + MEAN hits + infeasible == 20`.
7. Rules respected: `stack_size=2` -> every candidate has >=2 WR/TE from its QB's team; default rules -> >=1; a locked id appears
   in every candidate; an excluded id appears in none.
8. All lambdas = 0 -> every draw's optimum is MEAN (zero C* rows).
9. Determinism: `run(...)` twice (workers 1 vs 2, 10 draws) -> identical candidates frames.

## 7. Acceptance checks (reviewer runs these)

| # | Check | Pass bar |
|---|---|---|
| A1 | `git diff --stat main...feature/sims-selection-step1` | Only the 3 new files. 0 lines changed in any existing file (this IS the opt-in-off = main proof) |
| A2 | `venv/Scripts/python.exe scripts/test_sim_candidates.py` | all pass |
| A3 | Smoke: `venv/Scripts/python.exe scripts/sim_candidates.py --site dk --slate-id dk_classic_wk14_main_13Dec2026 --n-draws 120 --workers 4 --out-dir <scratchpad>` | exit 0, < 5 min, 3 files written, infeasible <= 1%, 0 validation failures, MEAN row present |
| A4 | Sim sanity from meta/readout (A3 run) | max mean err <= 1e-4; median sim_sd/sigma per QB/RB/WR/TE (final >= 10) in [0.9, 1.1]; 0 active non-DST rows with >5% draws < -3 |
| A5 | Stack guardrail on A3 output | every candidate QB+1 (>=1 WR/TE teammate); bring-back not forced; rerun with `--stack-size 2 --n-draws 30` -> all >=2 |
| A6 | Determinism | two runs `--n-draws 40 --seed 7`, `--workers 1` vs `--workers 4`: sha256 of candidates CSV identical |
| A7 | Exposure smoke (handoff guardrail), full default run (600 draws) on wk14 DK main | REPORT (not gate): top-15 `cand_exposure_pct`; any of the top-2 projected per position at 0%; n_unique; compare with the live pool `output/lineups_multi_dk_dk_classic_wk14_main_13Dec2026*.csv` if present (read only) |
| A8 | No writes in repo | `git status --porcelain` after A3/A7 shows only this plan file as untracked |
| A9 | Hygiene | no FC data, no `analysis/` FC-derived files, no `output/` files in the commit |

## 8. Explicitly out of scope for step 1

Field sim / contest scoring / ranking / overlap cap (step 2); game-shock recalibration and QB->receiver retune (step 3); player
outcome shapes beyond dud target (step 4); payouts (step 5); showdown; FD; UI/preset "Sim" option; any edit to
`optimizer.py`, `statline_model.py`, `classic_field.py`. Commit on the feature branch only when the coordinator says so; never
push to main.

---

## Cycle 2 fixes (planner decisions, 2026-12-09)

Reviewer cycle 1: PASS on scope, tests 9/9, A1-A9. The items below go in one pass on `feature/sims-selection-step1`.

### Item 1, stack-team search (step-2 blocker): DECISION = (a) re-rank per draw, with an exhaustive cross-check
Constraint found while deciding: `solve_lineup(stack_mode="qb", target_team=None)` is not an "any team" stack. In
`optimizer.add_stack_constraints` (:1306), `team_pool(None, ...)` returns an empty list and raises. So one free-team ILP per
draw would need an `optimizer.py` edit, which is out of scope. That leaves (a) or (b).

Why (a): it keeps today's ~3 min per 600 draws. Option (b) is ~24 solves/draw x 0.22 s, about 13 min at 4 workers on a 12-game
main slate, too slow for a pre-lock rebuild. The ranking error from (a) is measured, not assumed (new check A10). (b) stays
available as a flag.

Changes in `scripts/sim_candidates.py`:
- `CandRules` adds `stack_search: str = "draw"` (`"draw"` | `"all"` | `"mean"`, where `"mean"` = the cycle-1 behaviour,
  kept so the run can be reproduced). `stack_pool` (default 5) now means "teams solved PER DRAW".
- New `eligible_stack_teams(players, rules) -> list[dict]`: call `opt.resolve_stack_candidates(players, "qb",
  set(rules.stack_positions), [], [], None, 999, "auto", bring_back=..., locked_player_ids=...)`. This returns every viable
  QB team and keeps lock and bring-back handling. Computed once.
- New `rank_stack_teams(obj: pd.Series, players, teams, rules, value_per_dollar) -> list[dict]`. For each team, the score is
  the max over that team's QBs of `(obj[QB] - v*sal[QB]) + sum of the top rules.stack_size (obj - v*sal)` over that team's
  `stack_positions` players, where `v = value_per_dollar`. Ties break by team name, so the result is deterministic.
  Return the top `rules.stack_pool`.
- `value_per_dollar` = MEAN lineup `proj_sum / cfg["cap"]`. It is computed once after MEAN is solved, and passed to the
  workers through `_init_worker`.
- Flow change in `generate_candidates`:
  1. Solve MEAN first, in the parent process, over ALL eligible teams (exhaustive, ~24 solves, ~5 s), so MEAN is the true
     optimum under the rules.
  2. Each draw solves `rank_stack_teams(_proj_for(j), ...)` (when `stack_search="draw"`), every eligible team
     (`"all"`), or the fixed mean top-`stack_pool` (`"mean"`).
  3. Record the per-draw team list in rows as `stack_teams_tried` (`|`-joined).
- CLI: `--stack-search {draw,all,mean}`, default `draw`. Meta records `stack_search`, `n_eligible_teams`.
- Expected runtime: unchanged from cycle 1. About 3 min for 600 draws at 4 workers, plus about 5 s for MEAN.

New acceptance checks:
- **A10, ranking fidelity.** Run `--n-draws 40 --seed 20103` twice on wk14 DK main, once with `--stack-search draw` and once
  with `--stack-search all`. Pass if the per-draw lineup is identical in >= 90% of draws, and the median objective gap on
  mismatched draws is <= 0.5% of the `all` objective. On fail, the builder reports the numbers and switches the default to
  `all`. That is a pre-decided fallback, not a question for the coordinator.
- **A11, QB coverage.** Full default run (600 draws), wk14 DK main. Every QB in the top 8 by final_projection appears in
  >= 1 candidate. Report the exposure of the top 12 QBs, and name Malik Willis's exposure explicitly. Report the count of
  distinct stack teams used (cycle 1 was capped at 5).
- **A7, re-run.** Re-run A7 and report the before/after top-15 exposure.

Test additions (`scripts/test_sim_candidates.py`):
- `test_10_rank_stack_teams`: on the fixture, an objective that inflates team D's QB/WR (lowest implied total) puts D first.
  Ties are deterministic.
- `test_11_draw_vs_all`: 15 draws, `stack_search="draw"` with `stack_pool=4` (all fixture teams) equals `"all"` exactly.
  This tests the plumbing.

### Item 2, test 3 dispersion case: DECISION = keep the 0.7x case and add back a 0.9x case with a shift-aware dud bound
Reason: the 0.9x deviation is from the exact additive mean shift on gamma rows with shape k<1. That is an expected
property, not a defect. The test should pin the real behaviour, not drop the case.

In `test_3`, add rows with `sigma = 0.9*final`. For each remapped row, compute the reference dud rate from the same
target: `y, p = sim_joint._target_quantiles(final, sigma, d, u, rng)`, then `y += final - y.mean()`, then
`ref = mean(y < 0.5*final)`.
- Assert the sim's `P(pts < 0.5*final)` is within 0.03 of `ref`. This checks the sim against its target.
- Separately assert `|ref - p_eff| <= 0.10`. This documents the size of the shift effect; put the comment at the assert.
- Keep the `sd/sigma` in [0.9, 1.1] check for both cases.

### Item 3, meta status: DECISION = yes
Reason: step 2 must be able to refuse a failed pool from the file alone.
- In `main`, write `meta["status"] = "ok" | "fail"` and `meta["fail_reasons"] = [...]` (infeasible-count message, first 5
  validation failures).
- Compute both BEFORE writing the meta json. The files are still written on fail. The exit code is unchanged (2 on fail).
- In `run()`, put the same fields in the returned meta, so library callers get them too.

### Item 4, near-zero projection with large sigma: DECISION = document only
Change the `sim_joint._marginal_remap` docstring (around :339-349) to add: "Rows with final near 0 and a large sigma (e.g.
final 1e-5, sigma 3.0) cannot hit sd = sigma with a non-negative mean-preserving mixture. The mixture is infeasible, the LS
fallback k is floor-capped, and sim_sd ends far below sigma. This is intended: such players are never rostered. The math is
unchanged."
Also exclude `final < 1` rows from the A4 sd/sigma median. That is already true via the `final >= 10` filter; state it in the
readout note.

### Item 5, test 6 MEAN check: DECISION = compare against an independent exhaustive loop
Reason: `target_team=None` is not a valid "unpinned" qb-mode solve (see Item 1), so the strongest independent reference is
every QB team taken from the fixture data. The test must not use `gen["stack_cands"]`.
- In `test_6`, the team list = `sorted(players.loc[players.position=="QB","team"].unique())`.
- Call `solve_lineup` for each team with the same rules.
- Assert the MEAN ids equal the argmax.
- Assert the MEAN objective >= every per-team optimum - 1e-9.

### Item 6, td_deficit_teams (12 of 24 flagged): DECISION = known limitation, no code change
On half the teams, the projected QB passing TDs are fewer than the sum of the receivers' projected receiving TDs. The joint
TD allocation is therefore short and the remap fills the marginals. Dependence (ranks) is still joint, but the share of
co-movement that comes from TDs is understated. This goes to step 3 (game shock plus QB-to-receiver TD/yardage
recalibration). Keep the readout in the meta.

### Done = cycle 2
- A1-A9 still pass (A1: still only the 3 new files).
- Tests 1-11 pass.
- A10 and A11 are reported with numbers.
- Commit on the feature branch only.

---

## Cycle 3 fixes (final cycle, planner decisions 2026-12-09)

Reviewer cycle 2: PASS on everything. Three test-quality nits, one pass. Measured on the current fixture (seed 11, n=4000;
28 remapped rows, 4 of them QB):

| case | sd/sigma | max \|d_sim - p_eff\| |
|---|---|---|
| 0.7x | 0.985-1.011 | 0.004 |
| 0.9x | 0.989-1.012 | 0.034 |

QB rows max out at 0.0008.

### Item 1: rewrite `_check_dispersion` in test 3
- **Mask:** `used = audit2["remap_used"]`, which includes QB. Leave QB sigma as the fixture sets it (7.0). Only RB/WR/TE
  sigma is scaled by `sigma_mult`. Assert `used.sum() >= 10` and that `used` contains at least one QB row.
- **sd:** for all `used` rows, `0.9 <= sim_sd/sigma <= 1.1`.
- **0.7x case (the cycle-1 tight check is restored):** for all `used` rows, `|d_sim - p_eff| <= 0.03`. This is the cycle-1
  bar. Measured 0.004. Monte Carlo SE of a proportion at n=4000 is <= 0.008, so 0.03 is about 4 SE.
- **0.9x case (shift-aware, independent of the sim's RNG):**
  - Build the reference with a fresh stream `np.random.default_rng([12345, i])` and a 200,000-point u-grid.
  - Take `_target_quantiles(...)`, apply the additive shift `y += fin - y.mean()`, then `ref = mean(y < 0.5*fin)`.
  - Assert `|d_sim - ref| <= 0.02`. The reference shares no draws with the sim, so the remaining error is sampling only:
    about 2.5 SE at n=4000.
  - Separately assert `|d_sim - p_eff| <= 0.06`, with a comment. The exact mean shift on gamma shape k<1 rows moves dud
    mass. That effect was measured at 0.034 on this fixture, and 0.06 gives about 1.75x headroom plus MC noise. A larger
    gap would mean the remap changed, not noise.
- Remove the old `worst_ref`, which rebuilt the sim's own RNG stream `[11, 11, i]`.

### Item 2: add the draw-mode collapse to test 8
Keep the existing `"all"` case. Add `CandRules(stack_search="draw", stack_pool=1)` with `cand_lambdas=(0.0,)` and 10 draws.
Assert:
- zero C* rows
- `mean_row["sim_opt_count"] + len(infeasible) == 10`
- `len(infeasible) == 0`

This holds because at lam=0 every draw ranks teams on `final`. The top-1 team is then the MEAN stack team, only if
`rank_stack_teams`' top pick matches the MEAN team on the fixture. Also assert
`rank_stack_teams(final_series, ...)[0]["target_team"] == mean_row["stack_team"]`. If that assert fails on the fixture, use
`stack_pool=2` and record it in a comment. Do not loosen the C*==0 assert.

### Item 3: docstring for `rank_stack_teams` (sim_candidates.py ~138), docstring only
Add this text: "Heuristic team score for stack_search='draw' only (non-default; the default is 'all' after A10). Scores
ignore locks, excludes, min salary and the skill-vs-opposing-DST rule; those are enforced by solve_lineup on the chosen
teams. A team that is ranked out is never solved for that draw."

### Done = cycle 3
- Tests 1-11 pass.
- A1 still shows only the 3 new files.
- No production logic changes except the docstring.

---

## Round 1 spec (owner-approved round 1 of 2; goal: a totally finished, clean result)

Branch `feature/sims-selection-step1`, base 15381a19. `optimizer.py` is NOT edited.

### 0. Pass criteria, listed up front. The reviewer checks only these.

| ID | Check | Pass bar |
|---|---|---|
| P1 | Commit structure | Exactly two new commits on the branch: C1 holds the test/docstring edits, C2 holds the solver change. `git diff --stat main...HEAD` shows only the 3 new step-1 files. `optimizer.py`, `statline_model.py` and `classic_field.py` are unchanged. |
| P2 | Full test file | `venv/Scripts/python.exe scripts/test_sim_candidates.py` passes all tests (1-7, 8 revised, 9, 10 new, 11 new). No skips. |
| P3 | Test 3, 0.7x case | For every `remap_used` row (QB included): sd/sigma in [0.9, 1.1], and \|d_sim - p_eff\| <= 0.03. |
| P4 | Test 3, 0.9x case | For every `remap_used` row (QB included): sd/sigma in [0.9, 1.1]; \|d_sim - ref\| <= 0.03 against the independent reference; \|d_sim - p_eff\| <= 0.06. |
| P5 | Test 3 mask | `used = audit2["remap_used"]`, with `used.sum() >= 10` and at least 1 QB row in `used`. |
| P6 | Equivalence (wk14 DK main, 60 draws, seed 20103) | On every draw, the "any" and "all" objectives match within 1e-6, recomputed as the sum of the draw objective over the selected ids. The two modes have identical infeasible-draw sets. Any lineup mismatch must be an exact tie: equal objective within 1e-6, listed in the report. The MEAN lineup objective also matches within 1e-6. |
| P7 | Runtime | Clean default run: 600 draws, 4 workers, `--stack-search any`, wk14 DK main, nothing else running. Wall clock < 5 min, from the meta `timings_s` total. Also report mean solve time per draw for both modes, measured from the P6 run. |
| P8 | Regression of the step-1 checks on the P7 run | `status == "ok"`. Infeasible draws <= 1%. 0 validation failures. Every top-8 QB appears in >= 1 candidate (A11). Max mean error <= 1e-4. |
| P9 | Hygiene | No files under `output/`, `data/` or `analysis/` are committed. No FC data. Run output goes only to the scratchpad. |

Stop rule:
- If P7 fails, the builder reports the measured minutes, commits nothing further, and stops. Retuning is not allowed.
- If P3 or P4 misses its bar, the builder reports the number and stops. The tolerances are not widened in this round.

### 1. Any-team stack model (`scripts/sim_candidates.py`)
Design: **wrap, don't rebuild.** `solve_lineup` already adds every other rule (roster and FLEX, cap, min salary, locks,
skill-vs-opposing-DST, the QB-pass-catcher rule) through module functions. Only `opt.add_stack_constraints` (optimizer.py:1306,
called at :2537 as a module global) is per-team. Rebuilding the model would copy about 200 lines of rules and drift over time.
- **Sentinel:** `ANY_TEAM = "__ANY_TEAM__"`.
- **Wrapper:** add `_any_team_stack_constraints(prob, x, players, stack_mode, *, stack_size, stack_positions, bring_back,
  target_team, **kw)`.
  - When `target_team != ANY_TEAM`, it delegates to the saved original with identical arguments, so any other caller in the
    worker process is unaffected.
  - When `target_team == ANY_TEAM`, it encodes, with E = the eligible stack teams set at init from
    `opt.resolve_stack_candidates(..., 999, ...)`:
    - for every QB `q` whose team is not in E: `x[q] == 0`;
    - `sum(x[q] for QBs of E) == 1`;
    - for every `t` in E: `sum(x[p] for p in partners_t) >= stack_size * sum(x[q] for q in QB_t)`, where
      `partners_t` = players on team t whose position is in `stack_positions` and whose id is in `x`.

  This is exact: it allows exactly the lineups that are legal for some team in E, so its optimum equals the max over
  per-team optima.
- **Install:** `_install_any_team_patch(eligible_teams)` sets `opt.add_stack_constraints = wrapper`, keeping the original
  in a module global, and is idempotent. Call it in `_init_worker` and in the parent before the MEAN solve. Every solve
  still uses `stack_mode="qb"` and `target_team=ANY_TEAM`. The patch only ever lives inside sim_candidates processes.
- **Modes:** `CandRules.stack_search` takes `"any"` (new default) or `"all"`. `"all"` is the existing per-team loop with no
  patch, kept as an audit flag. `"draw"` and `"mean"` are removed.
  - If `rules.bring_back` is True, `"any"` silently switches to `"all"` and meta records
    `stack_search_effective="all"` and the reason. Bring-back is not encoded in the wrapper.
  - CLI: `--stack-search {any,all}`.
- **Use:** the MEAN lineup is one any-team solve with `optimization_projection=None`, and each draw is one any-team solve.
  `stack_team` is taken from the selected QB's team. `stack_teams_tried` becomes `"ANY"` or the `|`-list in "all" mode.

### 2. Deletions
- Delete `rank_stack_teams` and its docstring, the `"draw"`/`"mean"` branches, and `value_per_dollar` plumbing.
- Delete `test_10_rank_stack_teams` and the draw-mode case in test 8.
- Test 8 becomes: lam=0 with 10 draws in BOTH "any" and "all" gives 0 C* rows, `mean_row.sim_opt_count + infeasible == 10`,
  and infeasible == 0.
- New `test_10_any_equals_all`: fixture, 20 draws. Per draw, the objective matches within 1e-6 and the infeasible sets
  are equal. Lineups are equal or exact ties.
- New `test_11_patch_delegates`: after `_install_any_team_patch`, a plain `solve_lineup(..., target_team="A")` equals the
  pre-patch result.

### 3. Test 3 (from cycle 3, with the corrected bound)
- Mask `used = audit2["remap_used"]` (QB included). QB sigma stays at the fixture's 7.0.
- 0.7x: \|d_sim - p_eff\| <= 0.03. This is the cycle-1 bar; measured 0.004.
- 0.9x: the reference uses a fresh rng `[12345, i]`, a 200k u-grid, `_target_quantiles` and then the additive shift. Assert
  \|d_sim - ref\| <= **0.03**. Reason:
  - The reference is now independent, so the gap is the sum of two sampling errors: the sim's own target quantiles come
    from a 20x n sample, and d_sim is a proportion over n=4000.
  - The combined SE is about 0.008-0.01, and 0.03 is about 3 SE.
  - The measured value was 0.025. The old 0.02 bound ignored the sim-side target-sampling noise.
- Also assert \|d_sim - p_eff\| <= 0.06, which documents the k<1 shift effect (measured 0.034).

### 4. Equivalence + runtime run (builder executes, outputs to the scratchpad)
- `--n-draws 60 --stack-search any` and `--n-draws 60 --stack-search all`, same seed. Compare per draw with a small script in
  the scratchpad; the script is not committed. Report P6.
- Then a clean 600-draw default run for P7 and P8.

### 5. Commits
- **C1:** commit the current working-tree edits to `scripts/sim_candidates.py` and `scripts/test_sim_candidates.py` (the
  cycle-3 test/docstring changes) as is. Message: "sims step 1: cycle 3 test/docstring edits".
- **C2:** the solver change plus the section 2/3 test changes. Message: "sims step 1: single any-team stack model, drop draw
  heuristic".
- Do not commit this plan, the handoff, or any run output. Do not push or merge.

---

## Round 2 spec (final round). No numeric bar changes (P1-P9 and the test 3 bounds stay as they are)

### Item 1: test_11_patch_delegates
Fixture confirmed by a planner run. The per-team optima are:

| target_team | optimum | same lineup as the ANY optimum (135.8687)? |
|---|---|---|
| A | 135.8687 | yes |
| B | 134.7188 | no |
| C | 134.3122 | no |
| D | 133.2509 | no |

So B, C and D genuinely discriminate between a wrapper that delegates and one that ignores target_team.

Change test 11 to loop over `["A","B","C","D"]`, with `solve(team)` parameterized:
1. Collect all `before[team]` with the original function installed.
2. Install the patch twice (keep the idempotence and `_ORIG_ADD_STACK is orig` asserts).
3. Collect all `after[team]`.
4. For each team, assert:
   - the ids are equal;
   - the projection sums are within 1e-9;
   - the selected QB's team equals `team`.
5. Then assert:
   - `after["D"]` ids != the ANY_TEAM solve ids;
   - the ANY_TEAM objective >= every `after[team]` objective - 1e-9.
6. End with `sc._uninstall_any_team_patch()` and `assert opt.add_stack_constraints is orig`.

### Item 2: patch lifetime. DECISION = restore in finally
Restoring is better than a docstring-only note: `run()` is a library entry point, and a stale `_ANY_ELIGIBLE` from one slate
must not survive into the next call in the same process.
- Add `_uninstall_any_team_patch()`. If `_ORIG_ADD_STACK` is set, it restores `opt.add_stack_constraints`, then resets
  `_ORIG_ADD_STACK = None` and `_ANY_ELIGIBLE = frozenset()`.
- In `generate_candidates`, put one `try/finally` around everything from the parent-side install (MEAN solve) through the
  in-process `workers == 1` draw loop. The `finally` calls `_uninstall_any_team_patch()`.
- Spawned pool workers need no restore, because they exit with the pool.
- Add to the `_install_any_team_patch` docstring: "Process-global; not thread-safe. Callers must pair it with
  _uninstall_any_team_patch (generate_candidates does so in finally)."

### Item 3: unsupported stack options in ANY mode
Correction to the coordinator's spec: `solve_lineup` always forwards `game_stack_min_players` (at its default) to
`add_stack_constraints`, so raising on any non-zero value would fire on every call. It is also unused in qb mode by the
original function. Rule: in the ANY_TEAM branch, raise `ValueError` (same pattern as bring_back) if any of these hold:
- `kw.get("dog_stack_size")` is truthy AND `kw.get("dog_teams")` is truthy;
- `kw.get("mini_stack_type")` is not None;
- `kw.get("target_game")` is not None;
- `kw.get("bring_back_games")` is truthy.

`game_stack_min_players` is documented as ignored, because the original ignores it in qb mode too.

Confirmed by grep: `sim_candidates.py` passes none of these, so no current caller is affected.

Add `test_12_any_rejects_unsupported`: with the patch installed, a `solve_lineup(..., target_team=ANY_TEAM,
dog_stack_size=2, dog_teams=frozenset({"A"}))` raises `ValueError`. Uninstall afterwards in a finally.

### Commit
One commit, C3, with all the round-2 changes to `scripts/sim_candidates.py` and `scripts/test_sim_candidates.py`. The message is:
"sims step 1 round 2: patch-delegation test over all teams, restore patch in finally, reject unsupported ANY options", then a
blank line, then `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

Re-run P2 (all tests, including 11 and 12), P1 (3-file diff), and a 60-draw P6 spot check. Do not push or merge. The plan,
the handoff and run output stay uncommitted.
