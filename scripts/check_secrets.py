#!/usr/bin/env python3
"""Fail if a tracked file looks like it holds a secret. Prints where, never the value.

    python scripts/check_secrets.py            # tracked files as they are on disk
    python scripts/check_secrets.py --staged   # the index, i.e. what the next commit holds

Checks that private files (.env, keys, the DuckDB file) are not tracked, that no tracked
file contains a secret value from the local .env, and that nothing looks like a private
key, a cloud access key, or a password or token assigned a literal value.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PRIVATE_FILE = re.compile(
    r"(^|/)\.env(\.[^/]*)?$|\.(pem|p8|key|duckdb|duckdb\.wal)$", re.IGNORECASE
)
ALLOWED_FILES = {".env.example"}

SECRET_NAME = r"[A-Za-z0-9_]*(PASSWORD|PASSPHRASE|SECRET|TOKEN|API_KEY)"
PATTERNS = {
    "private key block": re.compile(r"-----BEGIN ([A-Z]+ )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "GitHub credential": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    # NAME=value or NAME: value with a literal of 8+ characters. Placeholders such as
    # <...>, ${...} and {{ env_var(...) }} are not literals and are skipped.
    "secret assigned a value": re.compile(
        rf"\b{SECRET_NAME}\b['\"]?\s*[:=]\s*['\"]?(?![<${{])([^\s'\"]{{8,}})", re.IGNORECASE
    ),
}
LOCAL_SECRET_VAR = re.compile(rf"^{SECRET_NAME}$", re.IGNORECASE)


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def tracked_paths(staged: bool) -> list[str]:
    args = ["diff", "--cached", "--name-only", "--diff-filter=ACMR"] if staged else ["ls-files"]
    return [p for p in git(*args, "-z").split("\0") if p]


def read(path: str, staged: bool) -> str | None:
    try:
        if staged:
            return subprocess.run(
                ["git", "show", f":{path}"], cwd=ROOT, check=True, capture_output=True
            ).stdout.decode()
        return (ROOT / path).read_text()
    except (UnicodeDecodeError, FileNotFoundError, subprocess.CalledProcessError):
        return None


def local_secret_values() -> set[str]:
    env = ROOT / ".env"
    if not env.exists():
        return set()
    values = set()
    for line in env.read_text().splitlines():
        name, sep, value = line.partition("=")
        value = value.strip().strip("'\"")
        if sep and LOCAL_SECRET_VAR.match(name.strip()) and len(value) >= 8:
            values.add(value)
    return values


def scan(staged: bool) -> list[str]:
    problems = []
    local_values = local_secret_values()
    for path in tracked_paths(staged):
        if PRIVATE_FILE.search(path) and Path(path).name not in ALLOWED_FILES:
            problems.append(f"{path}: private file is tracked")
            continue
        text = read(path, staged)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for name, pattern in PATTERNS.items():
                if pattern.search(line):
                    problems.append(f"{path}:{lineno}: {name}")
            if any(value in line for value in local_values):
                problems.append(f"{path}:{lineno}: value from your .env")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--staged", action="store_true", help="scan the index instead")
    args = parser.parse_args()

    problems = scan(args.staged)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"{len(problems)} possible secret(s) found.", file=sys.stderr)
        return 1
    print("No secrets found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
