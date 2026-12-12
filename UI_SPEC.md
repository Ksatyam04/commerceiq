# CommerceIQ interface contract

## Navigation and screens

Use a persistent tenant switcher and dataset/version selector. Switching tenant clears cached queries, selected IDs, job streams and unsaved forms after a discard confirmation. URLs carry tenant and resource identifiers; authorization does not depend on hidden navigation. Display data/version time separately from the browser's current time.

| Route under `/t/:tenantId` | Main interaction | Persisted result |
|---|---|---|
| `/datasets` | Create dataset; search and open existing datasets | Dataset with currency and timezone policy |
| `/datasets/:id/import` | Drop/select real file; upload byte progress; choose sheet | Upload and profiling job |
| `/uploads/:id/map` | Map columns, date format, decimal separator and cancellation rule; preview 20 rows | Immutable mapping revision |
| `/datasets/:id/versions/:versionId/review` | Inspect quality buckets, raw examples, reconciliation and warning acknowledgments | Review records; publish action for owner |
| `/datasets/:id/overview` | Versioned KPI cards, time series, product/country breakdown, cohorts and row drill-through | Query state in URL; saved scenario when requested |
| `/datasets/:id/forecasts` | Choose eligible scope/calendar/horizon; compare baseline runs | Experiment, predictions and evaluation report |
| `/datasets/:id/recommendations` | Configure temporal next-basket experiment; inspect eligibility and ranking evidence | Advanced experiment; explicit unavailable state before implementation |
| `/datasets/:id/scenarios` | Browse saved scenarios and create one on the published snapshot selected in the overview | Scenario with pinned version and initial revision |
| `/datasets/:id/scenarios/:scenarioId` | Edit assumptions/observations; preview arithmetic; create and assign tasks | Scenario revision and tasks |
| `/jobs/:jobId` | Stage, counts, warnings, cancel and retry eligible failure | Shared job history |
| `/activity` | Filter publication, upload, role and task audit events | Read-only audit view |

The import wizard has Back/Next controls with preserved server-side draft IDs. Mapping inputs offer actual detected columns, never only the UCI schema. Required mappings must be distinct except explicitly supported transformations. A preview shows original and normalized values side by side and exposes failed conversions. A changed mapping creates a revision and invalidates the old preview token; existing published versions remain unchanged.

## State matrix

| State | Visible UI | Enabled recovery |
|---|---|---|
| No datasets/publication | Explain first upload; show demo option separately | Create/upload; no invented zero charts |
| Uploading | Actual sent/total bytes; cancel upload | Retry after failure without duplicate submission |
| Profiling/building | Current stage, processed rows and known total; SSE connection state | Navigate away; reconnect; request cancellation |
| Needs mapping | Highlight missing or ambiguous fields | Save corrected mapping |
| Quality blocked | Rule names, counts, sample rows and affected parseable amounts | New mapping/upload; no owner override for invariant errors |
| Warnings awaiting review | Explain exclusion/uncertainty and impact | Editor/owner records reasoned acknowledgment |
| Ready | Candidate/previous KPI comparison and immutable manifest | Owner publishes with current revision |
| Stale publication form | Conflict banner naming newer revision | Refresh comparison; do not auto-overwrite |
| Worker failed/dead letter | Safe error code, stage and retry history | Explicit retry creates another job with same immutable inputs |
| Offline/SSE gap | Last known state with timestamp | Reconnect; fetch current job and publication before resuming |
| Forecast ineligible | Insufficient history/missing days/unsupported scope and counts | Adjust scope or provide adequate data |
| Empty filtered results | Active filters and zero qualifying rows | Clear filters; undefined ratios display “Not defined” |
| Forbidden or foreign ID | Generic access/not-found message | Return to authorized list; no resource metadata leak |

Every chart has a sortable table, meaningful units, legend and accessible text summary. KPI cards include definition, denominator and quality badges. A return amount is signed and visually distinguished without depending only on color. Monetary precision is rounded for display only. Pagination and filter changes show a loading state without presenting prior results as current.

Save scenarios through explicit submit, not keystroke side effects. Show a pending indicator and conflict handling for revisioned edits. Task status changes require a recorded outcome before “done.” A scenario banner says “Assumption-based comparison”; recommendation screens say “Offline historical experiment.” Never label a recommended action as proven profitable.

The forecast route pins the published version and selected experiment in the URL. The report shows the live job, eligibility and exclusion reasons, error support, and a paginated prediction table. A temporary report request failure leaves the last known job status visible while the report retries. Historical predictions display observed units alongside predicted units. A forward projection displays future quantities and labels its error table as development evidence. Editors and owners can save its comparison as a scenario and assign a task there. Owners review and reserve the one-time locked historical evaluation through the documented API.

Browser acceptance traverses owner/editor/viewer modes; keyboard-only mapping and publication; reload during a job; a second fresh upload; rollback; a nonexistent/foreign ID; malformed CSV; no customer IDs; no qualifying forecast; and a valid completed forecast. Capture screenshots only after real API interactions. Placeholder charts and simulated success toasts fail acceptance.
