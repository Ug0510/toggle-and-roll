"""Retrieve a small number of applicable, source-backed troubleshooting entries."""

from importlib.resources import files
import json
import re


def terms(value):
    return set(re.findall(r"[a-z0-9_-]+", value.casefold()))


def lookup(*, symptom, capability=None, sdk=None, version=None, limit=3):
    query = terms(symptom)
    entries = json.loads(files("toggle_roll").joinpath("issues.json").read_text())
    matches = []
    for entry in entries:
        if entry["status"] not in {"verified", "documented"}:
            continue
        if capability and capability not in entry["capabilities"] and "*" not in entry["capabilities"]:
            continue
        if sdk and entry["sdk"] not in {"any", sdk}:
            continue
        if version and entry["versions"] and not any(
            version.removeprefix("v") == known or version.removeprefix("v").startswith(known.removesuffix("*"))
            for known in entry["versions"] if known.endswith("*") or version.removeprefix("v") == known
        ):
            continue
        score = sum(len(query & terms(signature)) for signature in entry["signatures"])
        if score:
            matches.append((-score, entry["id"], entry))
    return [entry for _, _, entry in sorted(matches)[:limit]]
