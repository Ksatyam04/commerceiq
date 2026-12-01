# CommerceIQ dependency roadmap

All tasks begin `todo`; the coordinator records `in_progress`, `blocked` or evidence-backed `done`. Use a blocker reason for deferred work; do not introduce a different machine-readable status. A task is runnable only after its dependencies are done with valid check evidence. The six milestones group work; they are not mandatory approval stops.

| ID | Milestone / deliverable | Dependencies | Required evidence |
|---|---|---|---|
| C00 | M1: environment, contracts, repository and local commands | None | Runtime/tool inventory; explicit missing-dependency diagnostics; no-spend setup and startup/shutdown notes; live DB not required |
| C01 | M1: shared identity, memberships, domain migrations and API shell | C00 | PostgreSQL connection and migration succeed on empty DB; two tenants/three roles; CSRF and foreign-ID tests |
| C02 | M2: offline parser, canonical contract and quality fixtures | C00 | Non-UCI CSV/XLSX parse; malformed/oversized rejection; hand-calculated lineage/reconciliation without a live DB |
| C03 | M2: streaming uploads, profiling worker, mapping and Parquet | C01, C02 | Real persisted upload; live job/restart; new column mapping and immutable canonical artifacts |
| C04 | M2: quality review, version publication and rollback | C03 | Reconciliation/row conservation; conflict and duplicate publish tests; crash recovery |
| C05 | M3: versioned analytics and cohorts UI/API | C04 | Eight definitions, independent totals, filters and refresh show the current persisted version |
| C06 | M3: scenarios and assigned tasks | C05 | Real create/update/status flow; outcome required on completion; optimistic conflict |
| C07 | M4: calendar eligibility and baseline forecast worker | C04 | Three development origins, locked final protocol, reproducible predictions and ineligible case |
| C08 | M4: forecast UX and scenario integration | C06, C07 | Live run, actual error report, assumption-based comparison saved against immutable run |
| C09 | M5: independent UI state and accessibility components | C00 | Component-level loading/empty/conflict/offline/forbidden states; keyboard forms; no claim that fixture-only UI proves an integration |
| C10 | M5: security/recovery hardening and complete analytical MVP release | C05, C06, C08, C09 | Fresh data browser journey; tenant/upload attacks; lease/cancel/crash checks; API/schema verification; Windows clean-start demo |
| C11 | M6: append/correction contract and sensitivity | C10 | Stable-ID/overlap rules; late record, rerun and correction tests; no double counting |
| C12 | M6: learned forecast and recommendation experiment | C10 | Frozen temporal protocols, shared baselines, leakage tests and actual metrics |
| C13 | M6: advanced release and measured optimization | C11, C12 | Same-data SQL comparison, limitations, reproducible reports and final reviewer findings |

Graph branches: C00 enables C01, C02 and C09 independently, so unavailable PostgreSQL does not block parser fixtures or UI state components. C04 enables C05 and C07. A forecast data blocker does not prevent scenario CRUD. A publication-integrity defect blocks dependent analytics release. Component fixtures never replace C10's real integration. A missing paid tool is not a reason to add a subscription; use the documented local stack.

Build a tiny fixture path first, then a genuinely new file, then the optional reference workbook. A reference MVP with all workflows is materially larger than the earlier four-hour SQL slice. Do not promise completion within December or infer human learning time from agent execution speed. Record actual time, blocked dependencies and machine limits before revising estimates. Personal mastery may lag an otherwise verified application and must remain a separate checklist.
## Required post-MVP portfolio coverage

C14 adds an explicit trained ridge lag-regression baseline and persisted coefficient/error inspection. C15 adds dynamic RFM clustering with saved runs, members, analyst labels and linked action tasks. Both depend on C10 and use ADVANCED_METHODS.md / ADVANCED_API.yaml / advanced_schema.sql. C12 supplies recommendations. These coverage tasks are required before claiming the full requested ML breadth; they may follow December MVPs. C11/C13 append and optimization work can remain later where it is not a dependency.
