"""Reconstruct a native development tree from the public source checkout.

Usage: python3 -B integration/materialize.py /absolute/path/to/an/empty-directory
"""
import argparse
from pathlib import Path
import shutil

from installer import ROOT, instructions


# Source and synthetic test inputs only. In particular, never copy an entire checkout,
# including its environment, experiments, .git directory or newly generated files.
SOURCE_PATTERNS = (
    "LICENSE",
    "layer0/compose.yml", "layer0/Caddyfile.example", "layer0/.env.example",
    "layer0/setup-debian.sh", "layer0/probe-sdk.py", "layer0/probe-mcp.py",
    "layer1/pyproject.toml", "layer1/development/skill.schema.json",
    "layer1/toggle_roll/*.py", "layer1/toggle_roll/issues.json",
    "layer1/skills/flagsmith-*/skill.json", "layer1/skills/flagsmith-*/scripts/*.py",
    "layer1/eval/test_*.py", "layer1/eval/validate_skills.py", "layer1/eval/live_experiment.py",
    "layer1/eval/fixtures/checkout/checkout.py",
    "layer1/eval/fixtures/migration-source/*.py", "layer1/eval/fixtures/sdk-python/app.py",
    "layer1/eval/fixtures/sdk-python/pyproject.toml", "layer1/eval/fixtures/sdk-node/app.mjs",
    "layer1/eval/fixtures/sdk-node/package*.json",
    "layer2/skills/toggle-roll-master/scripts/*.py", "layer2/eval/test_router.py",
    "layer2/eval/fixtures/*/*.py", "layer2/eval/fixtures/*/pyproject.toml",
    "layer2/eval/fixtures/*/.toggle-roll/flagsmith-state.json",
    "layer3/*.py", "layer3/eval/test_*.py",
    "layer4/drill.py", "layer4/fixtures.py", "layer4/native.py",
    "layer4/provision_native.py", "layer4/ship_or_hold.py", "layer4/test_*.py",
    "layer4/eval/timeout_flagsmith.py", "layer4/static/app.js",
    "layer4/static/styles.css", "layer4/static/index.html", "layer4/protocol*.json",
    "integration/build.py", "integration/cli.py", "integration/installer.py",
    "integration/materialize.py", "integration/test_installer.py",
    "website/server.py", "website/public/index.html", "website/public/styles.css",
    "website/public/app.js",
    "website/public/assets/switch.svg", "website/public/assets/dm-sans.woff",
    "website/public/assets/dm-sans-license.txt",
    "real_simulater_testing/sandbox.py", "real_simulater_testing/http_smoke.py",
    "real_simulater_testing/test_sandbox.py",
    "real_simulater_testing/launch_pilot/*.py", "real_simulater_testing/launch_pilot/protocol*.json",
    "real_simulater_testing/kaggle/profiles.py", "real_simulater_testing/kaggle/privacy.py",
    "real_simulater_testing/kaggle/pilot.py", "real_simulater_testing/kaggle/operator.py",
    "real_simulater_testing/kaggle/practice.py",
)


def empty_destination(source, dest):
    source = source.resolve()
    if dest.is_symlink():
        raise ValueError("Choose an ordinary destination directory.")
    dest = dest.resolve()
    if dest.is_relative_to(source) or source.is_relative_to(dest):
        raise ValueError("Use a destination separate from the source checkout.")
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise ValueError("The destination must be empty.")
    return dest


def copy_source(source, dest):
    for pattern in SOURCE_PATTERNS:
        paths = sorted(source.glob(pattern))
        if not paths:
            raise FileNotFoundError(f"Required product source is missing: {pattern}")
        for path in paths:
            if path.resolve() != path or not path.is_file():
                raise ValueError(f"Expected an ordinary source file at {path}.")
            target = dest / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def materialize(dest):
    source = ROOT
    templates = source / "integration/skill-templates.json"
    if not templates.is_file():
        raise ValueError("Run this command from a public checkout containing integration/skill-templates.json.")
    files = instructions(source)
    dest = empty_destination(source, dest)
    copy_source(source, dest)
    shutil.copy2(source / "README.md", dest / "README.md")
    shutil.copy2(source / "layer0/LICENSE.flagsmith.txt", dest / "layer0/LICENSE.flagsmith.txt")
    shutil.copy2(source / "website/public/assets/catalog.json", dest / "website/public/assets/catalog.json")
    for name, content in files.items():
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    print(materialize(parser.parse_args().destination))
