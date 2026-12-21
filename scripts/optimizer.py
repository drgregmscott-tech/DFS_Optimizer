"""
optimizer.py
============

Session 3.1 -- Single Lineup Optimizer.

For a given site (DK/FD) and slate, reads that site's
`final_projections_{site}_{slate_id}.csv` (Session 2.4, extended in Session 3.1
to include DST/DEF -- see build_projections.py's module docstring, decision
#5) and solves for the single salary-cap-legal lineup that maximizes total
projected points, using each site's own cap/roster rules from
`ingest_salaries.py`'s `SITE_CONFIGS` (Session 1.3) rather than hardcoding
DK's numbers and assuming FD follows.

Design decisions (cleared with the same "flag, don't silently assume"
pattern as every prior session):

1. Solver: PuLP (already pinned in requirements.txt for exactly this
   phase, per Session 1.1's card). Uses PuLP's bundled CBC solver --
   no separate install needed. This is an integer LINEAR program, so
   CBC's branch-and-bound finds a certified GLOBAL optimum for a problem
   this size (9 slots, ~90 players) essentially instantly -- there is no
   approximation/heuristic risk here, which is what makes the roadmap's
   second validation checkbox ("no single-player swap would increase
   points without breaking a constraint") mathematically guaranteed by
   construction, not just something to eyeball.

2. FLEX eligibility = {RB, WR, TE}. This is standard classic-contest DFS
   rule on both DK and FD, but it is NOT present anywhere in
   `SITE_CONFIGS` (Session 1.3 only stores the roster_slots list itself,
   e.g. [...,"TE","FLEX","DST"], not which positions can fill FLEX).
   Hardcoded here as `FLEX_ELIGIBLE_POSITIONS` rather than silently
   assumed inline, flagged as a convention this project has never
   explicitly confirmed with the user -- if a future site/format allows
   QB in flex (superflex) this constant is the one place to change.

3. Constraint formulation: rather than one binary decision variable per
   (player, specific slot) -- which would need arbitrary tie-breaking
   between e.g. "RB slot 1" and "RB slot 2" for two interchangeable RBs
   -- this uses one binary variable per PLAYER (selected or not), with
   aggregate count constraints per position:
   - non-flex-eligible positions (QB, DST/DEF): exact count required.
   - flex-eligible positions (RB, WR, TE): each >= its own fixed
     minimum, and the RB+WR+TE pool together == fixed minimums + FLEX
     count. This is the standard DFS-optimizer ILP formulation and is
     equivalent to true per-slot assignment for any single-lineup
     problem, but avoids a meaningless symmetry the solver would
     otherwise have to break arbitrarily (which specific RB fills
     "RB1" vs "RB2" doesn't matter -- only which 2 RBs are selected
     does). Human-readable slot labels (RB1/RB2/FLEX/etc) are assigned
     AFTER solving, cosmetically, for the output file's `roster_slot`
     column -- this labeling never affects the optimization itself.

4. Zero-projection players (bye-week skill players and defenses --
   Session 2.4's decision #4b / this session's decision #5 in
   build_projections.py) are NOT filtered out of the player pool before
   optimizing. They're left in deliberately: the ILP will naturally
   never select a 0.0-projection player over a positive-projection
   alternative at the same or lower salary (there's no cap benefit to
   spending money on a locked $0), so filtering them out first would be
   redundant, not incorrect -- but leaving them in doubles as a live
   correctness check: if a bye-week player ever DOES get selected,
   something upstream (or in this file's constraints) is broken, since
   that should be mathematically impossible while any legal alternative
   exists at the same slot.

Usage:
    python3 optimizer.py --site dk --slate-id classic_wk10
    python3 optimizer.py --site fd --slate-id classic_wk10

Outputs:
    output/lineup_single_{site}_{slate_id}.csv
    One row per roster slot: roster_slot, player_name, position, team,
    salary, projection. Also prints total salary used, cap remaining,
    and total projected points to stdout.
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pulp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ingest_salaries import SITE_CONFIGS, normalize_team  # noqa: E402 -- Session 1.3's single source of truth for cap/roster/scoring per site

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "output"


def _multi_lineups_path(site: str, slate_id: str, client_id: str | None) -> Path:
    # WK3 postmortem §1 -- filesystem-safe suffix so a malformed/unsanitized
    # client_id (shouldn't happen -- optimizer_api.js already validates it,
    # but this is also reachable from a bare CLI run) can't escape the
    # output dir or produce a broken filename. "shared" reproduces the
    # pre-fix single shared filename exactly, for any caller that omits
    # --client-id.
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", client_id)[:64] if client_id else "shared"
    return OUTPUT_DIR / f"lineups_multi_{site}_{slate_id}_{safe}.csv"


_SE_PRESETS = {"cash", "se_gpp", "se3max_pool", "showdown_se"}
_GPP_PRESETS = {"mme_gpp", "showdown_gpp"}


def _run_construction_lint(out_path: Path, site: str, slate_id: str,
                           preset: str | None, n_lineups: int | None) -> None:
    """WK3 construction-rule audit follow-up (2026-09-29): run the read-only
    scripts/construction_lint.py against the lineup CSV this build just
    wrote, print its summary, and save it as a `<stem>.lint.txt` sidecar.

    STRICTLY INFORMATIONAL. Called only after the lineup CSV is already on
    disk; never changes the lineups, the exit code, or anything the UI
    poller reads (optimizer_api.js fetches only `<request_id>.csv` and
    `<request_id>.error.txt`). Every failure, including argparse's
    SystemExit, is swallowed into a one-line stderr note so a lint bug can
    never fail a real build."""
    try:
        import contextlib
        import io
        import construction_lint  # same scripts/ dir, already on sys.path

        pool = OUTPUT_DIR / f"final_projections_{site}_{slate_id}.csv"
        if preset in _SE_PRESETS:
            contest = "se"
        elif preset in _GPP_PRESETS:
            contest = "gpp"
        else:
            contest = "se" if not n_lineups or n_lineups <= 3 else "gpp"
        argv = [str(out_path), "--contest", contest]
        if pool.exists():
            argv += ["--pool", str(pool)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            construction_lint.main(argv)
        text = buf.getvalue()
        header = ("Construction lint (informational only -- never blocks a "
                  "build; see WK3_CONSTRUCTION_RULE_AUDIT.md):\n")
        print(header + text, end="" if text.endswith("\n") else "\n")
        sidecar = out_path.with_suffix(".lint.txt")
        sidecar.write_text(header + text, encoding="utf-8")
    except (Exception, SystemExit) as e:  # noqa: BLE001 -- must never fail a build
        print(f"NOTE: construction lint skipped ({type(e).__name__}: {e})", file=sys.stderr)

# See decision #2 above -- not present in SITE_CONFIGS, hardcoded here as
# the one place to change if a future site/format needs a different rule
# (e.g. superflex allowing QB in FLEX).
FLEX_ELIGIBLE_POSITIONS = {"RB", "WR", "TE"}
FLEX_SLOT_LABEL = "FLEX"

# ---------------------------------------------------------------------------
# Session 3.2 -- Multi-Lineup Generation + Exposure Limits
# ---------------------------------------------------------------------------
# Extends (does not replace) the single-lineup ILP above. Re-solves the same
# formulation repeatedly -- one legal, optimal-given-current-constraints
# lineup per iteration -- rather than any heuristic top-N or random shuffle.
# See decisions #5-8 below (continuing the numbering from the module
# docstring's Session 3.1 decisions).
#
# 5. Exposure cap enforcement is a HARD constraint (locking a player out of
#    the candidate pool entirely once they hit the cap), not a soft penalty
#    in the objective. A soft penalty could still let a player exceed the
#    cap if no better lineup exists without them -- the roadmap's validation
#    checkbox ("confirm no player exceeds the exposure cap set") asks for a
#    guarantee, not a probability, matching this project's general
#    "structural guarantee, not eyeballing" pattern (see Session 3.1's
#    decision #1 re: certified ILP optimum).
#
# 6. Exposure cap rounding: floor(max_exposure_pct * n_lineups), floored at
#    a MINIMUM of 1 rather than allowed to hit 0. A literal floor could
#    round to 0 for a small n_lineups/max_exposure_pct combination (e.g.
#    5% cap * 10 lineups = 0.5 -> floor 0), which would silently forbid a
#    player from ever being selected -- indistinguishable from a ban, not
#    what "no more than X%" implies. `max(1, floor(...))` used instead.
#
# 7. Lineup diversity is enforced with a HARD minimum-swap constraint
#    between every pair of lineups (each new lineup must differ from every
#    previously generated lineup in at least `uniqueness` players),
#    not a soft/randomized approach (e.g. adding noise to projections each
#    iteration). This keeps uniqueness auditable and guaranteed rather than
#    probabilistic. Known tradeoff, flagged rather than hidden: this
#    project's real-data test pool is thin (see ROADMAP.md's "Known Testing
#    Artifact" note -- only 4 non-zero-projection QBs in the 91-player DK
#    Madden Stream test pool), so a strict uniqueness floor can make later
#    lineups infeasible well before `n_lineups` is reached. Handled by
#    progressively relaxing `uniqueness` (by 1 each time a solve goes
#    infeasible) rather than crashing or silently stopping -- every
#    relaxation is printed to stderr, and if it's relaxed all the way to 0
#    and still infeasible, generation stops early with a clear count of how
#    many lineups were actually produced. This is a property of the small
#    test pool, not the algorithm -- expected to resolve itself against a
#    real, full-size slate the same way the "top 10" distortion did
#    (ROADMAP.md, same note).
#
#    Naming/default note (user addendum, 2026-07-22): this parameter was
#    originally implemented as `min_unique_swaps` with a default of 3.
#    Renamed to `uniqueness` (--uniqueness) to match standard DFS-optimizer
#    terminology, and the default changed to 1 to match the standard
#    convention -- both user-confirmed, not independently decided. The
#    mechanic itself (hard per-pair minimum-swap constraint, with automatic
#    relaxation on infeasibility) is unchanged.
#
# 8. Default exposure cap: 40% (`DEFAULT_MAX_EXPOSURE_PCT = 0.40`), matching
#    the example figure in the roadmap card itself. Kept the SAME for both
#    DK and FD by default rather than site-specific -- exposure is a
#    portfolio-construction choice (how much you're willing to bet on one
#    player being right) that doesn't have an obvious reason to differ by
#    site's salary cap or roster rules the way, say, chalk_score (Session
#    4.1, salary-tier-dependent) would. `--max-exposure` is exposed as a
#    CLI flag either way, so a future session or a live run can override
#    per-site without a code change if real usage shows a reason to.
DEFAULT_N_LINEUPS = 20
DEFAULT_MAX_EXPOSURE_PCT = 0.40
DEFAULT_UNIQUENESS = 1

# Session 7.3 -- Salary Floor (decision #28). 0 means "no floor," identical
# to every prior session's behavior (the ILP's own <= salary_cap constraint
# is the only salary constraint). A value > 0 (e.g. 95) adds a companion
# >= constraint at that %% of the site's cap, so a lineup can't leave more
# money on the table than the user wants -- most useful in regular-season
# slates where a thin, cheap-heavy lineup is rarely optimal anyway, but
# previously nothing stopped the solver from returning one if the
# objective happened to prefer it.
DEFAULT_MIN_SALARY_PCT = 0.0

# Session 15 (Pre-Season Hardening) -- decision #A2. Real Week 1 2026 data
# (a real DK slate, Colts QBs) showed a genuine current starter (Daniel
# Jones, back from a late-2025 injury, 13 real starts before that) ranked
# BELOW his own team's QB3 (Riley Leonard, 5 relevant games, one fluky
# season-ending garbage-time outing) -- traced to statline_model.py's
# participation signal, which cannot tell "missed the last month hurt, full
# workload now" from "is a permanent backup" (that gap is named explicitly
# in statline_model.py's own decision #9). Rather than build a second,
# unproven heuristic to guess which case a low-participation player is in,
# this is a hard floor: below threshold, out of the pool, full stop. The
# `--lock` flag (already existed, decisions #22/#23) is the deliberate
# human override for a case like Jones, where you know the real-world
# context the model can't see. ON by default -- a safety net that has to be
# remembered every slate isn't much of one. QB is strict (the position is
# structurally closest to winner-take-all: one real starter almost every
# week); RB/TE are moderate (real committees still show up on the field
# most weeks, so this only catches players who are genuinely inactive more
# often than not); WR is unrestricted by default (deep, egalitarian
# rotations make a low participation reading far less diagnostic there).
# User-confirmed defaults, 2026-08-14 -- not fit to data, a considered
# judgment call the same way SALARY_TOLERANCE_PCT_OF_CAP and other
# starting heuristics in this project were. First retuning target once
# real-season roster-decision outcomes exist to check it against.
DEFAULT_PARTICIPATION_FLOORS = "QB:0.6,RB:0.4,TE:0.4"

# ---------------------------------------------------------------------------
# Session 3.2 (addendum) -- Projection randomization
# ---------------------------------------------------------------------------
# User-requested addition after Session 3.2 shipped: an optional knob that
# lets the optimizer select against a randomized version of each player's
# projection, rather than always the exact `final_projection` value, as a
# second (complementary, not replacement -- user-confirmed) diversity lever
# alongside decision #7's hard swap constraint. Continuing the numbering:
#
# 9. Distribution: NORMAL (Gaussian), centered on the real `final_projection`,
#    with standard deviation = `randomization_pct` of that same real value
#    (e.g. pct=10 -> std_dev = 0.10 * final_projection). Chosen over a hard
#    uniform +/-X% bound after a quick industry check (FantasyCruncher PRO's
#    published approach, and the open-source `dfs-with-r/coach` optimizer,
#    both draw from a normal/log-normal distribution scaled off the
#    projection rather than a flat uniform window) -- this matches how real
#    DFS tools model projection uncertainty, and was the user's own stated
#    preference. Values are clipped at a floor of 0.0 (no negative fantasy
#    points) -- flagged, not hidden, that this clip makes the *realized*
#    distribution slightly right-skewed for low-projection players whose
#    std dev is large relative to their mean (mostly punt-salary players).
#
# 10. OFF by default (`randomization_pct=0`) -- reproduces every prior
#     session's exact deterministic behavior unchanged unless explicitly
#     requested via `--randomization-pct`, matching this project's "never
#     silently change existing behavior" pattern.
#
# 11. Randomization touches ONLY the ILP's objective (which players look
#     attractive enough to select) -- never salary, position, or the
#     `projection` value written to the output CSV. Every output row always
#     reports the player's REAL `final_projection`, not the noisy draw used
#     to pick them, so total-points figures in the output stay real,
#     auditable numbers rather than whatever noise got drawn that iteration.
#
# 12. Independent draw per lineup (user-confirmed): in multi-lineup mode, a
#     fresh random draw is taken for every lineup in the batch, not one
#     draw reused across the whole batch -- this is what actually makes
#     randomization function as a diversity lever lineup-to-lineup, used
#     TOGETHER WITH (not instead of) decision #7's hard swap constraint,
#     per explicit user direction.
#
# 13. Reproducibility: optional `--seed` flag seeds the RNG so a specific
#     run can be exactly replayed (used by this addendum's own validation
#     run, and useful for debugging a specific generated lineup later).
#     Omitted by default -- normal usage is genuinely random every run.
#
# 14. (Session 10.5, decision #3) SIGMA-MODE RANDOMIZATION is additive, not
#     a reinterpretation of pct-mode. `randomization_mode="pct"` (default)
#     is byte-identical to every prior session in every way. When
#     `randomization_mode="sigma"` is chosen, the per-player std_dev is
#     `pct/100 * sigma` rather than `pct/100 * final_projection`. Everything
#     else is unchanged: same clipping, same one-draw-per-lineup, same seed.
#     The entry-count scale (0 at n=1, linear to 1.0 at
#     DEFAULT_SIGMA_RAND_FULL_LINEUPS) is FLAGGED ARBITRARY -- no data
#     behind this schedule; first retuning target after the sweep.
#     Sigma-mode requires sigma in the pool (same pre-solve guard as lambda).
DEFAULT_RANDOMIZATION_PCT = 0.0
# Session 10.5 decision #3: n_lineups at which sigma-mode randomization
# reaches full scale. Linear ramp from 0 at n=1. FLAGGED ARBITRARY.
DEFAULT_SIGMA_RAND_FULL_LINEUPS = 20


# ---------------------------------------------------------------------------
# Session 3.3 -- Stacking Rules
# ---------------------------------------------------------------------------
# Continuing the numbering from Session 3.2's addendum decisions (#9-13).
#
# 14. Four independent stack modes, chosen via --stack-mode:
#     - "qb": QB + N teammates from --stack-positions. Covers Standard/
#       Double/Triple stacks and QB+RB depending on --stack-size and
#       --stack-positions -- these are all the same mechanism, just
#       different N/eligible-positions. Optionally extended with
#       --bring-back (an opponent player added on top).
#     - "game": Game Stack/Shootout -- no QB required, just a minimum
#       combined player count from both teams in one game, with at least
#       one player from each side.
#     - "mini": Mini-Stack -- either same-team RB+DST correlation, or two
#       opposing pass-catchers in one game, via --mini-stack-type.
#     - "none" (default): no stacking: existing Session 3.1/3.2 behavior
#       unchanged, byte-for-byte.
#
# 15. Enforcement is a HARD ILP constraint, same pattern as every other
#     constraint in this file (exposure, uniqueness, roster/salary) --
#     user-confirmed: "if stacking is enabled it is mandatory for every
#     lineup generated ... if disabled, no stacking is required." Not a
#     soft bonus added to the objective -- a soft bonus could still produce
#     an unstacked lineup if it scored higher, which isn't what "mandatory"
#     means.
#
# 16. Team/game selection: AUTO by default (highest Vegas implied_total for
#     QB/mini-stack team selection, highest over_under for game-stack),
#     with --stack-team/--stack-game as an explicit pin -- user-confirmed:
#     "both -- auto by default, with a CLI override available." Auto-
#     selection is restricted up front to teams/games that actually have
#     viable (non-zero-projection) players at every required role --
#     avoids wasting a solve attempt on a team whose QB or partner is a
#     confirmed bye/zero (decision #4b in build_projections.py).
#
# 17. Multi-lineup diversification: when auto-selecting (no explicit pin),
#     the batch ROTATES across a candidate pool of the top
#     --stack-candidate-pool teams/games by default, rather than repeating
#     one team/game across all N lineups. An explicit --stack-team/
#     --stack-game PINS the whole batch to that one target and
#     diversification does not apply, regardless of --stack-diversify --
#     user-confirmed: "most often this will be [diversify] ... but the
#     user needs to be able to say 'I want 20 stacked lineups from this
#     game only.'" --stack-diversify {auto,on,off} can force diversify on
#     or off explicitly when auto-selecting (it has no effect when a team/
#     game is pinned; a printed note flags this if the combination is
#     given, rather than silently ignoring the flag).
#
# 18. Stack partner positions default to {WR, TE, RB} (user-confirmed:
#     "any pass-catcher" -- RB included since some offenses use a
#     pass-catching RB as the correlated piece, e.g. a QB+RB checkdown
#     stack). Configurable via --stack-positions (comma-separated).
#
# 19. Bring-back pool is QB/RB/WR/TE from the opponent -- excludes the
#     opponent's DST/DEF deliberately: a shootout benefits the opponent's
#     SKILL players, not their defense, whose output is inversely
#     correlated with their own offense giving up a lot of points in a
#     shootout.
#
# 20. validate_stack() mirrors validate_lineup()'s existing pattern -- an
#     automated structural assertion that the requested stack actually
#     landed in the final lineup, not just trusted from the solver's
#     constraints (same "guarantee, not eyeballing" pattern as every other
#     validation in this file). Directly answers the roadmap's first
#     Session 3.3 validation checkbox.
#
# 21. An impossible stack request (a team/game with no legal partner at the
#     required position/count within the current candidate pool) raises a
#     RuntimeError from add_stack_constraints() BEFORE the solver even
#     runs, with a specific reason -- "fails loudly, not silently" (the
#     roadmap's second Session 3.3 validation checkbox), and cheaper than
#     waiting for an ILP infeasibility. A request that's only infeasible
#     for subtler reasons (e.g. legal partners exist but salary cap can't
#     fit all of them) still falls through to the solver and raises via
#     the existing "Solver did not find an optimal solution" path in
#     solve_lineup() -- both paths fail loudly, neither silently drops the
#     stack requirement.
DEFENSE_POSITION_LABELS = {"DST", "D", "DEF"}  # both sites' labels (Session 1.3's log)
STACK_ELIGIBLE_QB_PARTNER_POSITIONS = {"WR", "TE", "RB"}

DEFAULT_STACK_MODE = "none"
DEFAULT_STACK_SIZE = 1
# Session 7.3, decision #31: tightened from "WR,TE,RB" -- RB production
# doesn't correlate with the QB's own passing stats the way WR/TE does
# (rushing yards/TDs are a largely separate pool from passing yards/TDs),
# so defaulting to include it muddied what a QB stack is theoretically
# supposed to capture. Still fully supported as an opt-in via
# --stack-positions (STACK_ELIGIBLE_QB_PARTNER_POSITIONS unchanged) --
# only the DEFAULT changed, not what's allowed.
DEFAULT_STACK_POSITIONS = "WR,TE"
DEFAULT_GAME_STACK_MIN_PLAYERS = 4
DEFAULT_STACK_CANDIDATE_POOL = 5
DEFAULT_STACK_DIVERSIFY = "auto"  # auto | on | off -- see decision #17


def parse_stack_positions(raw: str) -> set:
    positions = {p.strip().upper() for p in raw.split(",") if p.strip()}
    invalid = positions - STACK_ELIGIBLE_QB_PARTNER_POSITIONS
    if invalid:
        raise SystemExit(
            f"--stack-positions has invalid position(s) {sorted(invalid)} -- "
            f"only {sorted(STACK_ELIGIBLE_QB_PARTNER_POSITIONS)} are eligible "
            f"QB-stack partners (decision #18)."
        )
    return positions


def parse_flex_positions(raw: str) -> set:
    """Session 7.3 -- FLEX Eligibility Restriction (decision #29). Validates
    a user-supplied subset of FLEX_ELIGIBLE_POSITIONS (RB/WR/TE) -- e.g.
    'WR,RB' to exclude TE from FLEX entirely. Empty/whitespace-only entries
    are ignored the same way --stack-positions handles them."""
    positions = {p.strip().upper() for p in raw.split(",") if p.strip()}
    invalid = positions - FLEX_ELIGIBLE_POSITIONS
    if invalid:
        raise SystemExit(
            f"--flex-positions has invalid position(s) {sorted(invalid)} -- "
            f"only {sorted(FLEX_ELIGIBLE_POSITIONS)} are FLEX-eligible at all."
        )
    if not positions:
        raise SystemExit("--flex-positions was given but resolved to an empty set.")
    return positions


def parse_team_pair(raw: str, flag_name: str) -> tuple:
    parts = [p.strip().upper() for p in raw.split("-")]
    if len(parts) != 2:
        raise SystemExit(f"{flag_name} must be TEAM-TEAM (e.g. KC-BUF), got: {raw!r}")
    return tuple(parts)


def parse_team_list(raw: str, flag_name: str) -> list:
    """Session 7.3 addition (decision #32) -- lets --stack-team pin MORE
    THAN ONE team (e.g. 'KC,SEA'), reusing the existing candidate-rotation
    machinery (originally built for auto-select diversification, decision
    #17) to rotate the batch across exactly the teams the user picked,
    instead of only ever pinning to one. A single team (no comma) still
    works exactly as before."""
    teams = [t.strip().upper() for t in raw.split(",") if t.strip()]
    if not teams:
        raise SystemExit(f"{flag_name} resolved to an empty team list: {raw!r}")
    return teams


def parse_game_list(raw: str, flag_name: str) -> list:
    """Same idea as parse_team_list, for --stack-game: comma-separates
    multiple TEAM-TEAM pairs (e.g. 'KC-BUF,SEA-ARI')."""
    pairs = [p.strip() for p in raw.split(",") if p.strip()]
    if not pairs:
        raise SystemExit(f"{flag_name} resolved to an empty game list: {raw!r}")
    return [parse_team_pair(p, flag_name) for p in pairs]


# ---------------------------------------------------------------------------
# Session 12 -- Team / Game Exposure Caps (decisions #36-38)
# ---------------------------------------------------------------------------
# 36. Two independent MAXIMUM constraints, additive to (not a replacement
#     for) the existing stacking MINIMUMs above -- a game stack's "at least
#     4 combined" and a game cap's "at most 3 combined" can be requested at
#     the same time; if they contradict, that surfaces the same way every
#     other constraint conflict does in this file: the solver returns
#     non-Optimal and solve_lineup() raises its existing generic RuntimeError
#     (no special-cased pre-check for this interaction, same reasoning as
#     decision #24's note that lock-vs-stack conflicts aren't pre-checked
#     either -- only STRUCTURAL infeasibility, independent of what else was
#     requested, gets a dedicated upfront check).
# 37. Multiple simultaneous caps are supported for both flags (e.g.
#     "KC:2,DEN:1" or "KC-DEN:4,SEA-ARI:3"), matching this file's existing
#     comma-list convention (decision #32's parse_team_list/parse_game_list).
# 38. A cap on a team/game with an unknown label (typo, or that team has a
#     bye and simply isn't in this slate's pool) is NOT a hard error -- it's
#     a real possibility (byes) as well as a likely typo, so it prints a
#     non-fatal NOTE (same pattern as an unmatched --exclude id) rather than
#     stopping the run. The constraint itself is still added -- with no
#     matching players, the resulting `<= cap` constraint is simply always
#     satisfied, a harmless no-op.
def parse_participation_floors(raw: str, flag_name: str) -> dict:
    """Parses '--participation-floors QB:0.6,RB:0.4,TE:0.4' into
    {'QB': 0.6, 'RB': 0.4, 'TE': 0.4}. A position simply absent from the
    string has no floor (0.0 -- unrestricted), matching WR's own default.
    Same parse shape as parse_team_cap_list() below, kept as a separate
    function rather than a generalized one because the value here is a
    0.0-1.0 participation share, not an integer roster-slot count, and the
    error messages should say so specifically rather than genericize."""
    floors = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" not in entry:
            raise SystemExit(
                f"{flag_name} entries must be POSITION:FLOOR (e.g. QB:0.6), "
                f"got: {entry!r}"
            )
        pos, _, floor_raw = entry.partition(":")
        pos = pos.strip().upper()
        try:
            floor = float(floor_raw.strip())
        except ValueError:
            raise SystemExit(f"{flag_name} entry {entry!r} has a non-numeric floor.")
        if not (0.0 <= floor <= 1.0):
            raise SystemExit(
                f"{flag_name} entry {entry!r} -- floor must be between 0.0 "
                f"and 1.0 (it's a share of games played, not a percentage)."
            )
        if pos in floors:
            raise SystemExit(f"{flag_name} lists position {pos} more than once.")
        floors[pos] = floor
    return floors


PARTICIPATION_FLOOR_QB_STARTER_ATT = 20.0
# F1 review (2026-11-18): a 0-game row is only exempt when the projection
# model already gives it a real role. On wk10 main every 0-game non-QB row
# projected <= 1.5 (min-salary depth), so a blanket 0-game exemption just
# re-admitted ~59 dead rows; 3.0 keeps debut starters, drops depth.
PARTICIPATION_FLOOR_NO_HISTORY_MIN_PROJ = 3.0


def apply_participation_floor(players: pd.DataFrame, participation_floors: dict,
                              locked_player_ids: set) -> pd.DataFrame:
    """Session 15, decision #A2. Shared by build_single_lineup() and
    build_multi_lineup() -- same filter, same exemptions, one place to
    fix it. Excludes any player whose position has a configured floor AND
    whose participation_effective is below it, UNLESS locked (decision
    #22/#23's existing override) or exempt. Exempt (F1, 2026-11-18): any QB
    projected for >= PARTICIPATION_FLOOR_QB_STARTER_ATT pass attempts, and
    rows with games_played NaN or <= 0 whose final_projection is >=
    PARTICIPATION_FLOOR_NO_HISTORY_MIN_PROJ (a 0-game player reads
    participation 0.0, NOT NaN, so the old "no history = NaN = exempt"
    wording never fired and real starters such as a debut-week starting QB
    -- Kyle McCord, wk10 -- were dropped; 0-game depth rows projecting near
    zero stay filtered). A position absent from
    participation_floors, or an empty participation_floors dict entirely
    (e.g. --participation-floors ''), is a no-op -- identical behavior to
    today, same convention as --min-projection at 0.0."""
    if not participation_floors:
        return players
    if "participation_effective" not in players.columns:
        print(
            "NOTE: --participation-floors was requested but this pool's "
            "final_projections file has no participation_effective column "
            "(built before this fix, or built without --volume-prior) -- "
            "floor skipped for this build. Re-run build_projections_"
            "statline.py --volume-prior to enable it.",
            file=sys.stderr,
        )
        return players

    pos = players["position"].astype(str)
    floor = pos.map(participation_floors).fillna(0.0)
    part = pd.to_numeric(players["participation_effective"], errors="coerce")
    # F1 (2026-11-18): one exempt mask shared by the print and the return.
    # 0-game / NaN-game rows have no history to judge (they read 0.0, not
    # NaN): exempt only if the projection gives them a real role. A QB
    # projected for >= PARTICIPATION_FLOOR_QB_STARTER_ATT pass attempts is a
    # real starter. If the columns are absent the corresponding exemption is
    # simply off (pre-fix behavior).
    if "games_played" in players.columns and "final_projection" in players.columns:
        gp = pd.to_numeric(players["games_played"], errors="coerce")
        fp = pd.to_numeric(players["final_projection"], errors="coerce").fillna(0)
        no_history = (gp.isna() | (gp <= 0)) & (fp >= PARTICIPATION_FLOOR_NO_HISTORY_MIN_PROJ)
    else:
        no_history = pd.Series(False, index=players.index)
    if "proj_pass_att" in players.columns:
        ppa = pd.to_numeric(players["proj_pass_att"], errors="coerce").fillna(0)
        qb_starter = (pos == "QB") & (ppa >= PARTICIPATION_FLOOR_QB_STARTER_ATT)
    else:
        qb_starter = pd.Series(False, index=players.index)
    exempt = no_history | qb_starter | players["player_id"].isin(locked_player_ids)
    drop = part.notna() & (part < floor) & (floor > 0.0) & ~exempt
    below_floor = players[drop]
    if len(below_floor):
        print(
            f"Pool filter: excluding {len(below_floor)} player(s) below "
            f"their position's --participation-floors threshold "
            f"(decision #A2): " + ", ".join(
                f"{r.player_name} ({r.position}, participation "
                f"{r.participation_effective:.2f} < {participation_floors.get(r.position, 0.0):.2f})"
                for r in below_floor.itertuples()
            ),
            file=sys.stderr,
        )
    return players[~drop].copy()


# ---------------------------------------------------------------------------
# Session 16 -- Thumbs Up/Down Projection Nudge (decisions #48-51)
# ---------------------------------------------------------------------------
# 48. A fixed, symmetric multiplier used ONLY as (or to center) the ILP
#     objective -- the exact same seam randomize_projections() already
#     established for --randomization-pct (decision #11): players
#     [\"final_projection\"] itself is NEVER touched, so a flagged player's
#     real, pipeline-calculated projection is always what's reported in
#     the output CSV and every downstream total (lineup_value, Total
#     projected points, etc.) -- never an inflated/deflated number. sigma
#     (the variance figure driving GPP scoring) is also left untouched: a
#     thumbs vote is a belief about the mean outcome, not new statistical
#     confidence about its spread.
# 49. Applied here, inside optimizer.py, at the same point randomization's
#     own draw is built -- well downstream of the real pipeline
#     (build_projections_statline.py) and the ownership model
#     (ownership_heuristic.py), which have both already finished by the
#     time this file ever runs. That means the user's personal opinion
#     never contaminates the ownership model's field-consensus estimate
#     (already computed and merged into final_projections before this
#     file runs) or the real actual-vs-projected accuracy log this
#     project is waiting on for Session 9.1/11.1. Deliberately NOT wired
#     into --min-projection/--participation-floors (both still filter on
#     the real number, same as every build before this session) -- a
#     thumbs vote nudges the solver's preference among already-eligible
#     players, it does not override a floor that exists to keep a
#     genuinely bad play out of consideration, matching this session's own
#     decision to skip a minimum-exposure floor for the same reason.
# 50. THUMBS_UP_MULTIPLIER / THUMBS_DOWN_MULTIPLIER are FLAGGED ARBITRARY,
#     same status as this project's other hand-picked, not-yet-fit
#     constants -- but not a blind guess: chosen from a real probe against
#     the live Week 1 FD Classic pool. A 10% boost moved three real fringe
#     players (RB/WR/TE, all previously 0/20 in a real 20-lineup batch at
#     40% max exposure) into a real, meaningfully-sized fraction of
#     lineups (5-25%) without maxing out the exposure cap the way 15%+
#     did for two of the three. Because the exposure cap (decision #5/#6,
#     unchanged here) is always the hard ceiling, this multiplier can
#     never functionally reproduce --lock (100%, every lineup) regardless
#     of its size -- it can only ever push a player up toward whatever cap
#     is already active.
# 51. A player_id in both --thumbs-up and --thumbs-down is a hard CLI
#     error, same "not a silent precedence rule" convention as decision
#     #25's --lock/--exclude overlap check. An id not found in the current
#     pool is a non-fatal NOTE (same as an unmatched --exclude id) --
#     ignored, since a since-scratched or renamed player shouldn't hard-
#     fail an otherwise-valid build.
THUMBS_UP_MULTIPLIER = 1.10
THUMBS_DOWN_MULTIPLIER = 0.90


def compute_thumbs_projection(players: pd.DataFrame, thumbs_up_ids: set,
                               thumbs_down_ids: set):
    """Returns None if no player is flagged -- callers use that to mean
    'no override, behave exactly as before this session' (same convention
    as optimization_projection=None already means for solve_lineup()).
    When non-None: a pd.Series indexed by player_id, equal to
    players['final_projection'] for every player EXCEPT those flagged,
    whose value is multiplied by THUMBS_UP_MULTIPLIER/THUMBS_DOWN_
    MULTIPLIER (decisions #48-51 above). Classic-pool version -- player_id
    is unique here. See compute_thumbs_projection_showdown() for the
    Showdown counterpart (player_id collides across CPT/FLEX rows)."""
    thumbs_up_ids = thumbs_up_ids or set()
    thumbs_down_ids = thumbs_down_ids or set()
    if not thumbs_up_ids and not thumbs_down_ids:
        return None

    base = players.set_index("player_id")["final_projection"]
    missing = (thumbs_up_ids | thumbs_down_ids) - set(base.index)
    if missing:
        print(
            f"NOTE: --thumbs-up/--thumbs-down player_id(s) {sorted(missing)} "
            f"not found in this pool -- ignored.", file=sys.stderr,
        )

    adjusted = base.copy()
    up = [pid for pid in thumbs_up_ids if pid in adjusted.index]
    down = [pid for pid in thumbs_down_ids if pid in adjusted.index]
    if up:
        adjusted.loc[up] = adjusted.loc[up] * THUMBS_UP_MULTIPLIER
    if down:
        adjusted.loc[down] = adjusted.loc[down] * THUMBS_DOWN_MULTIPLIER
    print(
        f"Projection adjustment for THIS SOLVE only (decisions #48-49) -- "
        f"the output still reports each player's real projection: {len(up)} "
        f"player(s) boosted {THUMBS_UP_MULTIPLIER:.0%}, {len(down)} "
        f"player(s) reduced to {THUMBS_DOWN_MULTIPLIER:.0%} of real "
        f"projection for solving purposes."
    )
    return adjusted


def parse_team_cap_list(raw: str, flag_name: str) -> dict:
    """Parses '--max-team-players KC:2,DEN:1' into {'KC': 2, 'DEN': 1}."""
    caps = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" not in entry:
            raise SystemExit(
                f"{flag_name} entries must be TEAM:N (e.g. KC:2), got: {entry!r}"
            )
        team, _, n_raw = entry.partition(":")
        team = team.strip().upper()
        try:
            n = int(n_raw.strip())
        except ValueError:
            raise SystemExit(f"{flag_name} entry {entry!r} has a non-integer cap.")
        if n < 0:
            raise SystemExit(f"{flag_name} entry {entry!r} -- cap cannot be negative.")
        if team in caps:
            raise SystemExit(f"{flag_name} lists team {team} more than once.")
        caps[team] = n
    if not caps:
        raise SystemExit(f"{flag_name} resolved to an empty cap list: {raw!r}")
    return caps


def parse_game_cap_list(raw: str, flag_name: str) -> dict:
    """Parses '--max-game-players KC-DEN:4,SEA-ARI:3' into
    {frozenset({'KC','DEN'}): 4, frozenset({'SEA','ARI'}): 3}. Keyed by
    frozenset (not the ordered tuple parse_team_pair returns) so KC-DEN
    and DEN-KC are treated as the same game."""
    caps = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" not in entry:
            raise SystemExit(
                f"{flag_name} entries must be TEAM-TEAM:N (e.g. KC-DEN:4), "
                f"got: {entry!r}"
            )
        pair_raw, _, n_raw = entry.partition(":")
        team_a, team_b = parse_team_pair(pair_raw.strip(), flag_name)
        try:
            n = int(n_raw.strip())
        except ValueError:
            raise SystemExit(f"{flag_name} entry {entry!r} has a non-integer cap.")
        if n < 0:
            raise SystemExit(f"{flag_name} entry {entry!r} -- cap cannot be negative.")
        key = frozenset({team_a, team_b})
        if key in caps:
            raise SystemExit(f"{flag_name} lists game {team_a}-{team_b} more than once.")
        caps[key] = n
    if not caps:
        raise SystemExit(f"{flag_name} resolved to an empty cap list: {raw!r}")
    return caps


# ---------------------------------------------------------------------------
# Session 16 -- Per-Player Exposure Override (decisions #52-55)
# ---------------------------------------------------------------------------
# 52. --player-exposure PID:PCT,PID:PCT (PCT is a 0.0-1.0 fraction, the
#     same convention --max-exposure itself already uses -- NOT a 0-100
#     integer like --max-team-players' counts above, since this is a
#     share of lineups, not a roster-slot count). A player named here uses
#     HIS OWN cap for the whole batch instead of --max-exposure's shared
#     default; every other player is unaffected.
# 53. Showdown: capped by real player_id, which already (pre-existing,
#     unchanged) tracks a player's Captain and FLEX rows as ONE combined
#     exposure count. Decision #52's override follows that same existing
#     convention automatically -- one cap per person, covering both roles,
#     not a separate cap per role.
# 54. A player who is BOTH locked AND given an explicit override is a hard
#     error, checked in validate_exposure_cap_feasibility() below (same
#     spot the other exposure-cap structural conflicts are already
#     checked) -- a lock already means "100% of lineups", so a lower
#     override on the same id can never be satisfiable.
# 55. An id not found in the current pool is a non-fatal NOTE, same as an
#     unmatched --exclude id -- checked in the same place as decision #54.
def parse_player_exposure_list(raw: str, flag_name: str) -> dict:
    """Parses '--player-exposure 00-0012345:0.5,00-0067890:0.3' into
    {'00-0012345': 0.5, '00-0067890': 0.3}. Same comma-list shape as
    parse_team_cap_list() above, but a 0.0-1.0 fraction (matching
    --max-exposure's own convention), not an integer count."""
    caps = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" not in entry:
            raise SystemExit(
                f"{flag_name} entries must be PLAYER_ID:PCT (e.g. "
                f"00-0012345:0.5), got: {entry!r}"
            )
        pid, _, pct_raw = entry.partition(":")
        pid = pid.strip()
        try:
            pct = float(pct_raw.strip())
        except ValueError:
            raise SystemExit(f"{flag_name} entry {entry!r} has a non-numeric percentage.")
        if not (0.0 < pct <= 1.0):
            raise SystemExit(
                f"{flag_name} entry {entry!r} -- percentage must be greater "
                f"than 0.0 and at most 1.0 (it's a fraction of lineups, e.g. "
                f"0.5 for 50%%, not a 0-100 integer)."
            )
        if pid in caps:
            raise SystemExit(f"{flag_name} lists player_id {pid} more than once.")
        caps[pid] = pct
    if not caps:
        raise SystemExit(f"{flag_name} resolved to an empty list: {raw!r}")
    return caps


# ---------------------------------------------------------------------------
# --position-exposure POS:PCT,POS:PCT -- Wk8 postmortem (2026-10-28): the
# Item 11 rebuild removed --max-exposure's shared cap entirely (0.5 -> 1.0)
# and left --player-exposure as the only remaining per-player override, but
# that's a per-NAME override -- it has to be re-pointed at whichever player
# is dominant each week, and capping just the current #1 pushes the #2
# player at that position straight to the same ceiling (whack-a-mole,
# confirmed by testing one TE at a time on real Wk3/6/8 slates). This flag
# is a per-POSITION default instead: every player at that position falls
# back to this cap unless --player-exposure names them individually (same
# "explicit player override always wins" precedence --dart-exposure-cap
# already uses). It's deliberately NOT a revival of the old cl-* shape
# terms (those penalized a lineup's point total for a shape choice, which
# is what pushed against real-field punt-mix history and got zeroed); this
# only throttles how many of the 100 lineups may repeat the same player at
# a position, and -- because exposure caps only bind lineups generated
# AFTER a player's count already hits the cap -- lineup #1 (solved first,
# every time) is unaffected by it: it always gets whichever player is
# actually best. Classic only for now, matching --dart-exposure-cap's own
# scope note.
def parse_position_exposure_list(raw: str, flag_name: str) -> dict:
    """Parses '--position-exposure TE:0.4,RB:0.6' into {'TE': 0.4, 'RB':
    0.6}. Same comma-list shape and 0.0-1.0 fraction convention as
    parse_player_exposure_list() above, keyed by position instead of
    player_id."""
    caps = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" not in entry:
            raise SystemExit(
                f"{flag_name} entries must be POSITION:PCT (e.g. "
                f"TE:0.4), got: {entry!r}"
            )
        pos, _, pct_raw = entry.partition(":")
        pos = pos.strip().upper()
        try:
            pct = float(pct_raw.strip())
        except ValueError:
            raise SystemExit(f"{flag_name} entry {entry!r} has a non-numeric percentage.")
        if not (0.0 < pct <= 1.0):
            raise SystemExit(
                f"{flag_name} entry {entry!r} -- percentage must be greater "
                f"than 0.0 and at most 1.0 (it's a fraction of lineups, e.g. "
                f"0.4 for 40%%, not a 0-100 integer)."
            )
        if pos in caps:
            raise SystemExit(f"{flag_name} lists position {pos} more than once.")
        caps[pos] = pct
    if not caps:
        raise SystemExit(f"{flag_name} resolved to an empty list: {raw!r}")
    return caps


# ---------------------------------------------------------------------------
# Require-N-From-Group -- generic "at least N of these specific players"
# ---------------------------------------------------------------------------
# A hard-minimum counterpart to --lock: --lock pins the SAME player(s) into
# every lineup; this pins a floor over a user-supplied POOL of candidates,
# where WHICH members satisfy it is left to the solver and can vary lineup
# to lineup within a batch. Deliberately takes only an explicit, manually-
# chosen player_id list -- never an auto-populated "top-K by our own
# ownership model" pool, since that model's pre-lock ranking has already
# failed its own validation check (see SHOWDOWN_RULES.md rule 10's 0.56
# field correlation) and this flag would otherwise be forcing lineups
# around a ranking we don't trust yet.
def parse_group_min_spec(raw: str, flag_name: str) -> tuple:
    """Parses '--require-n-from-group 101,102,103,104,105:3' into
    ({'101','102','103','104','105'}, 3) -- the player_id pool and the
    minimum number of that pool required in every lineup. The ':N' suffix
    is only on the trailing token; every other comma-separated entry is a
    bare player_id (same plain-id convention as --lock/--exclude)."""
    if ":" not in raw:
        raise SystemExit(
            f"{flag_name} must end with :N (e.g. 101,102,103:2), got: {raw!r}"
        )
    ids_raw, _, n_raw = raw.rpartition(":")
    try:
        n = int(n_raw.strip())
    except ValueError:
        raise SystemExit(f"{flag_name} -- trailing :N must be an integer, got: {n_raw!r}")
    if n < 1:
        raise SystemExit(f"{flag_name} -- N must be >= 1, got {n}.")
    pool = {pid.strip() for pid in ids_raw.split(",") if pid.strip()}
    if not pool:
        raise SystemExit(f"{flag_name} resolved to an empty player pool: {raw!r}")
    if n > len(pool):
        raise SystemExit(
            f"{flag_name} -- N ({n}) cannot exceed the pool size ({len(pool)})."
        )
    return pool, n


# ---------------------------------------------------------------------------
# Session 7.2 -- Lock / Exclude (UI-Optimizer Integration)
# ---------------------------------------------------------------------------
# Continuing the numbering from Session 3.3's stacking decisions (#14-21).
#
# 22. Two independent mechanisms, by player_id (not player_name -- names can
#     collide; player_id is this project's existing stable key throughout
#     build_projections.py/ingest_salaries.py):
#     - EXCLUDE: the player is removed from the candidate pool entirely,
#       before the solver ever sees them (same "not in the pool" pattern as
#       an exposure-locked-out player, decision #5) -- done once, by the
#       caller (build_single_lineup/build_multi_lineup), not inside
#       solve_lineup() itself, since it never needs to vary per-solve within
#       a single run.
#     - LOCK: the player is forced into every generated lineup via a hard
#       ILP constraint (x[pid] == 1), same "hard constraint, not a soft
#       nudge" pattern as every other rule in this file. Implemented inside
#       solve_lineup() itself (not pre-filtered) because it must still
#       participate in salary-cap/position-count constraints alongside every
#       other decision variable.
#
# 23. Locked players are exempt from BOTH the exposure cap's lock-out check
#     (decision #5/#6 -- a lock is an explicit, stronger override of "no
#     more than X%", not a conflicting rule to reconcile) AND from the
#     uniqueness swap count (decision #7) -- a locked player appears in
#     every lineup by definition, so counting them as an available "swap"
#     would inflate how many different players two lineups actually need,
#     making a uniqueness target infeasible for reasons unrelated to the
#     real pool being thin.
#
# 24. validate_lock_feasibility() mirrors add_stack_constraints()'s decision
#     #21 pattern: fails loudly with a specific, structural reason (too many
#     locked players at an exact-count position, locked RB/WR/TE overflowing
#     available FLEX-inclusive slots, locked salaries alone exceeding the
#     cap, or more locked players than roster slots exist at all) BEFORE the
#     solver ever runs, rather than surfacing as an opaque "did not find an
#     optimal solution." A lock that's only infeasible for subtler reasons
#     (e.g. conflicts with a simultaneous stack requirement) still falls
#     through to the solver's own infeasibility path -- both fail loudly,
#     neither silently drops the lock.
#
# 25. --lock and --exclude on the same player_id is a hard CLI error (fails
#     at argument-parsing time, not a silent "exclude wins"/"lock wins"
#     precedence rule).
#
# 26. player_id is now carried through assign_roster_slots() into the output
#     CSV (previously dropped after the solve). Needed so a UI can
#     round-trip "lock this specific player" from a rendered lineup without
#     a separate name-based lookup.
def parse_id_list(raw: str) -> set:
    return {p.strip() for p in raw.split(",") if p.strip()} if raw else set()


def parse_exclude_spec(raw: str) -> tuple:
    """--exclude counterpart to parse_lock_spec(). A Showdown pool lists each
    player twice (Captain/MVP row + FLEX row, same player_id), and a bare
    'player_id' excludes BOTH rows. Append ':ROLE' ('00-0012345:CPT',
    ':MVP' or ':FLEX') to drop only that one row -- e.g. keep a kicker at
    FLEX but never at Captain. Returns (player_ids: set, row_roles: dict
    {player_id: {ROLE, ...}}); ids holds only the bare (whole-player) tokens.
    Classic slates have no roles: main() folds role-specific tokens back into
    whole-player exclusions there."""
    ids = set()
    row_roles = {}
    for token in (raw.split(",") if raw else []):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            pid, role = token.split(":", 1)
            row_roles.setdefault(pid.strip(), set()).add(role.strip().upper())
        else:
            ids.add(token)
    return ids, row_roles


def parse_thumbs_spec(raw: str) -> tuple:
    """--thumbs-up/--thumbs-down counterpart to parse_exclude_spec() (bug
    fix, found live Nov 2026): a Showdown pool lists each player twice
    (Captain/MVP row + FLEX row, same player_id), and a bare 'player_id'
    thumbs BOTH rows -- same pre-existing convention as a bare --exclude
    token. Append ':ROLE' ('00-0012345:CPT', ':MVP' or ':FLEX') to thumb
    only that one row, e.g. like a guy at FLEX but not at Captain (Greg,
    Nov 2026 -- this was previously impossible: the UI's thumb buttons
    were keyed by bare player_id, so thumbing either row silently did the
    same to both). Returns (player_ids: set, row_roles: dict {player_id:
    {ROLE, ...}}); ids holds only the bare (whole-player) tokens.
    Classic slates have no roles: main() folds role-specific tokens back
    into whole-player thumbs there, same as --exclude."""
    ids = set()
    row_roles = {}
    for token in (raw.split(",") if raw else []):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            pid, role = token.split(":", 1)
            row_roles.setdefault(pid.strip(), set()).add(role.strip().upper())
        else:
            ids.add(token)
    return ids, row_roles


def parse_lock_spec(raw: str) -> tuple:
    """Bug fix (found live, Sep 2026): --lock previously only accepted a
    bare player_id, which on a Showdown pool locks that player into EITHER
    of his two rows (Captain/MVP or FLEX) -- decision #43's original
    behavior -- with no way to say which one. Since the solver was always
    free to pick whichever role happened to be optimal, a user trying to
    lock a specific guy in AS CAPTAIN had no way to stop the solver from
    playing him at FLEX instead.

    Extends the same comma-separated --lock string to optionally carry a
    ':ROLE' suffix per player_id, e.g. '00-0012345:CPT' or
    '00-0012345:MVP' to pin that player into the Captain/MVP slot
    specifically, or '00-0012345:FLEX' to pin him into a FLEX slot.
    A bare 'player_id' with no colon keeps the original either-role
    behavior unchanged -- this is purely additive.

    Returns (player_ids: set, role_map: dict) where role_map only has
    entries for tokens that specified a role. Classic slates have no
    roles at all -- callers on the classic path use player_ids and never
    look at role_map, so a stray ':ROLE' suffix there is simply inert."""
    ids = set()
    role_map = {}
    for token in (raw.split(",") if raw else []):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            pid, role = token.split(":", 1)
            pid = pid.strip()
            role = role.strip().upper()
            ids.add(pid)
            role_map[pid] = role
        else:
            ids.add(token)
    return ids, role_map


def validate_lock_feasibility(players: pd.DataFrame, locked_player_ids: set,
                               fixed_counts: dict, flex_count: int, salary_cap: int):
    """Decision #24 -- structural pre-check for a lock request, independent
    of which OTHER players end up selected. Does not check interaction with
    stacking or exposure -- those still fail loudly via their own existing
    paths (decision #21, solve_lineup's own RuntimeError) if a conflict
    exists there instead."""
    if not locked_player_ids:
        return
    locked = players[players["player_id"].isin(locked_player_ids)]
    unknown = locked_player_ids - set(locked["player_id"])
    if unknown:
        raise RuntimeError(
            f"Cannot lock player_id(s) {sorted(unknown)} -- not found in "
            f"the current candidate pool (already excluded, or an invalid "
            f"player_id)."
        )

    total_slots = sum(fixed_counts.values()) + flex_count
    if len(locked) > total_slots:
        raise RuntimeError(
            f"Cannot lock {len(locked)} player(s) -- only {total_slots} "
            f"roster slot(s) exist."
        )

    for pos, required in fixed_counts.items():
        if pos in FLEX_ELIGIBLE_POSITIONS:
            continue
        n_locked_here = int((locked["position"] == pos).sum())
        if n_locked_here > required:
            raise RuntimeError(
                f"Cannot lock {n_locked_here} {pos}(s) -- exactly {required} "
                f"{pos} slot(s) exist in this roster."
            )

    flex_locked = int(locked["position"].isin(FLEX_ELIGIBLE_POSITIONS).sum())
    flex_fixed_total = sum(c for pos, c in fixed_counts.items() if pos in FLEX_ELIGIBLE_POSITIONS)
    flex_capacity = flex_fixed_total + flex_count
    if flex_locked > flex_capacity:
        raise RuntimeError(
            f"Cannot lock {flex_locked} RB/WR/TE player(s) -- only "
            f"{flex_capacity} RB/WR/TE slot(s) (including FLEX) exist."
        )

    locked_salary = int(locked["salary"].sum())
    if locked_salary > salary_cap:
        raise RuntimeError(
            f"Locked players alone cost {locked_salary}, exceeding the "
            f"{salary_cap} salary cap -- cannot build a legal lineup."
        )


def validate_exposure_cap_feasibility(players: pd.DataFrame, locked_player_ids: set,
                                       max_team_players: dict = None,
                                       max_game_players: dict = None,
                                       player_exposure: dict = None,
                                       position_exposure: dict = None):
    """Decision #36's structural pre-check, same pattern and same scope
    limitation as validate_lock_feasibility's decision #24: only checks
    whether the LOCKED players themselves already violate a cap (in which
    case no legal lineup can ever exist, regardless of what else is
    requested) -- does not check interaction with stacking minimums or
    with each other. If a locked player fills a team's cap of 1, every
    OTHER player from that team is implicitly excluded by the cap
    constraint itself once added (decision #36) -- no separate mechanism
    needed for that half of the requested behavior.

    Session 16 (decisions #54-55): --player-exposure gets its own two
    checks here, run regardless of whether any locks were requested at
    all (unlike the team/game checks below, which only matter once a lock
    exists) -- an unknown player_id is a non-fatal NOTE, and a player who
    is BOTH locked and given an explicit override is a hard error, since a
    lock already means 100% of lineups and a lower cap on the same id can
    never be satisfied."""
    if player_exposure:
        unknown = set(player_exposure) - set(players["player_id"])
        if unknown:
            print(
                f"NOTE: --player-exposure references player_id(s) not "
                f"found in this pool: {sorted(unknown)} -- ignored.",
                file=sys.stderr,
            )
        if locked_player_ids:
            conflict = locked_player_ids & set(player_exposure)
            if conflict:
                raise RuntimeError(
                    f"player_id(s) {sorted(conflict)} are both --lock'd "
                    f"and given a --player-exposure override -- a lock "
                    f"already means 100% of lineups, so a lower cap on "
                    f"the same id can never be satisfied (decision #54). "
                    f"Remove one or the other."
                )

    if not locked_player_ids:
        return
    locked = players[players["player_id"].isin(locked_player_ids)]

    # Wk8 postmortem (2026-10-28) --position-exposure: a locked player
    # whose position carries a default cap below 100% is the same
    # unsatisfiable conflict as decision #54's player_exposure check above
    # -- unless that player is named individually in player_exposure
    # (which already wins over the position default, so a 100% player
    # override alongside a lock is fine).
    if position_exposure and locked_player_ids:
        player_exposure = player_exposure or {}
        for pid in sorted(locked_player_ids):
            if pid in player_exposure:
                continue
            row = players.loc[players["player_id"] == pid]
            if row.empty:
                continue
            pos = str(row.iloc[0]["position"]).upper()
            cap = position_exposure.get(pos)
            if cap is not None and cap < 1.0:
                raise RuntimeError(
                    f"player_id {pid} ({pos}) is --lock'd but --position-exposure "
                    f"caps {pos} at {cap:.0%} -- a lock already means 100% of "
                    f"lineups, so a lower position cap can never be satisfied. "
                    f"Give this player_id an explicit --player-exposure override "
                    f"of 1.0, or remove the lock."
                )

    if max_team_players:
        for team, cap in max_team_players.items():
            n_locked_here = int((locked["team"] == team).sum())
            if n_locked_here > cap:
                raise RuntimeError(
                    f"Cannot satisfy --max-team-players {team}:{cap} -- "
                    f"{n_locked_here} locked player(s) are already on {team}, "
                    f"exceeding that cap by itself."
                )

    if max_game_players:
        for game_key, cap in max_game_players.items():
            n_locked_here = int(locked["team"].isin(game_key).sum())
            if n_locked_here > cap:
                raise RuntimeError(
                    f"Cannot satisfy --max-game-players {'-'.join(sorted(game_key))}:"
                    f"{cap} -- {n_locked_here} locked player(s) are already in that "
                    f"game, exceeding that cap by itself."
                )


# ---------------------------------------------------------------------------
# Candidate ranking for auto-selection (decision #16)
# ---------------------------------------------------------------------------

def rank_candidate_teams(players: pd.DataFrame, partner_positions: set,
                          require_opponent_viable: bool = False) -> list:
    """Ranks teams by implied_total (desc), restricted to teams that have
    at least one viable (non-zero-projection) QB AND at least one viable
    partner at an eligible position -- a team failing either check can
    never satisfy a QB stack, so it's excluded from the candidate pool up
    front rather than only discovered after a wasted solve attempt.

    `require_opponent_viable` (added after real-data testing surfaced a
    gap -- see SESSION_LOG.md): when True (used for --bring-back), also
    requires the team's real opponent to have at least one player present
    in the CURRENT SALARY POOL. This matters for thin pools (e.g. a
    partial-slate test file) where a team's real Vegas opponent may not
    have any players in the pool at all -- auto-selecting that team would
    otherwise pick a candidate that's guaranteed to fail the bring-back
    constraint, rather than skipping it up front the same way a missing
    QB/partner already gets skipped."""
    has_qb = set(players.loc[
        (players["position"] == "QB") & (players["final_projection"] > 0), "team"
    ])
    has_partner = set(players.loc[
        players["position"].isin(partner_positions) & (players["final_projection"] > 0), "team"
    ])
    viable = has_qb & has_partner

    if require_opponent_viable:
        teams_in_pool = set(players["team"].unique())
        opponent_by_team = players.drop_duplicates("team").set_index("team")["opponent"]
        viable = {
            t for t in viable
            if opponent_by_team.get(t) not in (None, "BYE_OR_UNKNOWN")
            and opponent_by_team.get(t) in teams_in_pool
        }

    totals = (
        players[players["team"].isin(viable) & (players["implied_total"] > 0)]
        .drop_duplicates("team")
        .set_index("team")["implied_total"]
        .sort_values(ascending=False)
    )
    return totals.index.tolist()


def rank_candidate_games(players: pd.DataFrame, require_qb_viable: bool = False) -> list:
    """Ranks distinct real games (excludes bye-week/unknown rows -- see
    build_projections.py decision #6's BYE_OR_UNKNOWN sentinel) by
    over_under (desc). Returns a list of (team_a, team_b) tuples, deduped
    so each real game appears once regardless of which side's row it came
    from.

    Requires BOTH sides to actually have players present in the current
    pool -- not just that the game exists in Vegas data (a real, thin test
    pool can have a team's real Vegas opponent entirely absent from the
    salary file; found via real-data testing -- see SESSION_LOG.md).

    `require_qb_viable` (Session 7.3, decision #30 -- Game Stack now
    requires a QB from one of the two teams, see add_stack_constraints):
    when True, also requires at least one side to have a viable
    (non-zero-projection) QB, same up-front filtering rank_candidate_teams()
    already does for QB stacks -- a candidate game with no QB on either
    side can never satisfy the constraint, so it's excluded before a
    wasted solve attempt rather than only discovered after one. Defaults
    to False because this function is ALSO used for the opposing-pass-
    catchers mini-stack, which has no QB requirement at all -- filtering
    QB-less games out there would wrongly shrink a perfectly valid
    candidate pool."""
    real = players[(players["opponent"] != "BYE_OR_UNKNOWN") & (players["opponent"].notna())]
    if "over_under" not in real.columns or real.empty:
        return []
    teams_in_pool = set(players["team"].unique())
    pairs = real[["team", "opponent", "over_under"]].drop_duplicates()
    pairs = pairs[pairs["opponent"].isin(teams_in_pool)]  # both sides must have real pool players
    if require_qb_viable:
        has_qb = set(players.loc[
            (players["position"] == "QB") & (players["final_projection"] > 0), "team"
        ])
        pairs = pairs[pairs["team"].isin(has_qb) | pairs["opponent"].isin(has_qb)]
    seen = set()
    games = []
    for row in pairs.sort_values("over_under", ascending=False).itertuples():
        key = frozenset((row.team, row.opponent))
        if key in seen:
            continue
        seen.add(key)
        games.append((row.team, row.opponent))
    return games


# ---------------------------------------------------------------------------
# Constraint builder (decision #15) + post-solve validator (decision #20)
# ---------------------------------------------------------------------------

def top_bring_back_games(players: pd.DataFrame, top_n: int):
    """F5 (2026-11-18): the frozenset of the top-`top_n` games by over_under
    (rank_candidate_games order), each stored as a frozenset({team_a,
    team_b}). Returns None when top_n <= 0, meaning "bring-back applies to
    every game" (the unchanged, pre-F5 behavior)."""
    if not top_n or top_n <= 0:
        return None
    games = rank_candidate_games(players)
    if not games:
        # No over_under / no real games to rank: fall back to the old
        # every-game behavior rather than silently disabling bring-back.
        return None
    return frozenset(frozenset(g) for g in games[:top_n])


def bring_back_applies(bring_back_games, team: str, opp_team: str) -> bool:
    """True if the bring-back rule is in force for the game team vs opp_team:
    always when `bring_back_games` is None, else only if that game is among
    the top-N totals."""
    return bring_back_games is None or frozenset((team, opp_team)) in bring_back_games


def add_stack_constraints(prob, x: dict, players: pd.DataFrame, stack_mode: str,
                           stack_size: int = DEFAULT_STACK_SIZE,
                           stack_positions: set = None, bring_back: bool = False,
                           target_team: str = None, target_game: tuple = None,
                           game_stack_min_players: int = DEFAULT_GAME_STACK_MIN_PLAYERS,
                           mini_stack_type: str = None,
                           bring_back_games: frozenset = None,
                           dog_stack_size: int = 0, dog_teams: frozenset = None):
    """Adds hard ILP constraints (decision #15) for the requested stack.
    Only players present in `x` are referenced -- if the caller has already
    filtered the pool (e.g. exposure lock-outs, Session 3.2), a locked-out
    player simply contributes nothing rather than raising a KeyError, same
    defensive pattern as the existing uniqueness constraints below."""
    if stack_mode == "none":
        return

    def team_pool(team, positions):
        return [
            pid for pid in players.loc[
                (players["team"] == team) & (players["position"].isin(positions)), "player_id"
            ]
            if pid in x
        ]

    if stack_mode == "qb":
        qb_pool = team_pool(target_team, {"QB"})
        partner_pool = team_pool(target_team, stack_positions)
        eff_size = (max(stack_size, dog_stack_size)
                    if dog_stack_size and dog_teams and target_team in dog_teams
                    else stack_size)
        if not qb_pool or len(partner_pool) < eff_size:
            raise RuntimeError(
                f"Stack request impossible (decision #21): {target_team} has "
                f"{len(qb_pool)} available QB(s) and {len(partner_pool)} "
                f"available partner(s) at {sorted(stack_positions)} in the "
                f"current candidate pool, need 1 QB + {eff_size} partner(s)."
            )
        prob += pulp.lpSum(x[pid] for pid in qb_pool) == 1, f"stack_qb_{target_team}"
        prob += pulp.lpSum(x[pid] for pid in partner_pool) >= eff_size, f"stack_partners_{target_team}"

        if bring_back:
            opp_rows = players.loc[players["team"] == target_team, "opponent"]
            opp_team = opp_rows.iloc[0] if len(opp_rows) else None
            if not opp_team or opp_team == "BYE_OR_UNKNOWN":
                raise RuntimeError(
                    f"--bring-back requested but {target_team} has no real "
                    f"opponent this week (bye/unknown) -- decision #21."
                )
            # F5: outside the top-N totals the bring-back is simply not forced.
            if bring_back_applies(bring_back_games, target_team, opp_team):
                bringback_pool = team_pool(opp_team, {"QB", "RB", "WR", "TE"})  # decision #19 -- no DST
                if not bringback_pool:
                    raise RuntimeError(
                        f"--bring-back requested but {opp_team} has no viable "
                        f"skill-position players in the current candidate pool."
                    )
                prob += pulp.lpSum(x[pid] for pid in bringback_pool) >= 1, f"bring_back_{opp_team}"

    elif stack_mode == "game":
        team_a, team_b = target_game
        skill_and_def = {"QB", "RB", "WR", "TE", *DEFENSE_POSITION_LABELS}
        pool_a = team_pool(team_a, skill_and_def)
        pool_b = team_pool(team_b, skill_and_def)
        if not pool_a or not pool_b:
            raise RuntimeError(
                f"Game stack {team_a}/{team_b} impossible (decision #21): "
                f"one side has no available players in the current "
                f"candidate pool (a={len(pool_a)}, b={len(pool_b)})."
            )
        # Session 7.3, decision #30: a game stack now requires a QB from
        # ONE of the two teams (the lineup's single QB slot must land in
        # this game) -- without this, "≥1 each side + ≥N total" could be
        # satisfied entirely by uncorrelated skill players who happen to
        # be in the same game, which doesn't capture the shootout
        # correlation the strategy is supposed to be about. Deliberately
        # doesn't pin WHICH side's QB -- that's what QB Stack (+ bring-
        # back) is for, when you have a specific team's QB in mind rather
        # than "I like this game environment, not sure which side pops."
        qb_pool = team_pool(team_a, {"QB"}) + team_pool(team_b, {"QB"})
        if not qb_pool:
            raise RuntimeError(
                f"Game stack {team_a}/{team_b} impossible (decision #30): "
                f"neither side has a viable QB in the current candidate pool."
            )
        prob += pulp.lpSum(x[pid] for pid in qb_pool) == 1, f"game_stack_{team_a}_{team_b}_qb"
        prob += pulp.lpSum(x[pid] for pid in pool_a) >= 1, f"game_stack_{team_a}_min1"
        prob += pulp.lpSum(x[pid] for pid in pool_b) >= 1, f"game_stack_{team_b}_min1"
        prob += (
            pulp.lpSum(x[pid] for pid in pool_a + pool_b) >= game_stack_min_players,
            f"game_stack_{team_a}_{team_b}_total",
        )

    elif stack_mode == "mini":
        if mini_stack_type == "rb-dst":
            rb_pool = team_pool(target_team, {"RB"})
            dst_pool = team_pool(target_team, DEFENSE_POSITION_LABELS)
            if not rb_pool or not dst_pool:
                raise RuntimeError(
                    f"Mini-stack (RB+DST) impossible (decision #21): "
                    f"{target_team} has {len(rb_pool)} RB(s) and "
                    f"{len(dst_pool)} DST/DEF in the current candidate pool."
                )
            prob += pulp.lpSum(x[pid] for pid in rb_pool) >= 1, f"mini_rb_{target_team}"
            # DST/DEF is already exactly 1 for the whole lineup (fixed_counts) --
            # pinning this team's DST pool to == 1 forces THAT specific DST,
            # same pinning technique as the QB constraint above.
            prob += pulp.lpSum(x[pid] for pid in dst_pool) == 1, f"mini_dst_{target_team}"
        elif mini_stack_type == "opposing-pass-catchers":
            team_a, team_b = target_game
            pool_a = team_pool(team_a, {"WR", "TE"})
            pool_b = team_pool(team_b, {"WR", "TE"})
            if not pool_a or not pool_b:
                raise RuntimeError(
                    f"Mini-stack (opposing pass-catchers) impossible "
                    f"(decision #21): {team_a}/{team_b} missing a viable "
                    f"WR/TE on one side in the current candidate pool."
                )
            prob += pulp.lpSum(x[pid] for pid in pool_a) >= 1, f"mini_oppcatch_{team_a}"
            prob += pulp.lpSum(x[pid] for pid in pool_b) >= 1, f"mini_oppcatch_{team_b}"
        else:
            raise ValueError(f"Unknown --mini-stack-type: {mini_stack_type}")
    else:
        raise ValueError(f"Unknown --stack-mode: {stack_mode}")


def add_exposure_cap_constraints(prob, x: dict, players: pd.DataFrame,
                                  max_team_players: dict = None,
                                  max_game_players: dict = None):
    """Decision #36 -- hard `<= cap` ILP constraints, additive alongside
    whatever add_stack_constraints() already added. No-op (returns
    immediately, identical to every prior session's behavior) unless at
    least one cap was actually requested."""
    if not max_team_players and not max_game_players:
        return

    def team_pool(team):
        return [
            pid for pid in players.loc[players["team"] == team, "player_id"]
            if pid in x
        ]

    if max_team_players:
        for team, cap in max_team_players.items():
            pool = team_pool(team)
            if pool:
                prob += pulp.lpSum(x[pid] for pid in pool) <= cap, f"max_team_{team}"

    if max_game_players:
        for game_key, cap in max_game_players.items():
            pool = [pid for team in game_key for pid in team_pool(team)]
            if pool:
                label = "_".join(sorted(game_key))
                prob += pulp.lpSum(x[pid] for pid in pool) <= cap, f"max_game_{label}"


def add_group_min_constraint(prob, x: dict, group_player_ids: set, group_min_count: int = 0):
    """Hard ILP floor (--require-n-from-group): requires at least
    `group_min_count` of `group_player_ids` in the lineup. Unlike --lock,
    this does NOT pin which members are used -- the solver picks whichever
    `group_min_count` of the pool score best, and that can differ lineup to
    lineup in a multi-lineup build. No-op (identical to every prior
    session's behavior) unless both args are supplied."""
    if not group_player_ids or not group_min_count:
        return
    pool = [pid for pid in group_player_ids if pid in x]
    if len(pool) < group_min_count:
        raise RuntimeError(
            f"--require-n-from-group impossible: only {len(pool)} of the "
            f"{len(group_player_ids)} requested player_id(s) are in the "
            f"current candidate pool, need at least {group_min_count}."
        )
    prob += pulp.lpSum(x[pid] for pid in pool) >= group_min_count, "group_min"


# ---------------------------------------------------------------------------
# Session 17 -- Skill-vs-Opposing-DST Exclusion (decision #56)
# ---------------------------------------------------------------------------
# 56. Real DFS strategy: a skill player (QB/RB/WR/TE, or any future
#     non-DST roster position) scores well largely BECAUSE his own
#     offense is moving the ball -- which is the same thing that makes
#     the opposing DEFENSE score WORSE (fewer sacks/turnovers/points-
#     allowed bonus). The two are structurally negatively correlated,
#     so rostering your own DST/DEF alongside a skill player from that
#     DST's own opponent this week works against the lineup's own
#     internal correlation. User-confirmed via real generated lineups:
#     the solver, left alone, does pick exactly this combination when a
#     single good-value skill player in a good matchup outscores the
#     marginal alternative -- nothing before this session stopped it.
#     Default is a HARD exclusion, same "hard constraint, not a soft
#     nudge" pattern as every other rule in this file (decision #15's
#     stacking, decision #36's exposure caps, etc.) -- not a small
#     penalty in the objective, which could still let the combination
#     through if nothing else scored as well.
#
#     Both sides of the pair are decision variables -- WHICH DST the
#     solver ends up choosing is not known ahead of the solve -- so
#     this adds one `x[dst] + x[skill] <= 1` constraint per (DST
#     candidate, that DST's-opponent skill player) pair actually
#     present in the pool, rather than a fixed team-based pre-filter.
#     This is correct regardless of which DST the solver lands on, the
#     same reasoning `add_stack_constraints()` already uses for QB/
#     partner pools.
#
#     `--allow-skill-vs-opp-dst` turns the exclusion OFF for a run.
#     User's own real-lineup experience: this effect is much weaker on
#     small slates and Showdown, where the player pool is thin enough
#     that avoiding it can cost more than it saves -- the flag is the
#     override for exactly that case. Showdown does not reach this
#     code path yet regardless (full stacking-style constraints aren't
#     wired in for Showdown -- Session 13.4 deferred that), so today
#     the flag only has an effect on classic slates; it's still wired
#     up front so a future Showdown build only needs to stop skipping
#     it, not add new plumbing.
#
#     "Skill player" here is deliberately EVERY position that is NOT
#     DST/DEF (`DEFENSE_POSITION_LABELS`), not a hardcoded QB/RB/WR/TE
#     list -- so a future roster slot (e.g. K) is covered automatically
#     without a second place in the code to remember to update.
DEFAULT_EXCLUDE_SKILL_VS_OPP_DST = True


def add_skill_vs_opp_dst_constraints(prob, x: dict, players: pd.DataFrame):
    """Decision #56 -- for every DST/DEF candidate in the current pool,
    forbids the ILP from selecting both that DST and any skill player
    (any non-DST position) on the team it plays against this week.
    No-op for a DST row with no real opponent this week (bye/unknown),
    same `BYE_OR_UNKNOWN` handling used elsewhere in this file. Only
    players present in `x` are referenced, same defensive pattern as
    `add_stack_constraints()`, so an already-filtered pool (exposure
    lock-outs, --exclude, participation floors, etc.) never raises a
    KeyError here.

    Perf note (Wk8 postmortem 2026-10-28, build-time investigation): this
    used to re-filter the WHOLE `players` DataFrame with a fresh boolean
    mask for every single DST row (O(teams) full-pool scans), called fresh
    on every solve_lineup() invocation -- profiling a real 100-lineup batch
    showed this function alone at ~3.1s of ~16.4s total solve_lineup() time
    (50 calls, 5 stack-candidate solves x 10 lineups). Replaced with ONE
    groupby per call instead of one boolean-mask `.loc[]` scan per team."""
    skill_by_team = (
        players.loc[~players["position"].isin(DEFENSE_POSITION_LABELS)]
        .groupby("team")["player_id"].apply(list).to_dict()
    )
    dst_rows = players[players["position"].isin(DEFENSE_POSITION_LABELS)]
    for dst_row in dst_rows.itertuples():
        dst_pid = dst_row.player_id
        if dst_pid not in x:
            continue
        opp_team = dst_row.opponent
        if not opp_team or opp_team == "BYE_OR_UNKNOWN":
            continue
        for pid in skill_by_team.get(opp_team, []):
            if pid in x:
                prob += (
                    x[dst_pid] + x[pid] <= 1,
                    f"no_skill_vs_opp_dst_{dst_pid}_{pid}",
                )


PASS_CATCHER_POSITIONS = {"WR", "TE"}


def add_qb_pass_catcher_constraints(prob, x: dict, players: pd.DataFrame):
    """WK4 2026-10-02 -- was a passive construction_lint.py "info" flag only
    (CL_pc_pair_no_qb, never enforced, never surfaced in the UI); promoted to
    a hard roster-validity constraint on user request. For every team, 2+
    rostered WR/TE from that team requires that team's QB also rostered --
    same unconditional, no-flag treatment as the salary cap and roster-size
    constraints above, not an opt-in strategy knob like add_stack_constraints.
    If a team has no QB in the current pool at all (bye/locked out/excluded),
    caps that team's rostered pass-catchers at 1 rather than leaving the rule
    unenforceable. Only players present in `x` are referenced, same defensive
    pattern as add_skill_vs_opp_dst_constraints().

    Perf note (Wk8 postmortem 2026-10-28, build-time investigation): this
    used to re-filter the WHOLE `players` DataFrame with two fresh boolean
    masks per team (one for pass-catchers, one for QBs) -- profiling a real
    100-lineup batch showed this function at ~3.5s of ~16.4s total
    solve_lineup() time (50 calls). Replaced with two groupbys total per
    call instead of 2 x len(teams) boolean-mask `.loc[]` scans."""
    catchers_by_team = (
        players.loc[players["position"].isin(PASS_CATCHER_POSITIONS)]
        .groupby("team")["player_id"].apply(list).to_dict()
    )
    qbs_by_team = (
        players.loc[players["position"] == "QB"]
        .groupby("team")["player_id"].apply(list).to_dict()
    )
    for team in players["team"].unique():
        catcher_pool = [pid for pid in catchers_by_team.get(team, []) if pid in x]
        if len(catcher_pool) < 2:
            continue
        qb_pool = [pid for pid in qbs_by_team.get(team, []) if pid in x]
        if not qb_pool:
            prob += (
                pulp.lpSum(x[pid] for pid in catcher_pool) <= 1,
                f"qb_catcher_noqb_{team}",
            )
            continue
        prob += (
            pulp.lpSum(x[pid] for pid in catcher_pool)
            <= 1 + (len(catcher_pool) - 1) * pulp.lpSum(x[pid] for pid in qb_pool),
            f"qb_catcher_link_{team}",
        )


def validate_stack(lineup: pd.DataFrame, stack_mode: str,
                    stack_size: int = DEFAULT_STACK_SIZE, stack_positions: set = None,
                    bring_back: bool = False, target_team: str = None,
                    target_game: tuple = None,
                    game_stack_min_players: int = DEFAULT_GAME_STACK_MIN_PLAYERS,
                    mini_stack_type: str = None,
                    bring_back_games: frozenset = None,
                    dog_stack_size: int = 0, dog_teams: frozenset = None):
    """Decision #20 -- mirrors validate_lineup()'s pattern: an automated,
    structural re-check that the requested stack actually landed in the
    final lineup. `lineup` must include the `opponent` column (assign_
    roster_slots() carries it through as of this session)."""
    if stack_mode == "none":
        return

    if stack_mode == "qb":
        qb_rows = lineup[(lineup["team"] == target_team) & (lineup["position"] == "QB")]
        assert len(qb_rows) == 1, (
            f"STACK VALIDATION FAILED: expected exactly 1 {target_team} QB, found {len(qb_rows)}"
        )
        eff_size = (max(stack_size, dog_stack_size)
                    if dog_stack_size and dog_teams and target_team in dog_teams
                    else stack_size)
        partner_rows = lineup[(lineup["team"] == target_team) & (lineup["position"].isin(stack_positions))]
        assert len(partner_rows) >= eff_size, (
            f"STACK VALIDATION FAILED: expected >= {eff_size} {target_team} "
            f"partner(s) at {sorted(stack_positions)}, found {len(partner_rows)}"
        )
        opp_team = lineup.loc[lineup["team"] == target_team, "opponent"].iloc[0] if bring_back else None
        if bring_back and bring_back_applies(bring_back_games, target_team, opp_team):
            bringback_rows = lineup[lineup["team"] == opp_team]
            assert len(bringback_rows) >= 1, (
                f"STACK VALIDATION FAILED: --bring-back requested but no "
                f"{opp_team} player found in lineup"
            )

    elif stack_mode == "game":
        team_a, team_b = target_game
        n_a = (lineup["team"] == team_a).sum()
        n_b = (lineup["team"] == team_b).sum()
        n_qb = ((lineup["team"].isin([team_a, team_b])) & (lineup["position"] == "QB")).sum()
        assert n_qb == 1, (
            f"STACK VALIDATION FAILED: game stack {team_a}/{team_b} -- "
            f"lineup's QB isn't from either team (decision #30)"
        )
        assert n_a >= 1 and n_b >= 1, (
            f"STACK VALIDATION FAILED: game stack {team_a}/{team_b} missing "
            f"a player from one side (a={n_a}, b={n_b})"
        )
        assert n_a + n_b >= game_stack_min_players, (
            f"STACK VALIDATION FAILED: game stack {team_a}/{team_b} has "
            f"{n_a + n_b} combined players, need >= {game_stack_min_players}"
        )

    elif stack_mode == "mini":
        if mini_stack_type == "rb-dst":
            rb_rows = lineup[(lineup["team"] == target_team) & (lineup["position"] == "RB")]
            dst_rows = lineup[(lineup["team"] == target_team) & (lineup["position"].isin(DEFENSE_POSITION_LABELS))]
            assert len(rb_rows) >= 1 and len(dst_rows) == 1, (
                f"STACK VALIDATION FAILED: mini-stack (RB+DST) for "
                f"{target_team} -- found {len(rb_rows)} RB(s), {len(dst_rows)} DST/DEF"
            )
        elif mini_stack_type == "opposing-pass-catchers":
            team_a, team_b = target_game
            a_catch = lineup[(lineup["team"] == team_a) & (lineup["position"].isin({"WR", "TE"}))]
            b_catch = lineup[(lineup["team"] == team_b) & (lineup["position"].isin({"WR", "TE"}))]
            assert len(a_catch) >= 1 and len(b_catch) >= 1, (
                f"STACK VALIDATION FAILED: mini-stack (opposing pass-catchers) "
                f"{team_a}/{team_b} missing a WR/TE on one side"
            )


# ---------------------------------------------------------------------------
# Step 0: Load projections
# ---------------------------------------------------------------------------

INACTIVE_INJURY_STATUSES = {"OUT", "DOUBTFUL", "IR", "INACTIVE", "SUSPENDED"}


def load_final_projections(site: str, slate_id: str,
                           drop_inactive: bool = True,
                           quiet: bool = False) -> pd.DataFrame:
    path = OUTPUT_DIR / f"final_projections_{site}_{slate_id}.csv"
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Run build_projections.py --site {site} "
            f"--slate-id {slate_id} first (Session 2.4, extended in Session 3.1 "
            f"for DST/DEF -- decision #5)."
        )
    # Session 7.3 fix -- site_player_id MUST be read as str, not left to
    # pandas' default inference. A numeric-looking column with even ONE
    # missing value anywhere gets inferred as float64, not int64 -- which
    # silently corrupts EVERY id in the column into "43636560.0" once
    # written back out (found via a real user's download: every DK ID had
    # a spurious ".0" suffix, which DraftKings' own bulk-upload rejects
    # outright, same as a missing ID).
    df = pd.read_csv(path, dtype={"player_id": str, "site_player_id": str})
    required = {
        "player_id", "player_name", "position", "team", "salary", "final_projection",
        # Session 3.3 addition (build_projections.py decision #6) -- needed
        # for stack team/game auto-selection and bring-back/game-stack
        # constraints below. A final_projections file generated before this
        # addendum won't have these -- re-run build_projections.py.
        "opponent", "implied_total",
    }
    # Session 10.5 (decision #1): `sigma` is NOT in `required`. Legacy
    # final_projections files built by build_projections.py (the live
    # production path) carry no sigma column and must still load cleanly.
    # The stat-line path (build_projections_statline.py) does emit sigma;
    # a non-zero --lambda on a sigma-less file is a hard error raised at
    # solve time, not here. sigma_source is carried through for provenance
    # only -- never used in any constraint or objective.
    missing = required - set(df.columns)
    if missing:
        raise SystemExit(
            f"{path} is missing expected columns: {sorted(missing)}. "
            f"build_projections.py's output schema may have changed (or this "
            f"file predates Session 3.3's opponent/implied_total addition -- "
            f"re-run build_projections.py) -- update this script's "
            f"load_final_projections() to match."
        )

    # Found via a real FD roster build going fully infeasible even at
    # uniqueness=0, no stack, no salary floor, with a healthy real pool
    # (92 QB / 150 RB / 170 TE / 299 WR / 24 DST). Root cause: FD's real
    # raw export labels a defense row's position "D" (confirmed against a
    # real FD Week 1 2026 export), but SITE_CONFIGS["fd"]["roster_slots"]
    # names FD's defense slot "DEF". ingest_salaries.py already recognizes
    # "D" as a defense via defense_position_values (assigns it a DST_{team}
    # player_id), but never remaps the position LABEL itself to match the
    # roster slot name. parse_roster_requirements() builds fixed_counts
    # straight from roster_slots (so {"DEF": 1} for FD), and solve_lineup()
    # keys its player pool by the literal position string in this
    # DataFrame -- "D" != "DEF" meant the DEF slot's required player pool
    # was silently EMPTY on every FD build, an infeasible constraint (sum
    # of zero players must equal 1) with no error naming the real cause,
    # just "no legal lineup exists." DK never hit this: its roster slot
    # name ("DST") and its raw position label ("DST") already happened to
    # be the same string. Canonicalizing here, once, at load time, means
    # every downstream consumer (the ILP's by_position dict, stacking's
    # DST/mini-stack lookups, FLEX-eligibility checks) sees one consistent
    # label without needing its own fix.
    site_roster_slots = SITE_CONFIGS[site]["roster_slots"]
    canonical_def = next(
        (s for s in site_roster_slots if s in DEFENSE_POSITION_LABELS), None)
    if canonical_def:
        is_def = df["position"].astype(str).str.upper().isin(DEFENSE_POSITION_LABELS)
        df.loc[is_def, "position"] = canonical_def

    # 2026-12 DFS Army review (C2/C4/C12): per-row Vegas margin and home flag.
    # In-memory only -- never written to any output CSV (assign_roster_slots()
    # builds its output columns explicitly).
    if {"team", "opponent", "implied_total"} <= set(df.columns):
        df["vegas_margin"] = compute_vegas_margin(df)
        season, week = infer_season_week_from_slate_id(slate_id)
        home = load_home_teams(season, week, site)
        df["is_home"] = df["team"].astype(str).map(
            lambda t: 1 if normalize_team(t, site) in home else 0).astype(int)
    # Phase 2 audit: drop zero-projection and OUT/DOUBTFUL/IR/INACTIVE/SUSPENDED rows before any ILP
    # constraint or --randomization-mode sigma noise can touch them.
    if drop_inactive and not df.empty:
        proj_num = pd.to_numeric(df["final_projection"], errors="coerce").fillna(0.0)
        inj_bad = (
            df["injury_status"].astype(str).str.upper().isin(INACTIVE_INJURY_STATUSES)
            if "injury_status" in df.columns
            else pd.Series(False, index=df.index)
        )
        zero_proj = proj_num <= 0.0
        # Guard against an all-zero cold-start fixture (e.g. Week 1 built without --volume-prior)
        drop_mask = inj_bad | (zero_proj if (proj_num > 0.0).any() else False)
        n_drop = int(drop_mask.sum())
        if n_drop:
            if not quiet:
                n_inj = int(inj_bad.sum())
                n_zero = int((zero_proj & ~inj_bad).sum()) if (proj_num > 0.0).any() else 0
                print(
                    f"Pool hygiene: dropped {n_drop} inactive row(s) "
                    f"({n_inj} OUT/DOUBTFUL/IR, {n_zero} zero-projection) from candidate pool.",
                    file=sys.stderr,
                )
            df = df.loc[~drop_mask].copy()
    return df


# ---------------------------------------------------------------------------
# Step 1: Parse a site's roster_slots list into position requirements
# ---------------------------------------------------------------------------

def parse_roster_requirements(roster_slots: list) -> tuple:
    """Returns (fixed_counts, flex_count) where fixed_counts is
    {position: required_count} for every non-FLEX slot (e.g.
    {"QB": 1, "RB": 2, "WR": 3, "TE": 1, "DST": 1}) and flex_count is the
    number of FLEX slots (normally 1)."""
    fixed_counts = {}
    flex_count = 0
    for slot in roster_slots:
        if slot == FLEX_SLOT_LABEL:
            flex_count += 1
        else:
            fixed_counts[slot] = fixed_counts.get(slot, 0) + 1
    return fixed_counts, flex_count


# ---------------------------------------------------------------------------
# Session 3.2 (addendum): projection randomization -- see decisions #9-13
# ---------------------------------------------------------------------------

def randomize_projections(players: pd.DataFrame, randomization_pct: float,
                           rng: np.random.Generator,
                           mode: str = "pct",
                           n_lineups: int = 1,
                           base_override: pd.Series = None) -> pd.Series:
    """Returns a pd.Series indexed by player_id for use as the ILP objective.

    Session 3.2 (decisions #9-13): `mode="pct"` (default) draws from
    N(final_projection, pct/100 * final_projection), clipped at 0. This is
    the only mode that existed before Session 10.5 and is byte-identical.

    Session 10.5 (decision #14): `mode="sigma"` scales the std_dev on the
    pool's per-player sigma instead of the projection:
        std_dev = pct/100 * sigma * entry_scale
    where entry_scale ramps linearly 0 (n_lineups=1) -> 1.0 (n_lineups >=
    DEFAULT_SIGMA_RAND_FULL_LINEUPS). FLAGGED ARBITRARY: the ramp has no
    data behind it (decision #14). Hard error if sigma is absent or all-zero.

    Session 16 addition: `base_override` (decisions #48-49), when
    supplied, replaces players['final_projection'] as the CENTER of the
    noise draw -- e.g. compute_thumbs_projection()'s output, so a
    thumbs-up player's randomized draws land around his boosted number,
    not his real one. Reindexed to `players` here (the caller may pass a
    Series computed against a larger pool, e.g. before an exposure
    lock-out filter) so it always aligns with this call's own salary/sigma
    Series below. None (default) is every prior session's behavior,
    unchanged.

    Neither mode modifies `players` itself; output always reports the real
    final_projection (decision #11).
    """
    base = (
        base_override.reindex(players["player_id"].values)
        if base_override is not None
        else players.set_index("player_id")["final_projection"]
    )
    if randomization_pct <= 0:
        return base

    if mode == "sigma":
        if "sigma" not in players.columns:
            raise RuntimeError(
                "randomization_mode='sigma' requires a 'sigma' column in the "
                "pool -- build projections with build_projections_statline.py "
                "--sigma-recalibration (Session 10.5)."
            )
        sigma_s = players.set_index("player_id")["sigma"]
        if int((sigma_s > 0).sum()) == 0:
            raise RuntimeError(
                "randomization_mode='sigma' requested but every player has "
                "sigma=0. Use build_projections_statline.py --sigma-recalibration."
            )
        # Entry-count scale: 0 at n=1, linear ramp to 1.0. FLAGGED ARBITRARY.
        entry_scale = min(1.0, max(0.0, (n_lineups - 1) /
                                   max(1, DEFAULT_SIGMA_RAND_FULL_LINEUPS - 1)))
        std_dev = sigma_s * (randomization_pct / 100.0) * entry_scale
    else:
        std_dev = base * (randomization_pct / 100.0)

    noisy = rng.normal(loc=base.to_numpy(), scale=std_dev.to_numpy())
    return pd.Series(noisy, index=base.index).clip(lower=0.0)


# ---------------------------------------------------------------------------
# Step 2: Build and solve the ILP
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 2026-09-29 -- Classic construction soft terms (`--cl-*`), from the classic
# FC Lineup Study (410 real DK classic contests, 21.9M entries, 2022-2026;
# HANDOFF_classic_lineupstudy_findings_2026-09-29.md §3/§5). All three are
# SOFT per WK3_CONSTRUCTION_RULE_AUDIT.md §2 (Supported, pre-lock checkable,
# but each has a plausible exception the optimizer can't see), mirroring the
# Showdown --sd-cheap-tier-penalty / --sd-heavy-side-cpt-penalty precedent.
#   - DST salary band: $2.8-3.1k best (+0.8/+1.2/+1.2 cash pts SE/3MAX/20MAX),
#     $3.6k+ worst (-2.3/-2.8/-2.9). <$2.8k is only neutral (+0.3/+0.4), so
#     this is a BAND bonus, not "cheapest DST".
#   - Punt count (non-DST, salary <= $4,000 -- Phase 2's definition): 0 punts
#     -1.9 to -2.3 raw (+1.4 to +1.9 for >=1 punt after §5's projection/
#     ownership control), 1-2 neutral/best, 3+ -2.7 to -4.7. Different
#     magnitudes, so two separate weights.
#   - FLEX position (ORIGINAL, superseded 2026-10-02): RB +0.7 to +1.0, WR
#     -1.2 to -1.5 (4/4 both), TE -0.3 to -0.6. This was the RAW cash-lift
#     table only -- never projection-controlled. A controlled re-fit
#     (analysis/flex_position/, 381 contests, FLEX dummies + the FLEX
#     player's own proj/salary/ownership, see CLASSIC_RULES.md rule 3) found
#     RB vs TE is indistinguishable from 0 at every price tier -- flex_rb_bonus
#     is dead, kept only for manual override. WR vs TE instead REVERSES with
#     the FLEX player's own salary: mid-price WR ($4,900-$6,300) is a real
#     penalty, $6,300+ WR is a real, large bonus. flex_wr_penalty (flat, all
#     WR prices) is dead for the same reason -- replaced by the two
#     price-conditional terms below.
# ---------------------------------------------------------------------------
CL_DST_BAND_RANGE = (2800, 3100)       # inclusive, the Supported "best" band
CL_DST_EXPENSIVE_MIN = 3500            # inclusive, the Supported "worst" band (DFS Army review C9: 0.73 leverage at $3,500+)
CL_PUNT_MAX_SALARY = 4000              # punt = non-DST player priced <= this
CL_DST_POSITIONS = {"DST", "DEF"}
# 2026-10-02 FLEX price-tier re-fit (see CLASSIC_RULES.md rule 3): global
# pooled terciles of the FLEX-eligible salary distribution (12.5M entries,
# 2022-26) land at $4,900 / $6,300 -- matches the per-contest tercile cuts
# the controlled regression used closely enough to use as fixed CLI
# thresholds (same convention as CL_DST_BAND_RANGE/CL_PUNT_MAX_SALARY above:
# a fixed dollar band, not a per-slate percentile).
CL_FLEX_WR_MID_RANGE = (4900, 6300)    # inclusive lo, exclusive hi -- real penalty tier
CL_FLEX_WR_HIGH_MIN = 6300             # inclusive -- real, large bonus tier
# 2026-12 DFS Army review fixes (C1/C4/C7/C8/C12) -- classic soft-term thresholds.
CL_QB_MID_FAV_RANGE = (7.0, 9.5)        # inclusive, QB team's Vegas margin (rounded to 0.5)
CL_LOW_OWN_PCT = 5.0                     # "low-owned" = estimated_ownership_pct < this
CL_LOW_OWN_FREE_COUNT = 3                # penalty fires at FREE_COUNT+1 (=4) or more low-owned players
CL_VERY_LOW_OWN_PCT = 2.0                # per-player penalty threshold
CL_VERY_LOW_OWN_POSITIONS = {"RB", "WR"}


def add_classic_shape_terms(prob, x, players, fixed_counts,
                            dst_band_bonus: float = 0.0,
                            dst_expensive_penalty: float = 0.0,
                            zero_punt_penalty: float = 0.0,
                            three_plus_punt_penalty: float = 0.0,
                            same_pos_punt_penalty: float = 0.0,
                            flex_rb_bonus: float = 0.0,
                            flex_wr_penalty: float = 0.0,
                            flex_wr_highprice_bonus: float = 0.0,
                            flex_wr_midprice_penalty: float = 0.0,
                            four_wr_no_stud_penalty: float = 0.0,
                            qb_double_stack_bonus: float = 0.0,
                            qb_double_stack_bringback_bonus: float = 0.0,
                            qb_mid_fav_penalty: float = 0.0,
                            low_own_count_penalty: float = 0.0,
                            very_low_own_penalty: float = 0.0,
                            home_qb_bonus: float = 0.0,
                            home_te_bonus: float = 0.0):
    """Returns a pulp expression to ADD to the classic objective, or None
    when every weight is 0.0 (nothing added -- no aux variables, no
    constraints, so the problem is byte-identical to before).

    - DST band: per-row coefficient -- +dst_band_bonus on a DST priced in
      CL_DST_BAND_RANGE, -dst_expensive_penalty on one priced >=
      CL_DST_EXPENSIVE_MIN. Exactly one DST is rostered, so it's applied once.
    - FLEX position (flex_rb_bonus/flex_wr_penalty): classic has no explicit
      FLEX variable -- FLEX is whichever of RB/WR/TE exceeds its fixed count.
      So the term is linear: flex_rb_bonus * (n_RB - fixed_RB) -
      flex_wr_penalty * (n_WR - fixed_WR). With flex_count=1 each bracket is
      exactly 0 or 1. Both default 0.0 (dead per the 2026-10-02 controlled
      re-fit -- kept only so an explicit override still works).
    - FLEX WR price tier (flex_wr_highprice_bonus/flex_wr_midprice_penalty):
      2026-10-02, the live replacement -- EXACTLY scoped to the discretionary
      4th WR, unlike flex_rb_bonus/flex_wr_penalty's count-only bracket above
      (fine for a flat per-position bonus, not fine for a price-conditional
      one: a flat term doesn't care WHICH extra WR you have, but this one
      does). Mechanics: a binary y[p] per selected-WR-eligible player, with
      y[p] <= x[p] and sum(y) == n_WR - fixed_WR (0 normally, 1 when FLEX is
      a WR -- same bracket as flex_wr_penalty, just now also pinned to
      specific players). The price term is then written in y, not x, so it
      can only ever fire on AS MANY players as the roster actually has beyond
      its fixed WR requirement -- never on a mandatory WR, even if that WR's
      own salary happens to fall in CL_FLEX_WR_MID_RANGE. The solver (which
      is free to choose which selected WR(s) get y=1) naturally tags
      whichever one maximizes this term: the priciest WR if that clears
      CL_FLEX_WR_HIGH_MIN (to claim the bonus), or the cheapest non-mid WR if
      one exists (to dodge the penalty) -- so the mid-price penalty only ever
      bites a roster where EVERY selected WR beyond the fixed 3 is, in fact,
      mid-priced; it can't land on a required WR, and two $6.3k+ WRs only
      earn the bonus once (only one y can be 1).
      +flex_wr_highprice_bonus if the tagged WR is priced >= CL_FLEX_WR_HIGH_MIN,
      -flex_wr_midprice_penalty if priced in CL_FLEX_WR_MID_RANGE.
      NOTE 2026-10-06: both price-tier terms come from a DK FLEX-*slot*
      finding that does not hold at lineup level (CLASSIC_RULES.md rule 3);
      both default 0 in the presets, replaced by four_wr_no_stud_penalty.
    - four_wr_no_stud_penalty (2026-10-06, the lineup-level replacement):
      points subtracted ONCE when the lineup carries a WR beyond its fixed
      count (a 4-WR build) AND none of its WRs is priced >=
      CL_FLEX_WR_HIGH_MIN. History (FC Lineup Study, 382 contests, §5
      controls): 4-WR-no-$6.3k+-WR vs 3-WR is -1.6 to -1.8 points, and vs a
      3-WR lineup that also has no $6.3k+ WR still -0.9 to -1.0 points, 3-4/4
      seasons, SE/3MAX/20MAX all pass; 2026 real DK fields agree (12/15
      contests). Slot placement is irrelevant here -- it is a pure roster
      property. One binary z: M*z >= (n_WR - fixed_WR) - M*n_WR_stud, so z
      is forced to 1 only when there is an extra WR and zero studs.
    - Punt count is a whole-roster property, so it needs aux variables.
      punt_count = sum(x over non-DST rows with salary <= CL_PUNT_MAX_SALARY).
        z_zero (binary) >= 1 - punt_count      -> forced 1 only at 0 punts
        M * z_three (binary) >= punt_count - 2  -> forced 1 only at 3+ punts
      Both are penalized in the objective, so the solver sets each to 0
      whenever it's allowed. Hand trace (z_zero, z_three): pc=0 -> (1,0);
      1 -> (0,0); 2 -> (0,0); 3 -> (0,1); 4 -> (0,1). z_three is a flat
      bucket penalty (the evidence is a "3+" bucket, not per-extra-punt).
    - same_pos_punt_penalty (2026-10-23, Wk6 postmortem follow-up: the
      owner's own build rule -- "don't play two sub-$4,000 players at the
      same position" -- was never actually wired into the solver; the punt
      terms above only see a whole-roster COUNT, blind to which positions
      the punts sit in, so a double-cheap-TE build (the Wk6 Andrews+Otton
      bust, repeated in an early Wk7 look with Otton+Higbee) reads as a
      normal, allowed "2 punts" to the optimizer. A real-field raw check
      (`analysis/mega_chalk_exclusion`-adjacent ad hoc test, 62 SE_big
      contests 2022-25, exactly-2-punt entries split same-position vs
      different-position) leans the expected direction but does NOT clear
      this project's usual statistical bar: TE+TE -1.11 cash pts [95% CI
      -3.12,+1.08], WR+WR -1.18 [-4.08,+2.25], both CIs cross zero, season
      sign only 2-3 of 4. Shipped anyway as a SOFT owner-judgment term (not
      a hard constraint) on the owner's explicit instruction and value-math
      reasoning (a $3.5k player needing ~20 pts is needing ~6x value, which
      "is never" the base rate; two such plays needing to BOTH hit is a
      materially less likely joint event than one) -- same category as
      other manual-judgment levers in this codebase, not a backtested rule.
      One binary z[pos] per non-DST position actually present in the pool:
      M*z[pos] >= punt_count_by_pos[pos] - 1 (forced to 1 only when that
      position has 2+ punts, same M*z >= count-1 trick as z_three above).
      Summed across positions, not a single flat flag -- a lineup with BOTH
      a TE-TE punt and a WR-WR punt is doubly penalized, since that's two
      separate concentrated-risk events, not one."""
    if not any((dst_band_bonus, dst_expensive_penalty, zero_punt_penalty,
                three_plus_punt_penalty, same_pos_punt_penalty, flex_rb_bonus,
                flex_wr_penalty, flex_wr_highprice_bonus,
                flex_wr_midprice_penalty, four_wr_no_stud_penalty,
                qb_double_stack_bonus, qb_double_stack_bringback_bonus,
                qb_mid_fav_penalty, low_own_count_penalty, very_low_own_penalty,
                home_qb_bonus, home_te_bonus)):
        return None
    pl = players.set_index("player_id")
    salary = pl["salary"]
    position = pl["position"]
    terms = []

    if dst_band_bonus or dst_expensive_penalty:
        lo, hi = CL_DST_BAND_RANGE
        for pid in x:
            if position[pid] not in CL_DST_POSITIONS:
                continue
            s = salary[pid]
            if dst_band_bonus and lo <= s <= hi:
                terms.append(dst_band_bonus * x[pid])
            elif dst_expensive_penalty and s >= CL_DST_EXPENSIVE_MIN:
                terms.append(-dst_expensive_penalty * x[pid])

    if flex_rb_bonus:
        rbs = [pid for pid in x if position[pid] == "RB"]
        terms.append(flex_rb_bonus * (pulp.lpSum(x[p] for p in rbs) - fixed_counts.get("RB", 0)))
    if flex_wr_penalty:
        wrs = [pid for pid in x if position[pid] == "WR"]
        terms.append(-flex_wr_penalty * (pulp.lpSum(x[p] for p in wrs) - fixed_counts.get("WR", 0)))

    if flex_wr_highprice_bonus or flex_wr_midprice_penalty:
        mid_lo, mid_hi = CL_FLEX_WR_MID_RANGE
        wrs = [pid for pid in x if position[pid] == "WR"]
        # y[p]: "is p the discretionary (beyond-fixed-count) WR". Tied exactly
        # to the real extra-WR bracket, so it can only be 1 for as many
        # players as the roster actually has beyond fixed_counts["WR"].
        y = {pid: pulp.LpVariable(f"cl_flex_wr_tag_{pid}", cat="Binary") for pid in wrs}
        for pid in wrs:
            prob += y[pid] <= x[pid], f"cl_flex_wr_tag_le_x_{pid}"
        prob += (pulp.lpSum(y[p] for p in wrs)
                 == pulp.lpSum(x[p] for p in wrs) - fixed_counts.get("WR", 0)), "cl_flex_wr_tag_count"
        for pid in wrs:
            s = salary[pid]
            if flex_wr_highprice_bonus and s >= CL_FLEX_WR_HIGH_MIN:
                terms.append(flex_wr_highprice_bonus * y[pid])
            elif flex_wr_midprice_penalty and mid_lo <= s < mid_hi:
                terms.append(-flex_wr_midprice_penalty * y[pid])

    if four_wr_no_stud_penalty:
        wrs = [pid for pid in x if position[pid] == "WR"]
        studs = [pid for pid in wrs if salary[pid] >= CL_FLEX_WR_HIGH_MIN]
        big_m = sum(fixed_counts.values()) + 1  # >= any possible extra-WR count
        z_4ns = pulp.LpVariable("cl_four_wr_no_stud", cat="Binary")
        prob += (big_m * z_4ns
                 >= (pulp.lpSum(x[p] for p in wrs) - fixed_counts.get("WR", 0))
                 - big_m * pulp.lpSum(x[p] for p in studs)), "cl_four_wr_no_stud_def"
        terms.append(-four_wr_no_stud_penalty * z_4ns)

    if zero_punt_penalty or three_plus_punt_penalty:
        punt_ids = [pid for pid in x
                    if position[pid] not in CL_DST_POSITIONS and salary[pid] <= CL_PUNT_MAX_SALARY]
        punt_count = pulp.lpSum(x[p] for p in punt_ids)
        if zero_punt_penalty:
            z_zero = pulp.LpVariable("cl_zero_punt", cat="Binary")
            prob += z_zero >= 1 - punt_count, "cl_zero_punt_def"
            terms.append(-zero_punt_penalty * z_zero)
        if three_plus_punt_penalty:
            big_m = sum(fixed_counts.values()) + 1  # >= any possible punt_count
            z_three = pulp.LpVariable("cl_three_plus_punt", cat="Binary")
            prob += big_m * z_three >= punt_count - 2, "cl_three_plus_punt_def"
            terms.append(-three_plus_punt_penalty * z_three)

    if same_pos_punt_penalty:
        punt_positions = sorted({position[pid] for pid in x
                                  if position[pid] not in CL_DST_POSITIONS
                                  and salary[pid] <= CL_PUNT_MAX_SALARY})
        for pos in punt_positions:
            pos_punt_ids = [pid for pid in x
                             if position[pid] == pos and salary[pid] <= CL_PUNT_MAX_SALARY]
            pos_punt_count = pulp.lpSum(x[p] for p in pos_punt_ids)
            big_m = len(pos_punt_ids) + 1  # >= any possible pos_punt_count
            z_pos = pulp.LpVariable(f"cl_same_pos_punt_{pos}", cat="Binary")
            prob += big_m * z_pos >= pos_punt_count - 1, f"cl_same_pos_punt_def_{pos}"
            terms.append(-same_pos_punt_penalty * z_pos)

    if qb_double_stack_bonus or qb_double_stack_bringback_bonus:
        team_col = pl["team"]
        opp_col = pl["opponent"]
        qbs_by_team, pcs_by_team, skill_by_team = {}, {}, {}
        for pid in x:
            t = team_col[pid]; p = position[pid]
            if p == "QB":
                qbs_by_team.setdefault(t, []).append(pid)
            if p in PASS_CATCHER_POSITIONS:
                pcs_by_team.setdefault(t, []).append(pid)
            if p not in CL_DST_POSITIONS:
                skill_by_team.setdefault(t, []).append(pid)
        for t, qpids in qbs_by_team.items():
            pcs = pcs_by_team.get(t, [])
            if len(pcs) < 2:
                continue
            safe_t = re.sub(r"\W", "_", str(t))
            y2 = pulp.LpVariable(f"cl_qb2_{safe_t}", cat="Binary")
            prob += y2 <= pulp.lpSum(x[q] for q in qpids), f"cl_qb2_le_qb_{safe_t}"
            prob += 2 * y2 <= pulp.lpSum(x[c] for c in pcs), f"cl_qb2_le_pc_{safe_t}"
            if qb_double_stack_bonus:
                terms.append(qb_double_stack_bonus * y2)
            if qb_double_stack_bringback_bonus:
                opp = opp_col[qpids[0]]
                opp_pool = skill_by_team.get(opp, []) if opp and opp != "BYE_OR_UNKNOWN" else []
                if opp_pool:
                    b = pulp.LpVariable(f"cl_qb2_bb_{safe_t}", cat="Binary")
                    prob += b <= y2, f"cl_qb2_bb_le_y2_{safe_t}"
                    prob += b <= pulp.lpSum(x[o] for o in opp_pool), f"cl_qb2_bb_le_opp_{safe_t}"
                    terms.append(qb_double_stack_bringback_bonus * b)

    if qb_mid_fav_penalty and "vegas_margin" in pl.columns:
        lo, hi = CL_QB_MID_FAV_RANGE
        vm = pl["vegas_margin"]
        for pid in x:
            if position[pid] == "QB" and pd.notna(vm[pid]) and lo <= vm[pid] <= hi:
                terms.append(-qb_mid_fav_penalty * x[pid])

    if (low_own_count_penalty or very_low_own_penalty) and "estimated_ownership_pct" in pl.columns:
        own = pd.to_numeric(pl["estimated_ownership_pct"], errors="coerce")
        if low_own_count_penalty:
            low_ids = [pid for pid in x if pd.notna(own[pid]) and own[pid] < CL_LOW_OWN_PCT]
            if low_ids:
                big_m = sum(fixed_counts.values()) + 1
                z_low = pulp.LpVariable("cl_low_own_4plus", cat="Binary")
                prob += (big_m * z_low >= pulp.lpSum(x[p] for p in low_ids) - CL_LOW_OWN_FREE_COUNT,
                         "cl_low_own_4plus_def")
                terms.append(-low_own_count_penalty * z_low)
        if very_low_own_penalty:
            for pid in x:
                if (position[pid] in CL_VERY_LOW_OWN_POSITIONS and pd.notna(own[pid])
                        and own[pid] < CL_VERY_LOW_OWN_PCT):
                    terms.append(-very_low_own_penalty * x[pid])

    if (home_qb_bonus or home_te_bonus) and "is_home" in pl.columns:
        hm = pl["is_home"]
        for pid in x:
            if hm[pid] == 1:
                if home_qb_bonus and position[pid] == "QB":
                    terms.append(home_qb_bonus * x[pid])
                elif home_te_bonus and position[pid] == "TE":
                    terms.append(home_te_bonus * x[pid])

    return pulp.lpSum(terms) if terms else None


def classic_shape_adjustment(lineup: pd.DataFrame, fixed_counts: dict,
                             dst_band_bonus: float = 0.0,
                             dst_expensive_penalty: float = 0.0,
                             zero_punt_penalty: float = 0.0,
                             three_plus_punt_penalty: float = 0.0,
                             same_pos_punt_penalty: float = 0.0,
                             flex_rb_bonus: float = 0.0,
                             flex_wr_penalty: float = 0.0,
                             flex_wr_highprice_bonus: float = 0.0,
                             flex_wr_midprice_penalty: float = 0.0,
                             four_wr_no_stud_penalty: float = 0.0,
                             qb_double_stack_bonus: float = 0.0,
                             qb_double_stack_bringback_bonus: float = 0.0,
                             qb_mid_fav_penalty: float = 0.0,
                             low_own_count_penalty: float = 0.0,
                             very_low_own_penalty: float = 0.0,
                             home_qb_bonus: float = 0.0,
                             home_te_bonus: float = 0.0) -> float:
    """Same terms as add_classic_shape_terms(), evaluated on a solved lineup.
    Used by build_multi_lineup()'s cross-stack-candidate comparison so the
    soft terms aren't silently dropped when picking the best candidate.
    Returns 0.0 when every weight is 0.0."""
    total = 0.0
    pos = lineup["position"]
    sal = lineup["salary"]
    dst = lineup[pos.isin(CL_DST_POSITIONS)]
    for s in dst["salary"]:
        if CL_DST_BAND_RANGE[0] <= s <= CL_DST_BAND_RANGE[1]:
            total += dst_band_bonus
        elif s >= CL_DST_EXPENSIVE_MIN:
            total -= dst_expensive_penalty
    total += flex_rb_bonus * (int((pos == "RB").sum()) - fixed_counts.get("RB", 0))
    total -= flex_wr_penalty * (int((pos == "WR").sum()) - fixed_counts.get("WR", 0))
    if flex_wr_highprice_bonus or flex_wr_midprice_penalty:
        mid_lo, mid_hi = CL_FLEX_WR_MID_RANGE
        wr_sal = sal[pos == "WR"]
        n_extra_wr = len(wr_sal) - fixed_counts.get("WR", 0)
        if n_extra_wr > 0:
            # Mirrors add_classic_shape_terms()'s y[p] tagging exactly: the
            # solver always tags whichever n_extra_wr WR(s) maximize this
            # term, so replicate that choice here rather than scoring every
            # selected WR -- a mandatory (non-extra) WR never contributes,
            # regardless of its own salary.
            per_row = [flex_wr_highprice_bonus if s >= CL_FLEX_WR_HIGH_MIN
                       else (-flex_wr_midprice_penalty if mid_lo <= s < mid_hi else 0.0)
                       for s in wr_sal]
            total += sum(sorted(per_row, reverse=True)[:n_extra_wr])
    if four_wr_no_stud_penalty:
        wr_sal_all = sal[pos == "WR"]
        if (len(wr_sal_all) > fixed_counts.get("WR", 0)
                and not (wr_sal_all >= CL_FLEX_WR_HIGH_MIN).any()):
            total -= four_wr_no_stud_penalty
    n_punts = int(((~pos.isin(CL_DST_POSITIONS)) & (sal <= CL_PUNT_MAX_SALARY)).sum())
    if n_punts == 0:
        total -= zero_punt_penalty
    if n_punts >= 3:
        total -= three_plus_punt_penalty
    if same_pos_punt_penalty:
        punt_mask = (~pos.isin(CL_DST_POSITIONS)) & (sal <= CL_PUNT_MAX_SALARY)
        pos_punt_counts = pos[punt_mask].value_counts()
        total -= same_pos_punt_penalty * int((pos_punt_counts >= 2).sum())
    if qb_double_stack_bonus or qb_double_stack_bringback_bonus:
        qb_rows = lineup[pos == "QB"]
        if len(qb_rows):
            qt = qb_rows["team"].iloc[0]; qo = qb_rows["opponent"].iloc[0]
            n_pc = int(((lineup["team"] == qt) & pos.isin(PASS_CATCHER_POSITIONS)).sum())
            if n_pc >= 2:
                total += qb_double_stack_bonus
                if ((lineup["team"] == qo) & ~pos.isin(CL_DST_POSITIONS)).any():
                    total += qb_double_stack_bringback_bonus
    if qb_mid_fav_penalty and "vegas_margin" in lineup.columns:
        lo, hi = CL_QB_MID_FAV_RANGE
        q = lineup.loc[pos == "QB", "vegas_margin"]
        total -= qb_mid_fav_penalty * int(((q >= lo) & (q <= hi)).sum())
    if (low_own_count_penalty or very_low_own_penalty) and "estimated_ownership_pct" in lineup.columns:
        own = pd.to_numeric(lineup["estimated_ownership_pct"], errors="coerce")
        if low_own_count_penalty and int((own < CL_LOW_OWN_PCT).sum()) > CL_LOW_OWN_FREE_COUNT:
            total -= low_own_count_penalty
        if very_low_own_penalty:
            total -= very_low_own_penalty * int(
                (pos.isin(CL_VERY_LOW_OWN_POSITIONS) & (own < CL_VERY_LOW_OWN_PCT)).sum())
    if (home_qb_bonus or home_te_bonus) and "is_home" in lineup.columns:
        h = lineup["is_home"] == 1
        total += home_qb_bonus * int((h & (pos == "QB")).sum())
        total += home_te_bonus * int((h & (pos == "TE")).sum())
    return total


def solve_lineup(players: pd.DataFrame, salary_cap: int, fixed_counts: dict,
                  flex_count: int, previous_lineups: list = None,
                  uniqueness: int = 0,
                  optimization_projection: pd.Series = None,
                  stack_mode: str = DEFAULT_STACK_MODE, stack_size: int = DEFAULT_STACK_SIZE,
                  stack_positions: set = None, bring_back: bool = False,
                  target_team: str = None, target_game: tuple = None,
                  game_stack_min_players: int = DEFAULT_GAME_STACK_MIN_PLAYERS,
                  mini_stack_type: str = None,
                  bring_back_games: frozenset = None,
                  locked_player_ids: set = None,
                  min_salary: int = 0,
                  min_total_ownership: float = 0.0,
                  own_penalty: float = 0.0,
                  flex_positions: set = None,
                  lam: float = 0.0,
                  max_team_players: dict = None,
                  max_game_players: dict = None,
                  group_player_ids: set = None,
                  group_min_count: int = 0,
                  exclude_skill_vs_opp_dst: bool = DEFAULT_EXCLUDE_SKILL_VS_OPP_DST,
                  dst_band_bonus: float = 0.0,
                  dst_expensive_penalty: float = 0.0,
                  zero_punt_penalty: float = 0.0,
                  three_plus_punt_penalty: float = 0.0,
                  same_pos_punt_penalty: float = 0.0,
                  flex_rb_bonus: float = 0.0,
                  flex_wr_penalty: float = 0.0,
                  flex_wr_highprice_bonus: float = 0.0,
                  flex_wr_midprice_penalty: float = 0.0,
                  four_wr_no_stud_penalty: float = 0.0,
                  qb_double_stack_bonus: float = 0.0,
                  qb_double_stack_bringback_bonus: float = 0.0,
                  qb_mid_fav_penalty: float = 0.0,
                  low_own_count_penalty: float = 0.0,
                  very_low_own_penalty: float = 0.0,
                  home_qb_bonus: float = 0.0,
                  home_te_bonus: float = 0.0,
                  dog_stack_size: int = 0,
                  dog_teams: frozenset = None) -> pd.DataFrame:
    """`dst_band_bonus` .. `flex_wr_midprice_penalty` are the 2026-09-29 classic
    construction soft terms (`--cl-*` flags; evidence in
    HANDOFF_classic_lineupstudy_findings_2026-09-29.md §3/§5, tier = soft
    per WK3_CONSTRUCTION_RULE_AUDIT.md §2). All default 0.0, which adds no
    objective term, variable or constraint -- byte-identical to every
    prior session's behavior. See add_classic_shape_terms() for mechanics.

    `exclude_skill_vs_opp_dst` is a Session 17 addition (decision #56):
    True (default) adds a hard constraint forbidding the lineup's own
    DST/DEF from sharing a roster with a skill player on that DST's
    opponent this week -- see add_skill_vs_opp_dst_constraints() above
    for the full rationale. Pass False (wired up via --allow-skill-
    vs-opp-dst) to solve exactly as every prior session did, with no
    such constraint added.

    `lam` is a Session 10.5 addition (decision #2): the lambda
    coefficient on the variance penalty `sum(mu) - lam*sum(sigma^2)`.
    Defaults to 0.0 -- byte-identical to every prior session's behavior.
    Positive values penalize variance (floor-seeking, cash games); negative
    values reward it (upside-seeking, GPPs -- probe A3 showed the negative
    direction has little to act on: ~96% of same-position pairs are
    floor-seeking by construction). The penalty uses the REAL per-player
    sigma^2 always -- never the randomized draw -- so risk preference is
    stable across a portfolio even when projections are noisy.
    Hard error if lam != 0.0 and the pool has no sigma or all-zero sigma:
    a non-zero lambda on a sigma-less pool is silent nonsense, not a no-op.

    `min_salary` is a Session 7.3 addition (decision #28): 0 (default)
    adds no floor, identical to every prior session's behavior. A value > 0
    adds a companion `>= min_salary` constraint alongside the existing
    `<= salary_cap` one.

    `flex_positions` is a Session 7.3 addition (decision #29): defaults to
    None, meaning "every FLEX_ELIGIBLE_POSITIONS position can fill FLEX"
    (identical to every prior session's behavior). When a strict subset is
    supplied (e.g. {"RB", "WR"} to exclude TE from FLEX), positions left
    OUT of the subset get an exact `== required` constraint instead of the
    normal `>= required` one, so the solver can never place a "leftover"
    player from an excluded position into FLEX. The positions left IN the
    subset are unchanged (still `>= required`, free to absorb the FLEX
    slot) -- since the roster-size and total-flex-pool constraints below
    are unaffected, pinning the excluded positions to exact counts is
    sufficient on its own to force the extra slot into an allowed position.

    `previous_lineups`/`uniqueness` are Session 3.2 additions (see
    decision #7 above) -- default to None/0, which reproduces Session 3.1's
    exact single-lineup behavior unchanged. When provided, `previous_lineups`
    is a list of sets of player_id, and the solve adds one constraint per
    previous lineup requiring the new lineup to swap out at least
    `uniqueness` of that lineup's players.

    `optimization_projection` is a Session 3.2-addendum addition (decisions
    #9-13): an optional pd.Series indexed by player_id used AS THE ILP
    OBJECTIVE in place of `players["final_projection"]` -- e.g. a randomized
    draw from `randomize_projections()`. Defaults to None, which uses the
    real final_projection unchanged (identical to every prior session's
    behavior). Only the objective is affected -- salary/position constraints
    and the returned DataFrame's own `final_projection` column (used for
    display downstream) are untouched either way."""
    prob = pulp.LpProblem("dfs_lineup", pulp.LpMaximize)

    # One binary variable per player -- see decision #3 above.
    x = {
        pid: pulp.LpVariable(f"x_{pid}", cat="Binary")
        for pid in players["player_id"]
    }

    proj = optimization_projection if optimization_projection is not None else (
        players.set_index("player_id")["final_projection"]
    )
    salary = players.set_index("player_id")["salary"]
    position = players.set_index("player_id")["position"]

    # Session 10.5 (decision #2): mean-variance objective.
    # Precompute sigma^2 per player from the REAL sigma column (not the
    # randomized draw). getattr default 0.0 keeps this backward-compatible
    # with legacy pools that predate Session 10.3a.
    #
    # Bug fix (Session 13.4, found via Greg's real-data Showdown run and
    # backported here since classic has the IDENTICAL latent exposure):
    # build_projections.py's `sigma` column can be PRESENT but only
    # PARTIALLY populated -- Session 13.1's kicker model writes real sigma
    # for kicker rows, but skill/DST rows never get a sigma value merged
    # back in (dst_out's sigma is computed then dropped before the final
    # concat, never re-merged -- see build_projections.py's `_dst_extra`).
    # A `sigma` column that's NaN for most rows previously crashed PuLP
    # ("Cannot multiply variables with NaN/inf values") building the
    # objective below -- for ANY lam, including the default lam=0.0, since
    # 0 * NaN is NaN, not 0 (this is a real LP coefficient being built, not
    # a Python float that could short-circuit). `.fillna(0.0)` is the
    # correct fix, not a workaround -- a row with no real sigma should
    # never have contributed a variance penalty, identical to how this
    # exact fallback already behaves when the column is absent entirely.
    real_sigma = players.set_index("player_id")["sigma"].fillna(0.0) if "sigma" in players.columns else (
        players.set_index("player_id")["final_projection"] * 0.0
    )
    var = (real_sigma ** 2)

    if lam != 0.0:
        # Hard error here, not at solve time, so the message is clear and
        # not swallowed by the try/except in build_multi_lineup's candidate
        # loop (decision #35's precedent for pre-solve guards).
        n_nonzero_sigma = int((real_sigma > 0).sum())
        if n_nonzero_sigma == 0:
            raise RuntimeError(
                f"lam={lam} was requested but every player in this pool has "
                f"sigma=0. This pool was built by build_projections.py (the "
                f"legacy path, which emits no sigma) or by "
                f"build_projections_statline.py WITHOUT --sigma-recalibration. "
                f"Either use lam=0 (the default) or build projections with "
                f"build_projections_statline.py and --sigma-recalibration so "
                f"the pool carries real per-player sigma values."
            )

    shape_term = add_classic_shape_terms(
        prob, x, players, fixed_counts,
        dst_band_bonus=dst_band_bonus, dst_expensive_penalty=dst_expensive_penalty,
        zero_punt_penalty=zero_punt_penalty, three_plus_punt_penalty=three_plus_punt_penalty,
        same_pos_punt_penalty=same_pos_punt_penalty,
        flex_rb_bonus=flex_rb_bonus, flex_wr_penalty=flex_wr_penalty,
        flex_wr_highprice_bonus=flex_wr_highprice_bonus,
        flex_wr_midprice_penalty=flex_wr_midprice_penalty,
        four_wr_no_stud_penalty=four_wr_no_stud_penalty,
        qb_double_stack_bonus=qb_double_stack_bonus,
        qb_double_stack_bringback_bonus=qb_double_stack_bringback_bonus,
        qb_mid_fav_penalty=qb_mid_fav_penalty,
        low_own_count_penalty=low_own_count_penalty,
        very_low_own_penalty=very_low_own_penalty,
        home_qb_bonus=home_qb_bonus, home_te_bonus=home_te_bonus,
    )
    objective = (
        pulp.lpSum(x[pid] * proj[pid] for pid in x)
        - lam * pulp.lpSum(x[pid] * var[pid] for pid in x)
    )
    if shape_term is not None:
        objective = objective + shape_term
    # WK3 postmortem ownership lever (2026-09-30, track 2): optional linear
    # ownership term, objective -= own_penalty * sum(estimated_ownership_pct).
    # Positive = fade chalk, negative = reward chalk. Default 0.0 adds NO term
    # (byte-identical to prior behavior). Unproven -- see analysis/ownership_lever/.
    if own_penalty != 0.0:
        if "estimated_ownership_pct" not in players.columns:
            raise RuntimeError("--own-penalty requires estimated_ownership_pct in the pool")
        own_s = players.set_index("player_id")["estimated_ownership_pct"].fillna(0.0)
        objective = objective - own_penalty * pulp.lpSum(x[pid] * float(own_s[pid]) for pid in x)
    prob += objective, "mean_variance_objective"

    # Salary cap.
    prob += pulp.lpSum(x[pid] * salary[pid] for pid in x) <= salary_cap, "salary_cap"

    # Session 7.3 -- salary floor (decision #28). No-op unless a floor was
    # actually requested.
    if min_salary > 0:
        prob += pulp.lpSum(x[pid] * salary[pid] for pid in x) >= min_salary, "min_salary_floor"

    # Decision #35 (this session) -- minimum total lineup ownership, same
    # pattern as decision #28's salary floor: no-op unless requested, and
    # a simple ">=" companion constraint alongside the existing objective
    # rather than a second objective. Lets a normal run explore anywhere
    # from 0 (no floor, existing behavior) up to a very high floor, which
    # -- since points-maximization is still the objective -- converges
    # toward "the highest-owned lineup that's still as good as possible
    # given that floor" as the floor approaches the max achievable total,
    # letting a "super chalk" build and the true optimal be compared
    # directly on the same objective rather than needing a second, separate
    # ownership-only solve mode.
    if min_total_ownership > 0:
        if "estimated_ownership_pct" not in players.columns:
            raise RuntimeError(
                "--min-total-ownership was requested but this pool's "
                "final_projections file has no estimated_ownership_pct "
                "column -- re-run build_projections.py for this "
                "site/week first."
            )
        ownership = players.set_index("player_id")["estimated_ownership_pct"].fillna(0)
        prob += (
            pulp.lpSum(x[pid] * ownership[pid] for pid in x) >= min_total_ownership,
            "min_total_ownership_floor",
        )

    # Total roster size.
    total_slots = sum(fixed_counts.values()) + flex_count
    prob += pulp.lpSum(x[pid] for pid in x) == total_slots, "total_roster_size"

    by_position = {
        pos: players.loc[players["position"] == pos, "player_id"].tolist()
        for pos in set(position)
    }

    # Session 7.3 -- FLEX eligibility restriction (decision #29). Defaults
    # to every FLEX_ELIGIBLE_POSITIONS position, reproducing every prior
    # session's behavior unchanged.
    flex_positions = flex_positions if flex_positions is not None else set(FLEX_ELIGIBLE_POSITIONS)

    for pos, required in fixed_counts.items():
        pool = by_position.get(pos, [])
        if pos in FLEX_ELIGIBLE_POSITIONS:
            if pos in flex_positions:
                # Own minimum, can exceed via FLEX -- exact total enforced below.
                prob += pulp.lpSum(x[pid] for pid in pool) >= required, f"min_{pos}"
            else:
                # Excluded from FLEX this run -- pinned to its exact fixed
                # count, same treatment as a non-FLEX-eligible position.
                prob += pulp.lpSum(x[pid] for pid in pool) == required, f"exact_{pos}_no_flex"
        else:
            # QB / DST-DEF -- no FLEX eligibility, exact count.
            prob += pulp.lpSum(x[pid] for pid in pool) == required, f"exact_{pos}"

    flex_pool = [pid for pos in FLEX_ELIGIBLE_POSITIONS for pid in by_position.get(pos, [])]
    flex_fixed_total = sum(c for pos, c in fixed_counts.items() if pos in FLEX_ELIGIBLE_POSITIONS)
    prob += (
        pulp.lpSum(x[pid] for pid in flex_pool) == flex_fixed_total + flex_count,
        "rb_wr_te_pool_total",
    )

    # Session 7.2 -- lock constraints (decision #22). Excluded players are
    # never in `players` at all by this point (filtered by the caller), so
    # only locking needs handling here. Missing/infeasible locks are caught
    # earlier by validate_lock_feasibility(); this is a final defensive
    # check in case a locked player fell out of the pool mid-batch (e.g. a
    # caller bug), rather than a silent KeyError.
    locked_player_ids = locked_player_ids or set()
    missing_locks = locked_player_ids - set(x)
    if missing_locks:
        raise RuntimeError(
            f"Cannot lock player_id(s) {sorted(missing_locks)} -- not present "
            f"in this solve's candidate pool."
        )
    for pid in locked_player_ids:
        prob += x[pid] == 1, f"locked_{pid}"

    # Session 3.2 -- uniqueness constraints (decision #7). Only players
    # still present in this solve's pool are counted; a previously-used
    # player who has since been exposure-locked-out (decision #5, handled
    # by the caller filtering the pool before this function runs) simply
    # isn't in `x`, so referencing them here would be a KeyError -- filter
    # to the ones that are. Locked players (decision #23) are also excluded
    # from this count -- they appear in every lineup by definition, so
    # counting them as an available "swap" would inflate how many different
    # players two lineups actually need to satisfy `uniqueness`.
    if previous_lineups:
        for i, prev_ids in enumerate(previous_lineups):
            relevant = [pid for pid in prev_ids if pid in x and pid not in locked_player_ids]
            if not relevant:
                continue
            prob += (
                pulp.lpSum(x[pid] for pid in relevant) <= len(relevant) - uniqueness,
                f"uniqueness_vs_lineup_{i}",
            )

    # Session 3.3 -- stacking constraints (decision #15). Raises RuntimeError
    # up front (decision #21) if the requested stack has no viable players
    # in the current pool, before wasting a solve attempt.
    add_stack_constraints(
        prob, x, players, stack_mode, stack_size=stack_size,
        stack_positions=stack_positions, bring_back=bring_back,
        target_team=target_team, target_game=target_game,
        game_stack_min_players=game_stack_min_players,
        mini_stack_type=mini_stack_type,
        bring_back_games=bring_back_games,
        dog_stack_size=dog_stack_size, dog_teams=dog_teams,
    )

    # Session 12 -- team/game exposure caps (decision #36). No-op unless
    # requested, same as every other optional constraint above.
    add_exposure_cap_constraints(
        prob, x, players,
        max_team_players=max_team_players, max_game_players=max_game_players,
    )

    # --require-n-from-group: generic hard "at least N of these specific
    # players" floor, see add_group_min_constraint()'s own docstring.
    add_group_min_constraint(prob, x, group_player_ids, group_min_count)

    # Session 17 -- skill-vs-opposing-DST exclusion (decision #56). No-op
    # only if explicitly disabled via --allow-skill-vs-opp-dst; ON by
    # default, unlike every other optional constraint above.
    if exclude_skill_vs_opp_dst:
        add_skill_vs_opp_dst_constraints(prob, x, players)

    # WK4 2026-10-02 -- 2+ same-team pass-catchers requires that team's QB
    # also rostered. Unconditional, no flag -- a roster-validity rule, same
    # treatment as salary cap/roster size, not an opt-in strategy knob.
    add_qb_pass_catcher_constraints(prob, x, players)

    status = prob.solve(pulp.PULP_CBC_CMD(msg=False))
    if pulp.LpStatus[status] != "Optimal":
        raise RuntimeError(
            f"Solver did not find an optimal solution (status: "
            f"{pulp.LpStatus[status]}). Check that enough players exist "
            f"at every required position within the salary cap."
        )

    selected_ids = [pid for pid in x if x[pid].value() is not None and x[pid].value() > 0.5]
    return players[players["player_id"].isin(selected_ids)].copy()


# ---------------------------------------------------------------------------
# Step 3: Assign human-readable roster_slot labels (cosmetic, post-solve)
# ---------------------------------------------------------------------------

def _clean_site_id(value):
    """Defense in depth for the .0-suffix bug fixed in load_final_projections()
    above: even with that fix, a final_projections file WRITTEN before the
    fix could already have "43636560.0" baked into it as literal text (not
    just a read-time dtype issue) -- this strips a trailing ".0" from
    anything that looks like it, so an already-corrupted file self-heals
    on the next lineup build rather than needing a full pipeline re-run."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() == "nan":
        return None
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


LATE_WINDOW_CUTOFF_ET = "16:00"
GAMES_PARQUET_PATH = REPO_ROOT / "data" / "games.parquet"


def load_game_windows(season, week) -> dict:
    """team -> "early"/"late" for the given season/week from data/games.parquet
    (gametime is US/Eastern "HH:MM"; >= 16:00 is late). Empty dict on any
    missing data (no season/week, file missing, no rows, synthetic teams) so
    the FLEX late-swap preference in assign_roster_slots() is a no-op."""
    if season is None or week is None:
        return {}
    try:
        g = pd.read_parquet(GAMES_PARQUET_PATH,
                            columns=["season", "week", "home_team", "away_team", "gametime"])
    except Exception:
        return {}
    g = g[(g["season"] == int(season)) & (g["week"] == int(week))]
    out = {}
    for r in g.itertuples():
        t = str(r.gametime) if r.gametime is not None else ""
        if not re.match(r"^\d{2}:\d{2}$", t):
            continue
        w = "late" if t >= LATE_WINDOW_CUTOFF_ET else "early"
        out[r.home_team] = w
        out[r.away_team] = w
    return out


def infer_season_week_from_slate_id(slate_id: str):
    """Best-effort (season, week) for a slate id containing a DDMonYYYY date
    (e.g. dk_classic_wk4_main_04Oct2026): the games.parquet week whose
    gamedays include that date. (None, None) if not resolvable."""
    try:
        m = re.search(r"(\d{2}[A-Za-z]{3}\d{4})", str(slate_id))
        if not m:
            return None, None
        d = pd.to_datetime(m.group(1), format="%d%b%Y").strftime("%Y-%m-%d")
        g = pd.read_parquet(GAMES_PARQUET_PATH, columns=["season", "week", "gameday"])
        hit = g[g["gameday"].astype(str) == d]
        if hit.empty:
            return None, None
        return int(hit["season"].iloc[0]), int(hit["week"].iloc[0])
    except Exception:
        return None, None


def compute_vegas_margin(df: pd.DataFrame) -> pd.Series:
    """Per-row Vegas margin for the row's TEAM: own implied_total minus the
    opponent's implied_total, rounded to the nearest 0.5 (blended odds are
    not on a half-point grid, e.g. BUF 26.53 vs NE 17.42 = 9.11 -> 9.0).
    Positive = favored by that many points, negative = underdog. NaN when
    either side has no real implied total (bye/unknown/0)."""
    it = pd.to_numeric(df["implied_total"], errors="coerce")
    by_team = (pd.DataFrame({"team": df["team"], "it": it})
               .loc[it > 0].drop_duplicates("team").set_index("team")["it"])
    own = df["team"].map(by_team)
    opp = df["opponent"].map(by_team)
    margin = own - opp
    return (margin * 2).round() / 2


def load_home_teams(season, week, site: str) -> set:
    """Set of normalized team codes playing at HOME in (season, week) per
    data/games.parquet. Empty set on any missing data -- the home-bonus terms
    then become a no-op (main() prints a NOTE when a home weight is > 0)."""
    if season is None or week is None:
        return set()
    try:
        g = pd.read_parquet(GAMES_PARQUET_PATH, columns=["season", "week", "home_team"])
    except Exception:
        return set()
    g = g[(g["season"] == int(season)) & (g["week"] == int(week))]
    return {normalize_team(str(h), site) for h in g["home_team"]}


def underdog_teams(players: pd.DataFrame) -> frozenset:
    """Teams whose rounded vegas_margin is < 0 (strict; pick'em is not a dog)."""
    if "vegas_margin" not in players.columns:
        return frozenset()
    m = players.drop_duplicates("team").set_index("team")["vegas_margin"]
    return frozenset(m[m < 0].index)


def assign_roster_slots(selected: pd.DataFrame, fixed_counts: dict,
                        season=None, week=None) -> pd.DataFrame:
    remaining = selected.copy()
    rows = []

    # Non-flex-eligible fixed positions first (QB, DST/DEF) -- always an
    # exact match, no ambiguity possible.
    for pos, count in fixed_counts.items():
        if pos in FLEX_ELIGIBLE_POSITIONS:
            continue
        pool = remaining[remaining["position"] == pos]
        for i, row in enumerate(pool.itertuples(), start=1):
            label = pos if count == 1 else f"{pos}{i}"
            rows.append((label, row))
        remaining = remaining.drop(pool.index)

    # Flex-eligible positions -- fill each position's own fixed slots
    # first (highest projection first, arbitrary but deterministic tie-
    # break -- doesn't affect optimality, already solved), whatever's left
    # over across the whole RB/WR/TE pool becomes FLEX.
    #
    # Late-swap FLEX preference (purely a labeling choice -- no effect on
    # player selection or score): if exactly one position is in surplus and
    # any of its players are in a late (>=16:00 ET) game, the highest-salary
    # late one takes FLEX so it keeps RB/WR/TE swap flexibility. Otherwise
    # (no window data / no late surplus player / odd shape) legacy behavior.
    surplus = [p for p in ["RB", "WR", "TE"]
               if (remaining["position"] == p).sum() > fixed_counts.get(p, 0)]
    flex_pick = None
    if len(surplus) == 1:
        windows = load_game_windows(season, week)
        if windows:
            sp = remaining[remaining["position"] == surplus[0]]
            late = sp[sp["team"].map(windows) == "late"]
            if not late.empty:
                flex_pick = late.sort_values("salary", ascending=False, kind="stable").index[0]

    leftover = []
    for pos in ["RB", "WR", "TE"]:
        count = fixed_counts.get(pos, 0)
        pool = remaining[remaining["position"] == pos].sort_values(
            "final_projection", ascending=False
        )
        if flex_pick is not None and flex_pick in pool.index:
            leftover.append(pool.loc[[flex_pick]])
            pool = pool.drop(flex_pick)
            fixed_players = pool
            remaining = remaining.drop(flex_pick)
        else:
            fixed_players = pool.iloc[:count]
            leftover.append(pool.iloc[count:])
        for i, row in enumerate(fixed_players.itertuples(), start=1):
            label = pos if count == 1 else f"{pos}{i}"
            rows.append((label, row))
        remaining = remaining.drop(pool.index)

    leftover_df = pd.concat(leftover) if leftover else remaining.iloc[0:0]
    for row in leftover_df.itertuples():
        rows.append((FLEX_SLOT_LABEL, row))

    out = pd.DataFrame([
        {
            "roster_slot": label,
            # Session 7.2 addition (decision #26) -- carries the stable
            # player_id through to output so a UI can round-trip "lock this
            # exact player" without a separate name-based lookup.
            "player_id": row.player_id,
            "player_name": row.player_name,
            "position": row.position,
            "team": row.team,
            "salary": row.salary,
            "projection": row.final_projection,
            # Session 8 (this session) addition -- points per $1,000 salary,
            # the standard DFS "value" metric. Guarded against salary=0 (a
            # locked $0 player would otherwise divide by zero); rounded to
            # 2dp for readability, matching how projection/salary are
            # already displayed.
            "value": round(row.final_projection / (row.salary / 1000), 2) if row.salary else 0.0,
            # Session 3.3 addition -- needed by validate_stack() for
            # bring-back checks, and generally useful in the output CSV to
            # see who a selected player was facing.
            "opponent": row.opponent,
            # Session 7.3 addition -- the site's OWN player ID (DK's "ID",
            # FD's "Id"), needed for the "Download Lineups" DK/FD-import
            # feature -- their bulk-upload template requires this exact ID
            # (or "Name (ID)"), never just a name. getattr() default keeps
            # this backward-compatible with a final_projections file built
            # before build_projections.py carried site_player_id through.
            "site_player_id": _clean_site_id(getattr(row, "site_player_id", None)),
            # Session 10.5 (decision #1): sigma and sigma_source carried
            # through from the projection file so solve_lineup() can read
            # them from the returned DataFrame. sigma defaults to 0.0 for
            # files built before Session 10.3a (all legacy files); the
            # non-zero-lambda guard in solve_lineup() catches that case.
            # sigma_source is for provenance only -- never used in any
            # constraint or objective.
            "sigma": float(getattr(row, "sigma", 0.0) or 0.0),
            "sigma_source": getattr(row, "sigma_source", "") or "",
        }
        for label, row in rows
    ])
    return out


# ---------------------------------------------------------------------------
# Step 4: Validation assertions (roadmap's first checkbox -- automated,
# not manual eyeballing)
# ---------------------------------------------------------------------------

def validate_lineup(lineup: pd.DataFrame, salary_cap: int, roster_slots: list):
    total_salary = lineup["salary"].sum()
    assert total_salary <= salary_cap, (
        f"VALIDATION FAILED: lineup salary {total_salary} exceeds cap {salary_cap}"
    )
    assert len(lineup) == len(roster_slots), (
        f"VALIDATION FAILED: lineup has {len(lineup)} players, roster needs {len(roster_slots)}"
    )
    fixed_counts, flex_count = parse_roster_requirements(roster_slots)
    for pos, required in fixed_counts.items():
        if pos in FLEX_ELIGIBLE_POSITIONS:
            actual = (lineup["position"] == pos).sum()
            assert actual >= required, (
                f"VALIDATION FAILED: only {actual} {pos}(s) in lineup, need >= {required}"
            )
        else:
            actual = (lineup["position"] == pos).sum()
            assert actual == required, (
                f"VALIDATION FAILED: {actual} {pos}(s) in lineup, need exactly {required}"
            )
    flex_total_actual = lineup["position"].isin(FLEX_ELIGIBLE_POSITIONS).sum()
    flex_total_required = sum(c for pos, c in fixed_counts.items() if pos in FLEX_ELIGIBLE_POSITIONS) + flex_count
    assert flex_total_actual == flex_total_required, (
        f"VALIDATION FAILED: RB+WR+TE total {flex_total_actual}, need exactly {flex_total_required}"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def resolve_stack_candidates(players_all: pd.DataFrame, stack_mode: str,
                              stack_positions: set, stack_teams: list, stack_games: list,
                              mini_stack_type: str, candidate_pool_size: int,
                              diversify_requested: str, bring_back: bool = False,
                              locked_player_ids: set = None,
                              dog_candidates: int = 0) -> tuple:
    """Decision #16/#17, extended by decision #32. Returns (candidates,
    diversify_active, pin_note):
    - candidates: list of {"target_team":..., "target_game":...} dicts --
      one entry if a single team/game is pinned or not diversifying, one
      entry per pinned team/game if the user explicitly picked more than
      one (decision #32), or up to candidate_pool_size entries (ranked
      best-first) if auto-selecting with diversification.
    - diversify_active: whether the caller should rotate across
      `candidates` per lineup. False for a single pin (unchanged
      behavior); TRUE whenever more than one candidate is in play,
      whether that's from auto-ranking or the user explicitly picking
      multiple teams/games -- picking more than one IS the request to
      rotate across them, regardless of --stack-diversify.
    - pin_note: a string to print if --stack-diversify on was combined
      with a SINGLE explicit pin (has no effect there -- nothing to
      rotate across), else None.

    `locked_player_ids` (bug fix, found live Sep 2026 via WK3 postmortem --
    recurred wk2 and wk3): with --stack-mode qb and no explicit
    --stack-team, auto-ranking via rank_candidate_teams() ignores --lock
    entirely and can pick a team the locked QB isn't on. add_stack_
    constraints() then requires exactly one QB from that auto-picked team
    -- two different QBs for one slot, guaranteed Infeasible regardless of
    salary floor, projection floor or uniqueness, and the resulting error
    ("pool too thin") doesn't point at the real cause. When a locked
    player is a QB and no --stack-team was given, pin the stack to that
    QB's own team instead of auto-ranking, so the lock and the stack
    constraint can never fight each other."""
    pinned = bool(stack_teams or stack_games)
    pin_note = None
    locked_player_ids = locked_player_ids or set()

    if stack_mode == "qb" or (stack_mode == "mini" and mini_stack_type == "rb-dst"):
        partner_positions = stack_positions if stack_mode == "qb" else {"RB"}
        require_opp = bool(stack_mode == "qb" and bring_back)
        locked_qb_teams = []
        if stack_mode == "qb" and locked_player_ids:
            locked_qb_teams = sorted(set(
                players_all.loc[
                    players_all["player_id"].isin(locked_player_ids)
                    & (players_all["position"].astype(str).str.upper() == "QB"),
                    "team",
                ]
            ))
        if stack_teams:
            candidates = [{"target_team": t, "target_game": None} for t in stack_teams]
            conflicting = set(locked_qb_teams) - set(stack_teams)
            if conflicting:
                print(
                    f"WARNING: --lock includes a QB on {sorted(conflicting)} "
                    f"but --stack-team was explicitly set to {stack_teams} -- "
                    f"--stack-mode qb requires exactly one QB from the stack "
                    f"team, so this locked QB conflicts with the stack pin "
                    f"and the build will be Infeasible unless the locked "
                    f"QB's team is also pinned.",
                    file=sys.stderr,
                )
        elif locked_qb_teams:
            if len(locked_qb_teams) > 1:
                raise SystemExit(
                    f"--lock includes QBs from more than one team "
                    f"({locked_qb_teams}) together with --stack-mode qb and "
                    f"no --stack-team -- the stack constraint needs exactly "
                    f"one team's QB, so this can never be feasible. Pass "
                    f"--stack-team to pick one, drop one of the locked QBs, "
                    f"or use --stack-mode none."
                )
            candidates = [{"target_team": locked_qb_teams[0], "target_game": None}]
        else:
            ranked = rank_candidate_teams(players_all, partner_positions,
                                           require_opponent_viable=require_opp)
            if not ranked:
                raise RuntimeError(
                    "No team has both a viable QB/RB and a viable stack "
                    "partner/DST this week" +
                    (" with a real, in-pool opponent for --bring-back" if require_opp else "") +
                    " -- cannot auto-select a stack team."
                )
            top = ranked[:candidate_pool_size]
            if stack_mode == "qb" and dog_candidates > 0:
                dogs = underdog_teams(players_all)
                extra = [t for t in ranked if t not in top and t in dogs][:dog_candidates]
                top = top + extra
            candidates = [{"target_team": t, "target_game": None} for t in top]
    elif stack_mode == "game" or (stack_mode == "mini" and mini_stack_type == "opposing-pass-catchers"):
        if stack_games:
            candidates = [{"target_team": None, "target_game": g} for g in stack_games]
        else:
            ranked = rank_candidate_games(players_all, require_qb_viable=(stack_mode == "game"))
            if not ranked:
                raise RuntimeError("No real games found this week to auto-select a game/mini-stack from.")
            candidates = [{"target_team": None, "target_game": g} for g in ranked[:candidate_pool_size]]
    elif stack_mode == "mini":
        raise SystemExit(
            f"--stack-mode mini requires --mini-stack-type "
            f"{{rb-dst,opposing-pass-catchers}} (got: {mini_stack_type!r})."
        )
    else:
        candidates = [{"target_team": None, "target_game": None}]

    if pinned and len(candidates) == 1 and diversify_requested == "on":
        pin_note = (
            "--stack-diversify on was set together with a single explicit "
            "--stack-team/--stack-game pin -- diversify has nothing to "
            "rotate across with just one target; pass more than one "
            "(comma-separated) to actually diversify across your own picks "
            "(decision #32)."
        )
    diversify_active = ((not pinned) and (diversify_requested != "off")) or (pinned and len(candidates) > 1)
    return candidates, diversify_active, pin_note


def _stack_label(cand: dict) -> str:
    if cand.get("target_team"):
        return f"team:{cand['target_team']}"
    if cand.get("target_game"):
        return f"game:{cand['target_game'][0]}-{cand['target_game'][1]}"
    return ""


def compute_dart_exposure_overrides(players_all: pd.DataFrame, dart_floor_threshold: float,
                                     dart_exposure_cap: float, stack_mode: str,
                                     stack_positions: set, stack_teams: list, stack_games: list,
                                     mini_stack_type: str, candidate_pool_size: int,
                                     diversify_requested: str, bring_back: bool,
                                     dog_candidates: int = 0) -> dict:
    """Ad Hoc Session A6 -- --dart-exposure-cap's implementation. Returns
    {player_id: dart_exposure_cap} for every non-DST player whose
    statline_p10 falls below dart_floor_threshold and whose team is not
    this batch's own stack-candidate team(s) (resolved the same way
    build_multi_lineup()'s own stacking will resolve them -- decision
    #33's team-level candidate pool, not a per-lineup dynamic check).
    Deliberately does NOT exempt the bring-back/opponent side -- see
    below.

    Deliberately protects only the stack team itself, NOT its bring-back
    opponent -- found by testing, not assumed. An earlier version of this
    function also exempted each candidate team's real opponent (the
    bring-back side), on the theory that a low floor there is the
    correlation trade you're paying for. Real testing (this same Ad Hoc
    Session A6 chat) showed that's backwards: with --bring-back on, the
    solver satisfies the "one opponent-team player" requirement with
    whichever legal opponent player is cheapest, regardless of that
    player's own floor -- so the bring-back slot can just as easily be
    filled by dead-money filler (this session's real example: Kevin
    Austin Jr., statline_p10 = 0.07, repeatedly chosen as a $3,000 NO
    bring-back purely to free salary for Taylor/Loveland-caliber value
    elsewhere, not because he individually carries any correlation
    upside) as by a real bring-back piece. A genuine bring-back with a
    real floor (this session's example: Michael Wilson, ARI,
    statline_p10 = 2.40) clears this function's floor threshold on his
    own merits regardless of team, so he was never at risk from removing
    this exemption -- only the disguised-filler case was. The QB's own
    stack team stays exempt because that correlation is generated by the
    stack constraint directly (the QB and his teammate need each other to
    produce the same play), not by "cheapest legal name from team X,"
    which is exactly the distinction that made the bring-back side the
    wrong thing to protect."""
    if "statline_p10" not in players_all.columns:
        raise RuntimeError(
            "--dart-exposure-cap requires a projection file built with "
            "--sigma-recalibration (no statline_p10 column in this pool)."
        )

    protected_teams = _resolve_protected_stack_teams(
        players_all, stack_mode, stack_positions, stack_teams, stack_games,
        mini_stack_type, candidate_pool_size, diversify_requested, bring_back,
        dog_candidates=dog_candidates,
    )

    is_dst = players_all["position"].astype(str).str.upper().isin(DEFENSE_POSITION_LABELS)
    p10 = pd.to_numeric(players_all["statline_p10"], errors="coerce")
    dart_mask = (
        (~is_dst)
        & (p10 < dart_floor_threshold)
        & (~players_all["team"].isin(protected_teams))
    )
    dart_ids = set(players_all.loc[dart_mask, "player_id"])
    return {pid: dart_exposure_cap for pid in dart_ids}


def _resolve_protected_stack_teams(players_all: pd.DataFrame, stack_mode: str,
                                    stack_positions: set, stack_teams: list, stack_games: list,
                                    mini_stack_type: str, candidate_pool_size: int,
                                    diversify_requested: str, bring_back: bool,
                                    dog_candidates: int = 0) -> set:
    """Shared by --dart-exposure-cap and --cheap-filler-exposure-cap: the
    set of teams this batch's own stacking will treat as a stack
    candidate, resolved the same way build_multi_lineup() resolves them
    (decision #33's team-level candidate pool, not a per-lineup dynamic
    check). Deliberately NOT extended to each team's real opponent (the
    bring-back side) -- see compute_dart_exposure_overrides()'s docstring
    for why that exemption turned out to be the wrong one to make."""
    protected_teams = set()
    if stack_mode != "none":
        candidates, _, _ = resolve_stack_candidates(
            players_all, stack_mode, stack_positions, stack_teams, stack_games,
            mini_stack_type, candidate_pool_size, diversify_requested,
            bring_back=bring_back, dog_candidates=dog_candidates,
        )
        for cand in candidates:
            if cand.get("target_team"):
                protected_teams.add(cand["target_team"])
            if cand.get("target_game"):
                protected_teams.update(cand["target_game"])
    return protected_teams


def compute_cheap_filler_exposure_overrides(players_all: pd.DataFrame, cheap_filler_salary_max: int,
                                             cheap_filler_exposure_cap: float, stack_mode: str,
                                             stack_positions: set, stack_teams: list, stack_games: list,
                                             mini_stack_type: str, candidate_pool_size: int,
                                             diversify_requested: str, bring_back: bool,
                                             dog_candidates: int = 0) -> dict:
    """Wk8 postmortem cheap-filler-pattern item (2026-10-30) --
    --cheap-filler-exposure-cap's implementation. Returns
    {player_id: cheap_filler_exposure_cap} for every non-DST player whose
    salary falls at or below cheap_filler_salary_max and whose team is not
    this batch's own stack-candidate team(s) (same resolution and same
    deliberate non-exemption of the bring-back side as
    compute_dart_exposure_overrides() -- see that function's docstring).

    Different root cause from --dart-exposure-cap, so a different key:
    --dart-exposure-cap guards against a player whose own projection is
    genuinely bad (low statline_p10), independent of price.
    --cheap-filler-exposure-cap guards against the opposite failure mode --
    a player whose projection may be perfectly reasonable for his price
    (correctly discounted, not a projection bug) but who still gets
    rostered at very high exposure purely because being cheap frees up
    salary cap for studs elsewhere, almost independent of how good he
    actually is. Confirmed recurring across 5 real weeks' built pools
    (project_cheap_filler_pattern_recurring.md memory): Wk7's Ted Hurst
    III ($3,000 WR) sat at 50-59/100 exposure in real/rebuilt se3max_pool
    builds, a real pre-existing miss ("we were on him and he flopped"),
    not a hypothetical. Keying on salary (not floor/value) because the
    pattern recurs even when the player's own discount is already
    correct -- raising his floor or lowering his projection further would
    misdiagnose a construction problem as a projection problem."""
    if cheap_filler_salary_max <= 0:
        return {}

    protected_teams = _resolve_protected_stack_teams(
        players_all, stack_mode, stack_positions, stack_teams, stack_games,
        mini_stack_type, candidate_pool_size, diversify_requested, bring_back,
        dog_candidates=dog_candidates,
    )

    is_dst = players_all["position"].astype(str).str.upper().isin(DEFENSE_POSITION_LABELS)
    salary = pd.to_numeric(players_all["salary"], errors="coerce")
    filler_mask = (
        (~is_dst)
        & (salary <= cheap_filler_salary_max)
        & (~players_all["team"].isin(protected_teams))
    )
    filler_ids = set(players_all.loc[filler_mask, "player_id"])
    return {pid: cheap_filler_exposure_cap for pid in filler_ids}


def _print_control_summary(locked_player_ids: set, excluded_player_ids: set,
                            thumbs_up_ids: set = None, thumbs_down_ids: set = None,
                            player_exposure: dict = None,
                            thumbs_up_row_roles: dict = None, thumbs_down_row_roles: dict = None):
    """Session 16 -- one shared printer for main()'s per-player-control
    summary line(s), used at all four build call sites (classic/Showdown x
    single/multi) so the four don't drift out of sync with each other the
    way four hand-duplicated print statements could. thumbs_up_row_roles/
    thumbs_down_row_roles (Nov 2026 bug fix) are display-only here -- shown
    as 'pid:ROLE' tokens alongside the bare (whole-player) ids."""
    if locked_player_ids or excluded_player_ids:
        print(f"Locked: {sorted(locked_player_ids) or 'none'} | Excluded: {sorted(excluded_player_ids) or 'none'}")
    if thumbs_up_ids or thumbs_down_ids or thumbs_up_row_roles or thumbs_down_row_roles:
        up_display = sorted(thumbs_up_ids or []) + sorted(
            f"{pid}:{role}" for pid, roles in (thumbs_up_row_roles or {}).items() for role in roles)
        down_display = sorted(thumbs_down_ids or []) + sorted(
            f"{pid}:{role}" for pid, roles in (thumbs_down_row_roles or {}).items() for role in roles)
        print(f"Thumbs up: {up_display or 'none'} | Thumbs down: {down_display or 'none'}")
    if player_exposure:
        overrides = ", ".join(f"{pid}:{pct:.0%}" for pid, pct in sorted(player_exposure.items()))
        print(f"Player exposure overrides: {overrides}")


def build_single_lineup(site: str, slate_id: str, randomization_pct: float = DEFAULT_RANDOMIZATION_PCT,
                         rng: np.random.Generator = None,
                         randomization_mode: str = "pct",
                         stack_mode: str = DEFAULT_STACK_MODE, stack_size: int = DEFAULT_STACK_SIZE,
                         stack_positions: set = None, bring_back: bool = False,
                         lam: float = 0.0,
                         stack_teams: list = None, stack_games: list = None,
                         game_stack_min_players: int = DEFAULT_GAME_STACK_MIN_PLAYERS,
                         mini_stack_type: str = None,
                         candidate_pool_size: int = DEFAULT_STACK_CANDIDATE_POOL,
                         locked_player_ids: set = None,
                         excluded_player_ids: set = None,
                         min_salary: int = 0,
                         min_projection: float = 0.0,
                         min_total_ownership: float = 0.0,
                         own_penalty: float = 0.0,
                         flex_positions: set = None,
                         max_team_players: dict = None,
                         max_game_players: dict = None,
                         group_player_ids: set = None,
                         group_min_count: int = 0,
                         participation_floors: dict = None,
                         thumbs_up_ids: set = None,
                         thumbs_down_ids: set = None,
                         exclude_skill_vs_opp_dst: bool = DEFAULT_EXCLUDE_SKILL_VS_OPP_DST,
                         classic_shape: dict = None,
                         bring_back_top_games: int = 0,
                         dog_candidates: int = 0, dog_stack_size: int = 0) -> pd.DataFrame:
    config = SITE_CONFIGS[site]
    players = load_final_projections(site, slate_id)
    _slate_sw = infer_season_week_from_slate_id(slate_id)  # FLEX late-swap labeling only
    fixed_counts, flex_count = parse_roster_requirements(config["roster_slots"])

    # Session 7.2 -- exclude (decision #22): filtered once, up front, so the
    # solver never sees these players at all.
    locked_player_ids = locked_player_ids or set()
    excluded_player_ids = excluded_player_ids or set()
    if excluded_player_ids:
        missing_excl = excluded_player_ids - set(players["player_id"])
        if missing_excl:
            print(
                f"NOTE: --exclude player_id(s) {sorted(missing_excl)} not "
                f"found in this pool -- ignored.", file=sys.stderr,
            )
        players = players[~players["player_id"].isin(excluded_player_ids)].copy()

    if group_player_ids:
        missing_group = group_player_ids - set(players["player_id"])
        if missing_group:
            print(
                f"NOTE: --require-n-from-group player_id(s) {sorted(missing_group)} "
                f"not found in this pool -- ignored (shrinks the effective "
                f"pool, may make the requested N infeasible).", file=sys.stderr,
            )

    # Decision #34 -- see build_multi_lineup() for full rationale. Same
    # filter, same lock exemption, applied here for single-lineup mode too.
    if min_projection > 0:
        below_floor = players[
            (players["final_projection"] < min_projection)
            & (~players["player_id"].isin(locked_player_ids))
        ]
        if len(below_floor):
            print(
                f"Pool filter: excluding {len(below_floor)} player(s) below "
                f"--min-projection {min_projection} (decision #34): "
                f"{sorted(below_floor['player_name'].tolist())}",
                file=sys.stderr,
            )
        players = players[
            (players["final_projection"] >= min_projection)
            | (players["player_id"].isin(locked_player_ids))
        ].copy()

    # Session 15, decision #A2 -- see apply_participation_floor()'s own
    # docstring for the full rationale. Applied after --min-projection/
    # --exclude, same "narrow the pool down in independent passes" pattern.
    players = apply_participation_floor(players, participation_floors or {}, locked_player_ids)
    # F5: with bring_back_top_games = N > 0, --bring-back is only forced for
    # QB teams whose game is among the top-N totals of this pool.
    bring_back_games = top_bring_back_games(players, bring_back_top_games) if bring_back else None
    dog_teams = underdog_teams(players) if dog_stack_size else None

    # Decision #35 -- validated once, upfront, here -- NOT left to
    # solve_lineup()'s own check. solve_lineup() is called inside a
    # try/except RuntimeError loop when stacking (see build_multi_lineup),
    # and a missing-column error raised from inside that loop would get
    # silently swallowed and misreported as "stacking infeasible" instead
    # of the actual problem. Failing loudly here, before any solving
    # starts, keeps this project's established "never silently guess or
    # misreport" convention intact.
    if min_total_ownership > 0 and "estimated_ownership_pct" not in players.columns:
        raise SystemExit(
            "--min-total-ownership was requested but this pool's "
            "final_projections file has no estimated_ownership_pct "
            "column -- re-run build_projections.py for this site/week first."
        )

    validate_lock_feasibility(players, locked_player_ids, fixed_counts, flex_count, config["salary_cap"])
    validate_exposure_cap_feasibility(
        players, locked_player_ids,
        max_team_players=max_team_players, max_game_players=max_game_players,
    )

    # Session 16 (decisions #48-49) -- computed once, used either directly
    # as the objective or as randomization's center, exactly like
    # build_multi_lineup() below.
    thumbs_projection = compute_thumbs_projection(players, thumbs_up_ids, thumbs_down_ids)

    optimization_projection = None
    if randomization_pct > 0:
        rng = rng if rng is not None else np.random.default_rng()
        # n_lineups=1: entry_scale=0 in sigma-mode (off for single-entry, decision #14).
        optimization_projection = randomize_projections(
            players, randomization_pct, rng, mode=randomization_mode, n_lineups=1,
            base_override=thumbs_projection,
        )
    elif thumbs_projection is not None:
        optimization_projection = thumbs_projection

    # Session 3.3 -- single-lineup mode always uses the single BEST
    # candidate (no diversification concept for one lineup) unless pinned.
    target_team = target_game = None
    if stack_mode != "none":
        candidates, _, pin_note = resolve_stack_candidates(
            players, stack_mode, stack_positions, stack_teams, stack_games,
            mini_stack_type, candidate_pool_size, diversify_requested="off",
            bring_back=bring_back, locked_player_ids=locked_player_ids,
            dog_candidates=dog_candidates,
        )
        if pin_note:
            print(pin_note, file=sys.stderr)
        target_team = candidates[0]["target_team"]
        target_game = candidates[0]["target_game"]

    selected = solve_lineup(
        players, config["salary_cap"], fixed_counts, flex_count,
        optimization_projection=optimization_projection,
        stack_mode=stack_mode, stack_size=stack_size, stack_positions=stack_positions,
        bring_back=bring_back, target_team=target_team, target_game=target_game,
        game_stack_min_players=game_stack_min_players, mini_stack_type=mini_stack_type,
        bring_back_games=bring_back_games,
        locked_player_ids=locked_player_ids,
        min_salary=min_salary, min_total_ownership=min_total_ownership, own_penalty=own_penalty,
        flex_positions=flex_positions, lam=lam,
        max_team_players=max_team_players, max_game_players=max_game_players,
        group_player_ids=group_player_ids, group_min_count=group_min_count,
        exclude_skill_vs_opp_dst=exclude_skill_vs_opp_dst,
        dog_stack_size=dog_stack_size, dog_teams=dog_teams,
        **(classic_shape or {}),
    )
    if locked_player_ids:
        missing = locked_player_ids - set(selected["player_id"])
        assert not missing, (
            f"LOCK VALIDATION FAILED: player_id(s) {sorted(missing)} requested "
            f"locked but not present in the solved lineup"
        )
    lineup = assign_roster_slots(selected, fixed_counts, *_slate_sw)
    # Session 10.5 (decision #1): sigma_total = sum of all nine players'
    # recalibrated sigma values. Stored in attrs so it survives the
    # validate/return chain without widening the per-player DataFrame schema.
    # Zero when the projection file predates Session 10.3a (legacy path).
    lineup.attrs["sigma_total"] = round(float(lineup["sigma"].sum()), 4)
    validate_lineup(lineup, config["salary_cap"], config["roster_slots"])
    validate_stack(
        lineup, stack_mode, stack_size=stack_size, stack_positions=stack_positions,
        bring_back=bring_back, target_team=target_team, target_game=target_game,
        game_stack_min_players=game_stack_min_players, mini_stack_type=mini_stack_type,
        bring_back_games=bring_back_games,
        dog_stack_size=dog_stack_size, dog_teams=dog_teams,
    )

    zero_proj_selected = lineup[lineup["projection"] == 0.0]
    if len(zero_proj_selected):
        print(
            f"WARNING: {len(zero_proj_selected)} zero-projection player(s) selected "
            f"({', '.join(zero_proj_selected['player_name'])}) -- per decision #4 above "
            f"this should be mathematically impossible unless there is no legal "
            f"alternative at that slot/salary. Investigate before trusting this lineup.",
            file=sys.stderr,
        )

    return lineup


# ---------------------------------------------------------------------------
# Session 3.2 -- Multi-lineup generation with exposure caps
# ---------------------------------------------------------------------------

def build_multi_lineup(site: str, slate_id: str, n_lineups: int = DEFAULT_N_LINEUPS,
                        max_exposure_pct: float = DEFAULT_MAX_EXPOSURE_PCT,
                        lam: float = 0.0,
                        uniqueness: int = DEFAULT_UNIQUENESS,
                        randomization_pct: float = DEFAULT_RANDOMIZATION_PCT,
                        randomization_mode: str = "pct",
                        seed: int = None,
                        stack_mode: str = DEFAULT_STACK_MODE, stack_size: int = DEFAULT_STACK_SIZE,
                        stack_positions: set = None, bring_back: bool = False,
                        stack_teams: list = None, stack_games: list = None,
                        game_stack_min_players: int = DEFAULT_GAME_STACK_MIN_PLAYERS,
                        mini_stack_type: str = None,
                        candidate_pool_size: int = DEFAULT_STACK_CANDIDATE_POOL,
                        stack_diversify: str = DEFAULT_STACK_DIVERSIFY,
                        locked_player_ids: set = None,
                        excluded_player_ids: set = None,
                        min_salary: int = 0,
                        min_projection: float = 0.0,
                        min_total_ownership: float = 0.0,
                        own_penalty: float = 0.0,
                        flex_positions: set = None,
                        max_team_players: dict = None,
                        max_game_players: dict = None,
                        group_player_ids: set = None,
                        group_min_count: int = 0,
                        participation_floors: dict = None,
                        thumbs_up_ids: set = None,
                        thumbs_down_ids: set = None,
                        player_exposure: dict = None,
                        position_exposure: dict = None,
                        flex_position_cap: dict = None,
                        exclude_skill_vs_opp_dst: bool = DEFAULT_EXCLUDE_SKILL_VS_OPP_DST,
                        classic_shape: dict = None,
                        pool_slack_share: float = 0.0,
                        pool_slack_amount: int = 0,
                        anchor_first_lineup: bool = True,
                        bring_back_top_games: int = 0,
                        dog_candidates: int = 0, dog_stack_size: int = 0) -> tuple:
    """Generates up to `n_lineups` distinct, salary-cap-legal lineups, none
    of which use any single player in more than `max_exposure_pct` of the
    total requested lineups (decisions #5/#6 above). Returns
    (all_lineups_df, exposure_counts, n_generated) -- `n_generated` can be
    less than `n_lineups` if the pool is too thin to keep satisfying both
    the exposure caps and uniqueness requirement (decision #7); this is
    reported, never silently truncated without a printed reason.

    `randomization_pct`/`seed` are the Session 3.2-addendum projection-
    randomization params (decisions #9-13): if `randomization_pct > 0`, a
    FRESH normal draw is taken independently for EVERY lineup in the batch
    (decision #12) and used only as that lineup's ILP objective -- real
    `final_projection` values, exposure accounting, and the swap-uniqueness
    constraint (decision #7) are all unaffected and still apply.

    Session 3.3 stacking params: if `stack_mode != "none"`, every lineup in
    the batch is mandatorily stacked (decision #15). When auto-selecting
    (no `stack_teams`/`stack_games` pin) and `stack_diversify` allows it
    (decision #17), the batch ROTATES through up to `candidate_pool_size`
    candidate teams/games (best-first by implied_total/over_under) instead
    of repeating one target for all `n_lineups`. For each lineup, if the
    current rotation candidate turns out infeasible (e.g. its players got
    exposure-locked-out earlier in the batch), the remaining candidates are
    tried before falling back to uniqueness relaxation -- a stacking
    infeasibility and a diversity infeasibility are handled as separate,
    independently-retried problems rather than one giving up for the other.

    Session 7.2 params (decisions #22-25): `excluded_player_ids` are removed
    from the pool once, up front, for the whole batch. `locked_player_ids`
    are forced into EVERY lineup in the batch via a hard constraint, are
    exempt from the exposure lock-out check below (a lock is an explicit
    override, not a conflicting rule -- decision #23), and are exempt from
    the uniqueness swap count inside solve_lineup() for the same reason.

    Session 16 params: `thumbs_up_ids`/`thumbs_down_ids` (decisions #48-51)
    nudge the ILP objective only, computed once below and reused for every
    lineup in the batch -- players_all['final_projection'] itself, and
    therefore the real output, are never touched (see
    compute_thumbs_projection()). `player_exposure` (decisions #52-55)
    gives named players their own exposure cap instead of
    `max_exposure_pct`'s shared default -- everyone else is unaffected.

    `pool_slack_share`/`pool_slack_amount` are the Wk6 postmortem item A1
    addition (2026-10-19): an optional soft floor that forces a share of
    the batch to leave salary cap room unspent, so a cheaper, similarly-
    projected, less-owned stud-tier alternative has somewhere to go even
    when the top-projection combination would otherwise spend the cap out
    (see analysis/pool_slack/RESULTS.md). `pool_slack_share` (0.0 default
    = off, identical to every prior session's behavior) is the fraction of
    `n_lineups` solved against a reduced cap of `salary_cap -
    pool_slack_amount` instead of the real cap; those lineup slots are
    spread evenly across the batch (not bunched at the start) so they
    don't all compete for the same early exposure slots. `pool_slack_amount`
    (dollars withheld) only matters when `pool_slack_share > 0`."""
    config = SITE_CONFIGS[site]
    players_all = load_final_projections(site, slate_id)
    _slate_sw = infer_season_week_from_slate_id(slate_id)  # FLEX late-swap labeling only
    fixed_counts, flex_count = parse_roster_requirements(config["roster_slots"])
    rng = np.random.default_rng(seed) if randomization_pct > 0 else None

    locked_player_ids = locked_player_ids or set()
    excluded_player_ids = excluded_player_ids or set()
    if excluded_player_ids:
        missing_excl = excluded_player_ids - set(players_all["player_id"])
        if missing_excl:
            print(
                f"NOTE: --exclude player_id(s) {sorted(missing_excl)} not "
                f"found in this pool -- ignored.", file=sys.stderr,
            )
        players_all = players_all[~players_all["player_id"].isin(excluded_player_ids)].copy()

    if group_player_ids:
        missing_group = group_player_ids - set(players_all["player_id"])
        if missing_group:
            print(
                f"NOTE: --require-n-from-group player_id(s) {sorted(missing_group)} "
                f"not found in this pool -- ignored (shrinks the effective "
                f"pool, may make the requested N infeasible).", file=sys.stderr,
            )

    # Decision #34: pool-level minimum-projection filter. This is a
    # distinct step from optimization itself -- the same "filter pools:
    # remove injured or bad-matchup players" step every commercial DFS
    # optimizer runs before it ever solves anything. Without it, a deeply
    # constrained batch (exposure caps exhausting every viable player at a
    # position, or a stack target whose real QB happens to be a near-zero
    # player) can mathematically pull in a technically-legal but
    # practically insane player -- e.g. a $4,000 player projected at 1.44
    # points -- simply because nothing better was AVAILABLE at that point,
    # never because it was actually a good pick. This keeps such players
    # out of consideration from the start instead. Locked players
    # (decision #23) are EXEMPT -- an explicit lock is a deliberate
    # override and should never be silently dropped by a floor the user
    # didn't intend to apply to that specific pick.
    if min_projection > 0:
        below_floor = players_all[
            (players_all["final_projection"] < min_projection)
            & (~players_all["player_id"].isin(locked_player_ids))
        ]
        if len(below_floor):
            print(
                f"Pool filter: excluding {len(below_floor)} player(s) below "
                f"--min-projection {min_projection} (decision #34): "
                f"{sorted(below_floor['player_name'].tolist())}",
                file=sys.stderr,
            )
        players_all = players_all[
            (players_all["final_projection"] >= min_projection)
            | (players_all["player_id"].isin(locked_player_ids))
        ].copy()

    # Session 15, decision #A2 -- see apply_participation_floor()'s own
    # docstring. Applied after --min-projection/--exclude, before the
    # lock-feasibility check below, so a lock that only "works" because a
    # thin-participation player would otherwise have been filtered out
    # still gets validated against the REAL final pool.
    players_all = apply_participation_floor(players_all, participation_floors or {}, locked_player_ids)
    # F5: with bring_back_top_games = N > 0, --bring-back is only forced for
    # QB teams whose game is among the top-N totals of this pool.
    bring_back_games = top_bring_back_games(players_all, bring_back_top_games) if bring_back else None
    dog_teams = underdog_teams(players_all) if dog_stack_size else None

    # Decision #35 -- validated once, upfront, here -- NOT left to
    # solve_lineup()'s own check, which sits inside a try/except
    # RuntimeError loop when stacking (below). A missing-column error
    # raised from inside that loop would get silently swallowed and
    # misreported as "stacking infeasible" for all N lineups instead of
    # the actual problem. Failing loudly here, before the batch starts,
    # keeps this project's established "never silently guess or
    # misreport" convention intact.
    if min_total_ownership > 0 and "estimated_ownership_pct" not in players_all.columns:
        raise SystemExit(
            "--min-total-ownership was requested but this pool's "
            "final_projections file has no estimated_ownership_pct "
            "column -- re-run build_projections.py for this site/week first."
        )

    validate_lock_feasibility(players_all, locked_player_ids, fixed_counts, flex_count, config["salary_cap"])
    validate_exposure_cap_feasibility(
        players_all, locked_player_ids,
        max_team_players=max_team_players, max_game_players=max_game_players,
        player_exposure=player_exposure, position_exposure=position_exposure,
    )

    # Session 16 (decisions #52-55): a per-player cap dict instead of one
    # shared scalar. A player_id absent from `player_exposure` falls back
    # to `max_exposure_pct`, identical to every build before this session.
    # Wk8 postmortem (2026-10-28) --position-exposure: a player absent from
    # `player_exposure` but whose position is in `position_exposure` falls
    # back to THAT instead of the shared `max_exposure_pct` -- an explicit
    # --player-exposure entry still always wins, same precedence
    # --dart-exposure-cap already uses.
    player_exposure = player_exposure or {}
    position_exposure = position_exposure or {}
    position_by_pid = dict(zip(players_all["player_id"], players_all["position"].astype(str).str.upper()))
    exposure_cap_by_pid = {
        pid: max(1, math.floor(
            player_exposure.get(
                pid, position_exposure.get(position_by_pid.get(pid), max_exposure_pct)
            ) * n_lineups
        ))
        for pid in players_all["player_id"]
    }

    candidates = [{"target_team": None, "target_game": None}]
    diversify_active = False
    if stack_mode != "none":
        candidates, diversify_active, pin_note = resolve_stack_candidates(
            players_all, stack_mode, stack_positions, stack_teams, stack_games,
            mini_stack_type, candidate_pool_size, stack_diversify,
            bring_back=bring_back, locked_player_ids=locked_player_ids,
            dog_candidates=dog_candidates,
        )
        if pin_note:
            print(pin_note, file=sys.stderr)
        if diversify_active:
            print(
                f"Stacking: evaluating {len(candidates)} candidate "
                f"{'team' if stack_mode in ('qb',) or (stack_mode == 'mini' and mini_stack_type == 'rb-dst') else 'game'}(s) "
                f"for every lineup, keeping whichever scores highest each "
                f"time (decision #33): "
                f"{[_stack_label(c) for c in candidates]}",
            )
        else:
            print(f"Stacking: every lineup uses {_stack_label(candidates[0])}.")

    # Wk8 postmortem (2026-10-28) -- --flex-position-cap. --position-exposure
    # above caps how often any ONE player at a position gets used; it does
    # nothing about the AGGREGATE share of the pool that rosters ANY player
    # of that position in FLEX specifically, which is what a real-field
    # comparison (WK3_ROOT_CAUSE_FINDINGS.md line 632: 21-33% FLEX=TE) is
    # actually measured against -- confirmed live on the real Wk8 pool: TE
    # exposure spread across 14 different names (no single name near the
    # --position-exposure cap) while FLEX=TE stayed at 75% of the pool, barely
    # down from 81% before that fix. This is a genuinely different lever:
    # a hard ceiling on the COUNT of lineups whose FLEX slot is filled by a
    # given position at all, enforced by narrowing `flex_positions` for
    # later lineups in the batch once that position's quota is spent (same
    # mechanism --flex-positions already uses to exclude a position from
    # FLEX entirely, just applied progressively instead of for the whole
    # batch). Like --position-exposure, this can never affect lineup #1
    # (solved before any count is nonzero) and is not a point penalty on a
    # lineup's shape -- a lineup that gets TE in FLEX is scored exactly the
    # same as one that doesn't; it only throttles how many times that
    # outcome may repeat across the 100.
    flex_position_cap = flex_position_cap or {}
    flex_cap_count_by_pos = {
        pos: max(1, math.floor(pct * n_lineups))
        for pos, pct in flex_position_cap.items()
    }
    flex_fill_count_by_pos = {pos: 0 for pos in flex_cap_count_by_pos}
    base_flex_positions = flex_positions if flex_positions is not None else set(FLEX_ELIGIBLE_POSITIONS)

    exposure_count = {pid: 0 for pid in players_all["player_id"]}
    previous_lineups = []
    all_lineup_frames = []
    current_uniqueness = uniqueness
    n_generated = 0

    # Session 16 (decisions #48-49) -- computed once against the full pool,
    # reused for every lineup in the batch (a thumbs vote is fixed for the
    # whole build, unlike randomization's fresh per-lineup draw below).
    thumbs_projection = compute_thumbs_projection(players_all, thumbs_up_ids, thumbs_down_ids)

    # Pool-slack lever (item A1): evenly-spaced lineup indices (0-based)
    # that solve against a reduced cap, instead of the first N -- spreads
    # the slack lineups across the batch so they don't all collide with
    # each other for the same early exposure slots.
    slack_target_count = round(pool_slack_share * n_lineups) if pool_slack_share > 0 else 0
    slack_indices = (
        {round(i * n_lineups / slack_target_count) for i in range(slack_target_count)}
        if slack_target_count > 0 else set()
    )

    while n_generated < n_lineups:
        locked_out = {
            pid for pid, cnt in exposure_count.items()
            if cnt >= exposure_cap_by_pid[pid] and pid not in locked_player_ids
        }
        pool = players_all[~players_all["player_id"].isin(locked_out)]

        # Wk8 postmortem --flex-position-cap: narrow THIS lineup's FLEX
        # eligibility once a position's aggregate quota is spent. Checked
        # fresh every iteration (not just once) since fill counts change
        # lineup to lineup.
        current_flex_positions = {
            pos for pos in base_flex_positions
            if flex_fill_count_by_pos.get(pos, 0) < flex_cap_count_by_pos.get(pos, n_lineups + 1)
        }
        if not current_flex_positions:
            raise RuntimeError(
                "flex_position_cap excludes every FLEX-eligible position at "
                f"lineup {n_generated + 1}/{n_lineups} -- the caps given "
                f"({flex_position_cap}) leave no legal FLEX position once "
                f"their quotas are spent. Loosen the caps."
            )

        # Decision #12 -- independent draw per lineup, not one draw reused
        # for the whole batch.
        # F2 (2026-11-18): lineup #1 is anchored on the unperturbed objective
        # (thumbs projection if set) so the top lineup is the true optimum;
        # randomization applies from lineup #2 on.
        optimization_projection = None
        if randomization_pct > 0 and not (anchor_first_lineup and n_generated == 0):
            optimization_projection = randomize_projections(
                pool, randomization_pct, rng, mode=randomization_mode, n_lineups=n_lineups,
                base_override=thumbs_projection,
            )
        elif thumbs_projection is not None:
            optimization_projection = thumbs_projection

        # Decision #33 (supersedes decision #17's rotation schedule) --
        # TRUE GREEDY SELECTION. A lineup optimizer's job is to return the
        # best legal lineup possible at every step, full stop -- never a
        # lineup picked because it was "this index's turn" in a rotation.
        # So: solve against EVERY currently-viable stack candidate for this
        # lineup slot, and keep whichever one actually produces the
        # highest-scoring legal lineup -- even if that means the same
        # team/game gets picked repeatedly across several lineups in a row,
        # until its players hit their exposure cap or a uniqueness
        # constraint forces a swap. Diversification across teams/games now
        # emerges naturally from exposure caps and uniqueness depleting the
        # best option over time, not from a forced schedule that could
        # (and did -- see SESSION_LOG.md) hand out a worse candidate purely
        # because of where n_generated landed in the rotation.
        selected = None
        chosen_cand = None
        stack_infeasible_reason = None
        best_score = None
        lineup_salary_cap = (
            config["salary_cap"] - pool_slack_amount
            if n_generated in slack_indices else config["salary_cap"]
        )
        for cand in candidates:
            try:
                candidate_selected = solve_lineup(
                    pool, lineup_salary_cap, fixed_counts, flex_count,
                    previous_lineups=previous_lineups,
                    uniqueness=current_uniqueness,
                    optimization_projection=optimization_projection,
                    stack_mode=stack_mode, stack_size=stack_size,
                    stack_positions=stack_positions, bring_back=bring_back,
                    target_team=cand["target_team"], target_game=cand["target_game"],
                    game_stack_min_players=game_stack_min_players,
                    mini_stack_type=mini_stack_type,
                    bring_back_games=bring_back_games,
                    locked_player_ids=locked_player_ids,
                    min_salary=min_salary, min_total_ownership=min_total_ownership, own_penalty=own_penalty,
                    flex_positions=current_flex_positions, lam=lam,
                    max_team_players=max_team_players, max_game_players=max_game_players,
                    group_player_ids=group_player_ids, group_min_count=group_min_count,
                    exclude_skill_vs_opp_dst=exclude_skill_vs_opp_dst,
                    dog_stack_size=dog_stack_size, dog_teams=dog_teams,
                    **(classic_shape or {}),
                )
            except RuntimeError as e:
                stack_infeasible_reason = e
                continue
            # Score every candidate on the SAME values solve_lineup() just
            # optimized against -- real final_projection, or this lineup's
            # own randomized draw if randomization_pct > 0 (decision #12
            # still applies: one draw per lineup, shared across every
            # candidate tried for that lineup, so this comparison stays
            # apples-to-apples rather than mixing noisy and real scores).
            if optimization_projection is not None:
                candidate_score = optimization_projection.reindex(
                    candidate_selected["player_id"]
                ).sum()
            else:
                candidate_score = candidate_selected["final_projection"].sum()
            # 2026-09-29 --cl-* soft terms: include them in the cross-
            # candidate comparison too, else the solver's shape preference
            # would be discarded here. Skipped entirely when unset (0.0).
            if classic_shape and any(classic_shape.values()):
                candidate_score += classic_shape_adjustment(
                    candidate_selected, fixed_counts, **classic_shape,
                )
            if best_score is None or candidate_score > best_score:
                best_score = candidate_score
                selected = candidate_selected
                chosen_cand = cand

        if selected is None:
            if current_uniqueness > 0:
                print(
                    f"WARNING: lineup {n_generated + 1}/{n_lineups} infeasible with "
                    f"uniqueness={current_uniqueness} across all "
                    f"{len(candidates)} candidate(s) tried (pool too thin -- see "
                    f"decision #7; last reason: {stack_infeasible_reason}). "
                    f"Relaxing to {current_uniqueness - 1} and retrying.",
                    file=sys.stderr,
                )
                current_uniqueness -= 1
                continue
            print(
                f"WARNING: stopping early at {n_generated} of {n_lineups} requested "
                f"lineups -- no further legal lineup exists even with uniqueness "
                f"fully relaxed to 0 and every stack candidate tried (exposure caps "
                f"still enforced, decision #5). Last reason: {stack_infeasible_reason}. "
                f"See ROADMAP.md's 'Known Testing Artifact' note if this is the "
                f"small real-data test pool.",
                file=sys.stderr,
            )
            break

        if locked_player_ids:
            missing = locked_player_ids - set(selected["player_id"])
            assert not missing, (
                f"LOCK VALIDATION FAILED: player_id(s) {sorted(missing)} requested "
                f"locked but not present in lineup {n_generated + 1}"
            )
        lineup = assign_roster_slots(selected, fixed_counts, *_slate_sw)
        if flex_cap_count_by_pos:
            flex_rows = lineup[lineup["roster_slot"] == FLEX_SLOT_LABEL]
            if not flex_rows.empty:
                filled_pos = str(flex_rows["position"].iloc[0]).upper()
                if filled_pos in flex_fill_count_by_pos:
                    flex_fill_count_by_pos[filled_pos] += 1
        # Session 10.5 (decision #1): sigma_total on each lineup frame,
        # same as the single-lineup path.
        lineup.attrs["sigma_total"] = round(float(lineup["sigma"].sum()), 4)
        validate_lineup(lineup, config["salary_cap"], config["roster_slots"])
        validate_stack(
            lineup, stack_mode, stack_size=stack_size, stack_positions=stack_positions,
            bring_back=bring_back, target_team=chosen_cand["target_team"],
            target_game=chosen_cand["target_game"],
            game_stack_min_players=game_stack_min_players, mini_stack_type=mini_stack_type,
            bring_back_games=bring_back_games,
            dog_stack_size=dog_stack_size, dog_teams=dog_teams,
        )
        lineup.insert(0, "lineup_id", n_generated + 1)
        lineup["stack_target"] = _stack_label(chosen_cand) if stack_mode != "none" else ""
        all_lineup_frames.append(lineup)

        for pid in selected["player_id"]:
            exposure_count[pid] += 1
        previous_lineups.append(set(selected["player_id"]))
        n_generated += 1
        current_uniqueness = uniqueness  # reset relaxation for the next lineup

    if not all_lineup_frames:
        raise RuntimeError(
            "No lineups could be generated at all -- check pool size vs. roster "
            "requirements, exposure_cap (decision #6), and stack feasibility "
            "(decision #21) if stacking was requested."
        )

    all_lineups = pd.concat(all_lineup_frames, ignore_index=True)
    all_lineups = _rank_lineups_by_projection(all_lineups)
    all_lineups = _rank_lineups_by_proj_own(all_lineups, players_all)
    all_lineups = _tag_near_max_pivot(all_lineups, players_all)
    return all_lineups, exposure_count, n_generated


# ---------------------------------------------------------------------------
# Session 13.4 -- Optimizer ILP for Showdown Roster Construction
# ---------------------------------------------------------------------------
# Showdown/Single-Game pools (Session 13.2 ingest, Session 13.3/13.3b
# projections+ownership) have a structurally different shape than every
# classic pool this file has handled so far: each real player appears
# TWICE -- once as a FLEX-priced row, once as a CPT (DK) / MVP (FD) row at
# 1.5x salary AND 1.5x projection (`roster_role` column distinguishes the
# two, `player_id` is the SAME for both rows). The entire classic ILP above
# assumes one row == one player == one decision variable
# (`x = {pid: ... for pid in players["player_id"]}` at the top of
# solve_lineup() -- a dict comprehension, which would silently COLLAPSE a
# Showdown pool's two rows per player_id down to one, dropping half the
# pool's rows without even an error). Rather than retrofit that assumption
# out of the classic path (high risk of subtly changing classic's
# already-validated behavior for zero benefit -- classic pools will never
# have duplicate player_ids), this section adds a PARALLEL, self-contained
# solve path keyed on `_row_key` (`f"{player_id}::{roster_role}"`, unique
# per row) instead of `player_id`. Every classic function above is
# untouched.
#
# Decisions (continuing this file's numbering, #39+):
#
# 39. Decision variables are per ROW (`_row_key`), not per player. Three
#     ILP constraints replace classic's position-count machinery entirely,
#     since Showdown has no position-based roster slots at all -- any
#     position is eligible in either the 1 CPT/MVP slot or the N FLEX
#     slots (SITE_CONFIGS[site]["showdown"]["roster_slots"], Session 13.2):
#       - exactly 1 row with roster_role == captain_role_value selected
#       - exactly N rows with roster_role == "FLEX" selected
#       - total selected == roster size (6 DK / 5 FD)
#
# 40. Mutual exclusivity (NEW constraint type, doesn't exist in the classic
#     solver): for every player_id, at most 1 of their 2 rows (CPT + FLEX)
#     may be selected -- a real player can only occupy one of the six/five
#     real roster spots, priced one way or the other, never both.
#
# 41. Minimum 1 player per team (NEW constraint type): both teams in the
#     2-team pool must have >= `min_per_team` (1) selected player, reusing
#     `SITE_CONFIGS[site]["showdown"]["min_per_team"]` rather than a guess.
#     Summing selected rows by team is equivalent to summing selected
#     DISTINCT PLAYERS by team here specifically because decision #40's
#     mutual-exclusivity constraint already guarantees at most one row per
#     player is ever selected.
#
# 42. Salary: DK's captain-priced row already carries its real 1.5x salary
#     from the raw export (Session 13.2's ingest, confirmed against a real
#     08/06/2026 CAR@ARI file); FD's synthesized MVP row does the same
#     (`_prepare_fd_showdown`, same session). The existing single
#     `<= salary_cap` sum-of-selected-salaries constraint therefore needs
#     no special-casing for the captain multiplier -- it's already baked
#     into the per-row salary value, exactly as the roadmap card's Build
#     section anticipated.
#
# 43. Locking a player (`--lock`) locks them into the lineup in EITHER
#     role (`sum(both rows) == 1`), not a specific one -- the solver picks
#     whichever role (CPT or FLEX) is actually optimal given everything
#     else, same "structural guarantee, letting the solver decide what it
#     does best" philosophy as every other constraint in this file. A
#     role-specific lock (e.g. "must be captain") is not built this
#     session -- flagged as a possible follow-up if real usage wants it,
#     not guessed at without a stated need.
#
# 44. Uniqueness (multi-lineup diversity, decision #7's Showdown
#     counterpart) counts DISTINCT PLAYERS between two lineups, not rows/
#     roles -- a player who was CPT in lineup 1 and is FLEX in lineup 2 is
#     still "the same player" for diversity purposes; counting roles as
#     different would understate how repetitive two lineups actually are
#     to a real end user filling out two entries.
#
# 45. Stacking (Session 3.3's --stack-mode) is EXPLICITLY NOT SUPPORTED
#     for Showdown this session -- main() raises a clear parser.error()
#     rather than silently ignoring the flag or half-applying classic's
#     team-pool logic to a 2-team pool it was never built for. The
#     roadmap card flagged this as a real decision to make, not a given:
#     Showdown stacking (e.g. "at least N combined from this 2-team game")
#     is well-established real DFS strategy and the opponent-lookup logic
#     really would be simpler with only one possible opponent, but
#     correctly reinterpreting classic's 4 stack modes (qb/game/mini +
#     bring-back) against a positionless, CPT/FLEX-role pool is a
#     substantial, separately-testable piece of work in its own right --
#     bolting it on inside this already-highest-risk session risked
#     shipping either path half-validated. DEFERRED to a dedicated
#     follow-up (see SESSION_LOG.md/ROADMAP.md), not silently dropped.
#     `--max-game-players` is similarly rejected for Showdown (the
#     roadmap card's own note: game caps are meaningless when only one
#     game exists in the pool) -- `--max-team-players` carries over
#     unchanged and IS supported (decision below). `--flex-positions` and
#     `--min-total-ownership` are also rejected for Showdown this session
#     -- the former has no meaning (no position-restricted roster slots to
#     restrict further), the latter would need Showdown's own role-grouped
#     ownership budget threaded through a min-ownership floor, which is a
#     real feature but not built/validated this session -- same "decide,
#     don't half-work" discipline as stacking.
#
# 46. `--max-team-players` (Session 12's team exposure cap) DOES carry over
#     to Showdown unchanged -- it's a simple `<= cap` sum over a team's
#     selected rows, no reinterpretation needed, and team-level exposure
#     control is exactly as meaningful in a 2-team pool as a full slate.
DEFAULT_SHOWDOWN_N_LINEUPS = DEFAULT_N_LINEUPS
ROW_KEY_COL = "_row_key"


def is_showdown_pool(df: pd.DataFrame) -> bool:
    """Session 13.4 -- detects a Showdown/Single-Game final_projections
    file via the `slate_format` column Session 13.3 stamps on every row
    ("showdown" or "classic"). Mirrors build_projections.py's own
    is_showdown_slate() detection pattern (module docstring decision #0
    there) rather than requiring a separate always-remember-to-set CLI
    flag."""
    return (
        "slate_format" in df.columns
        and bool(len(df))
        and df["slate_format"].astype(str).eq("showdown").any()
    )


def load_showdown_pool(site: str, slate_id: str) -> pd.DataFrame:
    """Loads and validates a Showdown pool via the existing
    load_final_projections() (unchanged), then adds this section's
    `_row_key` (decision #39) and fails loudly (not silently) on any
    schema mismatch -- same "flag, don't silently assume" discipline as
    every other loader in this file."""
    df = load_final_projections(site, slate_id)
    if not is_showdown_pool(df):
        raise SystemExit(
            f"load_showdown_pool: final_projections_{site}_{slate_id}.csv "
            f"has no slate_format='showdown' rows -- this doesn't look like "
            f"a Showdown/Single-Game pool. Use the classic solve path "
            f"instead (omit --format showdown, or let --format auto detect "
            f"it), or re-run build_projections.py against a Showdown salary "
            f"file (Session 13.2/13.3) if one was expected."
        )
    cfg = SITE_CONFIGS[site]["showdown"]
    captain_role = cfg["captain_role_value"]
    flex_role = cfg["flex_role_value"]
    if "roster_role" not in df.columns:
        raise SystemExit(
            f"final_projections_{site}_{slate_id}.csv has slate_format="
            f"'showdown' but no roster_role column -- re-run "
            f"build_projections.py (Session 13.3)."
        )
    known_roles = {captain_role, flex_role}
    unknown = set(df["roster_role"].dropna().unique()) - known_roles
    if unknown:
        raise SystemExit(
            f"final_projections_{site}_{slate_id}.csv has unexpected "
            f"roster_role value(s) {sorted(unknown)} -- expected only "
            f"{sorted(known_roles)}."
        )
    role_counts = df["roster_role"].value_counts()
    n_cpt, n_flex = role_counts.get(captain_role, 0), role_counts.get(flex_role, 0)
    if n_cpt != n_flex:
        raise SystemExit(
            f"final_projections_{site}_{slate_id}.csv has an unbalanced "
            f"Showdown pool: {n_cpt} {captain_role} row(s) vs {n_flex} "
            f"{flex_role} row(s) -- every player should have exactly one "
            f"of each (Session 13.2/13.3 ingest contract)."
        )
    df = df.copy()
    df[ROW_KEY_COL] = df["player_id"].astype(str) + "::" + df["roster_role"].astype(str)
    return df


def compute_thumbs_projection_showdown(players: pd.DataFrame, thumbs_up_ids: set,
                                        thumbs_down_ids: set,
                                        thumbs_up_row_roles: dict = None,
                                        thumbs_down_row_roles: dict = None):
    """Row-keyed counterpart to compute_thumbs_projection() (decisions
    #48-51) -- player_id collides across a Showdown pool's CPT/FLEX rows,
    so this indexes by ROW_KEY_COL instead. A bare id in thumbs_up_ids/
    thumbs_down_ids still applies to BOTH a player's CPT and FLEX row
    (decision #53, unchanged pre-existing convention). thumbs_up_row_roles/
    thumbs_down_row_roles (bug fix, found live Nov 2026 -- see
    parse_thumbs_spec()) let a 'player_id:ROLE' token thumb only that one
    row, e.g. up at FLEX but down at Captain for the same guy -- the same
    row-level override --exclude's excluded_row_roles already has (see
    drop_excluded_rows()). Returns None if no player is flagged, same
    convention as the classic version."""
    thumbs_up_ids = thumbs_up_ids or set()
    thumbs_down_ids = thumbs_down_ids or set()
    thumbs_up_row_roles = thumbs_up_row_roles or {}
    thumbs_down_row_roles = thumbs_down_row_roles or {}
    if not thumbs_up_ids and not thumbs_down_ids and not thumbs_up_row_roles and not thumbs_down_row_roles:
        return None

    all_ids = thumbs_up_ids | thumbs_down_ids | set(thumbs_up_row_roles) | set(thumbs_down_row_roles)
    missing = all_ids - set(players["player_id"])
    if missing:
        print(
            f"NOTE: --thumbs-up/--thumbs-down player_id(s) {sorted(missing)} "
            f"not found in this pool -- ignored.", file=sys.stderr,
        )

    indexed = players.set_index(ROW_KEY_COL)
    adjusted = indexed["final_projection"].copy()
    up_rks = set(indexed.index[indexed["player_id"].isin(thumbs_up_ids)])
    down_rks = set(indexed.index[indexed["player_id"].isin(thumbs_down_ids)])

    # CPT and MVP are the same slot on DK/FD -- same alias set
    # drop_excluded_rows() uses for --exclude's row-role tokens.
    alias = {"CPT": {"CPT", "MVP"}, "MVP": {"CPT", "MVP"}, "FLEX": {"FLEX"}}
    for pid, roles in thumbs_up_row_roles.items():
        wanted = set().union(*(alias.get(r, {r}) for r in roles))
        up_rks |= set(indexed.index[(indexed["player_id"] == pid) & (indexed["roster_role"].isin(wanted))])
    for pid, roles in thumbs_down_row_roles.items():
        wanted = set().union(*(alias.get(r, {r}) for r in roles))
        down_rks |= set(indexed.index[(indexed["player_id"] == pid) & (indexed["roster_role"].isin(wanted))])

    up_rks = list(up_rks)
    down_rks = list(down_rks)
    if up_rks:
        adjusted.loc[up_rks] = adjusted.loc[up_rks] * THUMBS_UP_MULTIPLIER
    if down_rks:
        adjusted.loc[down_rks] = adjusted.loc[down_rks] * THUMBS_DOWN_MULTIPLIER
    print(
        f"Projection adjustment for THIS SOLVE only (decisions #48-49, "
        f"#53) -- the output still reports each player's real projection: "
        f"{len(up_rks)} row(s) boosted "
        f"{THUMBS_UP_MULTIPLIER:.0%}, {len(down_rks)} row(s) reduced to "
        f"{THUMBS_DOWN_MULTIPLIER:.0%} of real projection for solving "
        f"purposes."
    )
    return adjusted


def randomize_showdown_projections(players: pd.DataFrame, randomization_pct: float,
                                    rng: np.random.Generator, mode: str = "pct",
                                    n_lineups: int = 1,
                                    base_override: pd.Series = None) -> pd.Series:
    """Row-keyed counterpart to randomize_projections() (decisions #9-14) --
    that function indexes by player_id, which collides for a Showdown pool
    (2 rows share the same player_id). Identical distribution/clipping/
    sigma-mode logic, indexed by `_row_key` instead. `base_override`
    (Session 16, decisions #48-49) works the same way as the classic
    version -- see that function's docstring."""
    base = (
        base_override.reindex(players[ROW_KEY_COL].values)
        if base_override is not None
        else players.set_index(ROW_KEY_COL)["final_projection"]
    )
    if randomization_pct <= 0:
        return base

    if mode == "sigma":
        if "sigma" not in players.columns:
            raise RuntimeError(
                "randomization_mode='sigma' requires a 'sigma' column in "
                "the pool -- build projections with "
                "build_projections_statline.py --sigma-recalibration "
                "(Session 10.5)."
            )
        sigma_s = players.set_index(ROW_KEY_COL)["sigma"]
        if int((sigma_s > 0).sum()) == 0:
            raise RuntimeError(
                "randomization_mode='sigma' requested but every row has "
                "sigma=0. Use build_projections_statline.py "
                "--sigma-recalibration."
            )
        entry_scale = min(1.0, max(0.0, (n_lineups - 1) /
                                   max(1, DEFAULT_SIGMA_RAND_FULL_LINEUPS - 1)))
        std_dev = sigma_s * (randomization_pct / 100.0) * entry_scale
    else:
        std_dev = base * (randomization_pct / 100.0)

    noisy = rng.normal(loc=base.to_numpy(), scale=std_dev.to_numpy())
    return pd.Series(noisy, index=base.index).clip(lower=0.0)


def solve_showdown_lineup(players: pd.DataFrame, site: str,
                           previous_player_sets: list = None,
                           uniqueness: int = 0,
                           optimization_projection: pd.Series = None,
                           locked_player_ids: set = None,
                           locked_role_map: dict = None,
                           min_salary: int = 0,
                           lam: float = 0.0,
                           max_team_players: dict = None,
                           min_team_players: dict = None,
                           require_cpt_qb: bool = False,
                           cheap_tier_penalty: float = 0.0,
                           cheap_tier_range: tuple = (600, 1000),
                           stack_cap: int = None,
                           stack_cap_penalty: float = 0.0,
                           qb_partner_bonus: float = 0.0,
                           exclude_cpt_positions: set = None,
                           k_cpt_penalty: float = 0.0,
                           heavy_side_cpt_penalty: float = 0.0,
                           exclude_skill_vs_opp_dst: bool = DEFAULT_EXCLUDE_SKILL_VS_OPP_DST) -> pd.DataFrame:
    """Session 13.4 core ILP -- see decisions #39-46 above. `players` must
    already carry `_row_key` (load_showdown_pool()). Returns the selected
    rows (one per filled roster spot -- exactly 1 captain-role row + N
    flex-role rows).

    Postmortem §2/§3 Showdown-construction additions (2026-09-28), from
    142 real DK Showdown contests / 14.9M entries (HANDOFF_showdown_
    lineupstudy_findings_2026-09-28.md, HANDOFF_showdown_construction_
    detail_2026-09-28.md):
    - `require_cpt_qb`: hard constraint. A WR/TE captain with no same-team
      QB in the FLEX is the single worst skill build found (-7.6 to -7.7
      cash pts, 0.60-0.69x return, both contest types, CIs exclude 0).
      Only gates WR/TE captains -- RB/QB captains are untouched.
    - `cheap_tier_penalty` over `cheap_tier_range`: soft. The $600-1k FLEX
      tier underperforms (-1.7 to -2.6 cash pts, ~0.82x return) -- worse
      than a genuine <=$500 punt, which is neutral. Applied per FLEX row
      priced in that band.
    - `stack_cap`/`stack_cap_penalty`: soft. A captain's same-team FLEX
      count beyond `stack_cap` is graded via an excess penalty (QB
      captains specifically do best at 1-2 teammates, not 3-4; deep
      stacks are flat-to-negative for every skill captain in the data).
    - `qb_partner_bonus`: soft reward. A QB captain's RB/TE teammates
      outperform his WR1 as the "primary partner" even controlling for
      projection and salary (Supported in big GPP, Weak-to-Supported in
      SE) -- rewards each same-team RB/TE FLEX only when the captain is a
      QB, never forces it over a genuinely better WR play.
    - `exclude_cpt_positions`: hard. Added 2026-09-28 after a sanity-check
      MME build on a real slate showed 21% of captains landing on K/DST
      with none of the other four levers touching that at all -- Rule 3
      (DST captain: -4.5/-4.0 cash pts, Supported both contest types) was
      documented but never actually enforced. Excludes the named
      positions from the captain role entirely (row-level, not a penalty
      -- matches the same-strength evidence bar as require_cpt_qb).
    - `k_cpt_penalty`: soft. Rule 3's K-captain finding is only Weak
      (-1.8 cash pts, CI touches 0), so it gets a points penalty rather
      than exclude_cpt_positions' hard ban -- an unusually good kicker
      matchup can still win the captain slot.
    - `heavy_side_cpt_penalty`: soft. Added 2026-09-29 (SHOWDOWN_RULES.md
      rule 7, WK3_CONSTRUCTION_RULE_AUDIT.md §2): a flat penalty, applied
      once, when the captain's own team holds 4+ of the lineup's roster
      spots (captain + 3 or more same-team FLEX -- a 4-2 or 5-1 split with
      the captain on the heavy side). 4-2 CPT-heavy is -1.2 to -1.6 cash
      pts (Supported, mild); 5-1 is included so the term can never push
      the solver from 4-2 into a more lopsided 5-1. Shares the exact
      same_team_flex variable with `stack_cap`, so the two stack: at
      stack_cap=2 a CPT-heavy 4-2 already pays one unit of
      stack_cap_penalty before this term is added.
    These are first-pass point-scale conversions of the study's cash-lift
    findings, not a backtested-swept calibration like `lam` -- see the
    showdown_se/showdown_gpp preset comments in optimizer_presets.json.
    """
    cfg = SITE_CONFIGS[site]["showdown"]
    salary_cap = cfg["salary_cap"]
    captain_role = cfg["captain_role_value"]
    flex_role = cfg["flex_role_value"]
    roster_slots = cfg["roster_slots"]
    captain_count = sum(1 for s in roster_slots if s == captain_role)
    flex_count = sum(1 for s in roster_slots if s == flex_role)
    total_slots = len(roster_slots)
    min_per_team = cfg["min_per_team"]

    prob = pulp.LpProblem("dfs_showdown_lineup", pulp.LpMaximize)

    row_keys = players[ROW_KEY_COL].tolist()
    x = {rk: pulp.LpVariable(f"x_{rk}", cat="Binary") for rk in row_keys}

    indexed = players.set_index(ROW_KEY_COL)
    proj = optimization_projection if optimization_projection is not None else indexed["final_projection"]
    salary = indexed["salary"]
    team = indexed["team"]
    role = indexed["roster_role"]
    position = indexed["position"]

    # Bug fix (found via Greg's real-data run, Session 13.4): build_projections.py
    # (the legacy path) leaves a `sigma` column PRESENT but only PARTIALLY
    # populated -- Session 13.1's kicker model writes real sigma values for
    # kicker rows, but skill/DST rows never get a sigma column merged back in
    # (dst_out's sigma is computed then dropped before the final concat --
    # see build_projections.py's `_dst_extra`, never re-merged). The result is
    # a `sigma` column that EXISTS but is NaN for most rows, not absent. PuLP
    # raises "Cannot multiply variables with NaN/inf values" building the
    # objective the moment ANY coefficient is NaN -- this happens regardless
    # of lam's value (0 * NaN is NaN, not 0; there's no short-circuit,
    # this is building a real LP coefficient, not evaluating a Python float).
    # `.fillna(0.0)` is the correct fix, not a workaround: it's the exact
    # same "missing sigma = 0.0" fallback this file already uses when the
    # column is absent entirely (getattr(row, "sigma", 0.0) in
    # assign_showdown_roster_slots) -- a row with no real sigma should
    # never have contributed a variance penalty, present-but-NaN or
    # absent-column should behave identically.
    real_sigma = indexed["sigma"].fillna(0.0) if "sigma" in players.columns else pd.Series(0.0, index=indexed.index)
    var = real_sigma ** 2

    if lam != 0.0:
        if int((real_sigma > 0).sum()) == 0:
            raise RuntimeError(
                f"lam={lam} was requested but every row in this Showdown "
                f"pool has sigma=0. Either use lam=0 (the default) or build "
                f"projections with build_projections_statline.py "
                f"--sigma-recalibration so the pool carries real per-row "
                f"sigma values."
            )

    # Postmortem cheap-tier penalty (2026-09-28): a per-row objective
    # adjustment, not a constraint -- applies only to FLEX-role rows
    # priced inside cheap_tier_range (FLEX price; a CPT row's salary is
    # already the 1.5x-scaled figure, so this correctly only ever
    # touches the FLEX side of the pool).
    flex_role_rows_all = [rk for rk in row_keys if role[rk] == flex_role]
    cheap_lo, cheap_hi = cheap_tier_range
    adj_proj = proj.copy()
    if cheap_tier_penalty:
        for rk in flex_role_rows_all:
            if cheap_lo <= salary[rk] < cheap_hi:
                adj_proj[rk] = adj_proj[rk] - cheap_tier_penalty

    objective_terms = [
        pulp.lpSum(x[rk] * adj_proj[rk] for rk in x)
        - lam * pulp.lpSum(x[rk] * var[rk] for rk in x)
    ]

    prob += pulp.lpSum(x[rk] * salary[rk] for rk in x) <= salary_cap, "salary_cap"
    if min_salary > 0:
        prob += pulp.lpSum(x[rk] * salary[rk] for rk in x) >= min_salary, "min_salary_floor"

    # Decision #39 -- role slot counts + total roster size.
    captain_rows = [rk for rk in row_keys if role[rk] == captain_role]
    flex_rows = [rk for rk in row_keys if role[rk] == flex_role]
    prob += pulp.lpSum(x[rk] for rk in captain_rows) == captain_count, "captain_slot_count"
    prob += pulp.lpSum(x[rk] for rk in flex_rows) == flex_count, "flex_slot_count"
    prob += pulp.lpSum(x[rk] for rk in x) == total_slots, "total_roster_size"

    # Decision #40 -- CPT/FLEX mutual exclusivity per underlying player.
    for player_id, group in players.groupby("player_id"):
        rks = [rk for rk in group[ROW_KEY_COL] if rk in x]
        if len(rks) > 1:
            prob += pulp.lpSum(x[rk] for rk in rks) <= 1, f"mutex_{player_id}"

    # Decision #41 -- minimum 1 player per team.
    for t in players["team"].dropna().unique():
        rks = [rk for rk in row_keys if team[rk] == t]
        if rks:
            prob += pulp.lpSum(x[rk] for rk in rks) >= min_per_team, f"min_per_team_{t}"

    # Skill player vs. opposing DST (Session 17 decision #56's
    # add_skill_vs_opp_dst_constraints(), extended to Showdown 2026-09-30
    # -- see SHOWDOWN_RULES.md/WK3 postmortem: the UI's own checkbox for
    # this was silently a no-op on Showdown builds until now, since this
    # code path never called it despite being wired up front for exactly
    # this purpose (see the DEFAULT_EXCLUDE_SKILL_VS_OPP_DST comment
    # block above add_skill_vs_opp_dst_constraints()). Row-key aware,
    # unlike that function, since a Showdown pool carries two rows
    # (CPT/FLEX) per player -- forbids ANY row of a DST plus ANY row of a
    # skill player on that DST's opponent from being selected together.
    if exclude_skill_vs_opp_dst:
        opponent = indexed["opponent"]
        dst_rks = [rk for rk in row_keys if position[rk] in DEFENSE_POSITION_LABELS]
        for dst_rk in dst_rks:
            opp_team = opponent[dst_rk]
            if not opp_team or opp_team == "BYE_OR_UNKNOWN":
                continue
            skill_rks = [
                rk for rk in row_keys
                if team[rk] == opp_team and position[rk] not in DEFENSE_POSITION_LABELS
            ]
            for skill_rk in skill_rks:
                prob += (
                    x[dst_rk] + x[skill_rk] <= 1,
                    f"no_skill_vs_opp_dst_{dst_rk}_{skill_rk}",
                )

    # Decision #43 -- locks (either role).
    locked_player_ids = locked_player_ids or set()
    known_pids = set(players["player_id"])
    missing_locks = locked_player_ids - known_pids
    if missing_locks:
        raise RuntimeError(
            f"Cannot lock player_id(s) {sorted(missing_locks)} -- not "
            f"present in this solve's candidate pool."
        )
    # Bug fix (found live, Sep 2026, see parse_lock_spec()): a locked
    # player with a requested role pins that EXACT row, instead of
    # letting the solver freely pick between his Captain/MVP row and his
    # FLEX row as long as one of the two is selected.
    locked_role_map = locked_role_map or {}
    for locked_pid in locked_player_ids:
        rks = [rk for rk in players.loc[players["player_id"] == locked_pid, ROW_KEY_COL] if rk in x]
        requested_role = locked_role_map.get(locked_pid)
        if requested_role:
            role_aliases = {"CAPTAIN": captain_role, "CPT": captain_role, "MVP": captain_role, "FLEX": flex_role}
            resolved_role = role_aliases.get(requested_role, requested_role)
            if resolved_role not in (captain_role, flex_role):
                raise RuntimeError(
                    f"Cannot lock player_id {locked_pid} into role "
                    f"{requested_role!r} -- valid roles on this site's "
                    f"Showdown pool are {captain_role!r} (captain/MVP) "
                    f"and {flex_role!r}."
                )
            matching_rks = [rk for rk in rks if role[rk] == resolved_role]
            if not matching_rks:
                raise RuntimeError(
                    f"Cannot lock player_id {locked_pid} into role "
                    f"{resolved_role!r} -- no such row for this player "
                    f"exists in the current candidate pool (already "
                    f"excluded, or an invalid player_id)."
                )
            prob += pulp.lpSum(x[rk] for rk in matching_rks) == 1, f"locked_{locked_pid}_{resolved_role}"
        else:
            prob += pulp.lpSum(x[rk] for rk in rks) == 1, f"locked_{locked_pid}"

    # Decision #44 -- uniqueness vs. previous lineups, counted by player,
    # not row/role. `previous_player_sets` is a list of sets of player_id
    # (NOT row_key) -- see build_multi_showdown_lineup().
    if previous_player_sets:
        for i, prev_pids in enumerate(previous_player_sets):
            relevant_pids = [p for p in prev_pids if p in known_pids and p not in locked_player_ids]
            if not relevant_pids:
                continue
            relevant_rks = [
                rk for p in relevant_pids
                for rk in players.loc[players["player_id"] == p, ROW_KEY_COL]
                if rk in x
            ]
            prob += (
                pulp.lpSum(x[rk] for rk in relevant_rks) <= len(relevant_pids) - uniqueness,
                f"uniqueness_vs_lineup_{i}",
            )

    # Decision #46 -- team exposure caps (max_game_players is rejected for
    # Showdown up front in main(), decision #45 -- never reaches here).
    if max_team_players:
        for t, cap in max_team_players.items():
            rks = [rk for rk in row_keys if team[rk] == t]
            if rks:
                prob += pulp.lpSum(x[rk] for rk in rks) <= cap, f"max_team_{t}"

    # Decision #47 (this session's addendum, user-requested) -- MINIMUM
    # team count, the mirror of decision #46's maximum. This is the
    # "one-sided lineup" lever the user actually wanted in place of full
    # stacking (decision #45): "force 4/5/6 players from the same team"
    # is exactly `--min-team-players TEAM:N`. Reuses decision #41's
    # min-1-per-team mechanism (a plain `>= N` sum constraint) rather than
    # introducing a new constraint type -- min_per_team=1 is just this
    # same mechanism's default floor for every team; a user-supplied
    # min_team_players entry overrides that floor to something higher for
    # the specific team(s) named. Structural feasibility (can this team's
    # floor and the other team's own min_per_team floor both fit in
    # total_slots?) is pre-checked in main() before the solver ever runs
    # (same "fail loud, with a specific reason, before wasting a solve"
    # discipline as decision #21/#24 in the classic path), so an
    # impossible combination surfaces clearly rather than as an opaque
    # solver infeasibility.
    if min_team_players:
        for t, floor in min_team_players.items():
            rks = [rk for rk in row_keys if team[rk] == t]
            if rks:
                prob += pulp.lpSum(x[rk] for rk in rks) >= floor, f"min_team_{t}"

    # Postmortem construction rules (2026-09-28), see the docstring above.
    # `require_cpt_qb` is a hard constraint; `stack_cap`/`qb_partner_bonus`
    # are gated on which of the pool's exactly-2 teams the selected
    # captain is on (cfg["n_teams"] is always 2 for Showdown -- asserted,
    # not assumed, since the gating math below only holds for 2 teams).
    if require_cpt_qb:
        # Decision: only gates a WR/TE captain (the Supported finding).
        # RB/QB captains are untouched -- there was no comparable penalty
        # for them in the data.
        teams_with_qb = set(team[rk] for rk in flex_rows if position[rk] == "QB")
        for c_rk in captain_rows:
            if position[c_rk] not in ("WR", "TE"):
                continue
            c_team = team[c_rk]
            qb_flex_rks = [
                rk for rk in flex_rows
                if team[rk] == c_team and position[rk] == "QB"
            ]
            if c_team not in teams_with_qb:
                # No QB anywhere in this pool for this team (bye/DST-only
                # edge case) -- this captain can never satisfy the rule,
                # so exclude him outright rather than leaving a silently
                # unsatisfiable per-row constraint.
                prob += x[c_rk] == 0, f"require_cpt_qb_noqb_{c_rk}"
            else:
                prob += x[c_rk] <= pulp.lpSum(x[rk] for rk in qb_flex_rks), f"require_cpt_qb_{c_rk}"

    if exclude_cpt_positions:
        for c_rk in captain_rows:
            if position[c_rk] in exclude_cpt_positions:
                prob += x[c_rk] == 0, f"exclude_cpt_position_{c_rk}"

    if k_cpt_penalty:
        for c_rk in captain_rows:
            if position[c_rk] == "K":
                objective_terms.append(-k_cpt_penalty * x[c_rk])

    if stack_cap is not None or qb_partner_bonus or heavy_side_cpt_penalty:
        teams_present = sorted(t for t in players["team"].dropna().unique())
        if len(teams_present) != 2:
            print(
                f"WARNING: Showdown stack_cap/qb_partner_bonus/"
                f"heavy_side_cpt_penalty skipped -- "
                f"expected exactly 2 teams in the pool, found "
                f"{teams_present}.", file=sys.stderr,
            )
        else:
            team_a, team_b = teams_present
            flex_a = [rk for rk in flex_rows if team[rk] == team_a]
            flex_b = [rk for rk in flex_rows if team[rk] == team_b]
            cpt_a_rows = [rk for rk in captain_rows if team[rk] == team_a]
            cpt_b_rows = [rk for rk in captain_rows if team[rk] == team_b]
            cpt_a_var = pulp.lpSum(x[rk] for rk in cpt_a_rows)
            cpt_b_var = pulp.lpSum(x[rk] for rk in cpt_b_rows)
            big_m = flex_count

            use_stack_cap = stack_cap is not None and stack_cap_penalty
            if use_stack_cap or heavy_side_cpt_penalty:
                flex_a_count = pulp.lpSum(x[rk] for rk in flex_a)
                flex_b_count = pulp.lpSum(x[rk] for rk in flex_b)
                same_team_flex = pulp.LpVariable(
                    "same_team_flex_count", lowBound=0, upBound=flex_count
                )
                # Pinned both directions (not just a one-sided reward
                # bound) so this variable is exact regardless of what
                # else is in the objective.
                prob += same_team_flex <= flex_a_count + big_m * (1 - cpt_a_var), "stc_upperA"
                prob += same_team_flex <= flex_b_count + big_m * (1 - cpt_b_var), "stc_upperB"
                prob += same_team_flex >= flex_a_count - big_m * (1 - cpt_a_var), "stc_lowerA"
                prob += same_team_flex >= flex_b_count - big_m * (1 - cpt_b_var), "stc_lowerB"

            if use_stack_cap:
                stack_excess = pulp.LpVariable("stack_excess", lowBound=0)
                prob += stack_excess >= same_team_flex - stack_cap, "stack_excess_def"
                objective_terms.append(-stack_cap_penalty * stack_excess)

            if heavy_side_cpt_penalty:
                # Rule 7 (2026-09-29): captain's team holds 4+ roster
                # spots <=> same_team_flex >= 3. heavy_side is a binary
                # forced to 1 whenever same_team_flex >= 3 (the solver,
                # maximizing, keeps it at 0 otherwise since it only ever
                # costs points). Threshold is DK-derived (6-slot roster,
                # 4-2/5-1); on a 5-slot FD pool it fires on 4-1 only.
                heavy_flex_min = 3
                heavy_side = pulp.LpVariable("cpt_heavy_side", cat="Binary")
                prob += (
                    same_team_flex - (heavy_flex_min - 1)
                    <= (flex_count - (heavy_flex_min - 1)) * heavy_side,
                    "cpt_heavy_side_def",
                )
                objective_terms.append(-heavy_side_cpt_penalty * heavy_side)

            if qb_partner_bonus:
                rbte_a = [rk for rk in flex_a if position[rk] in ("RB", "TE")]
                rbte_b = [rk for rk in flex_b if position[rk] in ("RB", "TE")]
                rbte_a_count = pulp.lpSum(x[rk] for rk in rbte_a)
                rbte_b_count = pulp.lpSum(x[rk] for rk in rbte_b)
                cpt_a_qb_var = pulp.lpSum(
                    x[rk] for rk in cpt_a_rows if position[rk] == "QB"
                )
                cpt_b_qb_var = pulp.lpSum(
                    x[rk] for rk in cpt_b_rows if position[rk] == "QB"
                )
                # Pure reward term -- only needs upper bounds, since the
                # solver maximizes it and will naturally saturate to the
                # tightest applicable bound (0 when neither captain is a
                # QB, else that QB's own-team RB/TE FLEX count).
                qb_partner_pool = pulp.LpVariable(
                    "qb_partner_pool", lowBound=0, upBound=flex_count
                )
                prob += qb_partner_pool <= rbte_a_count + big_m * (1 - cpt_a_qb_var), "qbp_upperA"
                prob += qb_partner_pool <= rbte_b_count + big_m * (1 - cpt_b_qb_var), "qbp_upperB"
                prob += qb_partner_pool <= big_m * (cpt_a_qb_var + cpt_b_qb_var), "qbp_gate"
                objective_terms.append(qb_partner_bonus * qb_partner_pool)

    prob += pulp.lpSum(objective_terms), "mean_variance_objective"

    status = prob.solve(pulp.PULP_CBC_CMD(msg=False))
    if pulp.LpStatus[status] != "Optimal":
        raise RuntimeError(
            f"Solver did not find an optimal solution for this Showdown "
            f"lineup (status: {pulp.LpStatus[status]}). Check salary cap, "
            f"the min-1-per-team requirement, and lock/exposure settings."
        )

    selected_keys = [rk for rk in x if x[rk].value() is not None and x[rk].value() > 0.5]
    return players[players[ROW_KEY_COL].isin(selected_keys)].copy()


def assign_showdown_roster_slots(selected: pd.DataFrame, site: str) -> pd.DataFrame:
    """Cosmetic post-solve labeling, mirroring assign_roster_slots()'s
    pattern: the captain-role row gets its site's own label (CPT/MVP), and
    FLEX rows are numbered FLEX1..FLEXN by descending projection (arbitrary
    deterministic tie-break, same as classic -- doesn't affect optimality,
    already solved). `roster_role` is carried through into the output
    (unlike classic's `assign_roster_slots()`, which has no equivalent
    column to carry) -- pivot_finder.py's Session 13.4 fix needs it to
    join a Showdown cash lineup back to its pool row unambiguously (a
    player has 2 pool rows in Showdown; player_name/position/team alone no
    longer uniquely identifies one)."""
    cfg = SITE_CONFIGS[site]["showdown"]
    captain_role = cfg["captain_role_value"]
    flex_role = cfg["flex_role_value"]

    captain_rows = selected[selected["roster_role"] == captain_role]
    flex_rows = selected[selected["roster_role"] == flex_role].sort_values(
        "final_projection", ascending=False
    )

    rows = [(captain_role, row) for row in captain_rows.itertuples()]
    rows += [
        (f"{flex_role}{i}", row)
        for i, row in enumerate(flex_rows.itertuples(), start=1)
    ]

    out = pd.DataFrame([
        {
            "roster_slot": label,
            "player_id": row.player_id,
            "player_name": row.player_name,
            "position": row.position,
            "team": row.team,
            "roster_role": row.roster_role,
            "salary": row.salary,
            "projection": row.final_projection,
            "value": round(row.final_projection / (row.salary / 1000), 2) if row.salary else 0.0,
            "opponent": row.opponent,
            "site_player_id": _clean_site_id(getattr(row, "site_player_id", None)),
            "sigma": float(getattr(row, "sigma", 0.0) or 0.0),
            "sigma_source": getattr(row, "sigma_source", "") or "",
        }
        for label, row in rows
    ])
    return out


def validate_showdown_lineup(lineup: pd.DataFrame, site: str):
    """Session 13.4's counterpart to validate_lineup() -- an automated
    structural assertion, not eyeballing, matching this file's standing
    "guarantee, not eyeballing" discipline. Directly answers the roadmap
    card's first Showdown validation checkbox."""
    cfg = SITE_CONFIGS[site]["showdown"]
    salary_cap = cfg["salary_cap"]
    roster_slots = cfg["roster_slots"]
    captain_role = cfg["captain_role_value"]
    flex_role = cfg["flex_role_value"]
    min_per_team = cfg["min_per_team"]

    total_salary = lineup["salary"].sum()
    assert total_salary <= salary_cap, (
        f"VALIDATION FAILED: Showdown lineup salary {total_salary} exceeds cap {salary_cap}"
    )
    assert len(lineup) == len(roster_slots), (
        f"VALIDATION FAILED: Showdown lineup has {len(lineup)} players, roster needs {len(roster_slots)}"
    )
    n_captain = int((lineup["roster_role"] == captain_role).sum())
    n_flex = int((lineup["roster_role"] == flex_role).sum())
    expected_captain = sum(1 for s in roster_slots if s == captain_role)
    expected_flex = sum(1 for s in roster_slots if s == flex_role)
    assert n_captain == expected_captain, (
        f"VALIDATION FAILED: {n_captain} {captain_role} slot(s) filled, need exactly {expected_captain}"
    )
    assert n_flex == expected_flex, (
        f"VALIDATION FAILED: {n_flex} {flex_role} slot(s) filled, need exactly {expected_flex}"
    )
    assert lineup["player_id"].is_unique, (
        "VALIDATION FAILED: the same underlying player was selected in more "
        "than one roster slot (decision #40's CPT/FLEX mutual exclusivity "
        "was violated)"
    )
    n_teams_in_lineup = lineup["team"].nunique()
    assert n_teams_in_lineup == cfg["n_teams"], (
        f"VALIDATION FAILED: lineup has players from {n_teams_in_lineup} "
        f"team(s), need exactly {cfg['n_teams']}"
    )
    team_counts = lineup["team"].value_counts()
    assert (team_counts >= min_per_team).all(), (
        f"VALIDATION FAILED: a team has fewer than {min_per_team} player(s) "
        f"in lineup (decision #41): {team_counts.to_dict()}"
    )


def validate_min_team_players_feasibility(site: str, min_team_players: dict):
    """Decision #47's structural pre-check -- same "fail loud, before
    wasting a solve" discipline as classic's validate_lock_feasibility()/
    validate_exposure_cap_feasibility(). Two failure modes:
    1. A single team's floor exceeds what's structurally possible (total
       slots minus the OTHER team's own required min_per_team floor).
    2. Floors for both teams in a 2-team pool sum to more than total_slots
       (can't have >= 4 from team A AND >= 4 from team B in a 6-slot
       lineup)."""
    if not min_team_players:
        return
    cfg = SITE_CONFIGS[site]["showdown"]
    total_slots = len(cfg["roster_slots"])
    min_per_team = cfg["min_per_team"]

    for t, floor in min_team_players.items():
        max_possible_one_sided = total_slots - min_per_team
        if floor > max_possible_one_sided:
            raise SystemExit(
                f"--min-team-players {t}:{floor} is impossible -- a "
                f"{total_slots}-slot Showdown lineup must leave at least "
                f"{min_per_team} slot(s) for the other team (decision #41), "
                f"so {t} can have at most {max_possible_one_sided}."
            )

    if len(min_team_players) > 1 and sum(min_team_players.values()) > total_slots:
        raise SystemExit(
            f"--min-team-players floors {min_team_players} sum to more than "
            f"the {total_slots} total roster slots -- cannot satisfy both "
            f"at once."
        )


def drop_excluded_rows(players: pd.DataFrame, excluded_row_roles: dict) -> pd.DataFrame:
    """Drop individual (player_id, roster_role) rows named by --exclude
    'pid:ROLE' tokens (see parse_exclude_spec). CPT and MVP are the same slot
    on DK/FD, so either spelling matches the pool's captain role."""
    if not excluded_row_roles:
        return players
    alias = {"CPT": {"CPT", "MVP"}, "MVP": {"CPT", "MVP"}, "FLEX": {"FLEX"}}
    drop = pd.Series(False, index=players.index)
    for pid, roles in excluded_row_roles.items():
        wanted = set().union(*(alias.get(r, {r}) for r in roles))
        drop |= (players["player_id"] == pid) & players["roster_role"].isin(wanted)
    if not drop.any():
        print(f"NOTE: --exclude role token(s) {sorted(excluded_row_roles)} matched no pool row -- ignored.",
              file=sys.stderr)
    return players[~drop].copy()


def build_single_showdown_lineup(site: str, slate_id: str,
                                  randomization_pct: float = DEFAULT_RANDOMIZATION_PCT,
                                  rng: np.random.Generator = None,
                                  randomization_mode: str = "pct",
                                  lam: float = 0.0,
                                  locked_player_ids: set = None,
                                  locked_role_map: dict = None,
                                  excluded_player_ids: set = None,
                                  min_salary: int = 0,
                                  min_projection: float = 0.0,
                                  max_team_players: dict = None,
                                  min_team_players: dict = None,
                                  participation_floors: dict = None,
                                  thumbs_up_ids: set = None,
                                  thumbs_down_ids: set = None,
                                  thumbs_up_row_roles: dict = None,
                                  thumbs_down_row_roles: dict = None,
                                  excluded_row_roles: dict = None,
                                  require_cpt_qb: bool = False,
                                  cheap_tier_penalty: float = 0.0,
                                  cheap_tier_range: tuple = (600, 1000),
                                  stack_cap: int = None,
                                  stack_cap_penalty: float = 0.0,
                                  qb_partner_bonus: float = 0.0,
                                  exclude_cpt_positions: set = None,
                                  k_cpt_penalty: float = 0.0,
                                  heavy_side_cpt_penalty: float = 0.0,
                                  exclude_skill_vs_opp_dst: bool = DEFAULT_EXCLUDE_SKILL_VS_OPP_DST) -> pd.DataFrame:
    players = load_showdown_pool(site, slate_id)
    validate_min_team_players_feasibility(site, min_team_players)
    locked_player_ids = locked_player_ids or set()
    excluded_player_ids = excluded_player_ids or set()

    if excluded_player_ids:
        missing_excl = excluded_player_ids - set(players["player_id"])
        if missing_excl:
            print(
                f"NOTE: --exclude player_id(s) {sorted(missing_excl)} not "
                f"found in this pool -- ignored.", file=sys.stderr,
            )
        players = players[~players["player_id"].isin(excluded_player_ids)].copy()
    players = drop_excluded_rows(players, excluded_row_roles)

    # WK8 postmortem Item B (2026-11-02) -- --min-projection was rejected
    # outright for Showdown pools (decision #45 scoped the Session 13.4
    # work to the core ILP only); it's wired through here the same way
    # classic's build_single_lineup() does it (decision #34), applied per
    # row (CPT/FLEX) since a Showdown pool carries two rows per player.
    if min_projection > 0:
        below_floor = players[
            (players["final_projection"] < min_projection)
            & (~players["player_id"].isin(locked_player_ids))
        ]
        if len(below_floor):
            print(
                f"Pool filter: excluding {len(below_floor)} row(s) below "
                f"--min-projection {min_projection}: "
                f"{sorted(below_floor['player_name'].tolist())}",
                file=sys.stderr,
            )
        players = players[
            (players["final_projection"] >= min_projection)
            | (players["player_id"].isin(locked_player_ids))
        ].copy()

    # Bug fix (found live, Sep 2026) -- see main()'s participation_floors
    # comment above. Same filter, same lock exemption, classic already
    # applies at this exact point (after --exclude, before the solve).
    players = apply_participation_floor(players, participation_floors or {}, locked_player_ids)

    # Session 16 (decisions #48-49, #53); row-role args added Nov 2026 bug fix.
    thumbs_projection = compute_thumbs_projection_showdown(
        players, thumbs_up_ids, thumbs_down_ids, thumbs_up_row_roles, thumbs_down_row_roles)

    optimization_projection = None
    if randomization_pct > 0:
        rng = rng if rng is not None else np.random.default_rng()
        optimization_projection = randomize_showdown_projections(
            players, randomization_pct, rng, mode=randomization_mode, n_lineups=1,
            base_override=thumbs_projection,
        )
    elif thumbs_projection is not None:
        optimization_projection = thumbs_projection

    selected = solve_showdown_lineup(
        players, site,
        optimization_projection=optimization_projection,
        locked_player_ids=locked_player_ids,
        locked_role_map=locked_role_map,
        min_salary=min_salary, lam=lam,
        max_team_players=max_team_players,
        min_team_players=min_team_players,
        require_cpt_qb=require_cpt_qb,
        cheap_tier_penalty=cheap_tier_penalty,
        cheap_tier_range=cheap_tier_range,
        stack_cap=stack_cap,
        stack_cap_penalty=stack_cap_penalty,
        qb_partner_bonus=qb_partner_bonus,
        exclude_cpt_positions=exclude_cpt_positions,
        k_cpt_penalty=k_cpt_penalty,
        heavy_side_cpt_penalty=heavy_side_cpt_penalty,
        exclude_skill_vs_opp_dst=exclude_skill_vs_opp_dst,
    )
    if locked_player_ids:
        missing = locked_player_ids - set(selected["player_id"])
        assert not missing, (
            f"LOCK VALIDATION FAILED: player_id(s) {sorted(missing)} "
            f"requested locked but not present in the solved lineup"
        )

    lineup = assign_showdown_roster_slots(selected, site)
    lineup.attrs["sigma_total"] = round(float(lineup["sigma"].sum()), 4)
    validate_showdown_lineup(lineup, site)

    zero_proj_selected = lineup[lineup["projection"] == 0.0]
    if len(zero_proj_selected):
        print(
            f"WARNING: {len(zero_proj_selected)} zero-projection player(s) "
            f"selected ({', '.join(zero_proj_selected['player_name'])}) -- "
            f"same decision #4 concern as classic: investigate before "
            f"trusting this lineup.", file=sys.stderr,
        )

    return lineup


def build_multi_showdown_lineup(site: str, slate_id: str,
                                 n_lineups: int = DEFAULT_SHOWDOWN_N_LINEUPS,
                                 max_exposure_pct: float = DEFAULT_MAX_EXPOSURE_PCT,
                                 uniqueness: int = DEFAULT_UNIQUENESS,
                                 randomization_pct: float = DEFAULT_RANDOMIZATION_PCT,
                                 randomization_mode: str = "pct",
                                 seed: int = None,
                                 lam: float = 0.0,
                                 locked_player_ids: set = None,
                                 locked_role_map: dict = None,
                                 excluded_player_ids: set = None,
                                 min_salary: int = 0,
                                 min_projection: float = 0.0,
                                 max_team_players: dict = None,
                                 min_team_players: dict = None,
                                 participation_floors: dict = None,
                                 thumbs_up_ids: set = None,
                                 thumbs_down_ids: set = None,
                                 thumbs_up_row_roles: dict = None,
                                 thumbs_down_row_roles: dict = None,
                                 player_exposure: dict = None,
                                 excluded_row_roles: dict = None,
                                 require_cpt_qb: bool = False,
                                 cheap_tier_penalty: float = 0.0,
                                 cheap_tier_range: tuple = (600, 1000),
                                 stack_cap: int = None,
                                 stack_cap_penalty: float = 0.0,
                                 qb_partner_bonus: float = 0.0,
                                 exclude_cpt_positions: set = None,
                                 k_cpt_penalty: float = 0.0,
                                 heavy_side_cpt_penalty: float = 0.0,
                                 exclude_skill_vs_opp_dst: bool = DEFAULT_EXCLUDE_SKILL_VS_OPP_DST,
                                 anchor_first_lineup: bool = True) -> tuple:
    """Showdown counterpart to build_multi_lineup() -- same exposure-cap /
    uniqueness-relaxation loop (decisions #5-7), no stacking rotation
    (decision #45 -- not supported for Showdown this session). Session 16
    params (thumbs_up_ids/thumbs_down_ids/player_exposure) mirror
    build_multi_lineup()'s own -- see that function's docstring and
    decisions #48-55 above."""
    players_all = load_showdown_pool(site, slate_id)
    validate_min_team_players_feasibility(site, min_team_players)

    rng = np.random.default_rng(seed) if randomization_pct > 0 else None
    locked_player_ids = locked_player_ids or set()
    excluded_player_ids = excluded_player_ids or set()
    if excluded_player_ids:
        missing_excl = excluded_player_ids - set(players_all["player_id"])
        if missing_excl:
            print(
                f"NOTE: --exclude player_id(s) {sorted(missing_excl)} not "
                f"found in this pool -- ignored.", file=sys.stderr,
            )
        players_all = players_all[~players_all["player_id"].isin(excluded_player_ids)].copy()
    players_all = drop_excluded_rows(players_all, excluded_row_roles)

    # WK8 postmortem Item B (2026-11-02) -- see build_single_showdown_
    # lineup()'s matching comment: --min-projection is now wired through
    # for Showdown, applied per row (CPT/FLEX), same as classic (decision
    # #34).
    if min_projection > 0:
        below_floor = players_all[
            (players_all["final_projection"] < min_projection)
            & (~players_all["player_id"].isin(locked_player_ids))
        ]
        if len(below_floor):
            print(
                f"Pool filter: excluding {len(below_floor)} row(s) below "
                f"--min-projection {min_projection}: "
                f"{sorted(below_floor['player_name'].tolist())}",
                file=sys.stderr,
            )
        players_all = players_all[
            (players_all["final_projection"] >= min_projection)
            | (players_all["player_id"].isin(locked_player_ids))
        ].copy()

    # Bug fix (found live, Sep 2026) -- see main()'s participation_floors
    # comment above. Same filter, same lock exemption, classic already
    # applies at this exact point (after --exclude, before exposure-cap
    # feasibility validation and the solve loop).
    players_all = apply_participation_floor(players_all, participation_floors or {}, locked_player_ids)

    # Session 16 side-effect, worth flagging explicitly: build_multi_
    # showdown_lineup() never called validate_exposure_cap_feasibility()
    # before this session -- a locked player who already busts
    # --max-team-players on a Showdown slate previously only surfaced as
    # an opaque solver infeasibility. Needed here regardless for the new
    # --player-exposure checks (decisions #54-55), and extending it to the
    # pre-existing --max-team-players/lock conflict too is a pure
    # improvement (same upfront, specific error classic already had) --
    # not a behavior change for any build that doesn't hit that conflict.
    validate_exposure_cap_feasibility(
        players_all, locked_player_ids,
        max_team_players=max_team_players, player_exposure=player_exposure,
    )

    # Session 16 (decisions #52-55) -- per-player cap dict, same shape and
    # same fallback-to-shared-default as build_multi_lineup() above. A
    # showdown player_id is shared by his CPT and FLEX rows (decision #53)
    # so one cap here already covers both roles, unchanged pre-existing
    # behavior.
    player_exposure = player_exposure or {}
    exposure_cap_by_pid = {
        pid: max(1, math.floor(player_exposure.get(pid, max_exposure_pct) * n_lineups))
        for pid in players_all["player_id"].unique()
    }
    exposure_count = {pid: 0 for pid in players_all["player_id"].unique()}
    previous_player_sets = []
    all_lineup_frames = []
    current_uniqueness = uniqueness
    n_generated = 0

    # Session 16 (decisions #48-49, #53); row-role args added Nov 2026 bug fix.
    thumbs_projection = compute_thumbs_projection_showdown(
        players_all, thumbs_up_ids, thumbs_down_ids, thumbs_up_row_roles, thumbs_down_row_roles)

    while n_generated < n_lineups:
        locked_out = {
            pid for pid, cnt in exposure_count.items()
            if cnt >= exposure_cap_by_pid[pid] and pid not in locked_player_ids
        }
        pool = players_all[~players_all["player_id"].isin(locked_out)]

        # F2 (2026-11-18): anchor lineup #1 on the unperturbed objective.
        optimization_projection = None
        if randomization_pct > 0 and not (anchor_first_lineup and n_generated == 0):
            optimization_projection = randomize_showdown_projections(
                pool, randomization_pct, rng, mode=randomization_mode, n_lineups=n_lineups,
                base_override=thumbs_projection,
            )
        elif thumbs_projection is not None:
            optimization_projection = thumbs_projection

        try:
            selected = solve_showdown_lineup(
                pool, site,
                previous_player_sets=previous_player_sets,
                uniqueness=current_uniqueness,
                optimization_projection=optimization_projection,
                locked_player_ids=locked_player_ids,
                locked_role_map=locked_role_map,
                min_salary=min_salary, lam=lam,
                max_team_players=max_team_players,
                min_team_players=min_team_players,
                require_cpt_qb=require_cpt_qb,
                cheap_tier_penalty=cheap_tier_penalty,
                cheap_tier_range=cheap_tier_range,
                stack_cap=stack_cap,
                stack_cap_penalty=stack_cap_penalty,
                qb_partner_bonus=qb_partner_bonus,
                exclude_cpt_positions=exclude_cpt_positions,
                k_cpt_penalty=k_cpt_penalty,
                heavy_side_cpt_penalty=heavy_side_cpt_penalty,
                exclude_skill_vs_opp_dst=exclude_skill_vs_opp_dst,
            )
        except RuntimeError as e:
            if current_uniqueness > 0:
                print(
                    f"WARNING: Showdown lineup {n_generated + 1}/{n_lineups} "
                    f"infeasible with uniqueness={current_uniqueness} (pool "
                    f"too thin -- last reason: {e}). Relaxing to "
                    f"{current_uniqueness - 1} and retrying.", file=sys.stderr,
                )
                current_uniqueness -= 1
                continue
            print(
                f"WARNING: stopping early at {n_generated} of {n_lineups} "
                f"requested Showdown lineups -- no further legal lineup "
                f"exists even with uniqueness fully relaxed to 0. Last "
                f"reason: {e}", file=sys.stderr,
            )
            break

        if locked_player_ids:
            missing = locked_player_ids - set(selected["player_id"])
            assert not missing, (
                f"LOCK VALIDATION FAILED: player_id(s) {sorted(missing)} "
                f"requested locked but not present in lineup {n_generated + 1}"
            )
        lineup = assign_showdown_roster_slots(selected, site)
        lineup.attrs["sigma_total"] = round(float(lineup["sigma"].sum()), 4)
        validate_showdown_lineup(lineup, site)
        lineup.insert(0, "lineup_id", n_generated + 1)
        all_lineup_frames.append(lineup)

        for pid in selected["player_id"]:
            exposure_count[pid] += 1
        previous_player_sets.append(set(selected["player_id"]))
        n_generated += 1
        current_uniqueness = uniqueness

    if not all_lineup_frames:
        raise RuntimeError(
            "No Showdown lineups could be generated at all -- check pool "
            "size vs. the 6/5-slot roster + min-1-per-team requirement, "
            "exposure_cap, and lock settings."
        )

    all_lineups = pd.concat(all_lineup_frames, ignore_index=True)
    all_lineups = _rank_lineups_by_projection(all_lineups)
    return all_lineups, exposure_count, n_generated


PRESETS_PATH = REPO_ROOT / "data" / "optimizer_presets.json"


def _rank_lineups_by_projection(lineups):
    """Renumber lineup_id 1..N by total projection, best first (ties keep build order).

    WK3 postmortem S4: the lineup replay found the pool's top-projected lineup beats the pool average by 2-10 pts,
    so a batch is written best-first and the UI shows lineup 1 as the top pick. Pure renumbering/reordering: rows,
    exposure and every other column are untouched. Off: env DFS_RANK_LINEUPS=0.
    """
    import os
    if os.environ.get("DFS_RANK_LINEUPS", "1").strip().lower() in ("0", "false", "off", "no"):
        return lineups
    try:
        if lineups.empty or "lineup_id" not in lineups.columns or "projection" not in lineups.columns:
            return lineups
        tot = lineups.groupby("lineup_id", sort=False)["projection"].sum().reset_index()
        tot["_b"] = range(len(tot))
        tot = tot.sort_values(["projection", "_b"], ascending=[False, True])
        new_id = {old: i + 1 for i, old in enumerate(tot["lineup_id"])}
        out = lineups.copy()
        out["lineup_id"] = out["lineup_id"].map(new_id)
        return out.sort_values("lineup_id", kind="stable").reset_index(drop=True)
    except Exception as exc:  # noqa: BLE001 -- ranking must never break a build
        print(f"WARNING: lineup ranking skipped ({type(exc).__name__}: {exc}).", file=sys.stderr)
        return lineups


def _rank_lineups_by_proj_own(lineups, players_all, w=None):
    """Re-rank lineup_id 1..N (classic only) by z(sum projection) + w*z(sum log(own+0.5)),
    best first, on top of _rank_lineups_by_projection's pure-projection order.

    WK4 postmortem items 12/15/the 2026-10-07 lineup-sum re-check: production ownership-v2
    summed per lineup carries real held-out signal on history (partial corr +.032 to +.111,
    log-sum beats plain sum), and on a Wk4 re-check with the live preset it's directionally
    real but noisy at the single-pick level (combined Wk1-4: +.14 top-1 pct, CI crosses 0;
    steadier on a top-3/5 average, +.02 to +.07). Owner's call 2026-10-07: turned this ON by
    default at the history-picked weight (0.75). Reverted 2026-10-10: the literal ship bar
    (positive on both projection arms, held-out history) was never actually met -- arm "old"
    is -.019 -- and the +.14 headline number was mostly one slate (wk2_main); the real size is
    +.02 to +.04. The owner's actual goal for lineup_id order is "sortable by projection, since
    higher projection correlates with cashing," and the ownership signal is weakest exactly at
    the top of the pool where SE3max picks from (log-sum drops from +.111 across the whole pool
    to +.057 in the top 30). Default is OFF again: env DFS_RANK_OWN_W=0. Re-test after each new
    week (see analysis/lineup_own_signal/). Missing/NaN ownership is treated as 0.
    """
    import os
    w = float(os.environ.get("DFS_RANK_OWN_W", "0") or 0) if w is None else w
    if not w:
        return lineups
    try:
        if lineups.empty or "lineup_id" not in lineups.columns or "projection" not in lineups.columns:
            return lineups
        if players_all is None or "estimated_ownership_pct" not in players_all.columns:
            return lineups
        own_map = players_all.set_index("player_id")["estimated_ownership_pct"]
        g = lineups.groupby("lineup_id", sort=False)
        proj = g["projection"].sum()
        own_logsum = g["player_id"].apply(
            lambda ids: np.log(own_map.reindex(ids).fillna(0).clip(lower=0) + 0.5).sum()
        )
        tot = pd.DataFrame({"projection": proj, "own_logsum": own_logsum}).reset_index()
        tot["_b"] = range(len(tot))
        p_std = tot["projection"].std(ddof=0) or 1.0
        o_std = tot["own_logsum"].std(ddof=0) or 1.0
        zp = (tot["projection"] - tot["projection"].mean()) / p_std
        zo = (tot["own_logsum"] - tot["own_logsum"].mean()) / o_std
        tot["_score"] = zp + w * zo
        tot = tot.sort_values(["_score", "_b"], ascending=[False, True])
        new_id = {old: i + 1 for i, old in enumerate(tot["lineup_id"])}
        out = lineups.copy()
        out["proj_rank"] = out["lineup_id"]
        out["lineup_id"] = out["lineup_id"].map(new_id)
        return out.sort_values("lineup_id", kind="stable").reset_index(drop=True)
    except Exception as exc:  # noqa: BLE001 -- ranking must never break a build
        print(f"WARNING: proj+ownership ranking skipped ({type(exc).__name__}: {exc}).", file=sys.stderr)
        return lineups


def _tag_near_max_pivot(lineups, players_all, pct=None):
    """Wk6 postmortem item 5/A1 follow-up (2026-10-20): tags the single pool lineup, within
    `pct` of the pool's best projection, that carries the LOWEST summed real estimated_ownership_pct
    -- the "near-max-N%, least-owned" pivot rule (`analysis/classic_rerank_payout/RESULTS.md`),
    validated on 21 real history pools: using REAL post-lock ownership it beats the raw-projection
    pick on every metric at once (mean ROI, cash rate 48% vs 24%, tail nearly matched). On our own
    pre-lock modeled ownership the effect is NOT statistically distinguishable from zero in any of
    3 independent projection arms (all 90% CIs cross zero) -- correcting the original write-up's
    "2 of 3 arms hurt" framing, which mis-cited its own saved numbers (the "new" arm's dROI is
    actually -0.029, not the -0.21 quoted) and read wide, zero-crossing noise as a directional
    failure.

    Given that corrected picture (inconclusive-but-not-harmful, not "fails to transfer"), this
    ships as a purely ADDITIVE audit tag for the owner's own SE3Max Pool manual review to use or
    ignore -- it never touches `lineup_id` or sort order. That distinction matters: the
    projection+ownership BLEND re-rank (`_rank_lineups_by_proj_own`) was shipped default-on
    2026-10-07 then reverted 2026-10-10 specifically because it silently overrode `lineup_id`'s
    pure-projection order, which is the owner's explicit, deliberate intent (the frontend's real
    use case is "browse the top-projected lineups"). This feature doesn't repeat that mistake --
    it adds `near_max_pivot` (bool, True on every row of the ONE tagged lineup) plus
    `near_max_pivot_proj`/`near_max_pivot_own_sum` (float, repeated per row, context for review)
    and changes nothing else.

    `pct` (default 0.02, i.e. 2% -- the one band that held up on real history; 1%/5%/top-K
    variants were inconsistent) is read from env `DFS_NEAR_MAX_PIVOT_PCT` when not passed
    explicitly; set to 0 to disable (no columns added). No-op if ownership data isn't present."""
    import os
    if pct is None:
        pct = float(os.environ.get("DFS_NEAR_MAX_PIVOT_PCT", "0.02") or 0.0)
    if pct <= 0:
        return lineups
    try:
        if lineups.empty or "lineup_id" not in lineups.columns or "projection" not in lineups.columns:
            return lineups
        if players_all is None or "estimated_ownership_pct" not in players_all.columns:
            return lineups
        own_map = players_all.set_index("player_id")["estimated_ownership_pct"]
        g = lineups.groupby("lineup_id", sort=False)
        proj = g["projection"].sum()
        own_sum = g["player_id"].apply(
            lambda ids: own_map.reindex(ids).fillna(0).clip(lower=0).sum()
        )
        pmax = proj.max()
        band = proj[proj >= pmax * (1 - pct)]
        if band.empty:
            return lineups
        pivot_lid = own_sum.loc[band.index].idxmin()
        out = lineups.copy()
        out["near_max_pivot"] = out["lineup_id"] == pivot_lid
        out["near_max_pivot_proj"] = float(proj.loc[pivot_lid])
        out["near_max_pivot_own_sum"] = float(own_sum.loc[pivot_lid])
        return out
    except Exception as exc:  # noqa: BLE001 -- an audit tag must never break a build
        print(f"WARNING: near-max pivot tagging skipped ({type(exc).__name__}: {exc}).", file=sys.stderr)
        return lineups


def _load_preset_overrides():
    """Ad Hoc Session A3: scan sys.argv for --preset up front (before the
    parser exists) and return (overrides_dict, preset_name). Pre-scanning
    argv rather than reading args.preset after parse_args() is what lets the
    preset's values become each flag's `default=` at add_argument() time --
    argparse then handles "explicit CLI flag wins over preset" for free,
    with no separate merge/precedence logic to get wrong."""
    argv = sys.argv[1:]
    preset_name = None
    for i, tok in enumerate(argv):
        if tok == "--preset" and i + 1 < len(argv):
            preset_name = argv[i + 1]
        elif tok.startswith("--preset="):
            preset_name = tok.split("=", 1)[1]
    if preset_name is None:
        return {}, None
    if not PRESETS_PATH.exists():
        sys.exit(f"--preset {preset_name!r} requested but {PRESETS_PATH} not found.")
    presets = json.loads(PRESETS_PATH.read_text())
    presets.pop("_comment", None)
    if preset_name not in presets:
        sys.exit(
            f"Unknown --preset {preset_name!r}. Available: "
            f"{', '.join(sorted(presets))} (see {PRESETS_PATH})."
        )
    return presets[preset_name], preset_name


def main():

    _preset_overrides, _preset_name = _load_preset_overrides()

    def pdef(flag_key, fallback):
        """Preset-aware default: the preset's value for `flag_key` (the
        option string minus "--") if --preset was given and defines it,
        else the flag's normal built-in default."""
        return _preset_overrides.get(flag_key, fallback)

    parser = argparse.ArgumentParser()
    parser.add_argument("--site", choices=["dk", "fd"], required=True)
    parser.add_argument(
        "--preset", default=None,
        help="Ad Hoc Session A3: name of a starter flag bundle from "
             f"{PRESETS_PATH.relative_to(REPO_ROOT)} (e.g. 'cash', 'se_gpp', "
             "'mme_gpp') applied as this run's defaults -- any flag also "
             "passed explicitly on the command line overrides the preset's "
             "value for that flag. Purely a convenience for not having to "
             "reconfigure every flag by hand for a lineup type you build "
             "often; omit for the existing flag-by-flag behavior, unchanged.",
    )
    parser.add_argument("--slate-id", required=True,
        help="e.g. classic_wk10 or madden_07312026 -- matches build_projections.py's "
             "--slate-id and names the input/output files.")
    # Session 13.4 -- Showdown/Single-Game support.
    parser.add_argument(
        "--format", choices=["auto", "classic", "showdown"], default="auto",
        help="'auto' (default) detects Showdown vs. classic from the "
             "loaded final_projections file's slate_format column (Session "
             "13.2/13.3) -- normal runs never need to set this. 'classic'/"
             "'showdown' force that solve path and fail loudly up front if "
             "the file doesn't actually match (catches an accidental "
             "wrong-file run before wasting a solve attempt).",
    )
    parser.add_argument(
        "--n-lineups", type=int, default=pdef("n-lineups", None),
        help="If set, generate this many lineups with exposure caps (Session "
             "3.2) instead of a single optimal lineup (Session 3.1).",
    )
    parser.add_argument(
        "--max-exposure", type=float, default=pdef("max-exposure", DEFAULT_MAX_EXPOSURE_PCT),
        help=f"Max fraction of lineups any one player may appear in "
             f"(default {DEFAULT_MAX_EXPOSURE_PCT:.0%}%). Only used with --n-lineups.",
    )
    parser.add_argument(
        "--uniqueness", type=int, default=pdef("uniqueness", DEFAULT_UNIQUENESS),
        help=f"Minimum number of different players required between any two "
             f"generated lineups (default {DEFAULT_UNIQUENESS}). Only used "
             f"with --n-lineups.",
    )
    parser.add_argument(
        "--randomization-pct", type=float, default=pdef("randomization-pct", DEFAULT_RANDOMIZATION_PCT),
        help="Optional projection randomization (Session 3.2 addendum, decisions "
             "#9-13): 0 (default) uses each player's real final_projection "
             "unchanged. A value > 0 (typically 1-40) draws each player's "
             "projection from a normal distribution centered on their real "
             "final_projection with std_dev = that %% of the real value, "
             "clipped at 0, used only for that solve's objective -- output "
             "always reports the real projection. Works in both single- and "
             "multi-lineup modes; in multi-lineup mode each lineup gets its "
             "own independent draw.",
    )
    parser.add_argument(
        "--anchor-first-lineup", dest="anchor_first_lineup",
        action=argparse.BooleanOptionalAction,
        default=pdef("anchor-first-lineup", True),
        help="F2 (2026-11-18): by default lineup #1 of a multi-lineup build is "
             "solved on the unperturbed projections (randomization applies "
             "from lineup #2). Pass --no-anchor-first-lineup to randomize "
             "lineup #1 too (old behavior).",
    )
    parser.add_argument(
        "--randomization-mode", dest="randomization_mode",
        choices=["pct", "sigma"], default="pct",
        help="Session 10.5 (decision #14): randomization std_dev scale. "
             "'pct' (default) -- pct%% of each player's real final_projection "
             "(every prior session's behavior, unchanged). "
             "'sigma' -- pct%% of each player's real per-player sigma, with "
             "an entry-count ramp (off at n=1, full at "
             f"{DEFAULT_SIGMA_RAND_FULL_LINEUPS}+ lineups, FLAGGED ARBITRARY). "
             "Requires --sigma-recalibration in the projection build. "
             "Use with --n-lineups; --randomization-pct sets the overall scale.",
    )
    parser.add_argument(
        "--seed", type=int, default=None,
        help="Optional RNG seed for --randomization-pct, for reproducible runs. "
             "Omitted by default (genuinely random each run).",
    )
    # Session 3.3 -- Stacking Rules (decisions #14-21).
    parser.add_argument(
        "--stack-mode", choices=["none", "qb", "game", "mini"], default=pdef("stack-mode", DEFAULT_STACK_MODE),
        help="Stacking mode (default 'none' -- no stacking, existing behavior "
             "unchanged). 'qb': QB + N teammates (Standard/Double/Triple/QB+RB, "
             "optionally with --bring-back). 'game': Game Stack/Shootout, no QB "
             "required. 'mini': same-team RB+DST or opposing pass-catchers, via "
             "--mini-stack-type. Mandatory on every generated lineup when set "
             "(decision #15).",
    )
    parser.add_argument(
        "--stack-size", type=int, default=pdef("stack-size", DEFAULT_STACK_SIZE),
        help=f"Number of QB-stack partners required (default {DEFAULT_STACK_SIZE} "
             f"= Standard stack; 2 = Double; 3 = Triple). Only used with "
             f"--stack-mode qb.",
    )
    parser.add_argument(
        "--bring-back-top-games", type=int, default=pdef("bring-back-top-games", 0),
        help="F5 (2026-11-18): with --bring-back, only force the bring-back "
             "when the QB team's game is among the top N games by over_under "
             "(0 = every game, the old behavior). Bring-back correlation is "
             "~0.16 in the top-total tercile vs ~0.02 in the low tercile "
             "(2021-25).",
    )
    parser.add_argument(
        "--stack-positions", default=DEFAULT_STACK_POSITIONS,
        help=f"Comma-separated eligible QB-stack partner positions (default "
             f"'{DEFAULT_STACK_POSITIONS}' -- any pass-catcher, decision #18). "
             f"E.g. --stack-positions RB for a QB+RB checkdown stack specifically. "
             f"Only used with --stack-mode qb.",
    )
    parser.add_argument(
        "--bring-back", action="store_true", default=pdef("bring-back", False),
        help="Add-on to --stack-mode qb: require >=1 player from the stacked "
             "QB's opponent (decision #19 -- QB/RB/WR/TE only, never the "
             "opponent's DST/DEF).",
    )
    parser.add_argument(
        "--stack-team", default=None,
        help="Pin the stack to this team (e.g. KC), or a comma-separated list "
             "of teams (e.g. KC,SEA) to rotate the batch across exactly those "
             "teams instead of auto-selecting by Vegas implied total (decision "
             "#16, extended by #32). Used with --stack-mode qb or --stack-mode "
             "mini --mini-stack-type rb-dst.",
    )
    parser.add_argument(
        "--stack-game", default=None,
        help="Pin the stack to this exact game, TEAM-TEAM (e.g. KC-BUF), or a "
             "comma-separated list of games (e.g. KC-BUF,SEA-ARI) to rotate "
             "the batch across exactly those games instead of auto-selecting "
             "by over_under (decision #16, extended by #32). Used with "
             "--stack-mode game or --stack-mode mini --mini-stack-type "
             "opposing-pass-catchers.",
    )
    parser.add_argument(
        "--game-stack-min-players", type=int, default=DEFAULT_GAME_STACK_MIN_PLAYERS,
        help=f"Minimum combined players from both teams in a game stack "
             f"(default {DEFAULT_GAME_STACK_MIN_PLAYERS}). Only used with "
             f"--stack-mode game.",
    )
    parser.add_argument(
        "--mini-stack-type", choices=["rb-dst", "opposing-pass-catchers"], default=None,
        help="Required when --stack-mode mini: 'rb-dst' (same-team RB + that "
             "team's own DST/DEF) or 'opposing-pass-catchers' (a WR/TE from "
             "each side of one game).",
    )
    parser.add_argument(
        "--stack-candidate-pool", type=int, default=DEFAULT_STACK_CANDIDATE_POOL,
        help=f"When auto-selecting and diversifying (decision #17), how many "
             f"top teams/games (by implied_total/over_under) are eligible for "
             f"rotation across the batch (default {DEFAULT_STACK_CANDIDATE_POOL}).",
    )
    parser.add_argument("--stack-dog-candidates", type=int,
        default=pdef("stack-dog-candidates", 0),
        help="QB stack auto-select only: also evaluate up to N underdog teams "
             "(highest implied total first) that fall outside the top "
             "--stack-candidate-pool teams (DFS Army review C2). Default 0 (off).")
    parser.add_argument("--dog-stack-size", type=int,
        default=pdef("dog-stack-size", 0),
        help="QB stack only: when the stack team is an underdog (rounded Vegas "
             "margin < 0), require at least this many partners instead of "
             "--stack-size (C2). Default 0 (off = use --stack-size).")
    parser.add_argument(
        "--stack-diversify", choices=["auto", "on", "off"], default=DEFAULT_STACK_DIVERSIFY,
        help="Controls multi-lineup stack rotation (decision #17). 'auto' "
             "(default): diversify across candidates when auto-selecting, "
             "single target when pinned. 'on'/'off' force rotation on or off "
             "when auto-selecting -- has no effect when --stack-team/"
             "--stack-game is pinned (that always uses one target).",
    )
    # Session 7.2 -- Lock / Exclude (decisions #22-25).
    parser.add_argument(
        "--lock", default=None,
        help="Comma-separated player_id(s) to force into every generated "
             "lineup (decision #22). Fails loudly before solving if the "
             "request is structurally impossible (decision #24). Showdown "
             "only: append ':CPT' / ':MVP' / ':FLEX' to a player_id (e.g. "
             "'00-0012345:CPT') to pin that exact role instead of letting "
             "the solver pick freely between his Captain/MVP row and his "
             "FLEX row -- a bare player_id keeps the original either-role "
             "behavior. No effect on classic slates (no roles to pin).",
    )
    parser.add_argument(
        "--exclude", default=None,
        help="Comma-separated player_id(s) to remove from the candidate pool "
             "entirely (decision #22). Showdown only: a bare player_id "
             "removes BOTH his Captain and FLEX rows; append ':CPT' / ':MVP' "
             "/ ':FLEX' (e.g. '00-0012345:CPT') to remove only that one row.",
    )
    parser.add_argument(
        "--require-n-from-group", default=None,
        help="Comma-separated player_id pool with a trailing :N (e.g. "
             "'101,102,103,104,105:3') -- requires at least N of that pool "
             "in every generated lineup (classic only). Unlike --lock, does "
             "NOT pin which members are used; the solver picks whichever N "
             "score best, and that can vary lineup to lineup in a batch. "
             "The pool must be supplied explicitly (manually-chosen "
             "player_ids) -- there is no auto-populate-from-ownership-model "
             "option, since this project's own pre-lock ownership ranking "
             "hasn't been validated against the field closely enough to "
             "build lineups around yet.",
    )
    # Session 7.3 -- Salary Floor / FLEX Eligibility Restriction (decisions #28-29).
    parser.add_argument(
        "--min-salary-pct", type=float, default=DEFAULT_MIN_SALARY_PCT,
        help=f"Minimum %% of that site's salary cap the lineup must use "
             f"(default {DEFAULT_MIN_SALARY_PCT:.0f} -- no floor, existing "
             f"behavior unchanged). E.g. 95 requires spending at least 95%% "
             f"of the cap. A %% (not a flat dollar amount) so it travels "
             f"between DK's $50K and FD's $60K cap unchanged, same pattern "
             f"as pivot_finder.py's salary tolerance decision.",
    )
    parser.add_argument(
        "--flex-positions", default=None,
        help="Comma-separated subset of RB,WR,TE allowed to fill the FLEX "
             "slot (default: unset, meaning all three -- existing behavior "
             "unchanged). E.g. --flex-positions WR,RB excludes TE from "
             "FLEX entirely (each position still gets its own normal fixed "
             "slot(s) either way -- this only restricts the one extra FLEX "
             "seat).",
    )
    # Session 7.2b -- UI-Optimizer Integration (real-solver dispatch path).
    parser.add_argument(
        "--request-id", default=None,
        help="Decision #27: when set, output is written to "
             "output/ui_requests/{request-id}.csv INSTEAD OF the canonical "
             "lineup_single_{site}_{slate_id}.csv / lineups_multi_{site}_{slate_id}.csv "
             "path. Exists so an ad-hoc/interactive run (e.g. a UI 'try these "
             "settings' request dispatched via GitHub Actions) can never "
             "silently overwrite the canonical output file that live "
             "automation and other consumers read from. Omit for a normal, "
             "canonical run -- default behavior is unchanged.",
    )
    # WK3 postmortem §1 -- lineup-file overwrite race. The request-id file
    # above already isolates the per-run download; this flag isolates the
    # slate-keyed multi-lineup file (pivot_finder.py / refresh_data.yml's
    # pivot gate both read lineups_multi_{site}_{slate_id}.csv, so it can't
    # be request-id-keyed) when multiple people build on the same slate at
    # the same time. Folded into that filename as
    # lineups_multi_{site}_{slate_id}_{client-id}.csv. Sanitized to
    # filesystem-safe characters and defaults to "shared" (old behavior,
    # single shared file) so an omitted flag -- any manual CLI run -- is
    # unchanged.
    parser.add_argument(
        "--client-id", default=None,
        help="Anonymous per-browser id (from the UI's localStorage) or "
             "any caller-chosen tag, folded into the slate-keyed multi-"
             "lineup output filename so concurrent builds from different "
             "callers on the same slate don't overwrite each other. Omit "
             "for the old single shared filename.",
    )
    parser.add_argument(
        "--own-penalty", dest="own_penalty", type=float, default=pdef("own-penalty", 0.0),
        help="Track-2 test lever (2026-09-30): subtract own_penalty * sum(estimated "
             "ownership %%) from the classic objective. 0 = off (default). Positive "
             "fades chalk, negative rewards it. Unproven; see analysis/ownership_lever.",
    )
    parser.add_argument(
        "--pool-slack-share", type=float, default=pdef("pool-slack-share", 0.0),
        help="Wk6 postmortem item A1 (2026-10-19): fraction of the batch "
             "(0.0-1.0) solved against a reduced salary cap (cap minus "
             "--pool-slack-amount) instead of the full cap, so some pool "
             "lineups deliberately leave room to pivot to a cheaper, "
             "similarly-projected, less-owned stud-tier alternative. "
             "Default 0.0 = off, identical to every prior session's "
             "behavior. Classic (se3max_pool) only; see "
             "analysis/pool_slack/RESULTS.md before shipping this on.",
    )
    parser.add_argument(
        "--pool-slack-amount", type=int, default=pdef("pool-slack-amount", 500),
        help="Dollars of salary cap withheld on each pool-slack lineup "
             "(default 500, the middle of the $300-800 range scoped in "
             "the Wk6 postmortem). Only has an effect when "
             "--pool-slack-share > 0.",
    )
    parser.add_argument(
        "--min-total-ownership", type=float, default=0.0,
        help="Requires the lineup's summed estimated_ownership_pct across "
             "all 9 players to be at least this much (default 0.0 -- no "
             "floor, existing behavior unchanged; same units as the UI's "
             "'Total Own' stat, e.g. 57.5). Same pattern as "
             "--min-salary-pct (decision #28): a floor alongside the "
             "existing points-maximization objective, not a second "
             "objective. Setting this very high (near the max achievable "
             "for the slate) converges toward the single highest-owned "
             "legal lineup -- a 'super chalk' reference build you can "
             "directly compare against the unrestricted optimal.",
    )
    # Session 8 (this session) -- Pool-level value filter (decision #34).
    parser.add_argument(
        "--min-projection", type=float, default=0.0,
        help="Excludes any player projected below this many points from "
             "the candidate pool entirely, before optimization runs "
             "(default 0.0 -- no floor, existing behavior unchanged). "
             "This is the 'filter pools: remove injured or bad-matchup "
             "players' step every commercial DFS optimizer runs as a "
             "separate pass from the optimization itself -- without it, a "
             "deeply exposure/uniqueness-constrained batch or a forced "
             "stack target can mathematically pull in a technically-legal "
             "but practically unusable player (e.g. a $4,000 player "
             "projected at 1.44 points) simply because nothing better was "
             "available at that step, not because it was ever a good "
             "pick. Locked players (decision #22) are always exempt.",
    )
    # Session 15 (Pre-Season Hardening) -- participation floor.
    parser.add_argument(
        "--participation-floors", default=DEFAULT_PARTICIPATION_FLOORS,
        help="Comma-separated POSITION:FLOOR pairs (e.g. 'QB:0.6,RB:0.4,"
             "TE:0.4'). A player whose participation_effective (share of "
             "his team's last 5 played games he actually appeared in, "
             "post role-change-correction) falls below his position's "
             "floor is excluded from the candidate pool entirely, before "
             "optimization runs -- same pattern and same pass as "
             "--min-projection (decision #34), but on games-played "
             "evidence instead of point projection, since a low-sample "
             "fluke game can inflate a real backup's projection past a "
             "point floor without ever giving him real volume. Locked "
             "players (decision #22) are always exempt -- use --lock for "
             "a known exception (e.g. a starter you know is back from "
             "injury at full workload, whose recent-games history hasn't "
             "caught up yet). A position not listed has no floor. Players "
             "with no games-played history at all (true rookies, first "
             "career game) or a confirmed no-game week (bye/OUT) are "
             "always exempt -- this floor only applies where there IS "
             "real history to judge. Defaults to "
             f"{DEFAULT_PARTICIPATION_FLOORS!r} -- ON by default, not opt-"
             "in. Pass an empty string ('') to disable entirely.",
    )
    # Session 10.5 (decision #2) -- lambda variance penalty.
    parser.add_argument(
        "--lambda", dest="lam", type=float, default=pdef("lambda", 0.0),
        help="Session 10.5: lambda coefficient in the mean-variance objective "
             "sum(mu) - lambda*sum(sigma^2). Default 0.0 = pure-mean maximization "
             "(every prior session's behavior, unchanged). Positive values "
             "penalize variance (floor-seeking, cash games); negative values "
             "reward it (upside-seeking, GPPs). Requires a projection file built "
             "by build_projections_statline.py --sigma-recalibration: fails loud "
             "if the pool has no per-player sigma. The derived coarse grid from "
             "probe A3 (2018-2021 DK, 65 weeks): floor-seeking cash "
             "[0.039, 0.063, 0.104, 0.139, 0.188]; upside-seeking GPP "
             "[-0.003, -0.005, -0.014, -0.030, -0.095]. Session 10.5b swept "
             "this grid (DK, 2018-2021, 65 weeks, holdout): cash (beat@p44) "
             "best at lambda=0.063 (+0.006 over 0.0, <1 SE, suggestive not "
             "conclusive); 3-max GPP (beat@p50) also best at 0.063 but no "
             "clear winner over 0.0; large-field GPP (top@p90) best at "
             "lambda=-0.005, with any positive lambda actively harmful "
             "(median-pctile falls). lambda>=0.188 is harmful everywhere. "
             "This flag's own default stays 0.0 (unchanged historical "
             "behavior); the sweep's validated values are what Ad Hoc "
             "Session A3's cash/se_gpp/mme_gpp presets use -- see "
             "data/optimizer_presets.json and ROADMAP.md Ad Hoc Session A5.",
    )
    # Session 12 -- Team / Game Exposure Caps (decisions #36-38).
    parser.add_argument(
        "--max-team-players", default=None,
        help="Comma-separated TEAM:N caps on the max number of players "
             "from that team allowed in the lineup (e.g. 'KC:2,DEN:1'). "
             "Applies to every generated lineup (decision #36), same as "
             "stacking. Additive alongside any stacking minimums requested "
             "-- a contradictory combination surfaces as normal solver "
             "infeasibility, not a special-cased error.",
    )
    parser.add_argument(
        "--max-game-players", default=None,
        help="Comma-separated TEAM-TEAM:N caps on the max COMBINED players "
             "from both teams in that game (e.g. 'KC-DEN:4,SEA-ARI:3'). "
             "Applies to every generated lineup (decision #36), same as "
             "stacking.",
    )
    # Session 13.4 addendum (decision #47, user-requested) -- Showdown-only
    # "one-sided lineup" lever, the mirror of --max-team-players.
    parser.add_argument(
        "--min-team-players", default=None,
        help="Showdown ONLY: comma-separated TEAM:N floors on the minimum "
             "number of players from that team required in the lineup "
             "(e.g. 'KC:5' to force a lopsided KC-heavy build, up to "
             "roster_size - min_per_team since the other team must still "
             "have >= 1 player). This is the lever for 'make the lineup "
             "one-sided' without full stacking support (decision #45's "
             "deferral) -- fails loudly up front (not a solver "
             "infeasibility) if the requested floor(s) are structurally "
             "impossible.",
    )
    # WK3 postmortem §2/§3 (2026-09-28) -- Showdown construction rules from
    # 142 real DK Showdown contests / 14.9M entries. See solve_showdown_
    # lineup()'s docstring for the evidence behind each. Showdown-only;
    # main() below is a no-op for classic slates regardless of value.
    parser.add_argument(
        "--sd-require-cpt-qb", dest="sd_require_cpt_qb",
        action=argparse.BooleanOptionalAction, default=pdef("sd-require-cpt-qb", False),
        help="Showdown ONLY, hard constraint: a WR/TE captain must have "
             "his own team's QB somewhere in the FLEX (a WR/TE captain "
             "paired with another same-team WR/TE and no QB is the worst "
             "skill build found in 142 real contests: -7.6 to -7.7 cash "
             "pts, 0.60-0.69x return). Does not touch RB or QB captains. "
             "Use --no-sd-require-cpt-qb to force it off inside a preset "
             "that defaults it on.",
    )
    parser.add_argument(
        "--sd-cheap-tier-penalty", type=float, default=pdef("sd-cheap-tier-penalty", 0.0),
        help="Showdown ONLY, soft: points subtracted from a FLEX row's "
             "objective coefficient when its salary falls in "
             "--sd-cheap-tier-range (default $600-1000). That band "
             "underperforms a genuine <=$500 punt (-1.7 to -2.6 cash pts, "
             "~0.82x return vs a neutral punt) -- default 0.0 (off).",
    )
    parser.add_argument(
        "--sd-cheap-tier-range", default=None,
        help="Showdown ONLY: 'LOW:HIGH' FLEX-salary band --sd-cheap-tier-"
             "penalty applies to (default 600:1000, the band the real-"
             "field data flagged).",
    )
    parser.add_argument(
        "--sd-stack-cap", type=int, default=pdef("sd-stack-cap", None),
        help="Showdown ONLY, soft: same-team FLEX count (relative to "
             "whichever team the solved captain is on) beyond this many "
             "is penalized by --sd-stack-cap-penalty per excess player. "
             "QB captains specifically do best at 1-2 same-team FLEX, not "
             "3-4; deep stacks are flat-to-negative for every skill "
             "captain in 142 real contests. Default None (off).",
    )
    parser.add_argument(
        "--sd-stack-cap-penalty", type=float, default=pdef("sd-stack-cap-penalty", 0.0),
        help="Showdown ONLY: points subtracted per same-team FLEX player "
             "beyond --sd-stack-cap. No effect if --sd-stack-cap is unset.",
    )
    parser.add_argument(
        "--sd-qb-partner-bonus", type=float, default=pdef("sd-qb-partner-bonus", 0.0),
        help="Showdown ONLY, soft: points added per same-team RB/TE FLEX "
             "player, ONLY when the solved captain is a QB. A QB captain's "
             "RB/TE teammates beat his WR1 as primary partner even "
             "controlling for projection and salary (+4.9 to +11.3 cash "
             "pts; Supported in big-field GPP, Weak-to-Supported in "
             "single-entry). Never forces an RB/TE over a genuinely "
             "better WR -- just tips a close call. Default 0.0 (off).",
    )
    parser.add_argument(
        "--sd-exclude-cpt-positions", default=pdef("sd-exclude-cpt-positions", None),
        help="Showdown ONLY, hard: comma-separated positions barred from "
             "the captain role entirely (e.g. 'DST' or 'K,DST'). Added "
             "2026-09-28 after a real-slate MME sanity check showed 21%% "
             "of captains landing on K/DST with none of the other sd-* "
             "levers touching that -- DST captain is -4.5/-4.0 cash pts, "
             "Supported in both contest types. Default None (off).",
    )
    parser.add_argument(
        "--sd-k-cpt-penalty", type=float, default=pdef("sd-k-cpt-penalty", 0.0),
        help="Showdown ONLY, soft: points subtracted from a K captain "
             "row's objective coefficient. Weak evidence (-1.8 cash pts, "
             "CI touches 0) so this is a penalty, not an exclude -- an "
             "unusually good kicker matchup can still win the slot. "
             "Default 0.0 (off).",
    )
    parser.add_argument(
        "--sd-heavy-side-cpt-penalty", type=float,
        default=pdef("sd-heavy-side-cpt-penalty", 0.0),
        help="Showdown ONLY, soft (SHOWDOWN_RULES.md rule 7): points "
             "subtracted once when the captain's own team holds 4+ of the "
             "lineup's roster spots (a 4-2 or 5-1 split with the captain "
             "on the heavy side). 4-2 CPT-heavy is -1.2 to -1.6 cash pts, "
             "Supported (mild), n=142 real contests; 3-3 is best on "
             "average. 5-1 is included so the penalty can't push the "
             "solver from 4-2 into an even more lopsided 5-1. Stacks with "
             "--sd-stack-cap-penalty, which already charges per same-team "
             "FLEX beyond the cap -- size the two together. Default 0.0 "
             "(off).",
    )
    # 2026-09-29 -- classic construction soft terms from the classic FC
    # Lineup Study (410 real DK classic contests, 21.9M entries; HANDOFF_
    # classic_lineupstudy_findings_2026-09-29.md §3/§5). Classic-only; all
    # soft per WK3_CONSTRUCTION_RULE_AUDIT.md §2. Weights are a first-pass
    # point-scale conversion of the cash-rate lifts, NOT a backtested sweep.
    parser.add_argument(
        "--cl-dst-band-bonus", type=float, default=pdef("cl-dst-band-bonus", 0.0),
        help="Classic ONLY, soft: points added when the DST is priced "
             "$2,800-3,100 -- the best DST band in 410 real contests "
             "(+0.8/+1.2/+1.2 cash pts SE/3MAX/20MAX, 1.06-1.09x return). "
             "<$2.8k is only neutral (+0.3), so this is a band, not "
             "'cheapest DST'. Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-dst-expensive-penalty", type=float,
        default=pdef("cl-dst-expensive-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted when the DST is priced "
             f"${CL_DST_EXPENSIVE_MIN:,}+ (-2.3/-2.8/-2.9 cash pts, 0.86-0.90x return, 0/4 "
             "seasons in 20MAX). Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-zero-punt-penalty", type=float, default=pdef("cl-zero-punt-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted when the lineup has NO "
             "punt (non-DST player priced <=$4,000). 0 punts is -1.9 to "
             "-2.3 cash pts raw; >=1 punt still +1.4 to +1.9 after a "
             "projection/ownership control. Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-three-plus-punt-penalty", type=float,
        default=pdef("cl-three-plus-punt-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted ONCE when the lineup has "
             "3+ punts (-2.7 to -4.7 cash pts, uncontrolled). Flat bucket "
             "penalty, not per extra punt. Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-same-pos-punt-penalty", type=float,
        default=pdef("cl-same-pos-punt-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted ONCE PER POSITION that "
             "has 2+ punts (non-DST player priced <=$4,000), e.g. two "
             "sub-$4k TEs (TE + FLEX). The whole-roster punt-count terms "
             "above are blind to which position the punts sit in -- this "
             "catches the Wk6 Andrews+Otton / Wk7 Otton+Higbee double-cheap-"
             "TE shape they'd otherwise score as a normal '2 punts'. "
             "2026-10-23: a raw real-field check (62 SE_big contests "
             "2022-25, exactly-2-punt entries, same- vs different-position) "
             "leans the expected direction but does not clear this "
             "project's usual bar -- TE+TE -1.11 cash pts [95%% CI "
             "-3.12,+1.08], WR+WR -1.18 [-4.08,+2.25], both cross zero. "
             "Shipped as a soft owner-judgment term on the owner's explicit "
             "call (not a backtested rule) -- see CLASSIC_RULES.md rule 2 "
             "and WK6_POSTMORTEM_CHECKLIST.md A7. Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-flex-rb-bonus", type=float, default=pdef("cl-flex-rb-bonus", 0.0),
        help="Classic ONLY, soft, SUPERSEDED 2026-10-02: points added when "
             "FLEX is an RB (3 RBs). The raw +0.7 to +1.0 cash-pt lift did "
             "not survive a projection-controlled re-fit (RB vs TE is ~0 "
             "at every FLEX salary tier) -- see CLASSIC_RULES.md rule 3. "
             "Kept only for manual override; no evidence supports a "
             "nonzero value. Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-flex-wr-penalty", type=float, default=pdef("cl-flex-wr-penalty", 0.0),
        help="Classic ONLY, soft, SUPERSEDED 2026-10-02: flat points "
             "subtracted when FLEX is a WR (4 WRs), regardless of that WR's "
             "price. The raw -1.2 to -1.5 cash-pt lift did not survive a "
             "controlled re-fit -- WR vs TE is ~0 once controlled, and the "
             "real effect reverses by FLEX-WR salary (see --cl-flex-wr-"
             "highprice-bonus / --cl-flex-wr-midprice-penalty below and "
             "CLASSIC_RULES.md rule 3). Kept only for manual override. "
             "Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-flex-wr-highprice-bonus", type=float,
        default=pdef("cl-flex-wr-highprice-bonus", 0.0),
        help="Classic ONLY, soft: points added per rostered WR priced >= "
             f"${CL_FLEX_WR_HIGH_MIN:,} (CL_FLEX_WR_HIGH_MIN). 2026-10-02 "
             "controlled re-fit (analysis/flex_position/, 381 contests): a "
             "FLEX-tier WR this expensive beats FLEX=TE by +2.8 to +4.1 "
             "points and +3.9 to +6.1 cash-rate pts, 4/4 seasons, "
             "SE/3MAX/20MAX all pass. Applied per selected WR at this price, not scoped "
             "to 'whichever one is in FLEX' -- classic has no explicit FLEX "
             "variable (same limitation as --cl-flex-rb-bonus above), and "
             "the salary cap makes 2+ WRs this expensive rare. See "
             "CLASSIC_RULES.md rule 3. Default 0.0 (off).",
    )
    parser.add_argument(
        "--cl-flex-wr-midprice-penalty", type=float,
        default=pdef("cl-flex-wr-midprice-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted per rostered WR priced "
             f"${CL_FLEX_WR_MID_RANGE[0]:,}-${CL_FLEX_WR_MID_RANGE[1]:,} "
             "(CL_FLEX_WR_MID_RANGE). 2026-10-02 controlled re-fit: a "
             "FLEX-tier WR in this band is a real downgrade vs FLEX=TE "
             "(-1.3 to -1.5 points, -1.6 to -1.8 cash pts, 4/4 seasons; "
             "passes in SE and 20MAX, trends same direction but doesn't "
             "clear in 3MAX). Same per-row scoping caveat as "
             "--cl-flex-wr-highprice-bonus above. See CLASSIC_RULES.md "
             "rule 3. Default 0.0 (off). 2026-10-06: superseded by "
             "--cl-four-wr-no-stud-penalty (presets set this to 0).",
    )
    parser.add_argument(
        "--cl-four-wr-no-stud-penalty", type=float,
        default=pdef("cl-four-wr-no-stud-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted ONCE when the lineup is "
             "a 4-WR build (a WR beyond the fixed count, i.e. WR in FLEX) and "
             f"NONE of its WRs is priced >= ${CL_FLEX_WR_HIGH_MIN:,}. "
             "2026-10-06 lineup-level re-test of the FLEX-WR finding (FC "
             "history, §5 controls): -1.6 to -1.8 pts vs 3-WR builds, -0.9 to "
             "-1.0 pts vs 3-WR builds that also lack a $6.3k+ WR, passes "
             "SE/3MAX/20MAX, 3-4/4 seasons; 2026 real fields agree. See "
             "CLASSIC_RULES.md rule 3. Default 0.0 (off).",
    )
    parser.add_argument("--cl-qb-double-stack-bonus", type=float,
        default=pdef("cl-qb-double-stack-bonus", 0.0),
        help="Classic ONLY, soft: points added when the lineup's QB has 2+ same-team "
             "WR/TE (DFS Army review C1). Default 0.0 (off).")
    parser.add_argument("--cl-qb-double-stack-bringback-bonus", type=float,
        default=pdef("cl-qb-double-stack-bringback-bonus", 0.0),
        help="Classic ONLY, soft: extra points when the QB+2 also has >=1 non-DST "
             "player from the QB's opponent (C1). Default 0.0 (off).")
    parser.add_argument("--cl-qb-mid-fav-penalty", type=float,
        default=pdef("cl-qb-mid-fav-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted when the QB's team is favored "
             "by 7.0-9.5 (rounded Vegas margin; 10+ NOT included) (C4). Default 0.0 (off).")
    parser.add_argument("--cl-low-own-count-penalty", type=float,
        default=pdef("cl-low-own-count-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted ONCE when 4+ rostered players have "
             "estimated_ownership_pct < 5 (C7). Default 0.0 (off).")
    parser.add_argument("--cl-very-low-own-penalty", type=float,
        default=pdef("cl-very-low-own-penalty", 0.0),
        help="Classic ONLY, soft: points subtracted PER rostered RB/WR with "
             "estimated_ownership_pct < 2 (C8). Default 0.0 (off).")
    parser.add_argument("--cl-home-qb-bonus", type=float, default=pdef("cl-home-qb-bonus", 0.0),
        help="Classic ONLY, soft: points added when the QB's team is at home "
             "(games.parquet) (C12). Default 0.0 (off).")
    parser.add_argument("--cl-home-te-bonus", type=float, default=pdef("cl-home-te-bonus", 0.0),
        help="Classic ONLY, soft: points added PER rostered home TE (C12). Default 0.0 (off).")
    # Session 16 -- Per-Player Exposure Override + Thumbs Up/Down (decisions
    # #48-55).
    parser.add_argument(
        "--player-exposure", default=None,
        help="Comma-separated PLAYER_ID:PCT caps (e.g. "
             "'00-0012345:0.5,00-0067890:0.3') giving named players their "
             "OWN max-exposure ceiling instead of --max-exposure's shared "
             "default -- everyone else is unaffected. PCT is a 0.0-1.0 "
             "fraction, same convention as --max-exposure itself (decision "
             "#52). Only used with --n-lineups -- exposure has no meaning "
             "for a single lineup. On Showdown, one cap covers both a "
             "player's Captain and FLEX rows (decision #53), matching how "
             "--max-exposure already behaves there.",
    )
    # Wk8 postmortem (2026-10-28): --position-exposure. The Item 11 rebuild
    # (2026-10-28) uncapped --max-exposure entirely (0.5 -> 1.0) and that
    # was the right call for QB/RB/WR (validated: the cap was the dominant
    # cost vs the best legally-buildable lineup) -- but a real side effect
    # surfaced reviewing the first live Wk8 100-lineup pool built under it:
    # a single cheap, high-value TE (real example: Brenton Strange, $4,000,
    # our highest-owned TE that week) occupied the TE slot in 91/100
    # lineups, and the first ~19 lineups (ranked by projection -- what the
    # owner actually submits as #1) were near-duplicates of each other,
    # differing only in DST and a cheap WR3. Rebuilding Wk1-7 with current
    # code found this generalizes: the single most-used TE sat at
    # 24%-96% exposure across all 8 weeks tested (median ~51%), vs. the
    # real DK field's FLEX=TE rate of 21-33% (WK3_ROOT_CAUSE_FINDINGS.md
    # line 632) -- TE is a structurally thin, low-variance position, so an
    # uncapped exposure setting concentrates there hardest. Capping just
    # the single dominant TE by name (--player-exposure) fixed that one
    # name but promoted the #2 TE to the same ceiling (whack-a-mole,
    # confirmed on real Wk3/6/8 data) -- this flag caps the whole position
    # at once instead, so the cap holds regardless of which specific player
    # is chalk that week. Unlike the old cl-* classic shape terms (zeroed
    # in the same Item 11 rebuild), this is NOT a point penalty on a
    # lineup's shape -- it only throttles how many of the 100 lineups may
    # repeat the same player at a position. Because exposure caps only
    # start binding once a player's count already reaches the cap, lineup
    # #1 (solved first, every time) is unaffected: it always gets whichever
    # player is actually best, at any position. Classic only for now,
    # matching --dart-exposure-cap's own scope note below.
    parser.add_argument(
        "--position-exposure", default=pdef("position-exposure", None),
        help="Comma-separated POSITION:PCT caps (e.g. 'TE:0.4') giving "
             "every player at that position a shared max-exposure ceiling "
             "instead of --max-exposure's default -- positions not named "
             "here are unaffected. An explicit --player-exposure entry for "
             "a given player_id always wins over this flag's position "
             "default for that player (same precedence --dart-exposure-cap "
             "uses). PCT is a 0.0-1.0 fraction, same convention as "
             "--max-exposure. Only used with --n-lineups; classic slates "
             "only for now (no effect on Showdown).",
    )
    # Wk8 postmortem (2026-10-28), same day follow-up to --position-exposure
    # above: that flag caps any ONE player's exposure, but does nothing about
    # the AGGREGATE share of the pool rostering ANY player of a position in
    # FLEX specifically -- confirmed live on the real Wk8 pool, TE exposure
    # spread across 14 names under --position-exposure TE:0.4 (no single name
    # near the cap) while FLEX=TE stayed at 75% of the pool, barely down from
    # 81% before that fix, vs the real DK field's 21-33% (WK3_ROOT_CAUSE_
    # FINDINGS.md line 632). This flag is the aggregate counterpart: a hard
    # ceiling on how many of the n_lineups may have the NAMED position fill
    # FLEX at all, regardless of which player. Positions not named are
    # uncapped (the owner's own framing: "no cap for WR and RB, TE capped at
    # 35% to match the field"). Implemented by narrowing --flex-positions for
    # later lineups in the batch once a position's quota is spent (same
    # flex-restriction mechanism, applied progressively); like every other
    # exposure-style cap here, lineup #1 is unaffected (solved before any
    # count is nonzero) and this is NOT a point penalty on a lineup's shape.
    parser.add_argument(
        "--flex-position-cap", default=pdef("flex-position-cap", None),
        help="Comma-separated POSITION:PCT caps (e.g. 'TE:0.35') on how many "
             "of the n_lineups may have that position fill FLEX, regardless "
             "of which specific player -- positions not named here are "
             "uncapped. Different from --position-exposure, which caps one "
             "player's own exposure, not the position's aggregate share of "
             "FLEX. PCT is a 0.0-1.0 fraction. Only used with --n-lineups; "
             "classic slates only for now (no effect on Showdown).",
    )
    # Ad Hoc Session A6 (2026-09-13) -- Dart Exposure Cap. Grew out of a
    # user chat walking a real DK MME (20-lineup) build: a hand-inspection
    # of the exposure printout found Kevin Austin Jr. (a $3,000 WR3/bring-
    # back filler, statline_p10 = 0.07 -- essentially a coin-flip on
    # scoring anything at all) sitting at 20% exposure purely because he
    # was the cheapest legal filler in several lineups, not because of any
    # real correlation reasoning. Manually re-running with
    # --player-exposure capped him correctly, but that required first
    # eyeballing the exposure table and hand-picking the offending
    # player_id -- these two flags automate that same judgment call.
    #
    # Deliberately excludes DST: `statline_p10` is a flat 0.0 for every
    # DST regardless of matchup quality (the DST simulation doesn't
    # produce real percentile bands -- see the `sigma`/`statline_p10`
    # columns for any DEF/DST row), so a floor-based filter would
    # nonsensically catch the *best* matchup play (e.g. a team facing the
    # slate's worst offense) exactly as hard as the worst one. DST
    # exposure should be earned or lost on the opponent's own implied
    # team total, a completely different, already-existing signal
    # (`vegas_factor`/`implied_total`) -- not this flag's business.
    #
    # Also deliberately exempts this batch's own stack candidate team(s)
    # ONLY, not their real opponent(s) this week (the bring-back side) --
    # tested both ways in the same chat that motivated this flag. Exempting
    # the bring-back side too seemed right at first (a low floor there
    # looks like the correlation trade you're paying for) but real testing
    # showed the opposite: with --bring-back on, the solver satisfies "one
    # opponent-team player" with whichever legal name is CHEAPEST,
    # regardless of that player's own floor -- so the bring-back slot is
    # just as often filled by the exact dead-money filler this flag exists
    # to catch (this session's real example: Kevin Austin Jr., a $3,000 NO
    # WR with statline_p10 = 0.07, repeatedly chosen as Detroit's bring-
    # back purely to save cap space, not for his own merits). A genuine
    # bring-back with a real floor (this session's example: Michael
    # Wilson, ARI, statline_p10 = 2.40, Herbert's LAC/ARI bring-back)
    # clears the floor threshold on his own merits and was never at risk
    # from removing this exemption. The QB's own stack team stays exempt
    # because THAT correlation is generated directly by the stack
    # constraint (QB and teammate need each other to produce the same
    # play), which is the distinction the bring-back side lacked.
    #
    # No backtest validates a specific cap % or floor threshold the way
    # Session 10.5b's lambda sweep does for `--lambda` -- these are a
    # heuristic guard against a concrete failure mode observed in a real
    # build, not a swept/optimized value. Treat the presets' 0.10/1.0
    # defaults as a reasonable starting point to revisit, not a validated
    # constant.
    parser.add_argument(
        "--dart-floor-threshold", type=float, default=pdef("dart-floor-threshold", 1.0),
        help="A non-DST player whose statline_p10 (10th-percentile "
             "simulated outcome) falls below this value is considered a "
             "'dart' for --dart-exposure-cap's purposes (default 1.0 -- "
             "roughly 'better than even odds of scoring next to nothing'). "
             "Has no effect unless --dart-exposure-cap is also set. "
             "Requires a projection file built with --sigma-recalibration "
             "(same requirement as --lambda) -- fails loudly if the pool "
             "has no per-player statline_p10.",
    )
    parser.add_argument(
        "--dart-exposure-cap", type=float, default=pdef("dart-exposure-cap", None),
        help="Caps every 'dart' player (see --dart-floor-threshold) at "
             "this fraction of your --n-lineups batch (same 0.0-1.0 "
             "convention as --max-exposure/--player-exposure), UNLESS that "
             "player is on this batch's own stack-candidate team(s) -- a "
             "low floor there is the direct QB-stack correlation trade "
             "you're paying for, not accidental dead-money risk. The "
             "bring-back/opponent side is deliberately NOT exempt: testing "
             "showed a --bring-back build satisfies its 'one opponent-team "
             "player' requirement with whichever legal name is cheapest "
             "regardless of that player's own floor, so a real bring-back "
             "with a real floor clears this cap on his own merits anyway, "
             "while a disguised dead-money filler (the exact case this "
             "flag exists for) does not get a free pass just for sitting "
             "on the correlated team. DST is always exempt (statline_p10 "
             "is a flat 0.0 for every DST regardless of matchup, so a "
             "floor filter can't tell a good matchup from a bad one there "
             "-- see this flag's block comment above). An explicit "
             "--player-exposure entry for a given player_id "
             "always wins over this flag's computed cap for that player -- "
             "this only fills in players you haven't already named "
             "yourself. Only used with --n-lineups; classic slates only "
             "for now (no effect on Showdown). Omit (default) for "
             "unchanged prior behavior -- every dart-tier player still "
             "only bound by --max-exposure or an explicit --player-"
             "exposure entry, same as before this flag existed.",
    )
    parser.add_argument(
        "--cheap-filler-salary-max", type=int, default=pdef("cheap-filler-salary-max", 0),
        help="A non-DST player priced at or below this salary is "
             "considered a 'cheap filler' candidate for "
             "--cheap-filler-exposure-cap (default 0 -- off, unchanged "
             "prior behavior). Different failure mode from "
             "--dart-floor-threshold/--dart-exposure-cap: this guards "
             "against a player whose own projection may be perfectly "
             "reasonable for his price (correctly discounted, not a "
             "projection bug) but who still gets rostered at very high "
             "exposure purely because being cheap frees up salary cap "
             "for studs elsewhere -- confirmed recurring across 5 real "
             "weeks' built pools (Wk7's Ted Hurst III, $3,000 WR, a real "
             "pre-existing miss, not hypothetical). Has no effect unless "
             "--cheap-filler-exposure-cap is also set.",
    )
    parser.add_argument(
        "--cheap-filler-exposure-cap", type=float, default=pdef("cheap-filler-exposure-cap", None),
        help="Caps every 'cheap filler' player (see "
             "--cheap-filler-salary-max) at this fraction of your "
             "--n-lineups batch (same 0.0-1.0 convention as "
             "--max-exposure/--player-exposure/--dart-exposure-cap), "
             "UNLESS that player is on this batch's own stack-candidate "
             "team(s) -- same exemption logic as --dart-exposure-cap, "
             "including the deliberate non-exemption of the bring-back/"
             "opponent side (see --dart-exposure-cap's own help text for "
             "why). An explicit --player-exposure entry for a given "
             "player_id always wins over this flag's computed cap for "
             "that player. Only used with --n-lineups; classic slates "
             "only for now (no effect on Showdown). Omit (default) for "
             "unchanged prior behavior.",
    )
    parser.add_argument(
        "--thumbs-up", default=None,
        help=f"Comma-separated player_id(s) whose final_projection is "
             f"boosted to {THUMBS_UP_MULTIPLIER:.0%}% of its real value for "
             f"this build (decision #48). Works in single- or multi-"
             f"lineup mode, classic or Showdown. On a Showdown slate, a "
             f"bare player_id thumbs up BOTH his Captain/MVP and FLEX "
             f"rows -- append ':CPT', ':MVP', or ':FLEX' to a given id "
             f"(e.g. '00-0012345:FLEX') to thumb up only that one row "
             f"(bug fix, Nov 2026 -- same 'pid:ROLE' shape --lock/"
             f"--exclude already use).",
    )
    parser.add_argument(
        "--thumbs-down", default=None,
        help=f"Comma-separated player_id(s) whose final_projection is "
             f"reduced to {THUMBS_DOWN_MULTIPLIER:.0%}% of its real value "
             f"for this build (decision #48). Works in single- or multi-"
             f"lineup mode, classic or Showdown. Same ':CPT'/':MVP'/"
             f"':FLEX' row-specific suffix as --thumbs-up (Nov 2026).",
    )
    # Session 17 -- Skill-vs-Opposing-DST Exclusion (decision #56).
    parser.add_argument(
        "--allow-skill-vs-opp-dst", action="store_true",
        help="Turns OFF the default hard exclusion (decision #56) that "
             "forbids rostering a skill player (any non-DST position) from "
             "the team your own DST/DEF is playing against this week -- "
             "the two are negatively correlated (your DST scores better "
             "when that offense scores worse), so this combination is "
             "excluded by default. Pass this flag to allow it anyway -- "
             "e.g. small slates, where the effect is much weaker and a "
             "thin pool can make avoiding it cost more than it saves. No "
             "effect on Showdown builds yet (full stacking-style "
             "constraints aren't wired in there -- Session 13.4).",
    )
    args = parser.parse_args()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    config = SITE_CONFIGS[args.site]

    # Session 13.4 -- Showdown/Single-Game format detection (decision #45).
    # Loaded once here for detection; build_single_lineup()/build_multi_lineup()
    # (classic) and build_single_showdown_lineup()/build_multi_showdown_lineup()
    # (Showdown) each reload it themselves -- an extra read of a small
    # final_projections file is cheap and keeps every function's own
    # loading/validation self-contained rather than threading a pre-loaded
    # DataFrame through every call site.
    _format_probe = load_final_projections(args.site, args.slate_id, quiet=True)
    _detected_showdown = is_showdown_pool(_format_probe)
    if args.format == "classic" and _detected_showdown:
        parser.error(
            f"--format classic was requested but final_projections_"
            f"{args.site}_{args.slate_id}.csv is a Showdown pool "
            f"(slate_format='showdown')."
        )
    if args.format == "showdown" and not _detected_showdown:
        parser.error(
            f"--format showdown was requested but final_projections_"
            f"{args.site}_{args.slate_id}.csv is not a Showdown pool."
        )
    showdown_mode = _detected_showdown if args.format == "auto" else (args.format == "showdown")

    if showdown_mode:
        # Decision #45 -- explicitly rejected for Showdown this session,
        # not silently ignored or half-applied.
        if args.stack_mode != "none":
            parser.error(
                "--stack-mode is not supported for Showdown slates yet "
                "(Session 13.4 deferred this -- see ROADMAP.md/"
                "SESSION_LOG.md). Omit --stack-mode (or leave it at "
                "'none') for a Showdown run."
            )
        if args.max_game_players:
            parser.error(
                "--max-game-players has no meaning on a Showdown slate "
                "(only one game exists in a 2-team pool by definition) -- "
                "use --max-team-players instead, or omit."
            )
        if args.flex_positions:
            parser.error(
                "--flex-positions has no meaning on a Showdown slate -- "
                "any position is eligible in both the CPT/MVP slot and "
                "every FLEX slot."
            )
        if args.min_total_ownership:
            parser.error(
                "--min-total-ownership is not supported for Showdown "
                "slates yet (Session 13.4 scope is the core ILP only -- "
                "see ROADMAP.md/SESSION_LOG.md)."
            )
    elif args.min_team_players:
        parser.error(
            "--min-team-players only applies to Showdown slates -- classic "
            "slates already have full stacking support via --stack-mode "
            "(e.g. --stack-mode game for a shootout-style build)."
        )

    stack_positions = parse_stack_positions(args.stack_positions) if args.stack_mode == "qb" else None
    stack_teams = parse_team_list(args.stack_team, "--stack-team") if args.stack_team else None
    stack_games = parse_game_list(args.stack_game, "--stack-game") if args.stack_game else None
    if args.stack_mode == "mini" and not args.mini_stack_type:
        parser.error("--stack-mode mini requires --mini-stack-type {rb-dst,opposing-pass-catchers}")

    locked_player_ids, locked_role_map = parse_lock_spec(args.lock)
    excluded_player_ids, excluded_row_roles = parse_exclude_spec(args.exclude)
    if not showdown_mode:
        # Classic has no roles: a 'pid:ROLE' token is just an exclusion of pid.
        excluded_player_ids |= set(excluded_row_roles)
        excluded_row_roles = {}
    overlap = locked_player_ids & excluded_player_ids
    if overlap:
        parser.error(
            f"player_id(s) {sorted(overlap)} cannot be both --lock and "
            f"--exclude (decision #25)."
        )
    # Showdown row-level exclusions: a role-pinned lock cannot sit on an
    # excluded row, and a bare (either-role) lock cannot have BOTH rows excluded.
    _cap = {"CPT", "MVP"}
    for pid, roles in excluded_row_roles.items():
        if pid not in locked_player_ids:
            continue
        lr = locked_role_map.get(pid)
        if lr is not None:
            if (lr in _cap and roles & _cap) or (lr == "FLEX" and "FLEX" in roles):
                parser.error(f"player_id {pid} is --lock'd as {lr} but that same row is in "
                             f"--exclude (decision #25).")
        elif (roles & _cap) and "FLEX" in roles:
            parser.error(f"player_id {pid} is --lock'd but both his Captain and FLEX rows are in "
                         f"--exclude (decision #25).")
    if locked_role_map and not showdown_mode:
        print(
            f"NOTE: --lock role suffix(es) for {sorted(locked_role_map)} "
            f"ignored -- classic slates have no Captain/FLEX roles, this "
            f"only does anything on a Showdown slate.", file=sys.stderr,
        )

    # Session 16 -- decisions #48-51. Same "hard CLI error, not a silent
    # precedence rule" pattern as the --lock/--exclude overlap check above.
    # Bug fix (found live, Nov 2026) -- parse_thumbs_spec() extends the
    # --thumbs-up/--thumbs-down strings with the same 'pid:ROLE' row-
    # specific token --exclude/--lock already support, so a Showdown
    # player can be thumbed up at FLEX without also thumbing him up at
    # Captain (Greg: liked a guy in FLEX but not in Captain, and found the
    # UI's thumb buttons silently linked the two rows).
    thumbs_up_ids, thumbs_up_row_roles = parse_thumbs_spec(args.thumbs_up)
    thumbs_down_ids, thumbs_down_row_roles = parse_thumbs_spec(args.thumbs_down)
    if not showdown_mode:
        # Classic has no roles: a 'pid:ROLE' token is just a thumb on pid.
        thumbs_up_ids |= set(thumbs_up_row_roles)
        thumbs_down_ids |= set(thumbs_down_row_roles)
        thumbs_up_row_roles = {}
        thumbs_down_row_roles = {}
    thumbs_overlap = thumbs_up_ids & thumbs_down_ids
    if thumbs_overlap:
        parser.error(
            f"player_id(s) {sorted(thumbs_overlap)} cannot be both "
            f"--thumbs-up and --thumbs-down (decision #51)."
        )
    # Row-level overlap: a bare id on either side always conflicts with
    # anything on the other side for that same player_id; two role-only
    # tokens conflict only if their (CPT/MVP-aliased) rows actually
    # intersect -- same alias set drop_excluded_rows() uses.
    _thumbs_cap = {"CPT", "MVP"}
    for pid in (thumbs_up_ids | set(thumbs_up_row_roles)) & (thumbs_down_ids | set(thumbs_down_row_roles)):
        if pid in thumbs_up_ids or pid in thumbs_down_ids:
            parser.error(
                f"player_id {pid} cannot be both --thumbs-up and "
                f"--thumbs-down (decision #51)."
            )
        up_roles = set().union(*(_thumbs_cap if r in _thumbs_cap else {r} for r in thumbs_up_row_roles.get(pid, set())))
        down_roles = set().union(*(_thumbs_cap if r in _thumbs_cap else {r} for r in thumbs_down_row_roles.get(pid, set())))
        row_overlap = up_roles & down_roles
        if row_overlap:
            parser.error(
                f"player_id {pid} cannot be --thumbs-up and --thumbs-down "
                f"on the same row ({sorted(row_overlap)}) (decision #51)."
            )

    # Session 16 -- decisions #52-55. Unknown-id and lock-conflict checks
    # happen inside validate_exposure_cap_feasibility() below (both build
    # paths already call it), not here -- same split as --max-team-players'
    # own checks (structural feasibility inside the build function; only
    # this session's CLI-level parsing happens here).
    player_exposure = (
        parse_player_exposure_list(args.player_exposure, "--player-exposure")
        if args.player_exposure else None
    )
    if player_exposure and not args.n_lineups:
        print(
            "NOTE: --player-exposure was set but --n-lineups was not -- "
            "exposure has no meaning for a single lineup, ignored for "
            "this build.", file=sys.stderr,
        )

    # Wk8 postmortem (2026-10-28) -- --position-exposure. Same CLI-level
    # parsing split as --player-exposure above.
    position_exposure = (
        parse_position_exposure_list(args.position_exposure, "--position-exposure")
        if args.position_exposure else None
    )
    if position_exposure and not args.n_lineups:
        print(
            "NOTE: --position-exposure was set but --n-lineups was not -- "
            "exposure has no meaning for a single lineup, ignored for "
            "this build.", file=sys.stderr,
        )
    if position_exposure and showdown_mode:
        parser.error(
            "--position-exposure is not supported for Showdown slates yet "
            "(classic only, Wk8 postmortem 2026-10-28)."
        )

    # Wk8 postmortem (2026-10-28) -- --flex-position-cap. Same CLI-level
    # parsing split as --position-exposure above.
    flex_position_cap = (
        parse_position_exposure_list(args.flex_position_cap, "--flex-position-cap")
        if args.flex_position_cap else None
    )
    if flex_position_cap and not args.n_lineups:
        print(
            "NOTE: --flex-position-cap was set but --n-lineups was not -- "
            "exposure has no meaning for a single lineup, ignored for "
            "this build.", file=sys.stderr,
        )
    if flex_position_cap and showdown_mode:
        parser.error(
            "--flex-position-cap is not supported for Showdown slates "
            "(classic only, Wk8 postmortem 2026-10-28 -- Showdown has no "
            "FLEX slot concept the same way)."
        )

    # Session 7.3 -- decisions #28-29.
    flex_positions = parse_flex_positions(args.flex_positions) if args.flex_positions else None
    if not 0 <= args.min_salary_pct <= 100:
        parser.error("--min-salary-pct must be between 0 and 100.")
    min_salary = int(round((args.min_salary_pct / 100.0) * config["salary_cap"]))

    stack_kwargs = dict(
        stack_mode=args.stack_mode, stack_size=args.stack_size,
        stack_positions=stack_positions, bring_back=args.bring_back,
        bring_back_top_games=args.bring_back_top_games,
        stack_teams=stack_teams, stack_games=stack_games,
        game_stack_min_players=args.game_stack_min_players,
        mini_stack_type=args.mini_stack_type,
        candidate_pool_size=args.stack_candidate_pool,
        dog_candidates=args.stack_dog_candidates, dog_stack_size=args.dog_stack_size,
    )
    # 2026-09-29 -- classic --cl-* soft terms (classic path only; the
    # Showdown branch above returns before this is used).
    classic_shape = dict(
        dst_band_bonus=args.cl_dst_band_bonus,
        dst_expensive_penalty=args.cl_dst_expensive_penalty,
        zero_punt_penalty=args.cl_zero_punt_penalty,
        three_plus_punt_penalty=args.cl_three_plus_punt_penalty,
        same_pos_punt_penalty=args.cl_same_pos_punt_penalty,
        flex_rb_bonus=args.cl_flex_rb_bonus,
        flex_wr_penalty=args.cl_flex_wr_penalty,
        flex_wr_highprice_bonus=args.cl_flex_wr_highprice_bonus,
        flex_wr_midprice_penalty=args.cl_flex_wr_midprice_penalty,
        four_wr_no_stud_penalty=args.cl_four_wr_no_stud_penalty,
        qb_double_stack_bonus=args.cl_qb_double_stack_bonus,
        qb_double_stack_bringback_bonus=args.cl_qb_double_stack_bringback_bonus,
        qb_mid_fav_penalty=args.cl_qb_mid_fav_penalty,
        low_own_count_penalty=args.cl_low_own_count_penalty,
        very_low_own_penalty=args.cl_very_low_own_penalty,
        home_qb_bonus=args.cl_home_qb_bonus,
        home_te_bonus=args.cl_home_te_bonus,
    )
    if any(v < 0 for v in classic_shape.values()):
        parser.error("--cl-* weights must be >= 0 (each flag's sign is already "
                     "built in: bonuses add, penalties subtract).")
    if args.stack_dog_candidates < 0 or args.dog_stack_size < 0:
        parser.error("--stack-dog-candidates / --dog-stack-size must be >= 0.")
    if (classic_shape["low_own_count_penalty"] or classic_shape["very_low_own_penalty"]) \
            and "estimated_ownership_pct" not in _format_probe.columns:
        print("NOTE: low-ownership --cl-* terms requested but this pool has no "
              "estimated_ownership_pct column -- terms skipped.", file=sys.stderr)
    if (classic_shape["home_qb_bonus"] or classic_shape["home_te_bonus"]) \
            and int(_format_probe.get("is_home", pd.Series(dtype=int)).sum()) == 0:
        print("NOTE: home --cl-* bonuses requested but no home teams resolved for "
              "this slate (slate id has no DDMonYYYY date or games.parquet lacks "
              "the week) -- bonuses are a no-op.", file=sys.stderr)

    # Ad Hoc Session A6 -- --dart-exposure-cap. See that flag's own help
    # text and compute_dart_exposure_overrides()'s docstring for the full
    # rationale (DST exemption, team-level-not-per-lineup stack/bring-back
    # exemption). An explicit --player-exposure entry for a player_id
    # always wins over this flag's computed cap for that same id -- this
    # only fills in gaps the user hasn't already named themselves.
    if args.dart_exposure_cap is not None:
        if showdown_mode:
            parser.error(
                "--dart-exposure-cap is not supported for Showdown slates "
                "yet (classic only -- Ad Hoc Session A6)."
            )
        if not 0.0 <= args.dart_exposure_cap <= 1.0:
            parser.error("--dart-exposure-cap must be between 0.0 and 1.0.")
        if not args.n_lineups:
            print(
                "NOTE: --dart-exposure-cap was set but --n-lineups was not "
                "-- exposure has no meaning for a single lineup, ignored "
                "for this build.", file=sys.stderr,
            )
        else:
            dart_overrides = compute_dart_exposure_overrides(
                _format_probe, args.dart_floor_threshold, args.dart_exposure_cap,
                args.stack_mode, stack_positions, stack_teams, stack_games,
                args.mini_stack_type, args.stack_candidate_pool,
                args.stack_diversify, args.bring_back,
                dog_candidates=args.stack_dog_candidates,
            )
            player_exposure = player_exposure or {}
            newly_capped = {
                pid: pct for pid, pct in dart_overrides.items()
                if pid not in player_exposure
            }
            player_exposure.update(newly_capped)
            if newly_capped:
                # Most of these are bench/inactive-caliber names the solver
                # was never going to roster anyway (this cap is a harmless
                # no-op for them) -- naming all of them would be noise, not
                # signal, so only list names when the list is short enough
                # to actually be useful; otherwise just the count.
                if len(newly_capped) <= 15:
                    name_lookup = _format_probe.set_index("player_id")["player_name"]
                    capped_names = sorted(name_lookup.get(pid, pid) for pid in newly_capped)
                    detail = ": " + ", ".join(capped_names)
                else:
                    detail = " (mostly bench-caliber names never in contention -- see per-player exposure in the run's own output for who it actually affected)"
                print(
                    f"Dart exposure cap: {len(newly_capped)} player(s) with "
                    f"statline_p10 < {args.dart_floor_threshold} capped at "
                    f"{args.dart_exposure_cap:.0%} (DST and this batch's own "
                    f"stack team(s) exempt, bring-back side NOT exempt){detail}"
                )

    # Wk8 postmortem cheap-filler-pattern item (2026-10-30) --
    # --cheap-filler-exposure-cap. See that flag's own help text and
    # compute_cheap_filler_exposure_overrides()'s docstring for the full
    # rationale. Same precedence as --dart-exposure-cap: an explicit
    # --player-exposure entry always wins; checked against player_exposure
    # as it stands after the dart-cap block above, so a player already
    # dart-capped keeps that cap instead of being overwritten here.
    if args.cheap_filler_exposure_cap is not None:
        if showdown_mode:
            parser.error(
                "--cheap-filler-exposure-cap is not supported for Showdown "
                "slates yet (classic only)."
            )
        if not 0.0 <= args.cheap_filler_exposure_cap <= 1.0:
            parser.error("--cheap-filler-exposure-cap must be between 0.0 and 1.0.")
        if args.cheap_filler_salary_max <= 0:
            parser.error(
                "--cheap-filler-exposure-cap requires --cheap-filler-"
                "salary-max > 0 to say which players it applies to."
            )
        if not args.n_lineups:
            print(
                "NOTE: --cheap-filler-exposure-cap was set but --n-lineups "
                "was not -- exposure has no meaning for a single lineup, "
                "ignored for this build.", file=sys.stderr,
            )
        else:
            filler_overrides = compute_cheap_filler_exposure_overrides(
                _format_probe, args.cheap_filler_salary_max, args.cheap_filler_exposure_cap,
                args.stack_mode, stack_positions, stack_teams, stack_games,
                args.mini_stack_type, args.stack_candidate_pool,
                args.stack_diversify, args.bring_back,
                dog_candidates=args.stack_dog_candidates,
            )
            player_exposure = player_exposure or {}
            newly_capped = {
                pid: pct for pid, pct in filler_overrides.items()
                if pid not in player_exposure
            }
            player_exposure.update(newly_capped)
            if newly_capped:
                if len(newly_capped) <= 15:
                    name_lookup = _format_probe.set_index("player_id")["player_name"]
                    capped_names = sorted(name_lookup.get(pid, pid) for pid in newly_capped)
                    detail = ": " + ", ".join(capped_names)
                else:
                    detail = " (see per-player exposure in the run's own output for who it actually affected)"
                print(
                    f"Cheap filler exposure cap: {len(newly_capped)} player(s) "
                    f"<= ${args.cheap_filler_salary_max} capped at "
                    f"{args.cheap_filler_exposure_cap:.0%} (this batch's own "
                    f"stack team(s) exempt, bring-back side NOT exempt){detail}"
                )

    # Session 12 -- decisions #36-38.
    max_team_players = (
        parse_team_cap_list(args.max_team_players, "--max-team-players")
        if args.max_team_players else None
    )
    max_game_players = (
        parse_game_cap_list(args.max_game_players, "--max-game-players")
        if args.max_game_players else None
    )
    if max_team_players or max_game_players:
        pool_teams = set(load_final_projections(args.site, args.slate_id, quiet=True)["team"])
        if max_team_players:
            unknown_teams = set(max_team_players) - pool_teams
            if unknown_teams:
                print(
                    f"NOTE: --max-team-players references team(s) not in "
                    f"this slate's pool: {sorted(unknown_teams)} (typo, or "
                    f"a bye) -- that cap will be a no-op (decision #38).",
                    file=sys.stderr,
                )
        if max_game_players:
            for game_key in max_game_players:
                missing = game_key - pool_teams
                if missing:
                    print(
                        f"NOTE: --max-game-players references team(s) not "
                        f"in this slate's pool: {sorted(missing)} (typo, "
                        f"or a bye) -- that cap will be a no-op "
                        f"(decision #38).", file=sys.stderr,
                    )

    group_player_ids, group_min_count = (
        parse_group_min_spec(args.require_n_from_group, "--require-n-from-group")
        if args.require_n_from_group else (None, 0)
    )
    if group_player_ids and showdown_mode:
        parser.error(
            "--require-n-from-group is classic-only for now (Showdown's own "
            "chalk/ownership levers were dropped for the same pre-lock-"
            "accuracy reason -- see SHOWDOWN_RULES.md rule 10)."
        )

    # Session 15 -- participation floor. Originally scoped to classic
    # slates only, on the theory that Showdown's role/position model
    # (one player occupies Captain/MVP or FLEX, any position eligible
    # anywhere) wouldn't map onto a QB/RB/TE position-keyed floor the
    # same way. Bug fix (found live, Sep 2026, Greg's real Week 1 FD
    # Showdown build): that theory was wrong -- apply_participation_
    # floor() only ever filters the candidate pool by position +
    # participation_effective before the solve even starts; it has no
    # dependency on roster-slot structure at all, and a Showdown pool's
    # duplicated CPT/FLEX rows share the same player_id/position/
    # participation_effective, so filtering drops both rows for a
    # suppressed player cleanly. With this gap, an inactive/emergency
    # QB priced at the salary floor (e.g. a real Week 1 build rostering
    # a $1,000 third-string QB with 0.8% ownership purely as cap filler)
    # had nothing stopping him from filling a FLEX slot on a Showdown
    # build, same failure mode Session 15 already fixed for classic.
    participation_floors = (
        parse_participation_floors(args.participation_floors, "--participation-floors")
        if args.participation_floors else {}
    )

    # Decision #47 -- Showdown-only min-team-players floor.
    min_team_players = (
        parse_team_cap_list(args.min_team_players, "--min-team-players")
        if args.min_team_players else None
    )
    if min_team_players:
        validate_min_team_players_feasibility(args.site, min_team_players)
        pool_teams = set(load_final_projections(args.site, args.slate_id, quiet=True)["team"])
        unknown_teams = set(min_team_players) - pool_teams
        if unknown_teams:
            parser.error(
                f"--min-team-players references team(s) not in this "
                f"Showdown pool: {sorted(unknown_teams)} -- a Showdown "
                f"pool only has 2 teams, so (unlike --max-team-players) an "
                f"unknown team here can never be satisfied and isn't "
                f"treated as a harmless no-op."
            )

    # WK3 postmortem §2/§3 Showdown construction rules -- parsed once,
    # used by both the multi- and single-lineup Showdown call sites below.
    if args.sd_cheap_tier_range:
        _lo, _hi = args.sd_cheap_tier_range.split(":")
        sd_cheap_tier_range = (float(_lo), float(_hi))
    else:
        sd_cheap_tier_range = (600, 1000)
    sd_exclude_cpt_positions = (
        {p.strip().upper() for p in args.sd_exclude_cpt_positions.split(",") if p.strip()}
        if args.sd_exclude_cpt_positions else None
    )

    if showdown_mode:
        if args.n_lineups:
            lineups, exposure_count, n_generated = build_multi_showdown_lineup(
                args.site, args.slate_id, n_lineups=args.n_lineups,
                max_exposure_pct=args.max_exposure, uniqueness=args.uniqueness,
                randomization_pct=args.randomization_pct,
                randomization_mode=args.randomization_mode,
                anchor_first_lineup=args.anchor_first_lineup,
                seed=args.seed, lam=args.lam,
                locked_player_ids=locked_player_ids,
                locked_role_map=locked_role_map,
                excluded_player_ids=excluded_player_ids,
                min_salary=min_salary, min_projection=args.min_projection,
                max_team_players=max_team_players,
                min_team_players=min_team_players,
                participation_floors=participation_floors,
                thumbs_up_ids=thumbs_up_ids, thumbs_down_ids=thumbs_down_ids,
                thumbs_up_row_roles=thumbs_up_row_roles, thumbs_down_row_roles=thumbs_down_row_roles,
                player_exposure=player_exposure,
                excluded_row_roles=excluded_row_roles,
                require_cpt_qb=args.sd_require_cpt_qb,
                cheap_tier_penalty=args.sd_cheap_tier_penalty,
                cheap_tier_range=sd_cheap_tier_range,
                stack_cap=args.sd_stack_cap,
                stack_cap_penalty=args.sd_stack_cap_penalty,
                qb_partner_bonus=args.sd_qb_partner_bonus,
                exclude_cpt_positions=sd_exclude_cpt_positions,
                k_cpt_penalty=args.sd_k_cpt_penalty,
                heavy_side_cpt_penalty=args.sd_heavy_side_cpt_penalty,
                exclude_skill_vs_opp_dst=not args.allow_skill_vs_opp_dst,
            )
            if args.request_id:
                out_path = OUTPUT_DIR / "ui_requests" / f"{args.request_id}.csv"
                out_path.parent.mkdir(parents=True, exist_ok=True)
            else:
                out_path = _multi_lineups_path(args.site, args.slate_id, args.client_id)
            lineups.to_csv(out_path, index=False)

            exposure_cap = max(1, math.floor(args.max_exposure * args.n_lineups))
            override_note = f", {len(player_exposure)} player(s) using a custom cap" if player_exposure else ""
            top_exposure = sorted(exposure_count.items(), key=lambda kv: kv[1], reverse=True)[:10]
            print(f"[{config['label']}] Generated {n_generated}/{args.n_lineups} Showdown "
                  f"lineup(s) for slate {args.slate_id} (exposure cap: "
                  f"{exposure_cap}/{args.n_lineups} lineups = {args.max_exposure:.0%}{override_note})")
            _print_control_summary(locked_player_ids, excluded_player_ids,
                                    thumbs_up_ids, thumbs_down_ids, player_exposure,
                                    thumbs_up_row_roles, thumbs_down_row_roles)
            print("Top exposure (player_id: times used):")
            for pid, cnt in top_exposure:
                if cnt > 0:
                    print(f"  {pid}: {cnt}/{n_generated}")
            summary = lineups.groupby("lineup_id").agg(
                total_salary=("salary", "sum"), total_projection=("projection", "sum")
            )
            summary["lineup_value"] = (
                summary["total_projection"] / (summary["total_salary"] / 1000)
            ).round(2)
            summary["total_projection"] = summary["total_projection"].round(2)
            print("Per-lineup summary (lineup_id: salary used, total projection, value):")
            print(summary.to_string())
            print(f"Wrote {out_path}")
            _run_construction_lint(out_path, args.site, args.slate_id, args.preset, args.n_lineups)
        else:
            lineup = build_single_showdown_lineup(
                args.site, args.slate_id,
                randomization_pct=args.randomization_pct,
                randomization_mode=args.randomization_mode,
                rng=np.random.default_rng(args.seed) if args.randomization_pct > 0 else None,
                locked_player_ids=locked_player_ids,
                locked_role_map=locked_role_map,
                excluded_player_ids=excluded_player_ids,
                min_salary=min_salary, min_projection=args.min_projection, lam=args.lam,
                max_team_players=max_team_players,
                min_team_players=min_team_players,
                participation_floors=participation_floors,
                thumbs_up_ids=thumbs_up_ids, thumbs_down_ids=thumbs_down_ids,
                thumbs_up_row_roles=thumbs_up_row_roles, thumbs_down_row_roles=thumbs_down_row_roles,
                excluded_row_roles=excluded_row_roles,
                require_cpt_qb=args.sd_require_cpt_qb,
                cheap_tier_penalty=args.sd_cheap_tier_penalty,
                cheap_tier_range=sd_cheap_tier_range,
                stack_cap=args.sd_stack_cap,
                stack_cap_penalty=args.sd_stack_cap_penalty,
                qb_partner_bonus=args.sd_qb_partner_bonus,
                exclude_cpt_positions=sd_exclude_cpt_positions,
                k_cpt_penalty=args.sd_k_cpt_penalty,
                heavy_side_cpt_penalty=args.sd_heavy_side_cpt_penalty,
                exclude_skill_vs_opp_dst=not args.allow_skill_vs_opp_dst,
            )
            if args.request_id:
                out_path = OUTPUT_DIR / "ui_requests" / f"{args.request_id}.csv"
                out_path.parent.mkdir(parents=True, exist_ok=True)
            else:
                out_path = OUTPUT_DIR / f"lineup_single_{args.site}_{args.slate_id}.csv"
            lineup.to_csv(out_path, index=False)

            showdown_cap = SITE_CONFIGS[args.site]["showdown"]["salary_cap"]
            total_salary = lineup["salary"].sum()
            total_points = lineup["projection"].sum()
            lineup_value = round(total_points / (total_salary / 1000), 2) if total_salary else 0.0
            print(f"[{config['label']}] Optimal single Showdown lineup for slate {args.slate_id}:")
            _print_control_summary(locked_player_ids, excluded_player_ids, thumbs_up_ids, thumbs_down_ids,
                                    None, thumbs_up_row_roles, thumbs_down_row_roles)
            print(lineup.to_string(index=False))
            print(f"Total salary: {total_salary} / {showdown_cap} ({showdown_cap - total_salary} remaining)")
            print(f"Total projected points: {total_points:.2f}")
            print(f"Lineup value: {lineup_value} pts/$1000")
            print(f"Wrote {out_path}")
            _run_construction_lint(out_path, args.site, args.slate_id, args.preset, args.n_lineups)
        return

    if args.n_lineups:
        lineups, exposure_count, n_generated = build_multi_lineup(
            args.site, args.slate_id, n_lineups=args.n_lineups,
            max_exposure_pct=args.max_exposure,
            uniqueness=args.uniqueness,
            randomization_pct=args.randomization_pct,
            randomization_mode=args.randomization_mode,
            anchor_first_lineup=args.anchor_first_lineup,
            seed=args.seed,
            stack_diversify=args.stack_diversify,
            locked_player_ids=locked_player_ids,
            excluded_player_ids=excluded_player_ids,
            min_salary=min_salary, min_projection=args.min_projection,
            min_total_ownership=args.min_total_ownership,
            own_penalty=args.own_penalty,
            flex_positions=flex_positions,
            lam=args.lam,
            max_team_players=max_team_players, max_game_players=max_game_players,
            group_player_ids=group_player_ids, group_min_count=group_min_count,
            participation_floors=participation_floors,
            thumbs_up_ids=thumbs_up_ids, thumbs_down_ids=thumbs_down_ids,
            player_exposure=player_exposure,
            position_exposure=position_exposure,
            flex_position_cap=flex_position_cap,
            exclude_skill_vs_opp_dst=not args.allow_skill_vs_opp_dst,
            classic_shape=classic_shape,
            pool_slack_share=args.pool_slack_share,
            pool_slack_amount=args.pool_slack_amount,
            **stack_kwargs,
        )
        if args.request_id:
            out_path = OUTPUT_DIR / "ui_requests" / f"{args.request_id}.csv"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            lineups.to_csv(out_path, index=False)
            # Session 15 (Pre-Season Hardening), decision #B2 -- REAL BUG,
            # found while tracing why pivot suggestions never generate for
            # a real UI-built batch, not assumed. Every real "Build
            # Lineups" click in the deployed UI goes through
            # optimizer_api.js's dispatch, which always supplies a
            # request_id (a fresh UUID every click) -- so this branch, not
            # the `else` below, is what ACTUALLY runs for every real slate.
            # Before this fix, the only file written was the request_id-
            # keyed one above, used solely for the UI's poll-and-download
            # round trip -- output/lineups_multi_{site}_{slate_id}.csv (the
            # deterministic, slate-keyed name refresh_data.yml's pivot gate
            # and pivot_finder.py's load_lineup_players() both look for)
            # was NEVER written by a real UI build, only by a manual CLI
            # run with no --request-id, which real usage never does either.
            # Fixed by ALSO writing the slate-keyed copy here -- "most
            # recent batch wins" is the correct semantics for a pivot
            # source (pivots should reflect what you most recently built,
            # not some earlier historical batch), and this is a pure
            # addition: the request_id file and the UI's poll/download
            # behavior are completely unchanged.
            slate_path = _multi_lineups_path(args.site, args.slate_id, args.client_id)
            lineups.to_csv(slate_path, index=False)
            out_path = slate_path  # for the "Wrote {out_path}" log line below
            # The UI polls ui_requests/{request_id}.lint.txt -- lint the request-keyed file, not the slate copy.
            lint_path = OUTPUT_DIR / "ui_requests" / f"{args.request_id}.csv"
        else:
            out_path = _multi_lineups_path(args.site, args.slate_id, args.client_id)
            lineups.to_csv(out_path, index=False)
            lint_path = out_path

        exposure_cap = max(1, math.floor(args.max_exposure * args.n_lineups))
        override_note = f", {len(player_exposure)} player(s) using a custom cap" if player_exposure else ""
        top_exposure = sorted(exposure_count.items(), key=lambda kv: kv[1], reverse=True)[:10]

        print(f"[{config['label']}] Generated {n_generated}/{args.n_lineups} lineups "
              f"for slate {args.slate_id} (exposure cap: {exposure_cap}/{args.n_lineups} "
              f"lineups = {args.max_exposure:.0%}{override_note}"
              + (f", randomization: {args.randomization_pct:.0f}%)" if args.randomization_pct > 0 else ", randomization: off)"))
        _print_control_summary(locked_player_ids, excluded_player_ids,
                                thumbs_up_ids, thumbs_down_ids, player_exposure)
        if group_player_ids:
            print(f"Require-N-from-group: >= {group_min_count} of {sorted(group_player_ids)} in every lineup")
        print("Top exposure (player_id: times used):")
        for pid, cnt in top_exposure:
            if cnt > 0:
                print(f"  {pid}: {cnt}/{n_generated}")
        # Session 8 (this session) addition -- per-lineup value summary, so
        # a batch can be scanned at a glance for anything that looks off
        # (unusually low total salary used, or a lineup_value well below
        # the rest of the batch) without opening the CSV.
        summary = lineups.groupby("lineup_id").agg(
            total_salary=("salary", "sum"), total_projection=("projection", "sum")
        )
        summary["lineup_value"] = (
            summary["total_projection"] / (summary["total_salary"] / 1000)
        ).round(2)
        summary["total_projection"] = summary["total_projection"].round(2)
        print("Per-lineup summary (lineup_id: salary used, total projection, value):")
        print(summary.to_string())
        print(f"Wrote {out_path}")
        _run_construction_lint(lint_path, args.site, args.slate_id, args.preset, args.n_lineups)
    else:
        lineup = build_single_lineup(
            args.site, args.slate_id,
            randomization_pct=args.randomization_pct,
            randomization_mode=args.randomization_mode,
            rng=np.random.default_rng(args.seed) if args.randomization_pct > 0 else None,
            locked_player_ids=locked_player_ids,
            excluded_player_ids=excluded_player_ids,
            min_salary=min_salary, min_projection=args.min_projection,
            min_total_ownership=args.min_total_ownership,
            own_penalty=args.own_penalty,
            flex_positions=flex_positions,
            lam=args.lam,
            max_team_players=max_team_players, max_game_players=max_game_players,
            group_player_ids=group_player_ids, group_min_count=group_min_count,
            participation_floors=participation_floors,
            thumbs_up_ids=thumbs_up_ids, thumbs_down_ids=thumbs_down_ids,
            exclude_skill_vs_opp_dst=not args.allow_skill_vs_opp_dst,
            classic_shape=classic_shape,
            **stack_kwargs,
        )
        if args.request_id:
            out_path = OUTPUT_DIR / "ui_requests" / f"{args.request_id}.csv"
            out_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            out_path = OUTPUT_DIR / f"lineup_single_{args.site}_{args.slate_id}.csv"
        lineup.to_csv(out_path, index=False)

        total_salary = lineup["salary"].sum()
        total_points = lineup["projection"].sum()
        lineup_value = round(total_points / (total_salary / 1000), 2) if total_salary else 0.0
        print(f"[{config['label']}] Optimal single lineup for slate {args.slate_id}"
              + (f" (randomization: {args.randomization_pct:.0f}%):" if args.randomization_pct > 0 else ":"))
        _print_control_summary(locked_player_ids, excluded_player_ids, thumbs_up_ids, thumbs_down_ids)
        print(lineup.to_string(index=False))
        print(f"Total salary: {total_salary} / {config['salary_cap']} "
              f"({config['salary_cap'] - total_salary} remaining)")
        print(f"Total projected points: {total_points:.2f}")
        print(f"Lineup value: {lineup_value} pts/$1000")
        print(f"Wrote {out_path}")
        _run_construction_lint(out_path, args.site, args.slate_id, args.preset, args.n_lineups)


if __name__ == "__main__":
    # Session 7.2c hotfix (real live testing this session): RuntimeError is
    # this file's consistent signal for "the requested settings/pool
    # combination is infeasible" (decisions #21/#24, solver infeasibility,
    # "no lineups could be generated") -- never an internal bug (verified:
    # every raise RuntimeError(...) site in this file is one of those
    # cases). A full Python traceback for that case reads as "the system is
    # broken" to someone who just picked an incompatible combination of
    # controls (e.g. --bring-back against a pool whose real opponents
    # aren't present) -- print just the clean message instead. Any OTHER
    # exception type still gets its full traceback unchanged, since that
    # DOES mean something unexpected broke and needs real debugging.
    try:
        main()
    except RuntimeError as e:
        print(f"\nCould not generate a lineup with the current settings: {e}", file=sys.stderr)
        sys.exit(1)
