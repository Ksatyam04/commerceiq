# Local foundation

The application is not yet implemented. Run `python -m scripts.project doctor` to inspect the required executables; it exits nonzero when a dependency is missing. It does not establish server readiness. The intended loopback ports are 8102 (API), 5102 (frontend), and 5432 (PostgreSQL); the isolated database is `commerceiq_dev`. Use `npm.cmd` in PowerShell when `npm.ps1` is blocked by execution policy. No execution policy change is needed.

`python -m scripts.project seed`, `serve`, `worker`, `smoke`, `test`, and `verify` currently fail explicitly. Startup and shutdown instructions must be completed against a working implementation. `learning/independent/` is reserved for the owner and must not be completed by an agent. No paid services or external publication are part of this setup.
