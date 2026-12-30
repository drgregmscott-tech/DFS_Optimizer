# NFL Weekly Model Accuracy Report

Generated: `2026-12-30T13:34:01+00:00`  
Season: `2026` | Weeks: `1..16` | Rolling window: last `4` weeks (`Wk13..Wk16`) | Active rows graded: `22717`  
_Bias convention: `bias = mean(actual - proj)` (positive = model under-projected, negative = model over-projected)._  
_Governance: Report-only. Structural projection, ownership, and DST weights are NEVER auto-mutated; verify any proposed change on 2021-2025 5-year history._

## Executive Summary

- **[OK] DK Classic Rolling vs Salary:** skill_vs_sal=+0.479 RMSE (bias=-0.418, MAE=3.063, n=3033).
- **[WATCH] DK Classic QB WEEK flag:** Latest week >= 3 SD out (season bias=+0.307, n=1132).
- **[WATCH] DK Classic TE WEEK flag:** Latest week >= 3 SD out (season bias=-0.231, n=2111).
- **[OK] DK Optimizer's Curse (Top-20% value):** bias=+0.004 (n=2084, slates=41).
- **[OK] FD Classic Rolling vs Salary:** skill_vs_sal=+0.302 RMSE (bias=+0.147, MAE=2.574, n=1849).
- **[WATCH] FD Classic TE WEEK flag:** Latest week >= 3 SD out (season bias=+0.169, n=2108).
- **[OK] FD Optimizer's Curse (Top-20% value):** bias=-0.136 (n=1936, slates=31).

## 1. DK Report (Strictly Separate from FD)

Classic slates: `41` (`9762` rows) | Showdown slates: `49` (`1953` FLEX rows)  
Governing config/engine last changed: `2026-12-21` (classic: era-filtered, showdown: era-filtered).

### DK Classic — Season-to-Date (flags use current-era window)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 41 | 1132 | 1 | 4.319 | 6.532 | +0.307 | +1.6 | 0.782 | 9.70 | 10.00 | 7.510 | +0.978 | 100% | WEEK |
| RB | 41 | 2171 | 1 | 3.924 | 5.740 | -0.062 | -0.5 | 0.730 | 6.57 | 6.51 | 6.065 | +0.325 | 100% |  |
| WR | 41 | 3696 | 1 | 3.853 | 5.832 | +0.074 | +0.8 | 0.666 | 5.50 | 5.58 | 5.856 | +0.023 | 100% |  |
| TE | 41 | 2111 | 1 | 2.933 | 4.437 | -0.231 | -2.4 | 0.658 | 4.08 | 3.85 | 4.655 | +0.218 | 100% | WEEK |
| DST | 41 | 652 | 1 | 4.118 | 5.202 | -0.276 | -1.4 | 0.266 | 6.62 | 6.34 | 5.298 | +0.096 | 100% |  |
| ALL | 41 | 9762 | 1 | 3.742 | 5.588 | -0.019 | -0.3 | 0.715 | 5.99 | 5.98 | 5.854 | +0.266 | 100% |  |

### DK Classic — Rolling 4-Week Window (Wk13..Wk16)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 9 | 381 | 4 | 3.567 | 5.925 | -0.242 | -0.8 | 0.795 | 7.16 | 6.92 | 7.133 | +1.208 | 50% | WEEK |
| RB | 9 | 648 | 4 | 3.241 | 4.645 | -0.769 | -4.3 | 0.778 | 5.78 | 5.01 | 5.199 | +0.554 | 100% | PERSISTENT |
| WR | 9 | 1146 | 4 | 3.235 | 5.090 | -0.241 | -1.6 | 0.730 | 4.61 | 4.36 | 5.387 | +0.297 | 75% |  |
| TE | 9 | 708 | 4 | 2.151 | 3.405 | -0.561 | -4.4 | 0.696 | 3.08 | 2.52 | 3.671 | +0.266 | 75% | WEEK |
| DST | 9 | 150 | 4 | 3.999 | 4.947 | -0.017 | -0.0 | 0.213 | 6.56 | 6.54 | 5.025 | +0.078 | 50% |  |
| ALL | 9 | 3033 | 4 | 3.063 | 4.767 | -0.418 | -4.8 | 0.753 | 4.92 | 4.50 | 5.246 | +0.479 | 75% |  |

### DK Classic — Optimizer's Curse (Top-20% Projected Value vs Salary Baseline)

**Season-to-Date**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 41 | 2084 | 8.61 | 8.61 | +0.004 | 5.031 | 6.610 |
| Other 80% | 41 | 7678 | 5.28 | 5.26 | -0.025 | 3.392 | 5.276 |

**Rolling 4-Week Window**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 9 | 636 | 8.91 | 8.92 | +0.017 | 5.285 | 6.914 |
| Other 80% | 9 | 2397 | 3.86 | 3.33 | -0.533 | 2.473 | 4.008 |

### DK Classic — Salary-Tier Bias (Season-to-Date)

| tier | n | weeks | mean_proj | mean_actual | bias | z | same_sign | MAE | RMSE | flag |
|---|---|---|---|---|---|---|---|---|---|---|
| DST | 652 | 1 | 6.62 | 6.34 | -0.276 | -1.4 | 100% | 4.118 | 5.202 |  |
| QB $7k+ | 35 | 0 | 22.15 | 21.93 | -0.218 | -0.1 | - | 6.807 | 9.839 |  |
| QB <$4.5k | 459 | 1 | 1.69 | 1.51 | -0.185 | -1.2 | 100% | 1.586 | 3.312 |  |
| QB mid | 638 | 1 | 14.77 | 15.46 | +0.689 | +2.2 | 100% | 6.148 | 7.906 | WEEK |
| RB $7k+ | 164 | 0 | 19.44 | 19.40 | -0.043 | -0.1 | - | 6.816 | 8.630 |  |
| RB <$4.5k | 1065 | 1 | 2.28 | 1.60 | -0.675 | -7.0 | 100% | 2.210 | 3.237 |  |
| RB mid | 942 | 1 | 9.19 | 9.82 | +0.628 | +2.7 | 100% | 5.359 | 7.150 |  |
| TE $7k+ | 19 | 0 | 16.85 | 17.65 | +0.807 | +0.4 | - | 7.630 | 8.572 |  |
| TE <$4.5k | 1915 | 1 | 3.25 | 3.05 | -0.198 | -2.1 | 100% | 2.608 | 4.016 | WEEK |
| TE mid | 177 | 1 | 11.68 | 10.97 | -0.708 | -1.3 | 100% | 5.949 | 7.242 | WEEK |
| WR $7k+ | 186 | 0 | 17.40 | 18.40 | +1.006 | +1.2 | - | 8.814 | 10.966 |  |
| WR <$4.5k | 2708 | 1 | 3.13 | 2.92 | -0.206 | -2.5 | 100% | 2.804 | 4.302 |  |
| WR mid | 802 | 1 | 10.78 | 11.58 | +0.803 | +2.8 | 100% | 6.245 | 8.148 |  |

### DK Showdown (FLEX scale) — Season-to-Date

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 49 | 231 | 2 | 3.138 | 5.111 | -0.933 | -2.8 | 0.871 | 8.14 | 7.21 | 7.639 | +2.528 | 100% | PERSISTENT |
| RB | 49 | 438 | 2 | 3.103 | 5.398 | +0.762 | +3.0 | 0.825 | 4.87 | 5.63 | 5.800 | +0.402 | 100% |  |
| WR | 49 | 678 | 2 | 3.017 | 5.138 | -0.011 | -0.1 | 0.744 | 4.74 | 4.73 | 5.277 | +0.140 | 100% | PERSISTENT |
| TE | 49 | 407 | 2 | 2.262 | 3.767 | +0.084 | +0.5 | 0.700 | 3.12 | 3.21 | 3.892 | +0.125 | 100% |  |
| DST | 49 | 98 | 2 | 3.907 | 5.074 | -0.384 | -0.8 | 0.189 | 6.19 | 5.81 | 5.124 | +0.050 | 100% |  |
| K | 49 | 101 | 2 | 3.450 | 4.304 | +0.201 | +0.5 | 0.059 | 7.99 | 8.19 | 4.349 | +0.045 | 100% |  |
| ALL | 49 | 1953 | 2 | 2.960 | 4.898 | +0.065 | +0.6 | 0.781 | 5.08 | 5.14 | 5.438 | +0.539 | 100% |  |

### DK Showdown (FLEX scale) — Rolling 4-Week Window

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 13 | 60 | 4 | 3.211 | 5.106 | -1.894 | -3.1 | 0.861 | 8.06 | 6.17 | 5.962 | +0.856 | 100% | PERSISTENT |
| RB | 13 | 117 | 4 | 2.366 | 3.588 | +0.033 | +0.1 | 0.880 | 4.88 | 4.91 | 4.641 | +1.053 | 50% |  |
| WR | 13 | 190 | 4 | 2.595 | 4.234 | -0.595 | -1.9 | 0.766 | 4.58 | 3.99 | 4.420 | +0.186 | 75% |  |
| TE | 13 | 113 | 4 | 2.044 | 3.569 | +0.265 | +0.8 | 0.715 | 2.93 | 3.20 | 3.662 | +0.093 | 75% |  |
| DST | 13 | 26 | 4 | 3.674 | 4.902 | -0.329 | -0.3 | 0.160 | 6.37 | 6.04 | 4.851 | -0.051 | 75% |  |
| K | 13 | 27 | 4 | 3.224 | 4.042 | +0.062 | +0.1 | 0.107 | 7.72 | 7.78 | 3.892 | -0.150 | 75% |  |
| ALL | 13 | 533 | 4 | 2.582 | 4.105 | -0.375 | -2.1 | 0.794 | 4.94 | 4.56 | 4.523 | +0.418 | 75% |  |

_Showdown CPT/MVP sanity check (1.5x scale, excluded from tables above): n=1781 across 49 slates, bias=+0.180, MAE=4.732, RMSE=7.661._


## 2. FD Report (Strictly Separate from DK)

Classic slates: `31` (`9221` rows) | Showdown slates: `0` (`0` FLEX rows)  
Governing config/engine last changed: `2026-12-21` (classic: era-filtered).
_Caveat: MATERIAL (0.75 pts) and Z (2.5 / 3.0) thresholds are carried over from DK unvalidated for FD's scale. Note also that real 2026 FD contests award +3 yardage bonuses (300 pass / 100 rush / 100 rec), which `nfl_actual_scoring.py` includes in actuals._

### FD Classic — Season-to-Date (flags use current-era window)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 31 | 1115 | 1 | 4.034 | 6.325 | +0.262 | +1.4 | 0.782 | 7.79 | 8.05 | 7.028 | +0.703 | 100% |  |
| RB | 31 | 1950 | 1 | 3.088 | 5.159 | +0.613 | +5.3 | 0.736 | 4.50 | 5.12 | 5.367 | +0.208 | 100% |  |
| WR | 31 | 3530 | 1 | 2.843 | 4.897 | +0.476 | +5.8 | 0.644 | 3.35 | 3.82 | 4.720 | -0.177 | 100% |  |
| TE | 31 | 2108 | 1 | 2.116 | 3.614 | +0.169 | +2.1 | 0.638 | 2.40 | 2.57 | 3.595 | -0.019 | 100% | WEEK |
| DST | 31 | 518 | 1 | 4.106 | 5.165 | -0.297 | -1.3 | 0.277 | 6.67 | 6.37 | 5.263 | +0.098 | 100% |  |
| ALL | 31 | 9221 | 1 | 2.943 | 4.912 | +0.366 | +7.2 | 0.717 | 4.10 | 4.46 | 5.010 | +0.098 | 100% |  |

### FD Classic — Rolling 4-Week Window (Wk13..Wk16)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 5 | 234 | 4 | 3.553 | 6.099 | -0.006 | -0.0 | 0.780 | 6.75 | 6.74 | 7.098 | +1.000 | 50% |  |
| RB | 5 | 382 | 4 | 2.735 | 4.406 | +0.135 | +0.6 | 0.763 | 4.48 | 4.62 | 4.934 | +0.527 | 75% |  |
| WR | 5 | 705 | 4 | 2.615 | 4.700 | +0.371 | +2.1 | 0.694 | 3.16 | 3.53 | 4.740 | +0.041 | 75% |  |
| TE | 5 | 438 | 4 | 1.562 | 2.790 | -0.070 | -0.5 | 0.692 | 2.07 | 2.00 | 2.767 | -0.023 | 50% | WEEK |
| DST | 5 | 90 | 4 | 3.942 | 4.864 | -0.106 | -0.2 | 0.244 | 6.53 | 6.42 | 4.870 | +0.005 | 75% |  |
| ALL | 5 | 1849 | 4 | 2.574 | 4.487 | +0.147 | +1.4 | 0.739 | 3.79 | 3.94 | 4.790 | +0.302 | 50% |  |

### FD Classic — Optimizer's Curse (Top-20% Projected Value vs Salary Baseline)

**Season-to-Date**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 31 | 1936 | 6.91 | 6.77 | -0.136 | 4.271 | 5.937 |
| Other 80% | 31 | 7285 | 3.35 | 3.85 | +0.499 | 2.590 | 4.602 |

**Rolling 4-Week Window**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 5 | 384 | 7.48 | 7.55 | +0.067 | 4.333 | 5.929 |
| Other 80% | 5 | 1465 | 2.82 | 2.99 | +0.168 | 2.113 | 4.025 |

### FD Classic — Salary-Tier Bias (Season-to-Date)

| tier | n | weeks | mean_proj | mean_actual | bias | z | same_sign | MAE | RMSE | flag |
|---|---|---|---|---|---|---|---|---|---|---|
| DST | 518 | 1 | 6.67 | 6.37 | -0.297 | -1.3 | 100% | 4.106 | 5.165 |  |
| QB $7.5k+ | 197 | 0 | 19.82 | 19.51 | -0.309 | -0.5 | - | 7.222 | 9.430 |  |
| QB mid | 918 | 1 | 5.21 | 5.60 | +0.384 | +2.1 | 100% | 3.349 | 5.432 |  |
| RB $7.5k+ | 174 | 0 | 15.32 | 16.19 | +0.877 | +1.4 | - | 6.527 | 8.461 |  |
| RB <$5.5k | 1299 | 1 | 1.66 | 1.73 | +0.076 | +0.9 | 100% | 1.728 | 3.019 |  |
| RB mid | 477 | 1 | 8.31 | 10.29 | +1.980 | +5.9 | 100% | 5.535 | 7.606 |  |
| TE $7.5k+ | 15 | 0 | 9.66 | 14.89 | +5.234 | +2.7 | - | 7.836 | 9.028 |  |
| TE <$5.5k | 1956 | 1 | 1.90 | 2.01 | +0.108 | +1.5 | 100% | 1.837 | 3.200 |  |
| TE mid | 137 | 0 | 8.74 | 9.22 | +0.487 | +0.8 | - | 5.476 | 6.774 |  |
| WR $7.5k+ | 175 | 0 | 12.43 | 14.36 | +1.927 | +2.6 | - | 7.993 | 9.995 |  |
| WR <$5.5k | 2668 | 1 | 1.66 | 1.80 | +0.144 | +2.1 | 100% | 1.882 | 3.482 |  |
| WR mid | 687 | 1 | 7.60 | 8.99 | +1.396 | +5.2 | 100% | 5.260 | 7.119 |  |

## 3. Walk-Forward Leave-One-Week-Out Sensitivity Checks (Report Only)

_Tests whether a simple multiplicative post-projection scale improves out-of-sample Classic RMSE. No parameters are ever auto-updated._

### DK Classic

| position | status | weeks | n | median_scale | base_rmse | lowo_rmse | delta_rmse | win_rate | verdict |
|---|---|---|---|---|---|---|---|---|---|
| QB | KEEP_AS_IS | 16 | 1132 | 1.02 | 6.532 | 6.549 | -0.017 | 37.5% | No consistent gain (median scale 1.02, dRMSE=-0.017, 6/16 wks). |
| RB | KEEP_AS_IS | 16 | 2171 | 1.02 | 5.740 | 5.750 | -0.010 | 37.5% | No consistent gain (median scale 1.02, dRMSE=-0.010, 6/16 wks). |
| WR | KEEP_AS_IS | 16 | 3696 | 1.04 | 5.832 | 5.835 | -0.003 | 43.8% | No consistent gain (median scale 1.04, dRMSE=-0.003, 7/16 wks). |
| TE | KEEP_AS_IS | 16 | 2111 | 0.96 | 4.437 | 4.450 | -0.012 | 31.2% | No consistent gain (median scale 0.96, dRMSE=-0.012, 5/16 wks). |
| DST | KEEP_AS_IS | 16 | 652 | 0.95 | 5.202 | 5.204 | -0.002 | 50.0% | No consistent gain (median scale 0.95, dRMSE=-0.002, 8/16 wks). |

### FD Classic

| position | status | weeks | n | median_scale | base_rmse | lowo_rmse | delta_rmse | win_rate | verdict |
|---|---|---|---|---|---|---|---|---|---|
| QB | KEEP_AS_IS | 16 | 1115 | 1.00 | 6.325 | 6.356 | -0.031 | 0.0% | No consistent gain (median scale 1.00, dRMSE=-0.031, 0/16 wks). |
| RB | KEEP_AS_IS | 16 | 1950 | 1.04 | 5.159 | 5.124 | +0.035 | 68.8% | No consistent gain (median scale 1.04, dRMSE=+0.035, 11/16 wks). |
| WR | KEEP_AS_IS | 16 | 3530 | 1.04 | 4.897 | 4.877 | +0.019 | 81.2% | No consistent gain (median scale 1.04, dRMSE=+0.019, 13/16 wks). |
| TE | KEEP_AS_IS | 16 | 2108 | 1.04 | 3.614 | 3.606 | +0.008 | 75.0% | No consistent gain (median scale 1.04, dRMSE=+0.008, 12/16 wks). |
| DST | KEEP_AS_IS | 16 | 518 | 0.95 | 5.165 | 5.170 | -0.005 | 50.0% | No consistent gain (median scale 0.95, dRMSE=-0.005, 8/16 wks). |
