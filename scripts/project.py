"""Project-local application commands and foundation diagnostics."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


def doctor():
    missing = []
    for label, command in (("Python", [sys.executable, "--version"]),
                           ("Node", ["node", "--version"]),
                           ("npm", ["npm.cmd", "--version"]),
                           ("Git", ["git", "--version"]),
                           ("PostgreSQL client", ["psql", "--version"])):
        executable = shutil.which(command[0])
        if not executable:
            print(f"{label}: unavailable on PATH")
            missing.append(label)
            continue
        result = subprocess.run([executable, *command[1:]], capture_output=True, text=True)
        print(f"{label}: {(result.stdout or result.stderr).strip()}")
        if result.returncode:
            missing.append(label)
    print("PostgreSQL server, database and runtime role: not verified")
    print("Ports: API 8102, frontend 5102, PostgreSQL 5433 (loopback)")
    return 1 if missing else 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["doctor", "migrate", "seed", "serve", "worker", "smoke", "test", "verify"])
    args = parser.parse_args()
    if args.command == "doctor":
        return doctor()
    if args.command in {"migrate", "serve", "worker", "smoke", "test"}:
        # The supervisor can use its system interpreter. App dependencies stay in the project.
        venv = Path(__file__).resolve().parents[1] / ".venv"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if python.is_file() and Path(sys.prefix).resolve() != venv:
            return subprocess.call([str(python), "-m", "scripts.project", args.command])
        return run_backend(args.command)
    print(f"{args.command}: unavailable; application implementation is not yet present", file=sys.stderr)
    return 2


def run_backend(command):
    try:
        import psycopg
        if command == "test":
            return subprocess.call([
                sys.executable, "-m", "unittest", "discover", "-s", "backend/integration", "-v",
            ])
        if command == "smoke":
            frontend = Path(__file__).resolve().parents[1] / "frontend"
            return subprocess.call(["npm.cmd" if os.name == "nt" else "npm", "run", "test:ingestion"], cwd=frontend)
        if command == "migrate":
            from backend.app.migrations import migrate
            migrate()
        else:
            from functools import partial
            from backend.app.db import (Settings, connect, decisions_ready, forecasting_ready,
                                        ingestion_ready, publication_ready, runtime_ready)
            settings = Settings.local()
            with connect(settings.database_url) as conn:
                if not (runtime_ready(conn, publication=True) and ingestion_ready(conn) and publication_ready(conn)):
                    raise ValueError("Apply the project migrations and configure the restricted runtime role.")
                if command == "serve" and not decisions_ready(conn):
                    raise ValueError("Apply the C06 decisions migration before starting the API.")
                if not forecasting_ready(conn):
                    raise ValueError("Apply the C07 forecasting migration before starting the API or worker.")
            if command == "worker":
                from backend.app.import_worker import Worker
                Worker(partial(connect, settings.database_url)).run_forever()
            else:
                import uvicorn
                from backend.app.main import create_app
                uvicorn.run(create_app(settings, require_ingestion=True, require_publication=True, require_decisions=True,
                                       require_forecasting=True),
                            host="127.0.0.1",
                            port=settings.port, proxy_headers=False)
    except KeyboardInterrupt:
        return 0
    except ModuleNotFoundError:
        print("Install the project dependencies from backend/requirements.lock first.", file=sys.stderr)
        return 1
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (psycopg.Error, OSError, subprocess.TimeoutExpired):
        print("The configured native PostgreSQL service or psql client is unavailable.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
