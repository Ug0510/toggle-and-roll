"""Validate the portable skill manifests and local reference links."""

import argparse
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = {
    "project-discovery", "sdk-integration", "feature-flags", "remote-configuration", "segmentation",
    "percentage-rollout", "ab-experimentation", "safe-rollback", "flag-cleanup", "migration",
    "security-audit", "environment-management",
}


def check_skill(directory):
    manifest = json.loads((directory / "skill.json").read_text())
    header, body = (directory / "SKILL.md").read_text().split("---\n", 2)[1:]
    name = re.search(r"^name: ([\w-]+)$", header, re.M)
    description = re.search(r"^description:\s*(.+)$", header, re.M)
    assert name and name[1] == directory.name == manifest["id"], directory
    assert description and 1 <= len(description[1]) <= 1024, directory
    assert len(body.splitlines()) <= 500 and len(body.strip()) > 150, directory
    assert manifest["schema_version"] == 1 and "skill.json" in header, directory
    for key in ("capabilities", "prerequisites", "outputs", "completion_criteria"):
        assert manifest[key] and all(isinstance(item, str) and item for item in manifest[key]), (directory, key)
    assert isinstance(manifest["dependencies"], list), directory
    assert all(item.removeprefix("flagsmith-") in EXPECTED for item in manifest["dependencies"]), directory
    for spec in manifest["inputs"].values():
        assert spec["type"] in {"string", "integer", "number", "boolean", "object", "array"}, directory
        assert isinstance(spec["required"], bool), directory
    execution = manifest["execution"]
    assert execution["mode"] in {"scripted", "guided"} and execution["entrypoint"], directory
    assert isinstance(execution["supports_plan"], bool) and execution["writes"], directory
    for reference in re.findall(r"\]\(([^)]+)\)", body):
        if reference.startswith(("https://", "http://", "#")):
            continue
        target = directory / reference.split("#", 1)[0]
        assert target.resolve().is_relative_to(directory.resolve()) and target.exists(), (directory, reference)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-only", action="store_true")
    args = parser.parse_args()
    selected = {"percentage-rollout"} if args.reference_only else EXPECTED
    if not args.reference_only:
        assert {d.name for d in (ROOT / "skills").iterdir() if d.is_dir()} == {
            f"flagsmith-{name}" for name in selected
        }, "The skill library is missing a skill or contains an unexpected skill."
    for name in sorted(selected):
        check_skill(ROOT / "skills" / f"flagsmith-{name}")
    print(f"Validated {len(selected)} Agent Skills and their execution manifests.")


if __name__ == "__main__":
    main()
