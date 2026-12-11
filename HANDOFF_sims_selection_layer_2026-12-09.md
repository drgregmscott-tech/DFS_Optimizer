# Handoff: sims as a lineup-selection layer (2026-12-09)

Local handoff. Read first: `SUBAGENT_BRIEF.md`, `CLAUDE.md`, then this file.

## Owner decisions (settled, don't re-open)
- **Build a sim-based lineup-selection layer.** Sims are no longer "done".
- **No validation test program before building.** Past tests kept coming back inconclusive, and the bar here is
  different: the owner is **losing money on the 2026 year with the current system**. So the status quo is a known loser.
- Guardrails only (below). Plain talk, product framing. We are building what Stokastic/SaberSim-style tools do.

## Why the old "sims are done" verdict doesn't hold
- `analysis/D1_CONCLUSION_2026-11-18.md` judged sims **only on projection-mean accuracy** (RMSE). Sims don't change the
  mean by design. Their value is in which *combinations* get played and how those finish against the field.
- The same file says correlations as a lineup input were "never measured". A raw-sim lineup test came out
  +5.1 pts/lineup (CI +0.2 to +9.5) and was never resolved (`HANDOFF_gap_assessment_wrapup_2026-11-20.md`).
- `GAP_ASSESSMENT_2026-11-18.md` already ranked "no correlated lineup simulation" as the **#1 gap**. Its D1 scope
  (lines ~350-364) is still a good blueprint.
- Unmerged branch `claude/d1-part1-correlated-sims-004031` holds a joint-sim attempt (RB1 correlation overstated by ~0.10).
  Review it for reusable parts. Don't assume it's the right starting point.

## What Stokastic-style sims do (from the two articles the owner shared)
- https://www.stokastic.com/articles/nfl-dfs/nfl-dfs-sims-vs-optimizers
- https://www.stokastic.com/articles/dfs-strategy/dfs-projections-vs-simulations
1. Simulate whole games (shootout/blowout/grind), so teammates and opponents move together.
2. Simulate the contest: score each lineup against a field built from ownership, with duplicates penalized.
3. Rank lineups by simulated ROI under the contest's real payout structure. Cash games still use projections.
The articles are promotional with no backtest. The owner accepts the logic anyway.

## What we have today
| Piece | Where | Used to build lineups? |
|---|---|---|
| Player Monte Carlo, 4,000 draws, team-volume shared shock | `scripts/statline_model.py` (`simulate` ~L3390, `DEFAULT_SIMS` L370, design notes #6/#18) | **No.** It collapses to mean/sigma/p10/p90 before the optimizer. |
| Classic field simulator | `scripts/classic_field.py` `simulate_field` L78 | **No.** Only used for backtest grading. |
| Showdown field simulator | `scripts/showdown_field.py` `simulate_field` L28 | **No.** |
| Optimizer | `scripts/optimizer.py`: maximize mean (`--lambda` ~L5401, default 0), hard QB+N stack rule, independent-noise `--randomization-pct` ~L5114 | n/a |
| Ownership | Ownership model | Off in construction by default (`own_penalty` 0, re-rank off) |
| Payouts | None | n/a |

## The 7 gaps (all confirmed by reading code/measurements, not hypotheses)
1. **Wrong yardstick.** Sims were judged on projection error, not contest finish.
2. **Sim outcomes never reach lineup building.** Lineups are picked on summed means.
3. **No game-level shock.** Correlation is only within a team's volume. Nothing links both teams, and a QB's TDs aren't
   handed to receivers within each draw. 5-yr data: opposing correlation 0.16 in high-total games vs ~0.02 in low.
   Calibration targets 2021-25: WR1 0.38, WR2 0.37, TE1 0.30, RB1 0.10, opp QB 0.19, opp WR1 0.09.
4. **Sigma is just projection scaled up** (corr 0.95-0.99). No player-specific boom/bust shape.
5. **The field sim is never used in selection**, so ownership and duplicates don't affect which lineups get picked.
6. **No payout data**, so true ROI is impossible. The owner can enter payouts by hand (`data/contest_payouts.csv`, see GAP D6).
7. **Lineup variety comes from independent noise**, which breaks correlation (−3.0 pts on lineup #1 at 10%).

## Build order
1. **Sim-draw candidates:** each candidate lineup is the ILP optimum on one joint sim draw (needs a players × sims
   points matrix from the engine; add a new function and leave `simulate` unchanged). Fixes #7 and starts #2.
2. **Contest scoring:** score candidates against `classic_field.py` built from our ownership, across ~10k sims
   (GAP §Q sample-size note: 10k is the sweet spot; 25k+ only for 150-max milly). Rank by top-1%/top-10%/cash% by
   contest type, with an overlap cap for multi-entry. Fixes #5, so ownership and duplicates count automatically.
3. **Game-level shock + QB→receiver TD/yardage allocation** in the sim, calibrated to the targets in #3.
4. **Player-specific outcome shapes** (dud rate / role security from `cheat_sheet.py`).
5. **Payout capture** so ranking can move to true ROI; also lets live P&L compare the old and new modes.
Showdown sim comes after classic (the 2-team game makes it simpler; Wk5+ showdown cash collapse still open).

## Guardrails (not a test program)
- **Separate opt-in mode.** A new preset/flag (e.g. a "Sim" pool option). The current optimizer stays default and untouched.
  The owner builds a sim pool, reviews it like any pool, and decides per slate which to play. Promote it to default
  only when he chooses to.
- **One before/after exposure smoke check** on a real pool: no crazy exposures, no player stuck at 0%
  (see memory `feedback_validate_exposure_not_just_accuracy`).
- **QB+1, no bring-back stays the default stack**, as a setting the sim respects. Allow it to be toggled, never silently overridden.
- Never commit FC data. History = all 5 seasons 2021-25.

## Intended use (owner Q&A 2026-12-09)
- **GPPs:** the sim mode BUILDS the lineups played. That's the point, since the value is in which combinations get picked.
  Using it as information only would capture little of that.
- **Cash:** keep the current projection optimizer (Stokastic says the same).
- **Rollout:** build both pools per slate. Play sim lineups first in multi-entry (3-max/20-max), then SE once comfortable.
- **Side output worth surfacing in the UI:** per-player top-1% rate / leverage from the sims, as a read-out.

## First step for the new session
Plan step 1 (sim-draw candidates) in detail, review the unmerged D1 branch for reuse, then build on a branch.
