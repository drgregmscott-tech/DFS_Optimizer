"""Real DK points per game for AI-probe over/under-projection checks.

Why this exists (2026-11-29): the probe workflow used to check "over/under
projected" claims against final_projections' `season_avg` / `recent_form`.
Neither is an actual result. In build_projections_statline.py,
season_avg = final_projection / market_factor and
recent_form = season_avg * usage_trend_ratio, so comparing the projection
with either only reads back its own Vegas and usage adjustments.

This reads what the player actually scored, from weekly_stats_<season>,
for weeks strictly before --week.

Usage:
    python scripts/probe_actuals.py --week 12 --slate-file output/<final_projections>.csv "Kyle Pitts Sr." "Justice Hill"

Limits: DK points are rebuilt from nflverse stats (PPR plus the 300/100/100
yard bonuses, with INT and lost fumble at -1), so small differences from
DK's official scoring are possible. Only games with a stat row count, so a
game played with no recorded stats is missing and the average can read
high. Games from a previous team are included.
"""
import argparse
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def dk_points(w: pd.DataFrame) -> pd.Series:
    def col(name: str) -> pd.Series:
        return w[name].fillna(0)

    # nflverse PPR charges -2 per INT / lost fumble; DK charges -1.
    giveaways = (col("passing_interceptions") + col("sack_fumbles_lost")
                 + col("rushing_fumbles_lost") + col("receiving_fumbles_lost"))
    bonuses = 3 * ((col("passing_yards") >= 300).astype(int)
                   + (col("rushing_yards") >= 100).astype(int)
                   + (col("receiving_yards") >= 100).astype(int))
    return col("fantasy_points_ppr") + giveaways + bonuses


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+", help="player_name as spelled in the slate file")
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--week", type=int, required=True)
    ap.add_argument("--slate-file", required=True)
    args = ap.parse_args()

    slate = pd.read_csv(args.slate_file)
    w = pd.read_parquet(DATA_DIR / f"weekly_stats_{args.season}.parquet")
    w = w[(w["season_type"] == "REG") & (w["week"] < args.week)].copy()
    w["dk"] = dk_points(w)
    team = w.groupby(["team", "week"])["targets"].sum()

    for name in args.names:
        hit = slate[slate["player_name"] == name]
        if hit.empty:
            print(f"{name}: NOT FOUND in slate file")
            continue
        r = hit.iloc[0]
        g = w[w["player_id"] == r["player_id"]].sort_values("week")
        head = (f"{name} ({r['position']}, {r['team']}) "
                f"proj={r['final_projection']:.1f} vegas={r['vegas_factor']:.2f}")
        if g.empty:
            print(f"{head} | no {args.season} games before wk{args.week}")
            continue
        print(f"{head} | DK/g season {g['dk'].mean():.1f} (n={len(g)}), "
              f"last4 {g['dk'].tail(4).mean():.1f}, last3 {g['dk'].tail(3).mean():.1f} "
              f"| DK file avg {r.get('dk_avg_ppg', float('nan'))}")
        for _, x in g.tail(5).iterrows():
            share = x["targets"] / max(team.loc[(x["team"], x["week"])], 1)
            print(f"    wk{int(x['week']):<2} {x['team']:3s} car={int(x['carries']):2d} "
                  f"tgt={int(x['targets']):2d} ({share:.0%}) dk={x['dk']:.1f}")


if __name__ == "__main__":
    main()
