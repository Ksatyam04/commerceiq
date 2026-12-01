"""Foundation diagnostics; application commands fail until implemented."""
import argparse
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
    parser.add_argument("command", choices=["doctor", "seed", "serve", "worker", "smoke", "test", "verify"])
    args = parser.parse_args()
    if args.command == "doctor":
        return doctor()
    print(f"{args.command}: unavailable; application implementation is not yet present", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
