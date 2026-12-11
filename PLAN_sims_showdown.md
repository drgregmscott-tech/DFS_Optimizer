# PLAN: Sim (GPP) mode for DK Showdown slates (2026-12-10)

Local plan doc. Do not commit. Planner: Opus. Builder: Sonnet. Reviewer: Opus.

**Owner's goal (verbatim, from the handoff):** "Handoff: Add Sim (GPP) mode to Showdown slates. Goal: Extend the opt-in
Sim (GPP) build mode, which already works for DK Classic, to Showdown slates. The owner wants to build Showdown lineups
from the same sims-based selection layer."

**Restated:** the owner picks a DK Showdown slate in the UI, chooses Sim (GPP), and gets Showdown lineups (1 CPT + 5
FLEX) picked by the same rule as Classic: score sim-draw candidates against a simulated ownership field and pick by
dup-adjusted top-1% equity. The Classic sim path, the standard optimizer and all Classic tests stay as they are.

Everything below was checked against the code on `origin/main` (194c542b + UI slate saves, fetched 2026-12-10 09:44 CT)
and against local data. Line numbers are approximate.

---

## 0. Pass criteria (the reviewer checks only these)

| ID | Check | Pass bar |
|---|---|---|
| P1 | Classic unchanged | `test_sim_candidates.py`, `test_sim_select.py`, `test_sim_ui_export.py`, `test_sims_dispatch_validate.py` and `node scripts/test_sim_exclude_cap.js` pass. `git diff origin/main -- scripts/optimizer.py scripts/sim_field.py scripts/classic_field.py scripts/sim_joint.py scripts/sim_candidates.py scripts/showdown_field.py data/optimizer_presets.json .github/workflows/run_optimizer_dispatch.yml` is empty. A Classic sim run on wk14 main (seed fixed, local) gives byte-identical `sim_lineups_*.csv` and scores before/after the branch. |
| P2 | Showdown scoring | Every sim row: mean == `final_projection` within 1e-6 (CPT and FLEX rows). CPT row draw == 1.5 x FLEX row draw exactly. K rows have sd within 10% of `sigma` (not constant). |
| P3 | Showdown legality | Every candidate and pick passes `optimizer.validate_showdown_lineup` (1 CPT + 5 FLEX, cap $50,000, distinct players, both teams) plus the hard rules sent (require-CPT-QB, CPT position excludes, no skill vs opposing DST), locks (incl. `pid:CPT`) and excludes (incl. `pid:CPT`). |
| P4 | Field | Exactly `field_n` lineups, no resampling with replacement, all legal. Report per slate: CPT own MAE, FLEX own MAE, CPT-team split error, unique fraction, top-lineup share. Compared with real DK fields on every slate that has a results file (section 2.4). |
| P5 | End-to-end local | `dk_showdown_wk14_MIN_NE_10Dec2026`, contests `se` and `3max`: status ok, picks legal, export CSV has 6 rows per lineup with `roster_role`, CPT row first, CPT `site_player_id` is the CPT row's id. |
| P6 | GitHub | One cold and one warm run from the UI after merge (or `workflow_dispatch` per section 5). Cold <= 10 min, warm <= 5 min, both measured and reported. The UI timing hint uses the measured numbers. |
| P7 | UI | Sim (GPP) is enabled on a DK Showdown pool, disabled with a reason on FD. A Showdown sim result renders in the existing lineup viewer and the Sim panel with Showdown field numbers. Standard Showdown build dispatch URL byte-identical to main for the same control state. |
| P8 | Exposure smoke | One before/after on a real slate: no player stuck at 0% who is in the top-5 projected, no player > 70% in 3max picks unless locked. Report CPT position mix of picks vs field. |

**Stop rule.** Any miss: report the measured number and stop. No retuning inside the round.

---

## 1. Scoring and roster

### 1.1 What the data looks like (verified)
- A DK Showdown `final_projections_dk_dk_showdown_*.csv` has **two rows per player**, same `player_id`, different
  `site_player_id`, `roster_role` CPT/FLEX, `slate_format == "showdown"` (wk14 MIN_NE: 54 + 54 rows, 47 + 47 with
  projection > 0).
- The CPT row already carries 1.5x `salary`, `final_projection` and `sigma` (Jefferson 16,500 / 32.256 / 15.23 vs
  11,000 / 21.504 / 10.15). The stat columns (`proj_targets`, `proj_pass_att`, ...) are **identical** on both rows.
- `estimated_ownership_pct` sums to 100 on CPT rows and 500 on FLEX rows.
- `SITE_CONFIGS["dk"]["showdown"]` (`ingest_salaries.py` ~263): slots `CPT + 5 FLEX`, cap 50,000, `n_teams` 2,
  `min_per_team` 1, `captain_score_multiplier` 1.5.

### 1.2 How CPT is handled today
| Function | CPT handling | Use for Showdown sims |
|---|---|---|
| `optimizer.solve_lineup` (~2241) | None. Positional classic slots, QB stack. | **Classic-only.** Do not use. |
| `optimizer.solve_showdown_lineup` (~4019) | Row-keyed ILP over `_row_key` = `player_id::role`; CPT 1.5x comes from the row's own salary/projection; CPT/FLEX mutex; >= 1 per team; `optimization_projection` is a Series indexed by `_row_key`; all `sd-*` rules. 0.27 s per solve on wk14 MIN_NE (local). | **Reuse as is** for candidates. |
| `optimizer.load_showdown_pool`, `assign_showdown_roster_slots`, `validate_showdown_lineup`, `drop_excluded_rows`, `parse_lock_spec`, `parse_exclude_spec` | Row-keyed. | Reuse. |
| `sim_joint.simulate_joint` | Per **player**; no CPT. **No kicker model**: a K row is neither offense nor DST, so its raw row is zeros and `_marginal_remap`'s fallback sets it to a constant (= mean). | Reuse internals on **FLEX rows only**; add K (1.3). |
| `sim_candidates.py` | Refuses showdown (`run` ~477, `main` ~631). `CandRules`, `eligible_stack_teams`, `_any_team_stack_constraints`, `_solve_one`, `validate_candidates`, `pool_shortage_reason` (uncommitted WIP) are **Classic-only**. `make_lams`, `build_sim_pool`, `measure_t2` are generic. | New module; import the generic helpers. |
| `sim_select.py` | `ROSTER_SIZE = 9`, `_inc_ids` asserts 9, `load_candidates` keys incidence on `player_id` (collides on Showdown), `score_candidates` calls `_inc_ids` and `sim_field.field_matrix`, `_lineups_long` uses `assign_roster_slots` and `set_index("player_id")` (would return both rows), `validate_picks` checks a QB+1 classic stack. `dup_counts`, `greedy_select`, `paired_diff` are generic. | Generic parts reused through small additive kwargs (1.4); rest in a new module. |
| `sim_ui_export.py` | Hard-codes 9 rows per lineup; `REQUIRED_COLS` has no `roster_role`. | Additive change (step B7). |

### 1.3 Changes for CPT scoring (design)
**Row space.** Work in Showdown *row* space (CPT and FLEX rows of `fp`), not player space.
1. Simulate players once on the FLEX rows only: `sim_joint.pool_from_final_projections(fp_flex)`. Feeding both rows
   would list every receiver twice in the team's target pool and break the Dirichlet shares. The builder must assert that
   `player_id` is unique in the frame passed to `_joint_run`.
2. **Kicker:** after `_joint_run`, give each active K row a raw draw `mu + sigma * z`, `z = (Gamma(4,1) - 4) / 2` (the
   same shape DST uses), times `ENV[team] ** k_env_beta` (`info["env"]` already holds the per-team env series). Then run
   the existing `_marginal_remap` (the LS branch fits mean and sd exactly). The `k_env_beta` default is Greg's call (Q6).
3. CPT row draw = **1.5 x** the same player's FLEX row draw, the same draw index. Because CPT `final_projection` = 1.5 x
   FLEX exactly, CPT means come out exact with no second remap. Never multiply a CPT row's own projection again
   (SHOWDOWN_RULES "Mechanics").
4. Output: `pts_rows[2m, S]` float32 aligned to `fp` row order, plus the row keys.

**Roster shape and cap.** Nothing new to write. `solve_showdown_lineup` already enforces 1 CPT + 5 FLEX, the $50,000
cap, CPT/FLEX mutual exclusion and >= 1 per team. The field sampler enforces the same (cap, min salary, not all one team,
distinct players).

**Candidate objective per draw j:** `proj_row = final_row + lam * (draw_row_j - final_row)` as a Series indexed by
`_row_key`, passed as `optimization_projection`. The `sd-*` soft terms are added by the solver itself. MEAN
(`optimization_projection=None`) is always included. Dedupe on the sorted tuple of row keys: CPT-Jefferson and
FLEX-Jefferson lineups are different DK entries.

### 1.4 Minimal generic change to `sim_select.py` (additive; defaults keep Classic identical)
- `_inc_ids(inc, roster_size=ROSTER_SIZE)`
- `score_candidates(..., roster_size=ROSTER_SIZE, field_mat=None)`: use `field_mat` if given, else
  `sim_field.field_matrix(field)`.
- `player_readout(..., field_mat=None)`: same pattern.

No other edit to `sim_select.py`. P1's byte-identical Classic run is the guard.

---

## 2. Field model

### 2.1 Recommendation: (a) a separate Showdown field module, `scripts/sim_field_showdown.py`
- It forks the existing `scripts/showdown_field.py` `simulate_field`, the same way `sim_field.py` forked
  `classic_field.py`. `showdown_field.py` stays untouched, because `analysis/showdown_own/*` imports it.
- Why not generalize `sim_field.py`: the Classic sampler is built from slot structure (QB, then "hot" teammate slots
  drawn from `STACK_K_PROBS`, RB/WR/TE/FLEX/DST slots, salary floor $49,700). None of that carries over to CPT + 5
  FLEX. Generalizing it would put the Classic field cache keys and tests at risk for no reuse.
- `showdown_field.py` already has the right core: CPT and FLEX ownership vectors, iterative fitting (IPF) of draw weights
  on accepted lineups, the cap and min-salary window, both teams required, and an optional `split_target`.

**Two defects to fix in the fork (measured, scratch scripts, not committed):**
1. **The final step resamples with replacement** (`rng.choice(..., replace=True)`), the same defect `sim_field.py` fixed
   for Classic. It inflates duplicates.
2. **It keeps only one final batch.** With the defaults (150k batch, min salary 48,500), the last batch accepted only
   2,004 / 3,473 / 4,484 lineups on wk8 CAR_GB / wk5 TB_DAL / wk9 JAX_BAL. That is below a 5.9-8.9k field, so the
   resample duplicates rows heavily. Fork fix: accumulate batches at the best weights until `field_n` are accepted, keep
   the first `field_n`, and give up after 5 empty batches (same as `sim_field.simulate_field_accum`).

**Fork API:**
- `build_field_sd(fp, field_n, seed, cache_dir, min_salary=48500, split_target=None) -> (F[N,6] row indices into fp, info)`.
  Column 0 is the CPT row; columns 1-5 are FLEX rows.
- npz cache keyed by the sha256 of row keys, salary, CPT/FLEX ownership, n, seed, flags and the module's bytes.
- `field_summary_sd`: CPT own MAE and max, FLEX own MAE and max, CPT-team split (k = 1..5), unique fraction, top-lineup
  share, salary quantiles.

### 2.2 Showdown ownership data that exists locally (DK only)
- `data/ownership_actual_log.csv`: **17 DK Showdown slates, Wk1-9** (1,210 rows: 486 CPT / 724 FLEX), contest type
  `single_entry_gpp` (1,145 rows) or unknown. No FD rows; FD Showdown ownership does not exist and is not to be made up.
- `data/ownership_raw_dk_*showdown*.csv` (the raw sources for the log) and `data/ownership_model_showdown_dk.json`
  (trained on 15 slates, Wk1-8; committed 2026-11-02).
- **Logging gap:** real DK results files exist for 5 Showdown contests that are **not** in the ownership log: Wk9
  BUF_MIN, Wk11 CIN_WAS / IND_HOU / MIN_SF, Wk12 GB_LAR (`data/contest_results/...`). Logging them (Stage 6/7) gives 5
  more out-of-sample slates (Q8).

### 2.3 Calibration of our pre-lock Showdown ownership vs real (computed 2026-12-10 from the log)
| Role | Corr (mean / median) | MAE pp | MAE, players >= 1% real | Max error pp (mean per slate) | Top-5 real chalk bias pp |
|---|---|---|---|---|---|
| CPT | 0.81 / 0.83 | 2.12 | 3.92 | 14.0 | **-3.4** (17 of 17 slates under) |
| FLEX | 0.88 / 0.90 | 4.52 | 7.11 | 24.0 | **-6.1** (15 of 17 slates under) |

- **Truly out of sample: only Wk9 JAX_BAL and TB_CHI**, because the model was trained on Wk1-8. There: CPT corr
  0.92 / 0.87; FLEX corr 0.88 / 0.90; FLEX top-5 bias -13.5 / -4.8 pp.
- Wk1-8 numbers are in-sample for the 2026-11-02 refit. The "at lock" estimates for the 2026-11-02 backfilled slates
  (Wk4 ATL_NO, Wk5-8) may have been reconstructed rather than captured at lock. Treat the table as optimistic.
- `SHOWDOWN_RULES.md` quotes "0.56 correlation with the real field". That figure comes from the 2026-09-28 FC-history
  study with a different ownership rebuild, not from this log. The two numbers are not in conflict, but nobody should
  cite 0.56 as the current model.
- **What this means for sims:** we under-own the chalk. The simulated field is therefore too flat at the top, and
  chalk-heavy candidates look less duplicated than they are.

### 2.4 Field vs real DK fields (scratch measurement, current `showdown_field` sampler on our ownership)
| Slate | Real entries | Real unique frac | Real top lineup share | Sim top lineup share (no resample) | Real vs sim CPT-team split, max gap |
|---|---|---|---|---|---|
| wk3 ATL_GB | 8,871 | 0.378 | 0.68% | 0.45% | 8.4 pp (k=5) |
| wk5 TB_DAL | 8,873 | 0.381 | 2.58% | 1.09% | 2.5 pp |
| wk8 CAR_GB | 5,905 | 0.423 | 1.44% | 0.90% | 6.2 pp |
| wk9 JAX_BAL | 5,915 | 0.396 | 2.57% | 1.29% | 6.5 pp |

- Across the 22 DK Showdown results files on disk, **61-80% of entries in SE-size fields (2.4-8.9k) sit in a duplicated
  lineup**, unique fraction 0.34-0.55, and the most-played lineup has 40-296 copies.
- The sim reproduces the team-split shape reasonably well, but puts only **~0.4-0.7x** the real share on the single
  most-duplicated lineup.
- The real duplicate "head" is optimizer-chalk, not ownership marginals. This is the biggest calibration risk for
  Showdown, because duplicates are what equity divides by.
- **Step B4 measures this on all 22 files.** Whether v1 adds an "optimizer-chalk share" to the field is Greg's call (Q5).

---

## 3. Contest types

**What the repo shows Greg actually plays in DK Showdown** (`gmscott81` rows in `data/contest_results/**/dk_showdown_*`):
- 22 contests, 2026 Wk1-12. **21 had one entry**; wk8 PHI_WAS had 2 entries in a 2,368-entry field.
- Field sizes: 2,368-8,878 for 20 of them, plus two large ones (KC_SEA 47,327; CHI_TB 41,457), each with one entry.
- The ownership log calls them `single_entry_gpp`. One log source names a "SE3max" contest (wk2 NYG_LAR).
- Presets: `showdown_se` (3 lineups) and `showdown_gpp` (100 lineups, "150-max"). There is no evidence on disk that he
  plays Showdown 20-max or 150-max.
- No FD Showdown contest results; the only FD Showdown projection file is preseason/Wk1 NE_SEA.

**Construction rules vs contest types.** The brief's memory line ("K and 5-1 not supported, RB/WR CPT supported") is
about construction rules, and it is stale. Verified against `SHOWDOWN_RULES.md`:
- **RB/WR-only CPT: NOT supported** as a restriction (revised at n=49 and n=142; forcing it cost ~2 percentile points).
- **DST CPT** is hard-excluded (`--sd-exclude-cpt-positions DST`, Supported).
- **K CPT** is soft-penalized only (Weak).
- **5-1 is no worse than 4-2** (CI spans 0). Only a CPT-heavy 4-2/5-1 gets the soft `--sd-heavy-side-cpt-penalty`.
- "At most one K" is a harmless preference, not enforced.

The sims inherit these rules as the explicit `sd-*` values sent per build (section 4). They are not new contest gates.

**Supported list (backend and UI gate), pending Q3:**
- `site == "dk"`, Showdown pool, `contest in {"se", "3max"}`.
- `cash` is refused (same as Classic). `20max` is refused for Showdown until Greg asks for it.
- FD: refused ("no FanDuel ownership exists").

---

## 4. Stacking

- **Showdown has no QB+N stack mechanism, by design.** `optimizer.main` (~5936) rejects `--stack-mode` on a Showdown pool.
  The presets omit it, and "Showdown stacking is handled entirely by the sd-* flags".
- **"No bring-back" cannot apply.** DK requires both teams (`min_per_team` 1).
- **So QB+1 / no bring-back is a Classic rule.** For Showdown sims:
  1. `stack_size` / `bring_back` are **rejected** for Showdown at every layer (Worker 400, workflow `bad()`, script
     `SystemExit`). They are never silently dropped or remapped.
  2. The structural rules are passed **explicitly on every build**, never read from a preset default:
     `--sd-require-cpt-qb`, `--sd-exclude-cpt-positions`, `--sd-k-cpt-penalty`, `--sd-qb-partner-bonus`,
     `--sd-cheap-tier-penalty`, `--sd-cheap-tier-range`, `--sd-stack-cap`, `--sd-stack-cap-penalty`,
     `--sd-heavy-side-cpt-penalty`, `--allow-skill-vs-opp-dst` (off by default).
  3. The UI sends the values currently shown in its Showdown rule controls. Those controls default to the `showdown_se`
     bundle (`index.html` ~1920, ~5943-5960). The sim reads them with a new helper, so the standard dispatch code is not
     touched.
  4. The script's meta records the exact rule values used, and the Sim panel shows them under "Assumptions".
- **Q1:** does Greg want a Showdown analogue of QB+1 (for example "if a QB is rostered, at least 1 own pass-catcher")?
  The default plan is no new rule.
- **Q2:** do the UI's current controls drive the sims, or a fixed bundle?

---

## 5. Dispatch (outline)

**Routing:** `format = "showdown"` if and only if `slate_id` matches `^dk_showdown_[A-Za-z0-9_-]{1,52}$`. All 40+ real
Showdown slate ids have that prefix. The scripts then confirm `slate_format == "showdown"` from the file; a mismatch is
an error. No new workflow input is needed for the format.

**`run_sims_dispatch.yml`** (extend it, keep workflow ID 447712181):
- Add one `workflow_dispatch` input, `sd` (string), for a total of 10 inputs.
- `repository_dispatch` carries the `sd_*` keys in `client_payload.params`. The validate step folds both into one
  canonical `sd` string.
- **Validation (showdown branch only):**
  - `contest` in {se, 3max}.
  - `stack_size` must be empty, else `bad("stack size does not apply to Showdown")`.
  - `lock` / `exclude`: the existing `ids()` pattern unchanged (it already allows `pid:CPT`).
  - `sd_require_cpt_qb` in {true, false}.
  - `sd_cheap_tier_penalty`, `sd_stack_cap_penalty`, `sd_qb_partner_bonus`, `sd_k_cpt_penalty`,
    `sd_heavy_side_cpt_penalty`: `^[0-9]{1,2}(\.[0-9]{1,3})?$`.
  - `sd_stack_cap`: `^[0-5]$`.
  - `sd_cheap_tier_range`: `^[0-9]{1,5}:[0-9]{1,5}$` with low < high.
  - `sd_exclude_cpt_positions`: `^(QB|RB|WR|TE|K|DST)(,(QB|RB|WR|TE|K|DST)){0,5}$`.
  - `sd_allow_skill_vs_opp_dst` in {true, false}.
  - Output `format=showdown|classic` and `sd=<canonical k=v;k=v>`. `pkey` for showdown hashes `[format, sd, seed, lock,
    exclude]`.
- **Classic branch:** the existing lines and messages are untouched. Classic error strings must stay byte-identical,
  because `test_sims_dispatch_validate.py` regex-extracts them.
- **Run step:** `if [ "$FORMAT" = showdown ]` runs `sim_candidates_showdown.py`, `sim_select_showdown.py`, then
  `sim_ui_export.py`; `else` runs the existing commands verbatim.
- **Caches:**
  - Add two cache steps gated on `format == 'showdown'`, with keys `simfield-sd-...` / `simcand-sd-...`.
  - The `hashFiles` lists add `scripts/sim_*_showdown.py`, `scripts/showdown_field.py`, `scripts/sim_select.py`, and
    the existing step-1 data inputs.
  - The Classic cache steps get `&& steps.in.outputs.format == 'classic'` added to their `if:`; their keys do not change.
- **Commit, error-marker and concurrency blocks:** unchanged.
- **Known behavior change, the only one:** a `dk_showdown_*` slate sent to the sim workflow used to fail with "Showdown
  slates are not supported". It now runs.
- **Pre-merge testing:** the brief says `workflow_dispatch` works only from main. The pre-merge gate is therefore the
  local end-to-end run plus the validator tests. The GitHub cold/warm run (P6) happens after merge. If
  `gh workflow run run_sims_dispatch.yml --ref <branch>` does run the branch file (it was used for U4 earlier), use it,
  and read results with `gh api ...?ref=<branch>`.

**`optimizer_api.js`:**
- In `handleDispatchSims`, add one line right after the `validSlateId` check:
  `if (/^dk_showdown_/.test(slateId)) return handleDispatchSimsShowdown(url, env, slateId);`
- The new function mirrors the existing one:
  - Same site check: `dk` only, with the message "Sim builds are DraftKings only; FanDuel has no ownership data".
  - Contest in {se, 3max}.
  - `stack_size` present gives a 400.
  - `lock` / `exclude` use the **same** regex and messages, via a shared constant. Do not edit the existing `simPatterns`
    literal; `test_sim_exclude_cap.js` regex-extracts it.
  - The `sd_*` regexes are the same as the workflow's.
  - Event `run_sims_request`, `params.format = "showdown"`.
- `handlePollSims`: unchanged (request-scoped files are the same).
- Update the ping build marker. The owner deploys the Worker; agents never do.

---

## 6. UI (outline, `dfs_optimizer_frontend/index.html`, sim section ~6060+ only)

- `simBlockedReason()`:
  - FD: "Sim builds are DraftKings only."
  - DK Showdown pool: allowed. DK Classic: allowed as today.
- `updateBuildModeUi()`: on a Showdown pool, show only the supported contests (SE, 3-max) and hide 20-max. Restore all
  three options on Classic.
- `buildSimParams()`: on Showdown,
  - Send no `stack_size`.
  - **Locks must send `pid:ROLE`.** Today's filter `state.locked.dk[pid] === true` silently drops Showdown role locks,
    because those hold "CPT"/"FLEX". Mirror the standard path's `(v === true) ? pid : pid + ":" + v`.
  - Excludes are sent as-is (`pid:CPT` tokens).
  - Add the `sd_*` values through a new `buildSimSdParams()` that reads the same controls (copy the reads, do not
    refactor the standard path).
- Timing hint: on Showdown, "First Showdown sim build for a slate takes about N min; later builds on unchanged
  projections about M min", with N and M taken from P6's measured cold and warm runs (planning estimate ~5 / ~2 min).
- `renderSimPanel`:
  - If `meta.format === "showdown"`: show the CPT/FLEX ownership errors, CPT-team split error, unique fraction and
    top-lineup share instead of "stack-k max error".
  - Show the `sd-*` values used.
  - The readout table gets a Role column (the CPT and FLEX rows of a player are separate rows).
- `showSolvedLineup("dk", rows, true)` already detects Showdown from the `roster_role` column. The export must not
  include `slate_format`.

---

## 7. Build list (ordered; each step is one Sonnet task)

| # | Step | Files | Done when |
|---|---|---|---|
| B0 | Branch `feature/sims-showdown` from `origin/main`. Do not carry the uncommitted `pool_shortage_reason` WIP (Q7). | git | `git status` shows only allowed untracked files; the 4 Classic sim tests + JS test pass on the branch. |
| B1 | Additive kwargs in `sim_select.py` (1.4). | `scripts/sim_select.py`, new `scripts/test_sim_select_generic.py` | Classic tests pass. The new test shows a default call == an explicit `roster_size=9` call on a synthetic case (arrays equal), and a 6-slot synthetic case scores correctly against a hand-computed answer. |
| B2 | `simulate_joint_showdown` (1.3) with the K draw and 1.5x CPT rows. | new `scripts/sim_joint_showdown.py`, new `scripts/test_sim_joint_showdown.py` | P2 on wk14 MIN_NE and one more slate. The pool passed to `_joint_run` has unique `player_id`. `sim_joint.py` is unchanged (P1). Report corr(K, own QB) and corr(QB, WR1) in meta. |
| B3 | Showdown field fork (2.1). | new `scripts/sim_field_showdown.py`, new `scripts/test_sim_field_showdown.py` | Exactly `field_n` legal lineups on 4 slates. Deterministic per seed; a cache hit returns identical arrays. No `replace=True` sampling. |
| B4 | Field-vs-real report on all 22 DK Showdown results files (unique fraction at real entry count, top-lineup share, CPT-team split, salary q10/50/90). | new `analysis/sims_showdown/field_vs_real.py` + `RESULTS.md` | Table written with real vs sim per slate. **Stop and send to Greg (Q5) before B6 if the top-lineup share ratio is < 0.7 on the median slate.** |
| B5 | `sim_candidates_showdown.py`: per-draw `solve_showdown_lineup` with explicit `sd-*`, locks/excludes with roles, MEAN, dedupe on row keys, validation, `--out-dir` outside repo, refuse classic/FD/stack flags. | new `scripts/sim_candidates_showdown.py`, new `scripts/test_sim_candidates_showdown.py` | wk14 MIN_NE, 600 draws: 0 validation failures, <= 1% infeasible, unique candidate count and runtime reported. `--lock <pid>:CPT` gives that CPT in 100% of candidates; `--exclude <pid>:CPT` gives 0%. |
| B6 | `sim_select_showdown.py`: field (B3), sims (B2, seed+1), `score_candidates(roster_size=6, field_mat=F)`, `greedy_select` on player-id sets, Showdown legality check, confirm set (seed+3), lineups via `assign_showdown_roster_slots` indexed by `_row_key`, per-row readout. `CONTESTS_SD` per Q3/Q4; cash refused. Optional `--extra-lineups` maps (player_id, roster_role) to rows. | new `scripts/sim_select_showdown.py`, new `scripts/test_sim_select_showdown.py` | P3 + P5 locally for `se` and `3max`. Meta has `format`, `roster_size: 6`, the `sd` rules, the Showdown field summary, assumptions, and a waived/known-gap list carrying the B4 numbers. |
| B7 | `sim_ui_export.py`: rows per lineup = `meta.roster_size` (default 9); add `roster_role` to required columns when `format == showdown`; take waived lines from meta when present. | `scripts/sim_ui_export.py`, extend `scripts/test_sim_ui_export.py` (new test functions only) | Old tests pass unchanged; new Showdown test: 6 rows per lineup, CPT first, salary <= 50,000, `roster_role` present, no `slate_format` column. |
| B8 | Local end-to-end: B5 + B6 + B7 on wk14 MIN_NE (se, 3max) + Classic regression run. | none (scratch out-dirs) | P1 byte-identical Classic run, P5, P8 numbers reported. |
| B9 | Workflow (section 5). | `.github/workflows/run_sims_dispatch.yml`, extend `scripts/test_sims_dispatch_validate.py` | Classic validator checks unchanged and pass. New checks: each showdown rule accepts a good value and rejects a bad one; stack_size + showdown is rejected; classic `pkey` formula unchanged. `actionlint` (if available) clean; no `${{ }}` inside `run:` bodies. |
| B10 | Worker (section 5). | `cloudflare_worker/optimizer_api/optimizer_api.js`, new `scripts/test_sim_showdown_worker.js` | `node scripts/test_sim_exclude_cap.js` passes unchanged. The diff of existing functions is 1 added line. The new test drives `handleDispatchSimsShowdown` with a stubbed `fetch`: good input dispatches with `format: "showdown"`; FD, 20max, `stack_size` and a bad `sd_*` each return 400 with a specific message. |
| B11 | UI (section 6). | `dfs_optimizer_frontend/index.html` | Browser preview with `fetch` stubbed: Showdown pool, Sim enabled, contest options se/3max, dispatch URL carries `pid:CPT` locks and `sd_*`, no `stack_size`. FD shows the reason. Standard Showdown and Classic dispatch URLs byte-identical to main (3 control states). Stubbed poll renders 6-slot lineups and the Showdown panel with no console errors. |
| B12 | Post-merge live: owner merges PR(s), deploys the Worker, then one cold + one warm UI run on a current Showdown slate. Set the timing hint from the numbers. | — | P6, P7 measured and reported. |

Suggested PR split (same as Classic): PR1 = B1-B10 (inert until called), owner deploys the Worker, PR2 = B11.

---

## 8. Decisions for Greg (the builder must not make these)
1. **Q1 Stacking:** QB+1/no bring-back is Classic-only. DK Showdown requires both teams and the optimizer rejects
   stack-mode there. OK to use only the `sd-*` rules for Showdown sims, or do you want an "if QB, then 1+ own
   pass-catcher" rule?
2. **Q2 Rule weights:** should Showdown sim candidates use the `sd-*` values currently set in the UI (default
   `showdown_se`), or always the `showdown_gpp` bundle?
3. **Q3 Contests:** Showdown sims for SE and 3-max only (what the repo shows you play), or also 20-max / 150-max?
4. **Q4 Contest size:** when the box is blank, default SE 6,000 / 3-max 9,000 (your real fields are mostly 2.4-8.9k),
   or make the size required for Showdown? Duplicates scale with it.
5. **Q5 Field duplicates:** the sim field puts ~0.4-0.7x the real share on the most-duplicated lineup. Ship v1 with that
   shown as a warning, or first add an "optimizer-chalk" share to the field, calibrated on the 22 real Showdown fields
   (one extra build step)?
6. **Q6 Kicker:** should the kicker move with his own offense in the sim (fixed loading in v1), or stay independent?
7. **Q7 WIP:** `scripts/sim_candidates.py` has uncommitted `pool_shortage_reason` changes (not on main). Land them
   first, or leave them out of this work?
8. **Q8 Logging:** log the 5 unlogged Showdown contests (Wk9 BUF_MIN, Wk11 x3, Wk12 GB_LAR) before calibrating, so the
   calibration has 7 out-of-sample slates instead of 2?
9. **Q9 FD:** confirm FanDuel Showdown stays out (no real FD ownership exists).

---

## 9. Test plan
- **Classic (must pass, unchanged):** `test_sim_select.py`, `test_sim_ui_export.py`, `test_sim_candidates.py`, plus
  `test_sims_dispatch_validate.py` and `test_sim_exclude_cap.js`. Plus P1's byte-identical wk14 Classic sim run
  (fixed seed, local) before vs after.
- **New Showdown unit tests:** `test_sim_select_generic.py` (B1), `test_sim_joint_showdown.py` (B2: means, 1.5x, K sd,
  unique player ids), `test_sim_field_showdown.py` (B3: legality, exact n, no resampling, determinism, cache),
  `test_sim_candidates_showdown.py` (B5: role locks/excludes, hard rules, refusals), `test_sim_select_showdown.py` (B6:
  legality, distinct CPT ids, row-key indexing never returns two rows per player), the Showdown cases in
  `test_sim_ui_export.py` (B7), the dispatch validator cases (B9), and `test_sim_showdown_worker.js` (B10).
- **Local end-to-end:** wk14 MIN_NE `se` and `3max` produce a valid lineup set (P3, P5) and the P8 exposure smoke
  check. Run with `venv/Scripts/python` (system Python has no pandas).
- **GitHub:** one cold and one warm run (P6), plus one error path: `contest=20max` on a Showdown slate gives a Worker 400
  and a workflow `error.txt`.
- **Browser:** Showdown panel check as in B11, then live after deploy (P7).

## 10. Open risks (numbers where available)
1. **Duplicate head under-modeled:** the most-played lineup's share is 0.45-1.29% in the sim vs 0.68-2.58% real
   (~0.4-0.7x) on 4 slates, while 61-80% of real SE-size Showdown entries are duplicates. Chalky candidates' equity
   will be overstated, so the sims will lean chalkier than they should.
2. **Ownership under-owns the chalk:** top-5 chalk under-estimated by 3.4 pp at CPT (17/17 slates) and 6.1 pp at FLEX
   (15/17). Only 2 slates are truly out of sample (FLEX top-5 bias there: -13.5 and -4.8 pp). The field inherits this.
3. **No kicker in `sim_joint`:** K is a constant today, yet K is real FLEX chalk (wk14 Reichard 27% FLEX). B2 adds a
   simple K draw; its correlation with the offense is uncalibrated.
4. **Correlation not fit for single games:** the D1 v2 params (`game_env_sd` 0.24 etc.) come from Classic. There is a
   known miss (WR corr ~0.30 vs 0.338; RB1 too high). In Showdown, the CPT x1.5 multiplies any correlation error.
5. **Unproven, thin sample:** Greg's Showdown cash rate fell from 5/7 (Wk1-4) to 1/8 (Wk5-8) with no cause found;
   QB-CPT is a thin lead (p=0.18, n=16). Sims add no validation. Results are selection from sims and will be labeled
   "Unproven against real contests".
6. **Field acceptance:** the current sampler accepted 2.0-4.5k lineups per final batch, below a 6-9k field. The fork
   must accumulate batches. Min salary 48,500 was fit on Wk1-2 only; B4 re-checks salary use on 22 slates.
7. **Brittle source-regex tests:** `test_sims_dispatch_validate.py` and `test_sim_exclude_cap.js` extract regexes and
   error branches from the workflow and Worker text. Any edit to those lines breaks them, so the new code must not
   touch the existing literals.
8. **Timing:** the planning estimate is cold ~5 min / warm ~2 min (0.27 s per Showdown ILP solve locally, 600 draws
   on 4 workers). It has not been measured on Actions yet; the UI hint must use the P6 numbers.

---

## Addendum 2026-12-10 (after Greg's review): scope = "works like Classic", no result validation

Greg's words: "We aren't validating any results, we are just making sure the sims work on showdown slates too." And:
"We just want the sims to work just like they do for the classic slates, but on the showdown slates."

### A1. P8 is dropped
**What it checked:** after a real build, no top-5 projected player sits at 0% and no player is in more than 70% of
3-max picks.

**Why it was there:** the 2026-12-09 handoff guardrail asks for "one before/after exposure smoke check on a real pool",
and memory `feedback_validate_exposure_not_just_accuracy` says the same. Both were written for changes to *what* gets
rostered.

**Why it goes:** this work only adds a format. The Classic sim acceptance (PLAN_sims_ui_integration U1-U8) has no
exposure bar. P8 judged outcomes, which Greg did not ask for.

**Replacement F8 (functional parity with Classic), on `dk_showdown_wk14_MIN_NE_10Dec2026`, `se` and `3max`, fixed seed:**
- `sim_select_showdown` meta `status == "ok"`, and `len(picks) == n_pick` (1 and 3).
- 3-max picks are pairwise distinct, share at most `max_shared` players, and each passes P3.
- The candidate pool holds MEAN plus more than one sim candidate. Report the unique count; there is no floor, same as
  Classic.
- The export renders in the UI with the lineups, the Sim panel and the readout table.

These are the same checks Classic passes today: status, pick count, legality, overlap cap and export contract. Nothing
about which players were picked.

### A2. The duplicate gap is a calibration note, not a blocker
**Finding:** the field's top lineup gets about 0.33x its real share, on 21 of 22 slates.

**Why it does not block "works like Classic":**
- The duplicate machinery runs: the field is built from our ownership, duplicates are counted, and equity is divided by
  1 + expected dups.
- That is exactly the Classic mechanism. Classic also ships with a known field gap, its own waived S5 ownership error.

**Recommendation:** no optimizer-chalk share. Record the gap the way Classic does:
- Add one line to the Showdown `WAIVED_CHECKS` in `scripts/sim_select_showdown.py`: "Field top-lineup share ~0.33x
  real on 21/22 DK Showdown slates (analysis/sims_showdown/RESULTS.md); duplicates under-counted for chalk lineups.
  Waived by the owner 2026-12-10."
- That line then reaches meta and the UI banner through the existing path.
- P4's real-field comparison becomes informational only.
- Cost: one string, plus one test assertion that the line appears in meta.

### A3. Fixes (no design decision needed), on `feature/sims-showdown`
a. **Fallback banner.** In `dfs_optimizer_frontend/index.html` ~6267-6275, the Showdown `field_fallback` has no
   `accepted_at_stop`, so the banner prints "undefined". The same notice also appears again through `meta.warnings`.
   - When `meta.format === "showdown"`, show `ff.message` once in the banner and skip any `meta.warnings` entry equal
     to `ff.message`.
   - The Classic branch is unchanged.
   - Done when a stubbed Showdown meta with `fired: true` shows one banner with no "undefined", and the Classic stub
     renders as before.

b. **`data/ownership_actual_log.csv`.** Restore the two Wk9 `dk_classic_wk9_early_08Nov2026` rows to their exact
   `origin/main` text:
   - Omar Cooper Jr.: `22.116471124811238`
   - Tyler Warren: `22.541539536309116`

   Commit ac018376 rewrote the floats as `...1124` / `...0912`. Done when
   `git diff origin/main -- data/ownership_actual_log.csv` shows only added rows.

c. **Commit 27bab196** (branch HEAD, not pushed). Its trailer reads `Claude Sonnet 5.5`. Amend it to
   `Co-Authored-By: Claude Haiku 5.5 <noreply@anthropic.com>`, which matches the other 9 branch commits. This is a
   local amend only; do it before any push.

d. **Worker ping marker.** In `optimizer_api.js` ~1041, `build: "sims-cap-10000"` becomes
   `build: "sims-showdown-v1"`. That line is outside the regexes `test_sim_exclude_cap.js` extracts. Done when that
   test passes.

### A4. Round-2 build list changes
- **Remove:** P8.
- **Add:** F8 (A1), the waived line (A2), and fixes a-d (A3).
- **Changed:** B4's "stop and send to Greg" gate is closed by A2.
- **Unchanged:** P1-P7.

---

## Addendum 2026-12-10b: # Lineups and the Build panel settings drive Sim (GPP), Classic and Showdown

Greg's words: "I think it would be best if we can scope both the classic and showdown slates to generate the 20 lineups.
In my mind it should just follow the settings in the screenshot." And: "5 minutes is absolute maximum and for showdowns
it shouldn't be that long at all."

Panel in the screenshot:
- # Lineups 20, Max Exposure 100%, Uniqueness 1, Randomization 5%, Min Salary 49,000, Min Projection 0, Lambda 0.
- Position Exposure and FLEX Position Cap blank. Skill-vs-DST unchecked.
- Team Exposure Caps MIN:2, Min Team Players MIN:4. Preset Showdown SE.

Verified on `origin/main` (Classic) and `feature/sims-showdown` (Showdown). The sim UI (`buildSimParams` / `buildSimSdParams`)
sends only: contest, contest_size, stack_size (Classic) or sd_* (Showdown), lock, exclude.

### B-1. Settings map
| Panel setting | Classic sim today | Showdown sim today | Plan |
|---|---|---|---|
| # Lineups | Ignored; `n_pick` from `CONTESTS` (se 1, 3max 3, 20max 20) | Ignored; `CONTESTS_SD` (se 1, 3max 3) | **`n_lineups` -> `n_pick`** (1-150). Blank = the contest default. The contest select keeps setting only the default contest size. |
| Max Exposure % | Ignored | Ignored | Selection: new kwarg `greedy_select(..., max_exposure=None)` (generic, default None = today). A player becomes ineligible once he is in `floor(max_exp * n_pick)` picks, minimum 1. 100% = no-op. |
| Uniqueness | Ignored; `max_shared` 6 (picks differ by >= 3 of 9) | Ignored; `max_shared` 5 (differ by >= 1 of 6) | `max_shared = roster_size - uniqueness` (Classic 9-u, Showdown 6-u). Panel 1 gives Classic 8 and Showdown 5. |
| Randomization % | Not applied | Not applied | **Stay ignored** in Sim mode (Q-b1). The sim draws already supply variety. Independent noise breaks correlation (handoff gap 7: -3.0 pts on lineup #1 at 10%). Show "not used in Sim mode". |
| Lambda | Hard-coded 0 in candidate solves | Same (solver default 0) | Stay 0 (panel is 0). Show "not used in Sim mode". |
| Minimum Salary | Script supports `--min-salary` (`CandRules.min_salary` -> `solve_lineup`), but the workflow and UI never send it | Not passed (`solve_showdown_lineup` has `min_salary`) | Send it; candidate ILP floor in both. The field's own floor stays 49,700 Classic / 48,500 Showdown. |
| Minimum Projection | Ignored | Ignored | Pool filter before the candidate solves (same rule as `optimizer` ~3166). |
| Team Exposure Caps (TEAM:N per lineup) | Ignored (`solve_lineup` has `max_team_players`) | Ignored (`solve_showdown_lineup` has it) | Pass to the candidate ILP. Re-check in pick validation. |
| Min Team Players (Showdown) | n/a | Ignored (`solve_showdown_lineup` has `min_team_players`) | Pass to the candidate ILP and pick validation. Pre-check feasibility with `optimizer.validate_min_team_players_feasibility`. |
| Skill vs opposing DST | Always excluded (`CandRules` default True); UI checkbox ignored | **Honored** (`sd_allow_skill_vs_opp_dst` -> `--allow-skill-vs-opp-dst`) | Classic: add `--allow-skill-vs-opp-dst` sent from the same checkbox. |
| Position Exposure, FLEX Position Cap | Ignored | n/a | Blank in the screenshot. Leave unsupported in v1; show "not used in Sim mode" if set. |

**Conflict in the screenshot:** "max 2 MIN players" and "at least 4 MIN players" cannot both hold. The ILP is infeasible
in Standard mode too. The UI should block it with a plain message before dispatch (Q-b2).

### B-2. Getting 20 distinct lineups, and time
- **20 picks cost almost nothing.** Greedy selection measured 0.02-0.09 s. The candidate pools hold 401 (Showdown
  wk14) and 584-601 (Classic wk14) unique lineups, far more than 20 at uniqueness 1. If max exposure or uniqueness
  exhausts the pool, `greedy_select` already returns a plain fail reason.
- **Panel settings change only step 1** (candidates; its cache key `pkey` gets the new values). The field cache depends
  only on ownership and salary, so it still hits.

**Measured GitHub timings (s), from committed meta files** (step 1 = candidates, step 2 = selection):

| Run | Step 1 sim | Step 1 candidate solves | Step 1 total | Step 2 field | Step 2 sims | Step 2 scoring | Step 2 select | Step 2 confirm | Step 2 total |
|---|---|---|---|---|---|---|---|---|---|
| Classic main 20max cold (u4-fix-cold) | 1.5 | 34.9 | 62 | 132.8 | 17.1 | 10.0 | 0.1 | 26.0 | 188 |
| Classic main 20max warm | cached | | 0 | 0.1 | 16.8 | 12.5 | 0.1 | 28.1 | 59 |
| Showdown MIN_NE se cold (sd-cold-1) | 0.2 | 30.7 | 38 | 2.7 | 1.3 | 2.9 | 0.0 | 3.5 | 10.6 |
| Showdown MIN_NE se warm | cached | | 0 | 0.0 | 1.4 | 2.7 | 0.0 | 3.3 | 7.5 |

Runner setup (checkout, Python, pip cache, commit/push) comes on top. It is **not** in the meta, and B-4 step T1
measures it. The estimates below assume 60-90 s.

| Format | Cold | Warm | Panel setting changed, field cached |
|---|---|---|---|
| Classic | ~4.2 min scripts + setup = **~5.2-5.7 min: at or over the 5 min cap** | ~1 min + setup = **~2-2.5 min** | ~2 min + setup = ~3-3.5 min |
| Showdown | ~0.8 min + setup = **~2-2.5 min** | ~0.1 min + setup = **~1.2-1.7 min** | ~0.8 min + setup = ~2-2.5 min |

- Showdown time is almost all candidate solves (31 of 49 s cold), which matches 600 draws x 0.27 s / 4 workers ≈ 40 s.
- Classic cold time is mostly field calibration (133-152 s). The lineup count does not change it.

**To bring Classic cold under 5 min (Q-b3), in order of preference:**
1. Cut the information-only confirm pass to 2,000 sims, or turn it off in UI runs: saves ~20-26 s. Its numbers stay
   available on the CLI.
2. Cap Classic field calibration at 4 iterations instead of 6: saves ~40 s by estimate, to be measured. Only if (1) is
   not enough.

Showdown needs no change. If wanted, 400 draws instead of 600 cuts its candidate time by about a third.

### B-3. Frontend, Worker, workflow
- **`index.html` (sim section only):**
  - `buildSimParams` adds `n_lineups` (#ctrlNLineups), `max_exposure`, `uniqueness`, `min_salary`, `min_projection`,
    `max_team_players`, plus `min_team_players` (Showdown) and `allow_skill_vs_opp_dst` (Classic). Values are read
    from the same controls the standard path reads; copy the reads, the standard dispatch stays byte-identical.
  - A pre-dispatch check blocks a team cap below a min-team floor for the same team.
  - The Sim panel lists the settings used, plus "Randomization / Lambda / Position caps: not used in Sim mode".
  - Time hint: Showdown "about 2 min first build, about 1-2 min after"; Classic "about 5 min first build per slate,
    about 2-3 min after; changing Min Salary, Min Projection, team caps, locks or excludes adds ~1 min". Replace these
    with T1's measured numbers.
- **Worker** (`handleDispatchSims` and `handleDispatchSimsShowdown`): allowlist plus regex for the new keys:
  - `n_lineups` `^(?:[1-9]|[1-9][0-9]|1[0-4][0-9]|150)$`
  - `max_exposure` `^(?:[1-9]|[1-9][0-9]|100)$` (percent)
  - `uniqueness` `^[0-8]$` Classic, `^[0-5]$` Showdown
  - `min_salary` `^[0-9]{1,5}$` (<= 50,000)
  - `min_projection` `^[0-9]{1,3}(\.[0-9]{1,2})?$`
  - `max_team_players` / `min_team_players` `^[A-Z]{2,4}:[0-9](,[A-Z]{2,4}:[0-9]){0,1}$`
  - `allow_skill_vs_opp_dst` `true|false`

  Do not touch the existing `simPatterns` lock/exclude literal or its error branch (`test_sim_exclude_cap.js`).
- **Workflow:** `workflow_dispatch` is at 10 inputs. Replace the branch-only `sd` input (B9, not yet on main) with one
  `opts` string `k=v;k=v` that carries the `sd_*` keys and the new build keys.
  - The validate step checks each key with the same regexes, then emits individual outputs.
  - `pkey` for Classic becomes `[stack, seed, lock, exclude]` + (the new keys only when present), so a run with no new
    keys keeps today's key.
  - Pass `--n-pick`, `--max-exposure`, `--max-shared` to step 2, and `--min-salary`, `--min-projection`,
    `--max-team-players`, `--min-team-players`, `--allow-skill-vs-opp-dst` to step 1.

### B-4. Build order (each one Sonnet task)
| # | Step | Done when |
|---|---|---|
| N1 | `sim_select.greedy_select(..., max_exposure=None)`, additive | Classic tests pass. New test: max_exposure=None gives identical picks; 0.5 with n_pick 4 keeps every player in <= 2 picks. |
| N2 | `sim_select.py` / `sim_select_showdown.py`: `--n-pick` (overrides the contest's `n_pick`), `--max-exposure`, existing `--max-shared`; meta records `n_pick_source` | With no new flags, the Classic wk14 run is byte-identical to before (P1). `--n-pick 20` on Showdown se gives 20 distinct legal picks. |
| N3 | Candidates: Classic `--min-projection`, `--max-team-players`, `--allow-skill-vs-opp-dst` (min-salary exists); Showdown `--min-salary`, `--min-projection`, `--max-team-players`, `--min-team-players` | Every candidate obeys each flag (unit tests). An infeasible team cap/floor fails with a plain message before any solve. No flags = today's output. |
| N4 | Pick validation re-checks min salary, team caps and min-team floors | Unit tests for each. |
| N5 | `sim_ui_export`: no 9 or 6 x n_pick assumption beyond `roster_size` (already generic) | 20-lineup Classic and Showdown exports pass the export tests. |
| N6 | Classic confirm pass: `--confirm-sims` (default 10000 = today; the workflow passes 2000) | No flag = identical meta. The workflow run shows confirm time reduced. |
| N7 | Workflow `opts` + validation + pkey + flag pass-through | `test_sims_dispatch_validate.py` passes. New cases: each key good/bad; no-new-key Classic pkey unchanged. |
| N8 | Worker allowlist + regexes for both handlers | `test_sim_exclude_cap.js` and `test_sim_showdown_worker.js` pass. New cases: n_lineups 0/151/abc give 400; 20 passes. |
| N9 | UI params, conflict block, settings list, time hint | Stubbed `fetch`: the screenshot state sends `n_lineups=20 ... min_salary=49000` and is blocked on MIN 2 vs 4. Standard dispatch URLs byte-identical (3 states). |
| R1 | Classic regression | 4 Classic test files + JS test pass. Script-level wk14 Classic run with no new flags is byte-identical to `origin/main`. |
| T1 | Time check on GitHub after merge: Classic cold and warm, Showdown cold and warm, all with 20 lineups and the screenshot settings (team conflict removed) | **Classic cold <= 5:00**, Showdown cold <= 2:30, both warm <= 2:30, wall clock from dispatch to poll complete; setup time reported separately. Any miss: report and stop. The UI hint is set from these numbers. |

### B-5. Decisions for Greg
- **Q-b1:** OK that Randomization % and Lambda are ignored in Sim mode? The sims supply the variety, and random noise
  breaks correlation.
- **Q-b2:** the screenshot has MIN capped at 2 and floored at 4, which can't both hold. Which did you mean?
- **Q-b3:** Classic cold already runs about 5 min. OK to shorten the information-only "confirm" pass in UI runs to stay
  under 5 min?
- **Q-b4:** Uniqueness 1 lets Classic sim picks share 8 of 9 players (today the sim forces 3 different). Follow the
  panel?

### B-6. Greg's answers (2026-12-10) and the final build list (this supersedes B-1 to B-5 where they differ)
- **Randomization % and Lambda:** ignored in Sim mode; the UI says so.
- **Team Exposure Caps and Min Team Players:** DEFERRED. Greg says neither was actually applied. Do not build them, do
  not add the conflict check, and do not send them.
- **Confirm pass:** UI runs use 2,000 confirm sims. In `sim_select.run` the confirm pass scores a separate sim set
  (seed+3) **after** `greedy_select` has picked, so the picks cannot change. N6 proves it with a test.
  - Classic cold estimate: confirm drops from ~26 s to ~5 s, giving ~4.8-5.3 min including setup. **Still not certainly
    under 5:00.**
  - If T1 measures over 5:00, the pre-planned next step is capping Classic field calibration at 4 iterations (~-40 s
    estimated). Report that number to Greg before shipping it.
- **Uniqueness:** follows the panel. `max_shared = roster_size - uniqueness`; the fixed default applies to CLI runs only.
- **Kept:**
  - # Lineups -> `n_pick`; a blank box uses the contest default.
  - Max Exposure applies in selection.
  - Min Salary goes to the candidate ILP in both formats.
  - Min Projection is a pool filter. Classic skill-vs-DST comes from the checkbox.

| # | Step | Done when |
|---|---|---|
| N1 | `greedy_select(..., max_exposure=None)` (additive) | Classic tests pass; None gives identical picks; 0.5 with n_pick 4 keeps every player in <= 2 picks. |
| N2 | `--n-pick`, `--max-exposure`, `--max-shared` in both selectors; meta `n_pick_source` | No flags = byte-identical Classic wk14 run. **Uniqueness 1: Classic (`max_shared` 8) and Showdown (`max_shared` 5) each return 20 distinct legal picks on wk14.** |
| N3 | Candidates: Classic `--min-projection`, `--allow-skill-vs-opp-dst`; Showdown `--min-salary`, `--min-projection` | Every candidate obeys each flag; no flags = today's output. |
| N4 | Pick validation re-checks min salary and min projection | Unit tests. |
| N5 | Export of 20 lineups, Classic and Showdown | Export tests pass, 9 x 20 and 6 x 20 rows. |
| N6 | `--confirm-sims` (default 10000; the workflow passes 2000) | Test: picks identical at 10000 vs 2000; no flag = identical meta. |
| N7 | Workflow `opts` input, validation, pkey, pass-through | Validator tests pass; Classic pkey unchanged when no new keys. |
| N8 | Worker allowlist + regexes (`n_lineups`, `max_exposure`, `uniqueness`, `min_salary`, `min_projection`, `allow_skill_vs_opp_dst`) | Both JS tests pass; n_lineups 0/151/abc give 400. |
| N9 | UI params, "not used in Sim mode" list, time hint | Stubbed `fetch`: the screenshot state sends n_lineups=20, min_salary=49000, uniqueness=1, max_exposure=100; standard dispatch URLs byte-identical. |

Then **R1** (Classic regression) and **T1** (GitHub timing): Classic cold <= 5:00, Showdown cold <= 2:30, warm <= 2:30,
all at 20 lineups.
