#!/usr/bin/env python3
"""Report possible Flagsmith credential exposure using location-only evidence."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess


SKIP_DIRS = {
    ".git", ".agents", ".codex", ".next", ".tools", ".venv", "__pycache__",
    "build", "coverage", "dist", "node_modules", "vendor",
}
SOURCE = {
    ".cjs", ".cfg", ".conf", ".env", ".ini", ".js", ".json", ".jsx", ".mjs", ".properties",
    ".py", ".sh", ".toml", ".ts", ".tsx", ".xml", ".yaml", ".yml",
}
IS_SECRET_NAME = (
    r"FLAGSMITH_(?:(?:API_KEY|ACCESS_TOKEN)(?:_[A-Z0-9_]+)?|API_TOKEN|MANAGEMENT_API_TOKEN|"
    r"SERVER(?:_SIDE)?_ENVIRONMENT_KEY)"
)
PUBLIC_NAME = re.compile(rf"\b(?:NEXT_PUBLIC_|VITE_|REACT_APP_|PUBLIC_){IS_SECRET_NAME}\b", re.I)
SECRET_ASSIGNMENT = re.compile(
    rf"""\b(?:NEXT_PUBLIC_|VITE_|REACT_APP_|PUBLIC_)?{IS_SECRET_NAME}["']?\s*[:=]\s*["']?([a-z0-9+/=_.-]{{14,}})""",
    re.I,
)
AUTH_LITERAL = re.compile(r"\bApi-Key\s+([A-Za-z0-9+/=_.-]{14,})", re.I)
SERVER_LITERAL = re.compile(r"(?<![\w.])ser\.[A-Za-z0-9_-]{14,}(?:\.[A-Za-z0-9_-]+)?")
PLACEHOLDER = re.compile(r"^(?:changeme|replace|placeholder|your[_-]|example|dummy|redacted|undefined|null|process\.env)", re.I)
MAX_BYTES = 1_048_576


def candidate_paths(root):
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--"],
            capture_output=True, check=False, timeout=20,
        )
        if result.returncode == 0:
            return sorted({Path(os.fsdecode(name)) for name in result.stdout.split(b"\0") if name})
    except (OSError, subprocess.TimeoutExpired):
        pass
    paths = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        paths.extend((Path(directory) / name).relative_to(root) for name in files)
    return sorted(paths)


def has_literal(pattern, line):
    return any(not PLACEHOLDER.match(match.group(1)) for match in pattern.finditer(line))


def findings_for(line):
    if PUBLIC_NAME.search(line):
        yield "client-public-secret-variable"
    if has_literal(SECRET_ASSIGNMENT, line) or has_literal(AUTH_LITERAL, line):
        yield "possible-secret-literal"
    if SERVER_LITERAL.search(line):
        yield "possible-server-sdk-key"


def scan(root):
    findings = []
    skipped = []
    for relative in candidate_paths(root):
        if relative.is_absolute() or set(relative.parts) & SKIP_DIRS:
            continue
        if relative.suffix not in SOURCE and not relative.name.startswith((".env", "Dockerfile")):
            continue
        path = root / relative
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        label = relative.as_posix()
        try:
            if path.stat().st_size > MAX_BYTES:
                skipped.append({"path": label, "reason": "size limit"})
                continue
            with path.open(encoding="utf-8") as stream:
                for number, line in enumerate(stream, start=1):
                    findings.extend(
                        {"path": label, "line": number, "classification": finding}
                        for finding in findings_for(line)
                    )
        except (OSError, UnicodeError):
            skipped.append({"path": label, "reason": "unreadable"})
    return {"findings": findings, "skipped_files": skipped}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    root = parser.parse_args().repository.resolve()
    if not root.is_dir():
        parser.error("Repository root must be an existing directory.")
    print(json.dumps(scan(root), indent=2))


if __name__ == "__main__":
    main()
