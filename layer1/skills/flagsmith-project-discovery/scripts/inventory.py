#!/usr/bin/env python3
"""List flag integration evidence without returning source lines or values."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib


IGNORED_DIRS = {
    ".git", ".agents", ".codex", ".next", ".tools", ".venv", "__pycache__",
    "build", "coverage", "dist", "node_modules", "vendor",
}
LOCKFILES = {"npm-shrinkwrap.json", "package-lock.json", "pnpm-lock.yaml", "poetry.lock", "uv.lock", "yarn.lock"}
RUNTIME_FILES = {
    ".node-version", ".nvmrc", ".python-version", ".tool-versions", "Dockerfile",
    "Pipfile", "flagsmith.json", "requirements.txt", "runtime.txt", "setup.cfg",
    "setup.py",
}
CODE = {".cjs", ".js", ".jsx", ".mjs", ".py", ".ts", ".tsx"}
PROVIDERS = {
    "flagsmith": "Flagsmith",
    "@flagsmith/flagsmith": "Flagsmith browser",
    "@flagsmith/nodejs": "Flagsmith Node",
    "@flagsmith/react-native": "Flagsmith React Native",
    "flagsmith-nodejs": "Flagsmith Node legacy",
    "launchdarkly-server-sdk": "LaunchDarkly",
    "launchdarkly-js-client-sdk": "LaunchDarkly",
    "@launchdarkly/node-server-sdk": "LaunchDarkly",
    "unleash": "Unleash",
    "unleashclient": "Unleash",
    "unleash-client": "Unleash",
    "@openfeature/server-sdk": "OpenFeature",
    "@openfeature/web-sdk": "OpenFeature",
    "openfeature-sdk": "OpenFeature",
}
IMPORT = re.compile(
    r"""(?:\bfrom\s+|\bimport\s+|\brequire\s*\(\s*|\bimport\s*\(\s*)["']?([\w@/.-]+)"""
)
VARIABLE = re.compile(r"\b(?:NEXT_PUBLIC_|VITE_|REACT_APP_|PUBLIC_)?FLAGSMITH_[A-Z0-9_]+\b")
EVALUATION = re.compile(
    r"\b(?:get_environment_flags|get_identity_flags|get_experiment_flag|"
    r"getEnvironmentFlags|getIdentityFlags|getExperimentFlag|is_feature_enabled|hasFeature)\s*\("
)
VERSION = re.compile(r"[0-9~^<>=!*][A-Za-z0-9~^<>=!* ,.|+-]{0,55}")
MAX_BYTES = 1_048_576


def paths_in(root):
    try:
        tracked = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--"],
            capture_output=True, check=False, timeout=20,
        )
        if not tracked.returncode:
            return sorted({Path(os.fsdecode(p)) for p in tracked.stdout.split(b"\0") if p})
    except (OSError, subprocess.TimeoutExpired):
        pass

    paths = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in IGNORED_DIRS]
        for name in files:
            paths.append((Path(directory) / name).relative_to(root))
    return sorted(paths)


def provider_for(name):
    name = name.lower()
    return PROVIDERS.get(name) or PROVIDERS.get(name.split(".", 1)[0])


def dependency_rows(dependencies):
    rows = []
    for name, value in sorted(dependencies.items()):
        provider = provider_for(name)
        if provider:
            version = value.strip() if isinstance(value, str) else ""
            rows.append({
                "name": name,
                "provider": provider,
                "declared_version": version if VERSION.fullmatch(version) else None,
            })
    return rows


def npm_manifest(source):
    package = json.loads(source)
    dependencies = {}
    for field in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        if isinstance(package.get(field), dict):
            dependencies.update(package[field])
    scripts = package.get("scripts") or {}
    return {
        "runtime": "node",
        "sdk_dependencies": dependency_rows(dependencies),
        "script_names": sorted(scripts) if isinstance(scripts, dict) else [],
    }


def python_manifest(source):
    metadata = tomllib.loads(source)
    dependencies = {}
    for value in metadata.get("project", {}).get("dependencies", []):
        match = re.match(r"([\w.-]+)(?:\[[^\]]+\])?\s*(.*)", value)
        if match:
            dependencies[match[1]] = match[2]
    poetry = metadata.get("tool", {}).get("poetry", {}).get("dependencies", {})
    if isinstance(poetry, dict):
        dependencies.update(poetry)
    return {"runtime": "python", "sdk_dependencies": dependency_rows(dependencies)}


def source_evidence(path, source, report):
    for number, line in enumerate(source.splitlines(), start=1):
        for variable in sorted(set(VARIABLE.findall(line))):
            report["environment_variables"].append({"path": path, "line": number, "name": variable})
        providers = {provider_for(name) for name in IMPORT.findall(line)}
        for provider in sorted(providers - {None}):
            report["provider_imports"].append({"path": path, "line": number, "provider": provider})
        if EVALUATION.search(line):
            report["evaluation_sites"].append({"path": path, "line": number})


def inventory(root):
    report = {
        "manifests": [], "lockfiles": [], "runtime_files": [], "provider_imports": [],
        "environment_variables": [], "evaluation_sites": [], "tests": [], "skipped_files": [],
    }
    for relative in paths_in(root):
        if relative.is_absolute() or set(relative.parts) & IGNORED_DIRS:
            continue
        name = relative.name
        path = root / relative
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        label = relative.as_posix()
        if name in LOCKFILES:
            report["lockfiles"].append(label)
        if name in RUNTIME_FILES:
            report["runtime_files"].append(label)
        if relative.suffix in CODE and (
            name.startswith("test_") or re.search(r"\.(?:test|spec)\.", name) or "tests" in relative.parts
        ):
            report["tests"].append(label)
        manifest = {"package.json": npm_manifest, "pyproject.toml": python_manifest}.get(name)
        if manifest is None and relative.suffix not in CODE and name != ".env.example":
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                report["skipped_files"].append({"path": label, "reason": "size limit"})
                continue
            source = path.read_text(encoding="utf-8")
            if manifest:
                report["manifests"].append({"path": label, **manifest(source)})
            else:
                source_evidence(label, source, report)
        except (OSError, ValueError, TypeError, AttributeError):
            report["skipped_files"].append({"path": label, "reason": "unreadable or invalid format"})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    root = parser.parse_args().repository.resolve()
    if not root.is_dir():
        parser.error("Repository root must be an existing directory.")
    print(json.dumps(inventory(root), indent=2))


if __name__ == "__main__":
    main()
