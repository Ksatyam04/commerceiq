# Required post-MVP coverage: trained regression and customer segmentation

This release is required for CommerceIQ's complete portfolio coverage. C14 supplies an explicitly trained regression baseline; C15 supplies a usable clustering workflow. The earlier analytical MVP remains a valid milestone, but it is not this coverage release. Apply `advanced_schema.sql` after the shared and existing domain schemas; merge the additional routes in `ADVANCED_API.yaml`. All measurements below are proposed checks, not achieved results. No personal-study checkpoint blocks authorized implementation.

## 1. Ridge lag regression, end to end

Reuse the existing forecast experiment, prediction-artifact, job and scenario flows. The existing `lag_regression` method now means the following specified ridge model, not an unspecified future alternative. Compare it with both seven-day seasonal naive and trailing-seven-day mean on identical product sets, cutoffs and horizons. Record the fitted pipeline, coefficients, feature names, chosen regularization and actual predictions. A losing trained model still satisfies the methodological requirement when reported honestly.

Let `y[p,t]` be observed positive sold units for product `p` on complete source-local day `t`. At origin `t`, features include `y[p,t]`, `y[p,t−6]`, `y[p,t−13]`, `y[p,t−27]`, trailing seven/28-day means ending at `t`, a training-fitted product indicator, and known target-day sine/cosine calendar terms. For each horizon `h=1…7`, train a separate model for `y[p,t+h]`. A historical training example is usable only when both its features and its target are observed by that fold's training cutoff. Direct horizon models never borrow actuals from the forecast interval.

For standardized numeric features `X` and target `y`, solve:

\[
\min_{b,w}\;\sum_{i=1}^{n}(y_i-b-x_i^T w)^2+\alpha\sum_j w_j^2.
\]

The intercept is unpenalized. This uses a sum of squared errors, matching scikit-learn's Ridge convention; a mean-loss formulation would require rescaling its penalty. The gradient in `w` is `−2 Xᵀ(y−b−Xw)+2αw`. Use a numerical solver, not an explicit matrix inverse. Fit numeric means/scales and product encoding separately inside every training fold; never fit them on the full time series. Clip negative unit predictions to zero under the predeclared policy and retain pre-clip diagnostics. Coefficients express conditional fitted associations, not causal effects. [R1–R2]

Start with at most 20 training-selected products, seven horizons and three alpha values `{0.1,1,10}`. Require at least 112 complete daily observations for this reference profile: train through day 84 and evaluate 85–91, then 92–98 and 99–105 with expanding training; freeze selection before the final 106–112 interval. Require at least 42 valid training examples per eligible product/horizon after lag construction. The shorter MVP baseline fixture may correctly be ridge-ineligible. Select alpha using the development criterion already defined in `ML_EVALUATION.md`; report MAE, global WAPE, bias, product support and per-product errors. Unknown days, unseen products and insufficient history receive explicit eligibility reasons.

The UI adds a Ridge method card with actual development/final status, coefficients with units, scaling summary, clipping count and a residual table. New uploaded observations create a new version/run; they never modify an old model. The existing scenario projection uses the saved ready future-forecast experiment. C12's generic learned-candidate work must reuse this model/evidence where applicable; C14 does not require redundant training of an already equivalent verified run.

## 2. RFM features and transparent rule baseline

For an analyst-selected `as_of` date and lookback window, eligible customers have a nonempty source customer ID and at least one qualifying paid order in that window. Compute:

\[
R_c=\text{days}(as\_of-\text{last purchase}_c),\quad
F_c=\#\text{distinct qualifying invoices}_c,\quad
M_c=\sum\text{positive-priced accepted sales amount}_c.
\]

Monetary value is observed gross purchasing, not profit or customer lifetime value. Show signed returns separately. Unknown customers and return-only customers are excluded only from segmentation, with counts and reasons; their valid sales/returns remain in the application's financial totals. The currency and canonical transaction rules remain fixed by the version. Incomplete coverage is visible; it cannot establish customers' complete historical behavior.

Always compute transparent rule segments first, in this priority order: `recent_repeat_high_spend` when recency is within the declared recent-days threshold, frequency meets the repeat-order threshold and monetary value exceeds the explicitly entered currency threshold; otherwise `long_since_purchase` when recency exceeds the lapsed-days threshold; otherwise `single_observed_order` when frequency is one; otherwise `other_observed`. Persist thresholds. They are analyst policies, not learned truth. Initial recency/repeat suggestions may be 30 days, 90 days and three orders; the monetary threshold must be explicitly entered for the dataset currency.

## 3. Log-transformed, standardized clustering

Compute `u=(log1p(R),log1p(F),log1p(M))`. On the deterministic fitting customer sample, estimate 1st/99th percentile bounds for each feature, clip to those bounds, then compute `z[j]=(clipped_u[j]−mean[j])/scale[j]`. Use scale one for a constant column and disclose zero variance. Save all fitted transformations; never refit them during member inspection or scoring. Keep original RFM values and tail flags so clipping cannot hide wholesalers or unusual observations. [R2]

Fit KMeans for `k=2…6` on at most 20,000 eligible customers with explicit seed, `n_init=10`, `max_iter=300` and a single worker thread budget. Assign all eligible members using that saved pipeline. Require at least `max(50,10k)` fitting customers and enough distinct feature vectors; otherwise keep the rule baseline and report clustering ineligible. KMeans minimizes within-cluster squared Euclidean distance:

\[
\sum_c\|z_c-\mu_{a(c)}\|_2^2.
\]

Its cluster numbers have no stable business meaning across runs. Repeated initializations and seeds are explicit because relying on library defaults would obscure the search budget. [R3]

For each candidate, report silhouette on a fixed sample of at most 2,000 customers, cluster size/share and original-unit median/IQR RFM. Select a candidate using silhouette subject to declared size diagnostics; within 0.02, prefer smaller `k`. A provisional interpretation gate flags clusters smaller than `max(10,2% of eligible members)` or a largest cluster above 80%. These are review policies, not statistical laws. For the selected candidate, perform five deterministic 80% customer-subsample refits, refitting preprocessing each time; compare assignments on the same fixed anchor customers using adjusted Rand index. ARI compares partitions independently of label numbering; neither partition is ground truth here. [R4]

Report all five ARIs, their median and support. A provisional median below 0.6, degenerate partitions or failed size checks yields `rules_preferred`, with the candidate diagnostics preserved. Report feature-tail flags and distances beyond the fitting sample's 99th-percentile assigned-centroid distance. These are descriptive outlier flags, not fraud or anomalous-customer diagnoses. Do not optimize cluster agreement with the rule baseline: show a cross-tab so the analyst can judge whether added complexity changes a useful distinction. No minimum silhouette, accuracy or business uplift is promised.

## 4. Persisted product workflow and exposure rules

Add a Segments route to the existing dataset navigation. Its form selects an immutable version, date/window, rule thresholds and bounded run configuration. Submission creates a real job; the browser shows stages, exclusions and progress. A ready result provides rule-versus-cluster summaries, stability/size/outlier diagnostics, member pagination and an authorized order-history drawer. Analysts can save a descriptive label and rationale for each run-local segment, then create a linked scenario and assigned task. Every label edit uses an expected revision and audit event. Labels never silently transfer to another run's cluster number.

Ready run inputs, features and memberships are immutable. Mutable labels live separately. Unknown/insufficient data shows a rules-only or empty state; cancellation and failure preserve prior results. Real new data recomputes features and assignments through another run. A copied notebook or static member list fails acceptance. Tenant-aware stored files contain feature/model/report manifests; new segment tables reference the existing version and shared job/file records. Segment actions reuse existing scenario/task tables and atomically record their source run.

Derive `customer_key` from the SHA-256 of canonical JSON containing tenant ID, stable source-family key and the canonical customer ID. This is a deterministic join key, not anonymization. Preserve the mapping's ID normalization and source-family boundaries; identical-looking IDs from unrelated businesses are not one customer.

Use the authoritative `commerce_evaluation_exposures` protocol in the revised base schema and `ML_EVALUATION.md`. Ridge final bundles include predeclared baselines and cannot reset exposure through new run IDs, reimports, mapping changes or versions. Segment fitting/inspection is descriptive; register inspection of underlying canonical source groups before exposing rows or results, using the same stable product/date and basket identities. It creates no independent “final test.” Any later predictive claim using already exposed groups is exploratory unless a genuinely fresh frozen subset is available. Do not create another advanced-only exposure registry.

## 5. Required verification and bounded operation

C14 must preserve a fitted ridge artifact, reproduce one prediction from its saved coefficients/transforms, compare both baselines, and pass held-out-actual perturbation and cross-version exposure-reuse rejection. C15 must run on a new upload; reconcile eligible/excluded customers; save rule and cluster memberships; expose actual diagnostics; survive refresh; support label conflicts and a linked action task; and deny foreign-tenant run, member, artifact and label IDs. Include a synthetic fixture large enough to exercise fitting and a small/constant-feature fixture that returns honest ineligibility. Synthetic checks prove mechanics, not commercial accuracy.

Limit concurrent model jobs to one and preserve cancellation checkpoints between fits. Record hardware, duration and peak memory; resource-limit failure must not become invented success. Both tasks are stage 3 after C10, independent of personal study completion. Full portfolio coverage requires these checks even when the correct recommendation is to keep the simple baseline or rule segments.

## Primary mathematical references

- [R1] [scikit-learn Ridge objective](https://scikit-learn.org/stable/modules/generated/sklearn.linear_model.Ridge.html).
- [R2] [StandardScaler fitted statistics and outlier sensitivity](https://scikit-learn.org/stable/modules/generated/sklearn.preprocessing.StandardScaler.html).
- [R3] [KMeans objective and initialization controls](https://scikit-learn.org/stable/modules/generated/sklearn.cluster.KMeans.html).
- [R4] [Adjusted Rand index](https://scikit-learn.org/stable/modules/generated/sklearn.metrics.adjusted_rand_score.html).
