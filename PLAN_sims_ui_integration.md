# PLAN: sims on the front end ("Sim (GPP)" build mode), 2026-12-09

Local plan doc. Do not commit. Planner: Opus. Builder: Sonnet. Reviewer: Opus.

**Owner's request (verbatim):** "I want to be able to utilize the sims work we've done here on the front end and develop a
plan to make that happen now."

**Starting point:** steps 1 and 2 are committed on `feature/sims-selection-step1` (HEAD 4c435753). They are CLI only and
not merged. The step-2 waived misses are recorded in the 4c435753 commit message: S5 Gibbs ownership gap, S8 at 10.5 min.

---

## 0. Pass criteria (numeric; the reviewer checks only these)

| ID | Check | Pass bar |
|---|---|---|
| U1 | Standard build unchanged | `git diff main...HEAD -- scripts/optimizer.py .github/workflows/run_optimizer_dispatch.yml .github/workflows/refresh_data.yml data/optimizer_presets.json` is empty. In `optimizer_api.js` the diff has **0 removed lines** except the one final "action must be ..." error string. In `index.html`, a standard-mode "Build Lineups" produces a dispatch URL query string byte-identical to main's for the same control state (checked in the browser preview with `fetch` stubbed, 3 control states: default se3max_pool, with lock+exclude, showdown pool). |
| U2 | Tests | `scripts/test_sim_candidates.py`, `scripts/test_sim_select.py` and the new `scripts/test_sim_ui_export.py` all pass. |
| U3 | Export contract | The `{id}.csv` written by the adapter carries every column of a real `lineups_multi_dk_*_shared.csv` (lineup_id, roster_slot, player_id, player_name, position, team, salary, projection, value, opponent, site_player_id) plus sim columns. It has n_pick × 9 rows, each lineup's salary is <= 50,000, and the frontend's existing `parseCSV` + `showSolvedLineup` render it with no console errors (browser preview, file fed through a stubbed poll). |
| U4 | End-to-end on GitHub | One real sim run (wk14 DK main, 20max, from the branch via `workflow_dispatch`, then from the UI after merge): poll returns `complete` with lineups + meta. Wall clock from dispatch to complete: **cold <= 25 min, warm (cache hit) <= 10 min**. Both measured and reported. |
| U5 | Results view | The rendered page shows all of: the lineups; every `assumptions` string from meta, verbatim; the waived-miss note; the caveat "Unproven against real contests". The caveat and waived note must be visible without expanding anything. Also a per-lineup top-1% / equity / expected dups row and the player readout table. Checked by `get_page_text` on the preview. |
| U6 | Failure path | A sim dispatch with a non-existent slate id returns poll `status:"error"` with the script's message in <= 6 min. A FD or showdown slate cannot start a sim build in the UI (control disabled, with a reason shown). |
| U7 | Hygiene | The sim workflow commits only `output/ui_requests/{request_id}.*`. No FC data. No commit to `output/` or `data/` outside that. Field/candidate caches live in `actions/cache`, never in git. |
| U8 | Concurrency | A standard build and a sim build dispatched within 30 s of each other both reach `complete`. |

**Stop rule.** Any miss: report the measured number and stop. No widening and no retuning within the round.

---

## 1. Discovery (verified in the repo, 2026-12-09)

- **Frontend:** `dfs_optimizer_frontend/index.html`, a single static file (6,117 lines) on Cloudflare Pages (README
  "Deploying to Cloudflare Pages"). It has no backend.
- **Dispatch path:**
  1. "Build Lineups" (`#btnConfirm`) calls `confirmWithRealSolver()` (~index.html:5934).
  2. That calls `fetch(workerUrl("dispatch", params))` on the Cloudflare Worker `dfs-optimizer-api`
     (`cloudflare_worker/optimizer_api/optimizer_api.js`, deployed by hand with `npx wrangler deploy`).
  3. `handleDispatch` (:206) creates `request_id = crypto.randomUUID()`, copies params on an allowlist
     (`passthroughKeys`) into `client_payload.params`, and POSTs a `repository_dispatch` with
     `event_type: "run_optimizer_request"`.
- **Job:** `.github/workflows/run_optimizer_dispatch.yml`.
  - Sparse checkout of `scripts`, `data` and `output`; pip cache.
  - Builds CLI args from the payload and runs `python3 scripts/optimizer.py ... --request-id <id> --client-id <cid>`.
  - On failure it writes `output/ui_requests/{id}.error.txt`.
  - It commits `output/ui_requests/` plus the slate-keyed `lineups_multi_*` file, then pushes with a rebase-retry loop.
- **Results:** the frontend polls `action=poll` (`pollForResult`, ~index.html:5977, 4 s hint, `MAX_POLL_ATTEMPTS = 150`,
  about 10 min). `handlePoll` (:782) reads `{id}.error.txt`, then `{id}.csv`, through the GitHub contents API and
  returns `{status, csv}`. The frontend then calls `parseCSV` and `showSolvedLineup(site, rows, true)`.
- **Constraints that shape the plan:**
  - `repository_dispatch` always runs the workflow file **from the default branch (main)**. Nothing works from the UI
    until the workflow is on main.
  - The repo is **PUBLIC** (`gh repo view`), so runners are 4 vCPU and Actions minutes are free. Committed results are
    public, same as today's lineups.
  - Column mismatch: step-2 `sim_lineups_*.csv` has `final_projection`, while the frontend and `lineups_multi` use
    `projection` and `value`. An adapter is needed.
  - The step-1/2 CLIs refuse an `--out-dir` inside the repo, so the job writes to `$RUNNER_TEMP` and copies results in.

## 2. Minimal integration (all additive; standard path untouched)

| Layer | Change |
|---|---|
| New `scripts/sim_ui_export.py` | `export(out_dir, tag, request_id, dest_dir) -> paths`. Reads step-2 `sim_lineups_*`, `sim_selection_meta_*` and `sim_player_readout_*`. Writes `output/ui_requests/{id}.csv` (rename `final_projection`→`projection`; add `value` = projection/(salary/1000) rounded to 2; add `opponent` and `site_player_id` from final_projections; keep `pick_rank`, `top1_pct`, `eq1_pct`, `dup_exp`, `cand_id`). Writes `{id}.meta.json` = step-2 meta + step-1 meta summary + `waived_checks` (the two lines from 4c435753, verbatim) + `caveat: "Unproven against real contests"`. Writes `{id}.readout.csv`. If step-2 meta `status=="fail"`, it writes `{id}.error.txt` with the fail reasons instead. |
| New `.github/workflows/run_sims_dispatch.yml` | Triggers: `repository_dispatch: types [run_sims_request]` **and** `workflow_dispatch` with the same inputs, so it can be tested from the branch before merge (`gh workflow run run_sims_dispatch.yml --ref feature/...`). It mirrors run_optimizer_dispatch.yml's checkout, pip cache, error marker and commit-retry blocks. Steps: validate (site must be `dk`, contest in {3max, 20max, se}) → restore `actions/cache` → `sim_candidates.py --out-dir $RUNNER_TEMP/s1 --workers 4 [--stack-size] [--lock-ids] [--exclude-ids] [--seed]` → `sim_select.py --candidates ... --contest ... [--contest-size] --field-cache-dir $RUNNER_TEMP/fieldcache --out-dir $RUNNER_TEMP/s2 --workers 4 [--extra-lineups output/lineups_multi_dk_{slate}_{client_id}.csv if it exists]` → `sim_ui_export.py` → commit only `output/ui_requests/{id}.*`. `concurrency` is per request_id, same as the existing workflow. `timeout-minutes: 45`. |
| `optimizer_api.js` (additive) | New `handleDispatchSims` with its own allowlist: `contest`, `contest_size`, `stack_size`, `lock`, `exclude`, `seed`, `client_id`. Event type `run_sims_request`. It refuses a site other than `dk`. New `handlePollSims`: error.txt → `{status:"error"}`; csv present → `{status:"complete", csv, meta, readout}` (meta parsed JSON, readout CSV text); else pending with a 10 s hint. Two new route lines. Existing handlers are unchanged. |
| `index.html` (additive) | A "Build mode" radio next to the preset select: **Standard** (default, existing behaviour) / **Sim (GPP)**. Sim mode shows Contest (3-max / 20-max / SE), optional Contest size, and the existing lock/exclude/stack-size values. It is disabled with a reason for FD or showdown. `btnConfirm` routes to a new `confirmWithSims()` only when Sim is chosen; Standard calls the untouched `confirmWithRealSolver()`. New `pollForSimResult` (cap 270 attempts at a 10 s hint, about 45 min; shows elapsed time and "first sim build per slate takes ~20 min"). On complete it calls the existing `parseCSV` → `showSolvedLineup`, then renders the Sim panel (section 4). |

## 3. Long runs. Decision: background job + polling, with `actions/cache`, no pre-warm in v1
Why:
- This reuses the proven request_id/poll pattern, so there is no new infrastructure.
- The runner is ephemeral, so `actions/cache` keeps the expensive parts between runs:
  - the step-2 field (key = sha256 of the slate's `final_projections` file + sim_field.py + sim_select.py);
  - the step-1 candidates (key = that file hash + stack/lock/exclude/seed + sim_candidates.py + sim_joint.py).
- When ownership or projections refresh, the hash changes and the cache invalidates itself. That is correct: a stale
  field would be wrong.
- A pre-warm would need a hook in `refresh_data.yml` (the default pipeline, which must not change) or a new trigger. It
  would rebuild on every projection refresh, mostly wasted. If cold runs hurt in practice, add a manual "Prepare sims"
  button later.

Expected times:
- Cold ≈ 1-2 min of setup + step 1 ~3-5 min + step 2 ~11-15 min ≈ 16-22 min (U4 bar 25).
- Warm (both caches hit) ≈ 2 min of setup + ~1.5 min of selection ≈ 4-6 min (U4 bar 10).

## 4. Results view (Sim panel, under the lineup viewer)
1. **Always-visible banner** (no collapse): "Sim (GPP) build — Unproven against real contests." Below it, the
   `waived_checks` lines verbatim: the Gibbs ownership gap and the runtime note.
2. **Lineups:** the existing viewer (prev/next, cap meter). Each lineup also shows top-1% %, equity %, expected
   duplicates, and its source (sim candidate or the optimizer lineup `X_*`).
3. **"Assumptions" list:** every `meta.assumptions` string, verbatim, plus contest, contest size (marked "placeholder" if
   `contest_size_source=="default"`), field size, sims, seeds, field summary (ownership MAE, max error, stack-k error),
   timings.
4. **Player readout table:** name, pos, team, salary, projection, field own %, portfolio exposure %, leverage pp, top-1%
   when rostered. Sortable, built with the same table helper as the existing exposure table.

## 5. Merge and deploy path (owner runs the deploy commands; agents don't deploy)
Preconditions: U1, U2 and U3 pass on the branch, and the U4 cold/warm runs pass via `workflow_dispatch` from the branch.

1. **PR 1 → main:** steps 1/2 scripts, `sim_ui_export.py` plus its test, `run_sims_dispatch.yml`, and the worker
   change. The frontend is not in this PR. Nothing is user-visible yet: the workflow is inert until called, and the
   standard path is unchanged (U1).
2. **Owner:** `cd cloudflare_worker/optimizer_api && npx wrangler deploy`. Smoke test with curl:
   `dispatch_sims` then `poll_sims` (U4 warm).
3. **PR 2 → main:** the `index.html` change. Cloudflare Pages auto-deploys it. Re-run U4 from the UI, plus U5, U6
   and U8.
4. Rollback: revert PR 2, which hides the UI. The workflow and worker routes stay inert.

## 6. Review cycles. Recommendation: initial build + one correction cycle, then a status update to the owner
- **Round A (build):** everything in section 2.
- **Reviewer:** U1-U3 locally, U4 via `workflow_dispatch` from the branch.
- **Round B (correction):** fixes only, no new scope. Then a status update. The owner runs the merges and the worker
  deploy, and post-deploy U4-U8 are verified live.

If the post-deploy checks surface a defect, that is one more small fix round, called out explicitly. Not an open loop.

## 7. Out of scope
- FD and showdown sims.
- Payout entry/ROI.
- Pre-warm.
- Changing step-1/2 logic or defaults.
- Any edit to optimizer.py, presets, or the existing workflows.

---

## Correction round spec (the one allowed correction round; build round af995dda reviewed PASS)

Hard rules unchanged: U1 (standard build byte-identical to main), no edits to optimizer.py, presets or the existing
workflows, no push/merge/deploy. All bars U1-U8 unchanged. Any miss: report and stop.

### 1. Bad input hangs the UI. DECISION: both layers
Why both:
- The Worker 400 gives the user an instant, specific message. The existing dispatch-error path in index.html already
  shows `data.error`.
- The workflow marker covers `workflow_dispatch`/manual runs and any future drift between the two validators.

**Worker** (`optimizer_api.js`, `handleDispatchSims`, around line 836, the `simKeys` loop). Before copying, validate each
key that is present and return `json({error: ...}, 400)` on a mismatch:
- `contest_size`, `stack_size`, `seed`: `/^[0-9]{1,9}$/`
- `lock`, `exclude`: `/^[A-Za-z0-9_.,:-]{1,4000}$/`

These are the same regexes as run_sims_dispatch.yml lines ~95/99. The changes are additions only (U1 diff rule).

**Workflow** (`run_sims_dispatch.yml`):
1. Move **Checkout** to be the first step.
2. Give the validate step `continue-on-error: true` and `id: in`. On `bad(msg)`, print `error_msg=<msg>` to
   GITHUB_OUTPUT before exiting 1. Print `request_id` FIRST, once it passes its own regex.
3. Add the step "Write error marker on validation failure":
   - `if: steps.in.outcome == 'failure' && steps.in.outputs.request_id != ''`
   - It writes `output/ui_requests/${RID}.error.txt` containing `Sim build rejected: ${ERR}`, with RID and ERR passed as
     env, never interpolated.
4. Gate every later step (setup-python through export) on `steps.in.outcome == 'success'`.
5. The commit step stays `if: always()` and now always has a repo.
6. A final step fails the run if `steps.in.outcome == 'failure'`.
7. If request_id itself is invalid, no marker is possible. That is unreachable from the UI, because the Worker mints a
   UUID.

### 2. Stale step-1 cache. DECISION: widen both keys
The step-1 `hashFiles` (line ~90) becomes:
- `scripts/sim_candidates.py`, `scripts/sim_joint.py`, `scripts/optimizer.py`, `scripts/ingest_salaries.py`,
  `scripts/statline_model.py`, `scripts/scoring_rules.py`, `scripts/cheat_sheet.py`
- `data/statline_variance.json`, `data/games.parquet`, `data/dst_recal_v2.json`
- `data/snap_counts_*.parquet`, `data/weekly_stats_*.parquet`, `data/weekly_rosters_*.parquet`

Those are the dud-feature and season-inference inputs, verified from cheat_sheet.py:351-444 and statline_model.py:290.

The field key (line ~83) also adds `scripts/optimizer.py` and `scripts/ingest_salaries.py`, because `classic_field`
imports `DEFENSE_POSITION_LABELS` from optimizer.

### 3. Branch runs not visible to poll_sims. DECISION: document, don't change
Changing `fetchRepoFile` would remove lines from an existing function, which U1 forbids. Branch runs are a pre-merge test
only. Add a header comment in run_sims_dispatch.yml and a line in plan section 5: "Branch runs: read results with
`gh api repos/{owner}/{repo}/contents/output/ui_requests/<rid>.csv?ref=<branch>`." The reviewer's U4 branch check uses
that.

### 4. `data-lid` not quote-escaped. DECISION: fix
`escapeHtml` (an existing function) does not escape quotes, and changing it would touch the standard render path. Fix it
locally instead:
- In `renderSimPanel` (index.html ~6182), render `data-lid` from `String(parseInt(r.lineup_id, 10))` (non-numeric → skip
  the row).
- Leave the `esc()` text cells as they are.
- Change the `getAttribute("data-lid")` lookup (~6236) to compare as a string to the same normalized value.

### 5. `github.ref_name` in `run:`. DECISION: fix
In the commit step (~209, ~212), add `REF_NAME: ${{ github.ref_name }}` (and `RID`) to `env:`. Use `"$REF_NAME"` in
`git pull --rebase origin` and `git push origin HEAD:`. Grep the whole new workflow so that no other `${{ }}` appears
inside a `run:` body. Expressions are allowed in `env:`/`with:`/`if:` only.

### Re-checks this round
- U1 (re-diff; worker diff additions-only), U2, U3.
- U6 (now also: bad `lock="a b"` → Worker 400 immediately; a `workflow_dispatch` with `contest=cash` → `error.txt`
  written, readable via `gh api ...?ref=<branch>`).
- U7.
- U4 warm via branch `workflow_dispatch` (cache key changed, so expect one cold run first; report both).

### Commit
One commit on `feature/sims-selection-step1`: "sims UI: validation in Worker + workflow error marker, full cache keys,
quote-safe data-lid, env-passed ref name". End with the session's attribution line. No push.
