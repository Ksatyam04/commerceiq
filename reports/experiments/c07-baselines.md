# C07 synthetic baseline results

The generated 56-day fixture covers 2026-03-01 through 2026-04-25. Product P repeats daily sales of one through seven units each week. Its daily returns establish source-date coverage without changing the positive-unit target. A second product appears during the final seven days and is excluded by the first-28-day activity rule. This periodic synthetic construction verifies forecast mechanics and metric calculation. Commercial accuracy remains unmeasured.

The development cutoffs are 2026-03-28, 2026-04-04 and 2026-04-11. The server selected seasonal naive from the development errors. An owner froze the protocol for 2026-04-19 through 2026-04-25, and the worker evaluated both methods using data through 2026-04-18. The scores come from the worker's preserved prediction points.

| Evaluation | Method | Scored days | MAE, units | WAPE | Bias, units |
| --- | --- | ---: | ---: | ---: | ---: |
| Development | Seasonal naive | 21 | 0 | 0 | 0 |
| Development | Trailing mean | 21 | 1.7142857143 | 0.4285714286 | 0 |
| Locked historical | Seasonal naive | 7 | 0 | 0 | 0 |
| Locked historical | Trailing mean | 7 | 1.7142857143 | 0.4285714286 | 0 |

The trailing mean predicted four units for each final day. On April 19 it overshot one observed unit by three. It undershot six units on April 24 by two and seven units on April 25 by three. Check daily errors alongside the aggregate bias of zero before choosing an operational review target. The final window is a locked historical evaluation with unverified business-source aliases and external label access.

[Fixture and artifact verification](../verification/c07.md)
