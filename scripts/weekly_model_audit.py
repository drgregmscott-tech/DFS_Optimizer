"""
weekly_model_audit.py
=====================

Automated weekly NFL projection accuracy scorecard & report-only sensitivity
audit. Runs unattended on `data/projection_error_log.csv` (does NOT require
manual contest-export CSV downloads for projection accuracy).

Governance (anti-overfitting, matching grade_accuracy_week.py & CLAUDE.md):
  - NEVER auto-mutates any projection, ownership, DST, or scoring config.
  - Flags drift for human postmortem review only.
  - Keeps DK and FD strictly separate (never pooled into one number).
  - Keeps Classic and Showdown strictly separate.
  - Error / bias sign convention:
        error = actual_fpts - final_projection
        bias  = mean(actual_fpts - final_projection)
    Positive bias = model under-projected; negative bias = model over-projected.

Writes:
  output/weekly_accuracy_report.md
  output/weekly_accuracy_summary.json

Pure Python / NumPy / Pandas (zero scipy).

Usage:
  python scripts/weekly_model_audit.py
  python scripts/weekly_model_audit.py --season 2026 --rolling-weeks 4
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
ARCHIVE_DIR = DATA_DIR / "final_projections_archive"
OUTPUT_DIR = REPO_ROOT / "output"
SCRIPTS_DIR = Path(__file__).resolve().parent
LOG_PATH = DATA_DIR / "projection_error_log.csv"

DEFAULT_OUT_MD = OUTPUT_DIR / "weekly_accuracy_report.md"
DEFAULT_OUT_JSON = OUTPUT_DIR / "weekly_accuracy_summary.json"
DEFAULT_ROLLING_WEEKS = 4

sys.path.insert(0, str(SCRIPTS_DIR))
from grade_accuracy_week import (  # noqa: E402
    ENGINE_CODE,
    GOVERNING_CONFIGS_BY_SITE,
    MATERIAL,
    TIERS,
    Z_PERSIST,
    Z_WEEK,
)
from ingest_salaries import normalize_name  # noqa: E402

CURSE_THRESHOLDS = {
    "dk": {"watch": -0.75, "action": -1.25},
    "fd": {"watch": -0.75, "action": -1.25},
}
POS_ORDER = ["QB", "RB", "WR", "TE", "DST", "K"]
SCALE_GRID = [0.94, 0.96, 0.98, 1.00, 1.02, 1.04]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _git(*args: str) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        return res.stdout.strip()
    except OSError:
        return ""


def _last_commit_date(rel_path: str) -> pd.Timestamp | None:
    out = _git("log", "-1", "--format=%cI", "--", rel_path)
    if not out:
        return None
    try:
        return pd.Timestamp(out)
    except Exception:
        return None


def _fmt_num(v, fmt: str = "{:.3f}") -> str:
    if v is None:
        return "-"
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return str(v)
    if not np.isfinite(fv):
        return "-"
    return fmt.format(fv)


def md_table(rows: list[dict], columns: list[str], fmts: dict[str, str] | None = None) -> str:
    if not rows:
        return "_No qualifying rows._"
    fmts = fmts or {}
    lines = [
        "| " + " | ".join(columns) + " |",
        "|" + "|".join("---" for _ in columns) + "|",
    ]
    for row in rows:
        cells = []
        for c in columns:
            val = row.get(c)
            if c in fmts:
                cells.append(_fmt_num(val, fmts[c]))
            elif isinstance(val, (float, np.floating)):
                cells.append(_fmt_num(val, "{:.3f}"))
            elif val is None or (isinstance(val, float) and not np.isfinite(val)):
                cells.append("-")
            else:
                cells.append(str(val))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _json_safe(obj):
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj) if np.isfinite(obj) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def _resolve_proj_rel(site: str, slate_id: str) -> str | None:
    arch = ARCHIVE_DIR / f"{site}_{slate_id}.csv"
    if arch.exists():
        return f"data/final_projections_archive/{site}_{slate_id}.csv"
    out = OUTPUT_DIR / f"final_projections_{site}_{slate_id}.csv"
    if out.exists():
        return f"output/final_projections_{site}_{slate_id}.csv"
    return None


# ---------------------------------------------------------------------------
# Loading & enrichment
# ---------------------------------------------------------------------------

def load_and_enrich_log(season: int | None = None) -> tuple[pd.DataFrame, int]:
    if not LOG_PATH.exists():
        raise FileNotFoundError(f"{LOG_PATH} not found. Run scripts/log_results.py --auto first.")

    df = pd.read_csv(LOG_PATH, dtype={"player_id": str}, low_memory=False)
    df = df[df["slate_type"].astype(str).str.strip().str.lower() == "regular_season"].copy()
    df["season"] = pd.to_numeric(df["season"], errors="coerce").astype("Int64")
    df["week"] = pd.to_numeric(df["week"], errors="coerce").astype("Int64")
    df = df.dropna(subset=["season", "week"]).copy()
    df["season"] = df["season"].astype(int)
    df["week"] = df["week"].astype(int)

    if season is None:
        season = int(df["season"].max()) if not df.empty else 2026
    df = df[df["season"] == int(season)].copy()
    if df.empty:
        raise SystemExit(f"No regular_season rows found in {LOG_PATH} for season {season}.")

    df["site"] = df["site"].astype(str).str.strip().str.lower()
    df["position"] = (
        df["position"].fillna("").astype(str).str.strip().str.upper().replace({"D": "DST", "DEF": "DST"})
    )
    df["slate_format"] = df["slate_format"].fillna("classic").astype(str).str.strip().str.lower()
    df["roster_role"] = df["roster_role"].fillna("").astype(str).str.strip()
    df["final_projection"] = pd.to_numeric(df["final_projection"], errors="coerce")
    df["actual_fpts"] = pd.to_numeric(df["actual_fpts"], errors="coerce")
    df["error"] = df["actual_fpts"] - df["final_projection"]
    df["abs_error"] = df["error"].abs()

    if "salary" not in df.columns:
        df["salary"] = np.nan
    else:
        df["salary"] = pd.to_numeric(df["salary"], errors="coerce")
    for col in ("team", "opponent"):
        if col not in df.columns:
            df[col] = pd.NA
    if "engine_projection" not in df.columns:
        df["engine_projection"] = np.nan
    else:
        df["engine_projection"] = pd.to_numeric(df["engine_projection"], errors="coerce")

    # Enrich legacy rows (Weeks 1-9 logged before schema expansion) with salary/team/opponent
    missing_sal = df["salary"].isna()
    if missing_sal.any():
        proj_cache: dict[tuple[str, str], pd.DataFrame | None] = {}
        for (site, slate_id), idx in df.loc[missing_sal].groupby(["site", "slate_id"]).groups.items():
            key = (site, slate_id)
            if key not in proj_cache:
                rel = _resolve_proj_rel(site, slate_id)
                if rel is None:
                    proj_cache[key] = None
                else:
                    p = pd.read_csv(REPO_ROOT / rel, dtype={"player_id": str}, low_memory=False)
                    p["player_id"] = p["player_id"].astype(str).str.strip()
                    p["roster_role"] = (
                        p["roster_role"].fillna("").astype(str).str.strip()
                        if "roster_role" in p.columns
                        else ""
                    )
                    p["_norm"] = p["player_name"].map(normalize_name)
                    proj_cache[key] = p
            p = proj_cache[key]
            if p is None or p.empty:
                continue
            by_id = p.drop_duplicates(subset=["player_id", "roster_role"]).set_index(["player_id", "roster_role"])
            by_name = p.drop_duplicates(subset=["_norm", "roster_role"]).set_index(["_norm", "roster_role"])
            for i in idx:
                pid = str(df.at[i, "player_id"]).strip()
                rr = str(df.at[i, "roster_role"]).strip()
                hit = None
                if (pid, rr) in by_id.index:
                    hit = by_id.loc[(pid, rr)]
                else:
                    nm = normalize_name(str(df.at[i, "player_name"]))
                    if (nm, rr) in by_name.index:
                        hit = by_name.loc[(nm, rr)]
                if hit is not None:
                    if "salary" in hit and pd.notna(hit["salary"]):
                        df.at[i, "salary"] = float(hit["salary"])
                    if pd.isna(df.at[i, "team"]) and "team" in hit:
                        df.at[i, "team"] = hit["team"]
                    if pd.isna(df.at[i, "opponent"]) and "opponent" in hit:
                        df.at[i, "opponent"] = hit["opponent"]
                    if pd.isna(df.at[i, "engine_projection"]) and "engine_projection" in hit:
                        df.at[i, "engine_projection"] = pd.to_numeric(hit["engine_projection"], errors="coerce")

    # Normalize active evaluation filter across legacy & automated rows:
    # exclude pure 0/0 inactive benchwarmers that distort MAE
    df = df.dropna(subset=["final_projection", "actual_fpts"]).copy()
    active_mask = (df["final_projection"] > 0) | (df["actual_fpts"] != 0)
    df = df.loc[active_mask].copy()
    return df, int(season)


# ---------------------------------------------------------------------------
# Current-era window (reuses grade_accuracy_week.py lists)
# ---------------------------------------------------------------------------

def tag_current_era(df: pd.DataFrame, site: str) -> tuple[pd.DataFrame, str | None, dict[str, bool]]:
    out = df.copy()
    cfg_files = GOVERNING_CONFIGS_BY_SITE.get(site, []) + ENGINE_CODE
    changed = [d for d in (_last_commit_date(c) for c in cfg_files) if d is not None]
    if not changed:
        out["current_era"] = True
        return out, None, {f: True for f in out["slate_format"].unique()}

    era_start = max(changed)
    slate_dates: dict[str, pd.Timestamp | None] = {}
    for sid in out["slate_id"].unique():
        rel = _resolve_proj_rel(site, sid)
        slate_dates[sid] = _last_commit_date(rel) if rel else None

    out["current_era"] = out["slate_id"].map(
        lambda s: (slate_dates.get(s) is not None) and (slate_dates[s] >= era_start)
    )
    fell_back: dict[str, bool] = {}
    for fmt, idx in out.groupby("slate_format").groups.items():
        if out.loc[idx, "current_era"].any():
            fell_back[fmt] = False
        else:
            out.loc[idx, "current_era"] = True
            fell_back[fmt] = True
    return out, str(era_start.date()), fell_back


# ---------------------------------------------------------------------------
# Out-of-sample leave-one-week-out salary-only baseline
# ---------------------------------------------------------------------------

def attach_salary_baseline(df: pd.DataFrame) -> pd.DataFrame:
    """Attach LOWO linear salary-only prediction per (site, slate_format, position)."""
    out = df.copy()
    out["salary_pred"] = np.nan

    for (_site, _fmt, _pos), grp in out.groupby(["site", "slate_format", "position"]):
        valid = grp.dropna(subset=["salary", "actual_fpts"])
        if len(valid) < 8 or valid["salary"].std() == 0:
            continue
        weeks = sorted(valid["week"].unique())
        if len(weeks) >= 2:
            for wk in weeks:
                tr = valid[valid["week"] != wk]
                va = valid[valid["week"] == wk]
                if len(tr) < 8 or tr["salary"].std() == 0:
                    continue
                slope, intercept = np.polyfit(tr["salary"].to_numpy(float), tr["actual_fpts"].to_numpy(float), 1)
                out.loc[va.index, "salary_pred"] = intercept + slope * va["salary"].to_numpy(float)
        else:
            slope, intercept = np.polyfit(valid["salary"].to_numpy(float), valid["actual_fpts"].to_numpy(float), 1)
            out.loc[valid.index, "salary_pred"] = intercept + slope * valid["salary"].to_numpy(float)
    return out


# ---------------------------------------------------------------------------
# Metric & flag helpers
# ---------------------------------------------------------------------------

def calc_metrics(sub: pd.DataFrame) -> dict:
    a = sub["actual_fpts"].to_numpy(dtype=float)
    p = sub["final_projection"].to_numpy(dtype=float)
    mask = np.isfinite(a) & np.isfinite(p)
    a, p = a[mask], p[mask]
    n = int(len(a))
    if n == 0:
        return {
            "n": 0, "mae": None, "rmse": None, "bias": None, "sd": None,
            "z": None, "r": None, "mean_proj": None, "mean_actual": None,
            "sal_rmse": None, "skill_vs_sal": None,
        }
    err = a - p  # positive = model under-projected
    bias = float(np.mean(err))
    sd = float(np.std(err, ddof=1)) if n > 1 else 0.0
    z = bias / (sd / np.sqrt(n)) if sd > 0 and n > 1 else 0.0
    r = float(np.corrcoef(a, p)[0, 1]) if n > 2 and np.std(p) > 0 and np.std(a) > 0 else float("nan")
    rmse = float(np.sqrt(np.mean(err ** 2)))
    mae = float(np.mean(np.abs(err)))

    sal_rmse = None
    skill_vs_sal = None
    if "salary_pred" in sub.columns:
        sp = sub["salary_pred"].to_numpy(dtype=float)[mask]
        smask = np.isfinite(sp)
        if smask.sum() >= 8:
            m_rmse_s = float(np.sqrt(np.mean((a[smask] - p[smask]) ** 2)))
            s_rmse_s = float(np.sqrt(np.mean((a[smask] - sp[smask]) ** 2)))
            sal_rmse = round(s_rmse_s, 4)
            skill_vs_sal = round(s_rmse_s - m_rmse_s, 4)

    return {
        "n": n,
        "mae": round(mae, 4),
        "rmse": round(rmse, 4),
        "bias": round(bias, 4),
        "sd": round(sd, 4),
        "z": round(z, 2),
        "r": round(r, 4) if np.isfinite(r) else None,
        "mean_proj": round(float(np.mean(p)), 4),
        "mean_actual": round(float(np.mean(a)), 4),
        "sal_rmse": sal_rmse,
        "skill_vs_sal": skill_vs_sal,
    }


def _flag_for_group(trend_df: pd.DataFrame, latest_wk_df: pd.DataFrame) -> tuple[str, int, str]:
    """Return (flag, weeks_trend, same_sign_str) matching grade_accuracy_week.py thresholds."""
    if len(trend_df) < 8:
        return "", 0, "-"
    m_tr = calc_metrics(trend_df)
    wk_biases = trend_df.groupby("week")["error"].mean()
    signs = [float(np.sign(v)) for v in wk_biases.to_numpy() if v != 0]
    nwk = int(len(wk_biases))
    same = (max(signs.count(1.0), signs.count(-1.0)) / len(signs)) if signs else 0.0
    same_str = f"{same:.0%}"

    flag = ""
    if nwk >= 2 and abs(m_tr["bias"]) >= MATERIAL["proj"] and abs(m_tr["z"]) >= Z_PERSIST and same >= 2 / 3:
        flag = "PERSISTENT"
    elif len(latest_wk_df) >= 8:
        m_wk = calc_metrics(latest_wk_df)
        if abs(m_wk["bias"]) >= MATERIAL["proj"] and abs(m_wk["z"]) >= Z_WEEK:
            flag = "WEEK"
    return flag, nwk, same_str


def _pos_tier(row: pd.Series) -> str:
    pos = row["position"]
    if pos in ("DST", "K"):
        return pos
    sal = row["salary"]
    if pd.isna(sal):
        return f"{pos} (no sal)"
    hi, lo, hi_lab, lo_lab = TIERS[row["site"]]
    if sal >= hi:
        return f"{pos} {hi_lab}"
    if sal < lo:
        return f"{pos} {lo_lab}"
    return f"{pos} mid"


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------

def build_position_table(
    full_df: pd.DataFrame,
    trend_df: pd.DataFrame,
    latest_week: int,
) -> list[dict]:
    if full_df.empty:
        return []
    rows = []
    positions = [p for p in POS_ORDER if p in set(full_df["position"].unique())] + sorted(
        set(full_df["position"].unique()) - set(POS_ORDER)
    )
    for pos in positions + ["ALL"]:
        sub = full_df if pos == "ALL" else full_df[full_df["position"] == pos]
        sub_tr = trend_df if pos == "ALL" else trend_df[trend_df["position"] == pos]
        if sub.empty:
            continue
        m = calc_metrics(sub)
        flag, nwk, same_str = _flag_for_group(sub_tr, sub[sub["week"] == latest_week])
        rows.append({
            "position": pos,
            "slates": int(sub["slate_id"].nunique()),
            "n": m["n"],
            "weeks": nwk,
            "MAE": m["mae"],
            "RMSE": m["rmse"],
            "bias": m["bias"],
            "z": m["z"],
            "r": m["r"],
            "mean_proj": m["mean_proj"],
            "mean_actual": m["mean_actual"],
            "sal_RMSE": m["sal_rmse"],
            "skill_vs_sal": m["skill_vs_sal"],
            "same_sign": same_str,
            "flag": flag if pos != "ALL" else "",
        })
    return rows


def build_curse_table(classic_df: pd.DataFrame) -> list[dict]:
    valid = classic_df.dropna(subset=["salary_pred", "final_projection", "actual_fpts"]).copy()
    if valid.empty:
        return []
    valid["value_edge"] = valid["final_projection"] - valid["salary_pred"]
    valid["pct_rank"] = valid.groupby(["site", "slate_id", "position"])["value_edge"].rank(pct=True, method="average")
    rows = []
    for label, mask in [("Top-20% value", valid["pct_rank"] >= 0.80), ("Other 80%", valid["pct_rank"] < 0.80)]:
        g = valid[mask]
        if g.empty:
            continue
        m = calc_metrics(g)
        rows.append({
            "bucket": label,
            "slates": int(g["slate_id"].nunique()),
            "n": m["n"],
            "mean_proj": m["mean_proj"],
            "mean_actual": m["mean_actual"],
            "bias": m["bias"],
            "MAE": m["mae"],
            "RMSE": m["rmse"],
        })
    return rows


def build_tier_table(classic_df: pd.DataFrame, trend_df: pd.DataFrame, latest_week: int) -> list[dict]:
    if classic_df.empty:
        return []
    c = classic_df.copy()
    t = trend_df.copy()
    c["tier"] = c.apply(_pos_tier, axis=1)
    t["tier"] = t.apply(_pos_tier, axis=1)
    rows = []
    for tier_label in sorted(c["tier"].unique()):
        if "(no sal)" in tier_label:
            continue
        sub = c[c["tier"] == tier_label]
        sub_tr = t[t["tier"] == tier_label]
        if len(sub) < 8:
            continue
        m = calc_metrics(sub)
        flag, nwk, same_str = _flag_for_group(sub_tr, sub[sub["week"] == latest_week])
        rows.append({
            "tier": tier_label,
            "n": m["n"],
            "weeks": nwk,
            "mean_proj": m["mean_proj"],
            "mean_actual": m["mean_actual"],
            "bias": m["bias"],
            "z": m["z"],
            "same_sign": same_str,
            "MAE": m["mae"],
            "RMSE": m["rmse"],
            "flag": flag,
        })
    return rows


def lowo_scale_sensitivity(classic_df: pd.DataFrame, min_weeks: int = 6, min_rows: int = 150) -> list[dict]:
    """Leave-one-week-out multiplicative post-projection scale check (REPORT ONLY)."""
    results = []
    for pos in ["QB", "RB", "WR", "TE", "DST"]:
        sub = classic_df[classic_df["position"] == pos].dropna(subset=["final_projection", "actual_fpts"])
        weeks = sorted(sub["week"].unique())
        if len(weeks) < min_weeks or len(sub) < min_rows:
            results.append({
                "position": pos,
                "status": "INSUFFICIENT_SAMPLE",
                "weeks": len(weeks),
                "n": len(sub),
                "median_scale": None,
                "base_rmse": None,
                "lowo_rmse": None,
                "delta_rmse": None,
                "win_rate": None,
                "verdict": f"Need >= {min_weeks} wks and >= {min_rows} rows (have {len(weeks)} wks / {len(sub)} rows).",
            })
            continue

        loo_preds = np.zeros(len(sub), dtype=float)
        chosen = []
        wins = 0
        a_all = sub["actual_fpts"].to_numpy(float)
        p_all = sub["final_projection"].to_numpy(float)
        wk_arr = sub["week"].to_numpy()

        for wk in weeks:
            va_m = wk_arr == wk
            tr_m = ~va_m
            best_sc = min(
                SCALE_GRID,
                key=lambda sc: float(np.sqrt(np.mean((a_all[tr_m] - sc * p_all[tr_m]) ** 2))),
            )
            chosen.append(best_sc)
            pred_va = best_sc * p_all[va_m]
            loo_preds[va_m] = pred_va
            base_wk_rmse = float(np.sqrt(np.mean((a_all[va_m] - p_all[va_m]) ** 2)))
            loo_wk_rmse = float(np.sqrt(np.mean((a_all[va_m] - pred_va) ** 2)))
            if loo_wk_rmse < base_wk_rmse - 1e-9:
                wins += 1

        base_rmse = float(np.sqrt(np.mean((a_all - p_all) ** 2)))
        lowo_rmse = float(np.sqrt(np.mean((a_all - loo_preds) ** 2)))
        delta = base_rmse - lowo_rmse
        win_rate = wins / len(weeks)
        med_sc = float(np.median(chosen))
        if delta >= 0.05 and win_rate >= 0.70:
            status = "REVIEW_RECOMMENDED"
            verdict = f"REVIEW: scale ~{med_sc:.2f} improves LOWO RMSE by {delta:+.3f} ({wins}/{len(weeks)} wks). Verify on 2021-25 first."
        else:
            status = "KEEP_AS_IS"
            verdict = f"No consistent gain (median scale {med_sc:.2f}, dRMSE={delta:+.3f}, {wins}/{len(weeks)} wks)."

        results.append({
            "position": pos,
            "status": status,
            "weeks": len(weeks),
            "n": len(sub),
            "median_scale": round(med_sc, 3),
            "base_rmse": round(base_rmse, 4),
            "lowo_rmse": round(lowo_rmse, 4),
            "delta_rmse": round(delta, 4),
            "win_rate": round(win_rate, 3),
            "verdict": verdict,
        })
    return results


# ---------------------------------------------------------------------------
# Alerts & rendering
# ---------------------------------------------------------------------------

def build_site_report(site: str, df_site: pd.DataFrame, latest_week: int, rolling_weeks: int) -> dict:
    df_site, era_start, fell_back = tag_current_era(df_site, site)
    df_site = attach_salary_baseline(df_site)

    roll_start = max(1, latest_week - rolling_weeks + 1)
    classic_all = df_site[df_site["slate_format"] == "classic"].copy()
    classic_roll = classic_all[classic_all["week"] >= roll_start].copy()
    classic_era = classic_all[classic_all["current_era"]].copy()

    # Showdown graded on FLEX scale (matches grade_accuracy_week.py; CPT/MVP tracked as sanity count)
    sd_raw = df_site[df_site["slate_format"] == "showdown"].copy()
    sd_flex = sd_raw[sd_raw["roster_role"].str.upper() == "FLEX"].copy()
    sd_cap = sd_raw[sd_raw["roster_role"].str.upper().isin({"CPT", "MVP"})].copy()
    sd_flex_roll = sd_flex[sd_flex["week"] >= roll_start].copy()
    sd_flex_era = sd_flex[sd_flex["current_era"]].copy()

    classic_season_tbl = build_position_table(classic_all, classic_era, latest_week)
    classic_roll_tbl = build_position_table(classic_roll, classic_roll, latest_week)
    sd_season_tbl = build_position_table(sd_flex, sd_flex_era, latest_week)
    sd_roll_tbl = build_position_table(sd_flex_roll, sd_flex_roll, latest_week)
    curse_season = build_curse_table(classic_all)
    curse_roll = build_curse_table(classic_roll)
    tier_tbl = build_tier_table(classic_all, classic_era, latest_week)
    lowo_checks = lowo_scale_sensitivity(classic_all)

    cap_summary = None
    if not sd_cap.empty:
        cm = calc_metrics(sd_cap)
        cap_summary = {
            "n": cm["n"],
            "slates": int(sd_cap["slate_id"].nunique()),
            "bias": cm["bias"],
            "mae": cm["mae"],
            "rmse": cm["rmse"],
        }

    return {
        "site": site,
        "era_start": era_start,
        "fell_back": fell_back,
        "rolling_start_week": roll_start,
        "classic_slates": int(classic_all["slate_id"].nunique()),
        "showdown_slates": int(sd_raw["slate_id"].nunique()),
        "classic_rows": int(len(classic_all)),
        "showdown_flex_rows": int(len(sd_flex)),
        "showdown_cap_summary": cap_summary,
        "classic_season": classic_season_tbl,
        "classic_rolling": classic_roll_tbl,
        "showdown_season": sd_season_tbl,
        "showdown_rolling": sd_roll_tbl,
        "curse_season": curse_season,
        "curse_rolling": curse_roll,
        "salary_tiers": tier_tbl,
        "lowo_sensitivity": lowo_checks,
    }


def build_alerts(site_reports: dict[str, dict]) -> list[dict]:
    alerts: list[dict] = []
    for site, rep in site_reports.items():
        S = site.upper()
        # Classic skill vs salary baseline (rolling + season)
        all_row = next((r for r in rep["classic_season"] if r["position"] == "ALL"), None)
        roll_row = next((r for r in rep["classic_rolling"] if r["position"] == "ALL"), None)
        if roll_row and roll_row["skill_vs_sal"] is not None:
            sk = roll_row["skill_vs_sal"]
            if sk < -0.15 and roll_row["n"] >= 150:
                lvl = "ACTION NEEDED"
            elif sk < 0.0 and roll_row["n"] >= 150:
                lvl = "WATCH"
            else:
                lvl = "OK"
            alerts.append({
                "level": lvl,
                "check": f"{S} Classic Rolling vs Salary",
                "msg": f"skill_vs_sal={sk:+.3f} RMSE (bias={roll_row['bias']:+.3f}, MAE={roll_row['MAE']:.3f}, n={roll_row['n']}).",
            })
        elif all_row:
            alerts.append({
                "level": "INSUFFICIENT SAMPLE",
                "check": f"{S} Classic Rolling vs Salary",
                "msg": f"Not enough salary-matched rows (n={all_row['n']}).",
            })

        # PERSISTENT / WEEK flags on Classic positions & tiers
        for row in rep["classic_season"]:
            if row["flag"] == "PERSISTENT":
                alerts.append({
                    "level": "ACTION NEEDED",
                    "check": f"{S} Classic {row['position']} PERSISTENT bias",
                    "msg": f"bias={row['bias']:+.3f} (z={row['z']:+.1f}, {row['same_sign']} same sign across {row['weeks']} wks, n={row['n']}).",
                })
            elif row["flag"] == "WEEK":
                alerts.append({
                    "level": "WATCH",
                    "check": f"{S} Classic {row['position']} WEEK flag",
                    "msg": f"Latest week >= 3 SD out (season bias={row['bias']:+.3f}, n={row['n']}).",
                })
        for row in rep["salary_tiers"]:
            if row["flag"] == "PERSISTENT":
                alerts.append({
                    "level": "ACTION NEEDED",
                    "check": f"{S} Classic Tier {row['tier']} PERSISTENT bias",
                    "msg": f"bias={row['bias']:+.3f} (z={row['z']:+.1f}, {row['same_sign']} same sign across {row['weeks']} wks, n={row['n']}).",
                })

        # Optimizer's Curse
        top_curse = next((r for r in rep["curse_season"] if r["bucket"] == "Top-20% value"), None)
        th = CURSE_THRESHOLDS[site]
        if not top_curse or top_curse["n"] < 100:
            n_val = top_curse["n"] if top_curse else 0
            alerts.append({
                "level": "INSUFFICIENT SAMPLE",
                "check": f"{S} Optimizer's Curse (Top-20% value)",
                "msg": f"n={n_val} < 100.",
            })
        elif top_curse["bias"] <= th["action"]:
            alerts.append({
                "level": "ACTION NEEDED",
                "check": f"{S} Optimizer's Curse (Top-20% value)",
                "msg": f"bias={top_curse['bias']:+.3f} (n={top_curse['n']}, slates={top_curse['slates']}).",
            })
        elif top_curse["bias"] <= th["watch"]:
            alerts.append({
                "level": "WATCH",
                "check": f"{S} Optimizer's Curse (Top-20% value)",
                "msg": f"bias={top_curse['bias']:+.3f} (n={top_curse['n']}, slates={top_curse['slates']}).",
            })
        else:
            alerts.append({
                "level": "OK",
                "check": f"{S} Optimizer's Curse (Top-20% value)",
                "msg": f"bias={top_curse['bias']:+.3f} (n={top_curse['n']}, slates={top_curse['slates']}).",
            })

        # LOWO sensitivity review recommendations
        for rec in rep["lowo_sensitivity"]:
            if rec["status"] == "REVIEW_RECOMMENDED":
                alerts.append({
                    "level": "WATCH",
                    "check": f"{S} LOWO Scale Sensitivity ({rec['position']})",
                    "msg": rec["verdict"],
                })
    return alerts


def render_markdown(summary: dict) -> str:
    pos_cols = ["position", "slates", "n", "weeks", "MAE", "RMSE", "bias", "z", "r", "mean_proj", "mean_actual", "sal_RMSE", "skill_vs_sal", "same_sign", "flag"]
    pos_fmts = {
        "MAE": "{:.3f}", "RMSE": "{:.3f}", "bias": "{:+.3f}", "z": "{:+.1f}", "r": "{:.3f}",
        "mean_proj": "{:.2f}", "mean_actual": "{:.2f}", "sal_RMSE": "{:.3f}", "skill_vs_sal": "{:+.3f}",
    }
    curse_cols = ["bucket", "slates", "n", "mean_proj", "mean_actual", "bias", "MAE", "RMSE"]
    curse_fmts = {"mean_proj": "{:.2f}", "mean_actual": "{:.2f}", "bias": "{:+.3f}", "MAE": "{:.3f}", "RMSE": "{:.3f}"}
    tier_cols = ["tier", "n", "weeks", "mean_proj", "mean_actual", "bias", "z", "same_sign", "MAE", "RMSE", "flag"]
    tier_fmts = {"mean_proj": "{:.2f}", "mean_actual": "{:.2f}", "bias": "{:+.3f}", "z": "{:+.1f}", "MAE": "{:.3f}", "RMSE": "{:.3f}"}
    lowo_cols = ["position", "status", "weeks", "n", "median_scale", "base_rmse", "lowo_rmse", "delta_rmse", "win_rate", "verdict"]
    lowo_fmts = {"median_scale": "{:.2f}", "base_rmse": "{:.3f}", "lowo_rmse": "{:.3f}", "delta_rmse": "{:+.3f}", "win_rate": "{:.1%}"}

    lines = [
        "# NFL Weekly Model Accuracy Report",
        "",
        f"Generated: `{summary['generated_at']}`  ",
        f"Season: `{summary['season']}` | Weeks: `{summary['week_min']}..{summary['week_max']}` "
        f"| Rolling window: last `{summary['rolling_weeks']}` weeks (`Wk{summary['rolling_start_week']}..Wk{summary['week_max']}`) "
        f"| Active rows graded: `{summary['total_active_rows']}`  ",
        "_Bias convention: `bias = mean(actual - proj)` (positive = model under-projected, negative = model over-projected)._  ",
        "_Governance: Report-only. Structural projection, ownership, and DST weights are NEVER auto-mutated; verify any proposed change on 2021-2025 5-year history._",
        "",
        "## Executive Summary",
        "",
    ]
    for a in summary["alerts"]:
        lines.append(f"- **[{a['level']}] {a['check']}:** {a['msg']}")

    for idx, (site, rep) in enumerate(summary["sites"].items(), start=1):
        S = site.upper()
        lines += [
            "",
            f"## {idx}. {S} Report (Strictly Separate from {'FD' if site == 'dk' else 'DK'})",
            "",
            f"Classic slates: `{rep['classic_slates']}` (`{rep['classic_rows']}` rows) | "
            f"Showdown slates: `{rep['showdown_slates']}` (`{rep['showdown_flex_rows']}` FLEX rows)  ",
        ]
        if rep["era_start"]:
            fb_note = ", ".join(
                f"{fmt}: {'fallback (all wks)' if is_fb else 'era-filtered'}"
                for fmt, is_fb in sorted(rep["fell_back"].items())
            )
            lines.append(f"Governing config/engine last changed: `{rep['era_start']}` ({fb_note}).")
        if site == "fd":
            lines.append(
                "_Caveat: MATERIAL (0.75 pts) and Z (2.5 / 3.0) thresholds are carried over from DK unvalidated for FD's scale. "
                "Note also that real 2026 FD contests award +3 yardage bonuses (300 pass / 100 rush / 100 rec), "
                "which `nfl_actual_scoring.py` includes in actuals._"
            )
        lines += [
            "",
            f"### {S} Classic — Season-to-Date (flags use current-era window)",
            "",
            md_table(rep["classic_season"], pos_cols, pos_fmts),
            "",
            f"### {S} Classic — Rolling {summary['rolling_weeks']}-Week Window (Wk{rep['rolling_start_week']}..Wk{summary['week_max']})",
            "",
            md_table(rep["classic_rolling"], pos_cols, pos_fmts),
            "",
            f"### {S} Classic — Optimizer's Curse (Top-20% Projected Value vs Salary Baseline)",
            "",
            "**Season-to-Date**",
            "",
            md_table(rep["curse_season"], curse_cols, curse_fmts),
            "",
            f"**Rolling {summary['rolling_weeks']}-Week Window**",
            "",
            md_table(rep["curse_rolling"], curse_cols, curse_fmts),
            "",
            f"### {S} Classic — Salary-Tier Bias (Season-to-Date)",
            "",
            md_table(rep["salary_tiers"], tier_cols, tier_fmts),
            "",
        ]
        if rep["showdown_slates"] > 0:
            lines += [
                f"### {S} Showdown (FLEX scale) — Season-to-Date",
                "",
                md_table(rep["showdown_season"], pos_cols, pos_fmts),
                "",
                f"### {S} Showdown (FLEX scale) — Rolling {summary['rolling_weeks']}-Week Window",
                "",
                md_table(rep["showdown_rolling"], pos_cols, pos_fmts),
                "",
            ]
            if rep["showdown_cap_summary"]:
                cs = rep["showdown_cap_summary"]
                lines.append(
                    f"_Showdown CPT/MVP sanity check (1.5x scale, excluded from tables above): "
                    f"n={cs['n']} across {cs['slates']} slates, bias={cs['bias']:+.3f}, MAE={cs['mae']:.3f}, RMSE={cs['rmse']:.3f}._"
                )
                lines.append("")

    lines += [
        "## 3. Walk-Forward Leave-One-Week-Out Sensitivity Checks (Report Only)",
        "",
        "_Tests whether a simple multiplicative post-projection scale improves out-of-sample Classic RMSE. "
        "No parameters are ever auto-updated._",
        "",
    ]
    for site, rep in summary["sites"].items():
        lines += [
            f"### {site.upper()} Classic",
            "",
            md_table(rep["lowo_sensitivity"], lowo_cols, lowo_fmts),
            "",
        ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description="Weekly NFL DFS accuracy audit (report-only).")
    ap.add_argument("--season", type=int, default=None, help="Season year (default: latest in log).")
    ap.add_argument("--rolling-weeks", type=int, default=DEFAULT_ROLLING_WEEKS)
    ap.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    ap.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    args = ap.parse_args()

    df, season = load_and_enrich_log(season=args.season)
    week_min = int(df["week"].min())
    week_max = int(df["week"].max())
    roll_start = max(1, week_max - max(1, args.rolling_weeks) + 1)

    site_reports: dict[str, dict] = {}
    for site in ("dk", "fd"):
        sub = df[df["site"] == site].copy()
        if sub.empty:
            continue
        site_reports[site] = build_site_report(site, sub, latest_week=week_max, rolling_weeks=args.rolling_weeks)

    alerts = build_alerts(site_reports)
    summary = _json_safe({
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "season": season,
        "week_min": week_min,
        "week_max": week_max,
        "rolling_weeks": int(args.rolling_weeks),
        "rolling_start_week": roll_start,
        "total_active_rows": int(len(df)),
        "alerts": alerts,
        "sites": site_reports,
    })

    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_md.write_text(render_markdown(summary), encoding="utf-8")
    args.out_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print(f"Wrote {args.out_md}")
    print(f"Wrote {args.out_json}")
    print(f"\nExecutive Summary ({len(alerts)} checks):")
    for a in alerts:
        print(f"  [{a['level']}] {a['check']}: {a['msg']}")


if __name__ == "__main__":
    main()
