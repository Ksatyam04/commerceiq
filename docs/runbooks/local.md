# Local checks

Run `python -m unittest discover -s backend/tests -v` from the repository root for the offline CSV, XLSX, mapping, and quality checks. Python 3.12 is sufficient. The tests generate their fixtures in memory.

Run `python -m scripts.project doctor` to inspect the required executables. It exits nonzero when a dependency is missing. Server readiness is a separate check. The intended loopback ports are 8102 (API), 5102 (frontend), and 5432 (PostgreSQL). The isolated database is `commerceiq_dev`. Use `npm.cmd` in PowerShell when execution policy blocks `npm.ps1`.

`python -m scripts.project seed`, `serve`, `worker`, `smoke`, `test`, and `verify` currently fail explicitly. Startup and shutdown instructions must be completed against a working implementation. `learning/independent/` is reserved for the owner and must not be completed by an agent. No paid services or external publication are part of this setup.
