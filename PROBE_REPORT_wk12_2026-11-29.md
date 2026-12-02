# Wk12 AI-probe cross-check (2026-11-29)

Slate: `output/final_projections_dk_dk_classic_wk12_main_29Nov2026.csv`, refresh committed
10:58 UTC (4:58 AM CT) today. Local checkout was 197 commits behind and was pulled first.
Build-derived pool: `ea0c6653` (committed 5:16 AM CT, after the refresh).

## Read first

- **`season_avg` and `recent_form` are not actual results.** In this engine
  `season_avg` = `final_projection` / Vegas factor, and `recent_form` = `season_avg` x usage trend
  (`build_projections_statline.py` ~1673-1705). Comparing the projection with either is circular.
  The probe template said to use them for over/under calls (corrected 2026-11-29), and the
  Wk11 report did. Every over/under call below uses real DK points per game, Wk1-11, rebuilt
  from `weekly_stats_2026` (`scripts/probe_actuals.py`; small scoring differences from DK are
  possible).
- **The pasted answers came from an older question set.** They cover six questionable players.
  Today's file has Tee Higgins and Mike Evans QUESTIONABLE (David Njoku too), and the chat
  addressed none of them. Check inactives. The chat also answered none of the current
  build-derived section (Justice Hill was covered as a fringe name).
- Every availability claim matches our file: Tuten, A.J. Brown, Maye, Doubs, Cooper, Herbert,
  Purdy, Brian Robinson OUT; Darnold and Marks active (Marks at 0.8 participation).
  No rebuild is needed for these.
- Matchup traps: no matchup signal exists for QB/RB/WR/TE (`matchup_factor` = 1.0). Only game
  script (`vegas_factor`) can be checked. The SF run-defense claim and the CIN rain claim
  were not verified.

## Correction (later 2026-11-29): false snap cut on WAS and CIN

`data/snap_counts_2026.parquet` has no Wk11 rows for WAS or CIN.
`build_snap_role_features` scores a stat row with no snap row as 0 snaps, and it only re-pulls
when the file's newest week is older than week-1. Most WAS/CIN RB/WR/TE are therefore cut by up
to 1.5 points in today's DK file (Antonio Williams, Okonkwo, Diggs, Chase, Higgins, Chase Brown
and others). **Fixed (f85541bc) and rebuilt** (refresh run 46257964549, success). Antonio
Williams 7.8 -> 9.3, Okonkwo 8.0 -> 9.4, Diggs 11.0 -> 12.2, Chase 20.9 -> 22.2, Higgins
14.4 -> 16.8, Croskey-Merritt 8.3 -> 9.2, Gesicki 5.8 -> 7.0. Chase Brown stays 13.9: with real
Wk11 snaps his -1.5 cut remains. No other checked projection or injury status moved materially.
Lineup pools built before this refresh are stale.

## Claim by claim

Beneficiaries and roles:
- **Rodriguez (Tuten out):** agree on role. He gets +4.2 vacancy points (12.4 proj). He has
  averaged 6.0 actual and never topped 11 carries. Abdullah (+2.0) and LeQuint Allen (+0.9)
  also get a share. The 18-touch figure is conditional on a JAX lead and not checkable. He is
  48.9% owned in our model (chat 45.8%), so the main risk is a thin-history chalk back.
- **JAX passing up:** Parker Washington's 28.5% target share is out. Thomas +2.7, Cameron +2.5.
  Meyers gets 0 by design (the top remaining WR cell did not improve held-out testing). He is
  9.8 proj vs 9.4 actual. Agree.
- **Bijan / Hebert:** agree. Bijan 78% carry share, 18.0 proj (20.7 actual, Vegas 0.82).
  Herbert 4.5.
- **A.J. Brown out, no beneficiary:** NE target share goes Hollins 19.5%, Douglas 17.1%,
  Henry 14.4%, Raridon 13.5%. Nobody stands out. Agree.
- **Cooper out, no clear beneficiary:** Wilson 14.2, Mitchell 9.5, Shepard 1.9 at 0.2
  participation. Agree.
- **Montgomery / Marks:** 10.6 and 9.6. A split, consistent with the chat.
- **Richardson, Mac Jones, Uiagalelei:** 13.7, 13.4, 10.9. Starter-level numbers. The chat says
  this is Uiagalelei's first start; our data shows 1 prior game played.
- **Henry under 70% snaps, Hill steady:** confirmed (Henry 45-55% over Wk7-11).

Named players:
- **Gordon:** carries 25, 19, 16, 20, 11 (Wk7-11), so down is confirmed. "Targets up" is weak:
  16% then 9% share. Proj 12.8 vs 12.2 season and 9.6 last four, even with Vegas 0.81.
  Overprojected. The script is already partly priced, so thumbs down, not exclude.
- **Charbonnet:** 3 games, 8.3 DK/game, none over 10 PPR. Proj 11.1. Overprojected. His carries
  did rise (6, 16, 20), which cuts against "steady and low". Small sample.
- **Hill:** 15.2 DK over his last three vs 8.0 season, proj 10.2. Snaps flat at 46-55% and
  targets 8, 3, 7, 5 after Wk7, so the jump is production more than role. No action.
- **Pitts:** 5.3 DK last three, 7.9 season, proj 8.6. Wk10 12% share confirmed. Overprojected.
- **Mason Taylor:** 4.2 last three, proj 6.6. His 7.2 season average leans on one 25-point game.
  The chat's snap figure is a week old (Wk11: 83% snaps, 2 targets). Overprojected.
- **Hutchinson, M. Washington, Bateman, Barner:** chat skipped them. Data: 8.5 / 9.1 / 6.9 / 7.5
  proj vs 10.7 / 9.9 / 6.7 / 8.2 last four. No flag.

Chalk (ownership, not bucketed): Rodriguez 48.9 (chat 45.8), Skattebo 33.3 (35.9), Meyers 46.5
(49.8 vs 14.1), Lawrence 21.5 (23; we have Burrow slightly higher at 22.9). **Hockenson 8.0 vs
chat 25%+** (FFC 13.7) is the one big gap.
- **Chase Brown "bad chalk":** not confirmed. 13.9 proj vs 14.0 season, 15.8 last three, and a
  -1.5 snap adjustment is already in it.
- **Skattebo:** 14.8 vs 16.1 last four. Agree.
- **DST:** we have NE first (9.6, 33.9% owned). Seattle at $2,800 is only 6.3, so we do not see
  it as a standout value.

Blowouts: implied totals match (JAX 31.1 vs TEN 17.2; MIA 17.1; ATL 17.4). Lawrence is 23.2
proj vs 20.7 actual. We found no separate early-pull adjustment, so treat that as a small
unpriced risk.

Cheap-value finder: its DK fringe list now includes Thomas, Cameron and Rodriguez, which the
chat's question set did not ask about. The chat surfaced no new cheap skill player.

## Build-derived players (chat silent: these verdicts rest on our data only)

Hockenson, Strange, Schultz and Elijah Higgins get a thumb below. The rest are in "checked".

## Frontend action list

**Thumbs up:**
- T.J. Hockenson: underprojected. 9.2 vs 11.1 season, 11.5 last three, with Addison out and Vegas 1.13. Modest; note the chat expects far more ownership than we do.

**Thumbs down:**
- Ollie Gordon II: carries down, proj 12.8 vs 9.6 last four, MIA implied 17.1.
- Zach Charbonnet: proj 11.1 vs 8.3 actual (3 games).
- Kyle Pitts Sr.: proj 8.6 vs 5.3 last three, ATL implied 17.4.
- Mason Taylor: proj 6.6 vs 4.2 last three.
- Brian Thomas Jr.: proj 8.3 vs 5.7 last four, about 3 targets a game, about 50% snaps, 20% owned. The lift is vacancy plus Vegas 1.46.
- Brenton Strange: proj 8.6 vs 5.9 last three, target share 8-9% over Wk9-11. The lift is Vegas 1.46. (Our data only.)
- Dalton Schultz: targets 6, 6, 4, 2, 1; proj 6.7 vs 5.5 last three. (Our data only.)
- Elijah Higgins: proj 4.4 vs 2.5 last three, 1 target in Wk11. (Our data only.)

**Exclude (high-risk trap):**
- none

**Checked, no bust-risk flag** (not a safety claim):
- Chris Rodriguez Jr. (role confirmed; thin history at heavy chalk)
- Josh Cameron (7 targets in Wk11; proj 7.6 vs 8.2 last three, but one 15.7 game drives that)
- Xavier Hutchinson (chat skipped; target share swings, 25% then 12%)
- AJ Barner (chat skipped)
- Rashod Bateman (chat skipped; 17% share in Wk11)
- Malik Washington (chat skipped)
- Justice Hill (see above)
- Mack Hollins (8.0 vs 10.2 last three; NE has a backup QB)
- Antonio Williams (7.8 vs 14.0 last three, a possible underprojection, but a 21-point Wk11 drives much of it and Wk10 was 2 targets)
- Nate Boerkircher (punt, 0.8 participation)
- Charlie Kolar (Wk11: 50% snaps, 1 target; proj 4.6 already low)
- Kenyon Sadiq
- Greg Dulcich (2.2 last three is poor, but 21% target share in Wk11)
- Eli Raridon
- Gunnar Helm
- Chig Okonkwo
- Hunter Henry (7.6 vs 5.6 last three; mild, backup QB)
- Mark Andrews
