# CommerceIQ analytical and ML evaluation

## Frozen evidence and eligibility

An experiment binds tenant, dataset version, canonical contract, feature version, code revision, dependency lock hash, calendar, training cutoff, horizon, scope and random seed where relevant. Record hardware and actual durations. Never replace the input version while an experiment runs. Keep selection choices and errors, including losing models.

Use generated deterministic fixtures for correctness, the optional attributed UCI source for a historical benchmark, and fresh uploaded data for application behavior. These are different evidence sources. A generated fixture validates mechanics; it cannot establish commercial forecasting accuracy.

The baseline release uses daily positive observed sold units and a seven-day horizon. Require 56 declared complete daily observations, with at least 28 before the first development cutoff, three nonoverlapping seven-day development horizons and one final seven-day horizon. Longer histories are welcome. Pick products by a predeclared activity rule using data available at the earliest cutoff; report excluded products. Unknown dates are not zero-filled. A user may explicitly declare zero-observed-sales days within a covered calendar; preserve that assertion in the run contract. Suppress forecasts when history is inadequate instead of returning fabricated predictions.

For a fixed example with 56 observations indexed 1–56, train through day 28 and score 29–35, expand through 35 and score 36–42, expand through 42 and score 43–49; freeze the chosen method, refit through 49 and evaluate 50–56 once. The application calculates actual dates and verifies complete windows. If a learned method needs more training history, report its ineligibility on this minimum fixture and use a longer dataset.

## Forecast baselines and candidate

Seasonal naive predicts the value observed seven days earlier. For horizons beyond seven days, recursively repeat the last observed seven-day pattern; never read actuals inside the forecast horizon. The trailing-mean baseline predicts the mean of the seven observations available at cutoff for every future day. These two are required even if the candidate performs better.

The advanced candidate is a CPU-bounded pooled lag regression or histogram gradient boosting model. Record lags, shifted rolling summaries, product encoding and calendar features. Fit encoders, imputation and model selection on each training window only. Choose direct horizon-specific models or recursive predictions and document how future lags are constructed. Actual future sales cannot be used as inputs. Limit the initial search to five declared configurations. Select using an aggregate development metric plus a documented low-volume diagnostic; never select the product universe or threshold using final-period outcomes.

Keep one separately frozen final-period definition per snapshot/protocol. Consuming it marks it consumed in the metadata before results are exposed. Reopening the same report is allowed; changing a method after inspection creates exploratory analysis, not another independent final test. New confirmatory claims require new held-out observations. A historical dashboard may already expose the analyst to outcomes; record this and use an exploratory label where appropriate. A locked protocol is not proof that no human has ever seen those dates.

An exploratory forward projection uses the latest 56 declared days of a published snapshot. It selects the baseline from the same three development windows and applies that baseline to the latest seven complete daily observations. The future horizon begins the next day and has no actual labels or out-of-sample score. The persisted error metrics and supporting observations refer to development only. The queue records exposure through the last observed training day before the worker can use those amounts. A scenario applies a user-entered percentage to the immutable future predictions.

## Exposure across revisions

`commerce_evaluation_exposures` records development, outcome inspection and final reservations against a stable source family and canonical group hash, with actor, job and provenance. Resolve source aliases from preserved lineage; upload, dataset, mapping, experiment and holdout UUIDs are not fresh-data identities. For forecasting, a group identifies the business source, stable product and actual target date. For recommendation, it identifies the source customer/basket group. Corrections, reformatting, new container hashes or renamed columns do not erase that identity. Unresolved lineage cannot qualify as demonstrably fresh evidence. Store aliases in immutable source/run manifests; never accept a client-supplied freshness assertion as verification.

Every development/inspection write and final reservation uses the same sorted, transaction-scoped advisory locks for canonical group keys. Before dispatch, the service checks all prior development, inspection and final exposures across versions, then reserves the entire final set and creates its job in one transaction. The partial unique index prevents two final reservations for one group. A retry may resume only the same logical job and identical frozen bundle hash; reservations survive failed jobs. Direct target-value drill-through or error analysis records inspection before returning outcomes. Ordinary non-outcome metadata does not itself consume a test.

A frozen bundle can include the selected method and predeclared baselines, all configurations, source groups, code versions, metrics and reporting rules. They run under one reservation; comparing those prespecified results does not require separate supposedly fresh tests. Adding or selecting a method after seeing final results is exploratory. If any proposed final member is already exposed, reject the final claim with a conflict; the owner may explicitly run the complete set as exploratory or freeze a genuinely fresh subset and disclose its exclusions. Never silently drop inconvenient examples.

Require a declaration of known or uncertain exposure outside the application. The ledger cannot detect labels read elsewhere, infer what a person remembers, prove independence or guarantee statistical purity. Known/uncertain selection exposure precludes an unqualified fresh-final label. This rule is tenant-private; it does not compare or disclose another tenant's business records.

## Metric definitions

For actuals `y` and predictions `p`, MAE is `sum(abs(p-y))/n`; WAPE is `sum(abs(p-y))/sum(abs(y))`; signed bias is `sum(p-y)/n`. WAPE is null with `zero_actual_denominator` when its denominator is zero. Report support and MAE for those series. Do not average per-product WAPE without explaining weights. Publish global WAPE and unweighted per-product MAE separately. Avoid MAPE for zero-heavy sales. Negative candidate unit predictions must follow a predefined policy, such as clipping at zero; apply it consistently and record it.

Include errors by product volume and horizon, actual/predicted plots, and at least three inspected failures. Optional prediction intervals require a stated method and time-respecting calibration; report empirical coverage and width. A naive residual band is not a calibrated guarantee. No minimum accuracy or percentage improvement is required: a truthful baseline winner is a valid result.

## Recommendation experiment

The goal is ranking products in an identified customer's next observed basket. Eligibility requires a customer with at least one qualifying training basket and a later evaluation basket. Exclude anonymous rows from this experiment only, retaining them in sales totals. Keep all lines of a basket together. Freeze chronological development and final cutoffs; train and define the candidate catalog using earlier data only. A later new product is out of catalog and must be counted separately, not silently removed to improve scores.

Compare training-period global product popularity against co-purchase ranking. Build product pairs within historical baskets, not across the entire customer history without a declared rule. A simple smoothed conditional score is `(pair_count + alpha × popularity_probability)/(anchor_count + alpha)` for predeclared positive `alpha`; document the way scores from multiple recent products combine. Whether previously purchased products are eligible is a fixed repeat-purchase policy, not a tuning trick. All models receive the same candidate set, history and exclusions.

For each test basket, Recall@K is the fraction of its distinct relevant eligible products returned in the top K; Hit@K is a separate “at least one” measure. Report NDCG@K with binary relevance only when the ordering matters, candidate-catalog coverage, customer coverage and popularity results. Evaluate multiple baskets per customer with a customer-level summary; do not treat correlated lines as independent observations. Offline associations do not measure causal sales uplift. Production messaging, individualized pricing and A/B experimentation are outside this release.

## Required leakage and correctness tests

Assert that every feature's source time is at or before its cutoff; perturb held-out actuals and verify training features/predictions are unchanged. Verify fitting never receives final rows. Test recursive horizons, unknown days, incomplete boundary periods, zero denominators, cold-start products and customers. Recommendation fixtures detect future catalog inclusion, split basket lines and duplicates. Test batch/API result parity and verify all saved metrics can be recomputed from preserved prediction artifacts. Publish actual outputs and limitations in `reports/experiments/`; pending experiments stay labeled pending.
