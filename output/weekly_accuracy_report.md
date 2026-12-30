# NFL Weekly Model Accuracy Report

Generated: `2026-12-30T14:12:48+00:00`  
Season: `2026` | Weeks: `1..16` | Rolling window: last `4` weeks (`Wk13..Wk16`) | Active rows graded: `22662`  
_Bias convention: `bias = mean(actual - proj)` (positive = model under-projected, negative = model over-projected)._  
_Governance: Report-only. Structural projection, ownership, and DST weights are NEVER auto-mutated; verify any proposed change on 2021-2025 5-year history._

## Executive Summary

- **[OK] DK Classic Rolling vs Salary:** skill_vs_sal=+0.475 RMSE (bias=-0.415, MAE=3.086, n=3003).
- **[WATCH] DK Classic QB WEEK flag:** Latest week >= 3 SD out (season bias=+0.317, n=1118).
- **[WATCH] DK Classic TE WEEK flag:** Latest week >= 3 SD out (season bias=-0.229, n=2107).
- **[OK] DK Optimizer's Curse (Top-20% value):** bias=+0.002 (n=2077, slates=41).
- **[OK] FD Classic Rolling vs Salary:** skill_vs_sal=+0.302 RMSE (bias=+0.152, MAE=2.590, n=1834).
- **[WATCH] FD Classic TE WEEK flag:** Latest week >= 3 SD out (season bias=+0.169, n=2106).
- **[OK] FD Optimizer's Curse (Top-20% value):** bias=-0.143 (n=1932, slates=31).

## 1. DK Report (Strictly Separate from FD)

Classic slates: `41` (`9732` rows) | Showdown slates: `49` (`1948` FLEX rows)  
Governing config/engine last changed: `2026-12-21` (classic: era-filtered, showdown: era-filtered).

### DK Classic — Season-to-Date (flags use current-era window)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 41 | 1118 | 1 | 4.365 | 6.573 | +0.317 | +1.6 | 0.779 | 9.81 | 10.13 | 7.549 | +0.976 | 100% | WEEK |
| RB | 41 | 2163 | 1 | 3.937 | 5.754 | -0.060 | -0.5 | 0.729 | 6.59 | 6.53 | 6.075 | +0.321 | 100% |  |
| WR | 41 | 3692 | 1 | 3.857 | 5.835 | +0.075 | +0.8 | 0.665 | 5.51 | 5.59 | 5.858 | +0.023 | 100% |  |
| TE | 41 | 2107 | 1 | 2.936 | 4.441 | -0.229 | -2.4 | 0.657 | 4.08 | 3.86 | 4.659 | +0.218 | 100% | WEEK |
| DST | 41 | 652 | 1 | 4.117 | 5.202 | -0.275 | -1.4 | 0.266 | 6.62 | 6.34 | 5.298 | +0.096 | 100% |  |
| ALL | 41 | 9732 | 1 | 3.751 | 5.596 | -0.017 | -0.3 | 0.715 | 6.01 | 5.99 | 5.861 | +0.264 | 100% |  |

### DK Classic — Rolling 4-Week Window (Wk13..Wk16)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 9 | 367 | 4 | 3.679 | 6.036 | -0.231 | -0.7 | 0.790 | 7.41 | 7.18 | 7.246 | +1.210 | 50% | WEEK |
| RB | 9 | 640 | 4 | 3.274 | 4.687 | -0.771 | -4.2 | 0.775 | 5.85 | 5.07 | 5.227 | +0.540 | 100% | PERSISTENT |
| WR | 9 | 1142 | 4 | 3.244 | 5.097 | -0.239 | -1.6 | 0.730 | 4.62 | 4.38 | 5.395 | +0.298 | 75% |  |
| TE | 9 | 704 | 4 | 2.155 | 3.412 | -0.557 | -4.4 | 0.696 | 3.09 | 2.53 | 3.679 | +0.267 | 75% | WEEK |
| DST | 9 | 150 | 4 | 3.992 | 4.946 | -0.011 | -0.0 | 0.214 | 6.55 | 6.54 | 5.025 | +0.079 | 50% |  |
| ALL | 9 | 3003 | 4 | 3.086 | 4.792 | -0.415 | -4.8 | 0.752 | 4.96 | 4.54 | 5.267 | +0.475 | 75% |  |

### DK Classic — Optimizer's Curse (Top-20% Projected Value vs Salary Baseline)

**Season-to-Date**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 41 | 2077 | 8.61 | 8.61 | +0.002 | 5.032 | 6.611 |
| Other 80% | 41 | 7655 | 5.31 | 5.28 | -0.021 | 3.404 | 5.288 |

**Rolling 4-Week Window**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 9 | 629 | 8.91 | 8.92 | +0.009 | 5.290 | 6.919 |
| Other 80% | 9 | 2374 | 3.91 | 3.39 | -0.527 | 2.502 | 4.046 |

### DK Classic — Salary-Tier Bias (Season-to-Date)

| tier | n | weeks | mean_proj | mean_actual | bias | z | same_sign | MAE | RMSE | flag |
|---|---|---|---|---|---|---|---|---|---|---|
| DST | 652 | 1 | 6.62 | 6.34 | -0.275 | -1.4 | 100% | 4.117 | 5.202 |  |
| QB $7k+ | 35 | 0 | 22.16 | 21.93 | -0.223 | -0.1 | - | 6.811 | 9.847 |  |
| QB <$4.5k | 445 | 1 | 1.73 | 1.56 | -0.170 | -1.1 | 100% | 1.615 | 3.362 |  |
| QB mid | 638 | 1 | 14.77 | 15.46 | +0.687 | +2.2 | 100% | 6.148 | 7.906 | WEEK |
| RB $7k+ | 164 | 0 | 19.44 | 19.40 | -0.042 | -0.1 | - | 6.815 | 8.632 |  |
| RB <$4.5k | 1057 | 1 | 2.29 | 1.61 | -0.674 | -6.9 | 100% | 2.220 | 3.250 |  |
| RB mid | 942 | 1 | 9.19 | 9.82 | +0.626 | +2.7 | 100% | 5.362 | 7.155 |  |
| TE $7k+ | 19 | 0 | 16.85 | 17.65 | +0.807 | +0.4 | - | 7.630 | 8.572 |  |
| TE <$4.5k | 1911 | 1 | 3.25 | 3.06 | -0.195 | -2.1 | 100% | 2.610 | 4.019 | WEEK |
| TE mid | 177 | 1 | 11.68 | 10.97 | -0.712 | -1.3 | 100% | 5.952 | 7.243 | WEEK |
| WR $7k+ | 186 | 0 | 17.39 | 18.40 | +1.009 | +1.3 | - | 8.817 | 10.968 |  |
| WR <$4.5k | 2704 | 1 | 3.13 | 2.92 | -0.204 | -2.5 | 100% | 2.807 | 4.305 |  |
| WR mid | 802 | 1 | 10.78 | 11.58 | +0.800 | +2.8 | 100% | 6.245 | 8.146 |  |

### DK Showdown (FLEX scale) — Season-to-Date

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 49 | 231 | 2 | 3.116 | 5.067 | -0.914 | -2.8 | 0.873 | 8.12 | 7.21 | 7.639 | +2.571 | 100% | PERSISTENT |
| RB | 49 | 437 | 2 | 3.108 | 5.406 | +0.749 | +2.9 | 0.824 | 4.89 | 5.64 | 5.799 | +0.392 | 50% |  |
| WR | 49 | 676 | 2 | 3.021 | 5.155 | -0.006 | -0.0 | 0.743 | 4.75 | 4.75 | 5.277 | +0.122 | 100% | PERSISTENT |
| TE | 49 | 406 | 2 | 2.263 | 3.764 | +0.080 | +0.4 | 0.701 | 3.13 | 3.21 | 3.897 | +0.133 | 100% |  |
| DST | 49 | 98 | 2 | 3.913 | 5.077 | -0.378 | -0.7 | 0.188 | 6.18 | 5.81 | 5.124 | +0.047 | 100% |  |
| K | 49 | 100 | 2 | 3.384 | 4.232 | +0.203 | +0.5 | -0.067 | 8.07 | 8.27 | 4.302 | +0.070 | 100% |  |
| ALL | 49 | 1948 | 2 | 2.957 | 4.898 | +0.066 | +0.6 | 0.781 | 5.09 | 5.15 | 5.437 | +0.539 | 100% |  |

### DK Showdown (FLEX scale) — Rolling 4-Week Window

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 13 | 60 | 4 | 3.126 | 4.939 | -1.820 | -3.0 | 0.867 | 7.99 | 6.17 | 5.962 | +1.024 | 100% | PERSISTENT |
| RB | 13 | 116 | 4 | 2.379 | 3.617 | -0.021 | -0.1 | 0.878 | 4.98 | 4.96 | 4.632 | +1.015 | 75% |  |
| WR | 13 | 188 | 4 | 2.608 | 4.298 | -0.582 | -1.9 | 0.760 | 4.61 | 4.03 | 4.415 | +0.118 | 75% |  |
| TE | 13 | 112 | 4 | 2.044 | 3.554 | +0.253 | +0.8 | 0.720 | 2.97 | 3.23 | 3.678 | +0.124 | 75% |  |
| DST | 13 | 26 | 4 | 3.696 | 4.914 | -0.306 | -0.3 | 0.157 | 6.34 | 6.04 | 4.851 | -0.063 | 75% |  |
| K | 13 | 26 | 4 | 2.963 | 3.727 | +0.064 | +0.1 | -0.256 | 8.01 | 8.08 | 3.664 | -0.063 | 75% |  |
| ALL | 13 | 528 | 4 | 2.568 | 4.096 | -0.377 | -2.1 | 0.796 | 4.98 | 4.60 | 4.515 | +0.419 | 75% |  |

_Showdown CPT/MVP sanity check (1.5x scale, excluded from tables above): n=1776 across 49 slates, bias=+0.181, MAE=4.729, RMSE=7.661._


## 2. FD Report (Strictly Separate from DK)

Classic slates: `31` (`9206` rows) | Showdown slates: `0` (`0` FLEX rows)  
Governing config/engine last changed: `2026-12-21` (classic: era-filtered).
_Caveat: MATERIAL (0.75 pts) and Z (2.5 / 3.0) thresholds are carried over from DK unvalidated for FD's scale. Note also that real 2026 FD contests award +3 yardage bonuses (300 pass / 100 rush / 100 rec), which `nfl_actual_scoring.py` includes in actuals._

### FD Classic — Season-to-Date (flags use current-era window)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 31 | 1108 | 1 | 4.056 | 6.345 | +0.267 | +1.4 | 0.781 | 7.84 | 8.11 | 7.048 | +0.704 | 100% |  |
| RB | 31 | 1946 | 1 | 3.094 | 5.165 | +0.616 | +5.3 | 0.736 | 4.51 | 5.13 | 5.372 | +0.207 | 100% |  |
| WR | 31 | 3528 | 1 | 2.843 | 4.897 | +0.477 | +5.8 | 0.644 | 3.35 | 3.82 | 4.722 | -0.176 | 100% |  |
| TE | 31 | 2106 | 1 | 2.118 | 3.616 | +0.169 | +2.1 | 0.638 | 2.40 | 2.57 | 3.596 | -0.020 | 100% | WEEK |
| DST | 31 | 518 | 1 | 4.105 | 5.164 | -0.296 | -1.3 | 0.277 | 6.66 | 6.37 | 5.263 | +0.098 | 100% |  |
| ALL | 31 | 9206 | 1 | 2.947 | 4.916 | +0.367 | +7.2 | 0.717 | 4.10 | 4.47 | 5.014 | +0.098 | 100% |  |

### FD Classic — Rolling 4-Week Window (Wk13..Wk16)

| position | slates | n | weeks | MAE | RMSE | bias | z | r | mean_proj | mean_actual | sal_RMSE | skill_vs_sal | same_sign | flag |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QB | 5 | 227 | 4 | 3.646 | 6.192 | +0.008 | +0.0 | 0.776 | 6.94 | 6.95 | 7.198 | +1.005 | 50% |  |
| RB | 5 | 378 | 4 | 2.764 | 4.438 | +0.142 | +0.6 | 0.760 | 4.52 | 4.66 | 4.959 | +0.521 | 75% |  |
| WR | 5 | 703 | 4 | 2.617 | 4.700 | +0.373 | +2.1 | 0.695 | 3.16 | 3.54 | 4.747 | +0.047 | 75% |  |
| TE | 5 | 436 | 4 | 1.567 | 2.799 | -0.068 | -0.5 | 0.690 | 2.07 | 2.01 | 2.772 | -0.027 | 50% | WEEK |
| DST | 5 | 90 | 4 | 3.933 | 4.862 | -0.101 | -0.2 | 0.245 | 6.52 | 6.42 | 4.870 | +0.008 | 75% |  |
| ALL | 5 | 1834 | 4 | 2.590 | 4.505 | +0.152 | +1.4 | 0.738 | 3.82 | 3.97 | 4.807 | +0.302 | 50% |  |

### FD Classic — Optimizer's Curse (Top-20% Projected Value vs Salary Baseline)

**Season-to-Date**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 31 | 1932 | 6.91 | 6.77 | -0.143 | 4.255 | 5.917 |
| Other 80% | 31 | 7274 | 3.36 | 3.86 | +0.503 | 2.600 | 4.614 |

**Rolling 4-Week Window**

| bucket | slates | n | mean_proj | mean_actual | bias | MAE | RMSE |
|---|---|---|---|---|---|---|---|
| Top-20% value | 5 | 380 | 7.48 | 7.56 | +0.085 | 4.301 | 5.904 |
| Other 80% | 5 | 1454 | 2.86 | 3.03 | +0.170 | 2.142 | 4.061 |

### FD Classic — Salary-Tier Bias (Season-to-Date)

| tier | n | weeks | mean_proj | mean_actual | bias | z | same_sign | MAE | RMSE | flag |
|---|---|---|---|---|---|---|---|---|---|---|
| DST | 518 | 1 | 6.66 | 6.37 | -0.296 | -1.3 | 100% | 4.105 | 5.164 |  |
| QB $7.5k+ | 197 | 0 | 19.83 | 19.51 | -0.313 | -0.5 | - | 7.223 | 9.432 |  |
| QB mid | 911 | 1 | 5.25 | 5.64 | +0.392 | +2.2 | 100% | 3.371 | 5.452 |  |
| RB $7.5k+ | 174 | 0 | 15.32 | 16.19 | +0.875 | +1.4 | - | 6.529 | 8.462 |  |
| RB <$5.5k | 1295 | 1 | 1.66 | 1.74 | +0.078 | +0.9 | 100% | 1.732 | 3.024 |  |
| RB mid | 477 | 1 | 8.31 | 10.29 | +1.981 | +5.9 | 100% | 5.539 | 7.609 |  |
| TE $7.5k+ | 15 | 0 | 9.66 | 14.89 | +5.234 | +2.7 | - | 7.836 | 9.028 |  |
| TE <$5.5k | 1954 | 1 | 1.90 | 2.01 | +0.108 | +1.5 | 100% | 1.838 | 3.201 |  |
| TE mid | 137 | 0 | 8.74 | 9.22 | +0.485 | +0.8 | - | 5.482 | 6.778 |  |
| WR $7.5k+ | 175 | 0 | 12.44 | 14.36 | +1.923 | +2.6 | - | 7.994 | 9.995 |  |
| WR <$5.5k | 2666 | 1 | 1.66 | 1.80 | +0.145 | +2.2 | 100% | 1.883 | 3.482 |  |
| WR mid | 687 | 1 | 7.60 | 8.99 | +1.395 | +5.2 | 100% | 5.258 | 7.117 |  |

## 3. Walk-Forward Leave-One-Week-Out Sensitivity Checks (Report Only)

_Tests whether a simple multiplicative post-projection scale improves out-of-sample Classic RMSE. No parameters are ever auto-updated._

### DK Classic

| position | status | weeks | n | median_scale | base_rmse | lowo_rmse | delta_rmse | win_rate | verdict |
|---|---|---|---|---|---|---|---|---|---|
| QB | KEEP_AS_IS | 16 | 1118 | 1.02 | 6.573 | 6.586 | -0.013 | 37.5% | No consistent gain (median scale 1.02, dRMSE=-0.013, 6/16 wks). |
| RB | KEEP_AS_IS | 16 | 2163 | 1.02 | 5.754 | 5.761 | -0.007 | 37.5% | No consistent gain (median scale 1.02, dRMSE=-0.007, 6/16 wks). |
| WR | KEEP_AS_IS | 16 | 3692 | 1.04 | 5.835 | 5.838 | -0.003 | 43.8% | No consistent gain (median scale 1.04, dRMSE=-0.003, 7/16 wks). |
| TE | KEEP_AS_IS | 16 | 2107 | 0.96 | 4.441 | 4.453 | -0.012 | 31.2% | No consistent gain (median scale 0.96, dRMSE=-0.012, 5/16 wks). |
| DST | KEEP_AS_IS | 16 | 652 | 0.95 | 5.202 | 5.204 | -0.002 | 50.0% | No consistent gain (median scale 0.95, dRMSE=-0.002, 8/16 wks). |

### FD Classic

| position | status | weeks | n | median_scale | base_rmse | lowo_rmse | delta_rmse | win_rate | verdict |
|---|---|---|---|---|---|---|---|---|---|
| QB | KEEP_AS_IS | 16 | 1108 | 1.00 | 6.345 | 6.376 | -0.031 | 0.0% | No consistent gain (median scale 1.00, dRMSE=-0.031, 0/16 wks). |
| RB | KEEP_AS_IS | 16 | 1946 | 1.04 | 5.165 | 5.130 | +0.035 | 68.8% | No consistent gain (median scale 1.04, dRMSE=+0.035, 11/16 wks). |
| WR | KEEP_AS_IS | 16 | 3528 | 1.04 | 4.897 | 4.878 | +0.019 | 81.2% | No consistent gain (median scale 1.04, dRMSE=+0.020, 13/16 wks). |
| TE | KEEP_AS_IS | 16 | 2106 | 1.04 | 3.616 | 3.608 | +0.008 | 75.0% | No consistent gain (median scale 1.04, dRMSE=+0.008, 12/16 wks). |
| DST | KEEP_AS_IS | 16 | 518 | 0.95 | 5.164 | 5.170 | -0.005 | 50.0% | No consistent gain (median scale 0.95, dRMSE=-0.005, 8/16 wks). |
