"""Install the Toggle & Roll catalog and Python runtime into one project."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from zipfile import ZipFile


RELEASE = "0.2.0"
RECEIPT = "installation.json"
AGENTS = {"codex": ".agents/skills", "claude": ".claude/skills"}
NAMES = tuple("flagsmith-" + name for name in (
    "ab-experimentation", "environment-management", "feature-flags", "flag-cleanup",
    "migration", "percentage-rollout", "project-discovery", "remote-configuration",
    "safe-rollback", "sdk-integration", "security-audit", "segmentation",
))
MASTER = "toggle-roll-master"
ROOT = Path(__file__).resolve().parents[1]
SPECIALIST_NOTE = (
    "\n## Using the project installation\n\n"
    "From the target repository, use `python3 .toggle-roll/cli.py layer1` in place of the "
    "`toggle-roll` utility in the examples. The `flagsmith` commands use the official Flagsmith CLI.\n"
)


class InstallError(Exception):
    pass


def instruction_paths():
    return {
        "integration/agent-guide.md",
        *(f"{directory}/SKILL.md" for directory in skill_paths().values()),
        "layer1/skills/flagsmith-ab-experimentation/references/cli-and-api.md",
        "layer1/skills/flagsmith-migration/references/transfers.md",
        "layer1/skills/flagsmith-sdk-integration/references/sdks.md",
        "layer2/skills/toggle-roll-master/references/routing.md",
    }


def instructions(root):
    """Load only the native runtime instructions, in either supported source layout."""
    paths = instruction_paths()
    templates = root / "integration/skill-templates.json"
    if not templates.is_file():
        return {name: (root / name).read_bytes() for name in paths}
    rows = json.loads(templates.read_text(encoding="utf-8"))
    if not isinstance(rows, dict) or rows.keys() != paths:
        raise InstallError("Expected templates for the canonical Toggle & Roll instructions.")
    if any(not isinstance(lines, list) or not all(isinstance(line, str) for line in lines)
           for lines in rows.values()):
        raise InstallError("Each skill template must contain a list of text lines.")
    return {name: "".join(lines).encode("utf-8") for name, lines in rows.items()}


def source_payload():
    """The distributable's explicit allowlist excludes local settings and evidence."""
    for name in ["cli.py", "installer.py"]:
        yield name, (ROOT / "integration" / name).read_bytes()
    for path, data in instructions(ROOT).items():
        if path.endswith("/SKILL.md") and path.startswith("layer1/"):
            data += SPECIALIST_NOTE.encode()
        yield path.removeprefix("integration/"), data
    for pattern in ["layer1/toggle_roll/*.py", "layer1/toggle_roll/issues.json",
                    "layer1/eval/fixtures/checkout/checkout.py", "layer3/*.py"]:
        for path in sorted(ROOT.glob(pattern)):
            yield path.relative_to(ROOT).as_posix(), path.read_bytes()
    directories = [ROOT / "layer1/skills" / name for name in NAMES]
    directories.append(ROOT / "layer2/skills" / MASTER)
    for directory in directories:
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".json"}:
                continue
            yield path.relative_to(ROOT).as_posix(), path.read_bytes()


def payload():
    archive = getattr(globals().get("__loader__"), "archive", None)
    if not archive:
        return dict(source_payload())
    with ZipFile(archive) as package:
        items = {}
        for name in package.namelist():
            if not name.startswith("bundle/") or name.endswith("/"):
                continue
            rel = Path(name.removeprefix("bundle/"))
            if rel.is_absolute() or ".." in rel.parts or rel.as_posix() in items:
                raise InstallError("Invalid bundle member.")
            items[rel.as_posix()] = package.read(name)
        return items


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_directory(path, *, create=False):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise InstallError(f"Expected a directory, found another entry at {path}.")
    if create:
        path.mkdir(exist_ok=True)


@contextmanager
def locked_project(root):
    state = root / ".toggle-roll"
    safe_directory(state, create=True)
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield state
    finally:
        os.close(fd)


def skill_paths():
    return {**{n: "layer1/skills/" + n for n in NAMES}, MASTER: "layer2/skills/" + MASTER}


def links(root, agents, *, create_dirs=False):
    runtime = root / ".toggle-roll/runtime"
    entries = {root / ".toggle-roll/cli.py": "runtime/cli.py"}
    for agent in agents:
        directory = root / AGENTS[agent]
        safe_directory(directory.parent, create=create_dirs)
        safe_directory(directory, create=create_dirs)
        for name, target in skill_paths().items():
            entries[directory / name] = os.path.relpath(runtime / target, directory)
    return entries


def agent_guides(root, agents):
    names = {"codex": "AGENTS.md", "claude": "CLAUDE.md"}
    return {root / names[agent]: ".toggle-roll/runtime/agent-guide.md" for agent in agents}


def link_matches(path, target):
    return path.is_symlink() and os.readlink(path) == target


def accessible_agents(root):
    # Other tools sometimes symlink an entire host configuration to a shared directory.
    # Discovery and removal must not traverse that unmanaged directory.
    result = []
    for agent, location in AGENTS.items():
        folder = root / location
        if all(not p.is_symlink() and (not p.exists() or p.is_dir()) for p in (folder.parent, folder)):
            result.append(agent)
    return result


def runtime_receipt(runtime):
    safe_directory(runtime)
    marker = runtime / RECEIPT
    if marker.is_symlink() or not marker.is_file():
        raise InstallError("The runtime directory has no Toggle & Roll installation receipt.")
    try:
        record = json.loads(marker.read_text())
        if (record["product"] != "Toggle & Roll" or record["schema"] != 1
                or not isinstance(record["files"], dict) or not record["files"]):
            raise ValueError
    except (ValueError, KeyError, TypeError) as exc:
        raise InstallError("The runtime installation receipt is invalid.") from exc
    actual = {}
    expected_dirs = {
        parent.as_posix()
        for name in record["files"]
        for parent in Path(name).parents if parent != Path(".")
    }
    for path in runtime.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise InstallError(f"Unexpected entry in runtime: {path.relative_to(runtime)}")
        if path.is_dir() and path.relative_to(runtime).as_posix() not in expected_dirs:
            raise InstallError(f"Preserving a directory added to the runtime: {path.relative_to(runtime)}")
        if path.is_file() and path != marker:
            actual[path.relative_to(runtime).as_posix()] = digest(path.read_bytes())
    if actual != record["files"]:
        raise InstallError("Installed runtime files have been edited, added or removed. Preserve local changes before reinstalling.")
    return record


def install(root, selection):
    agents = tuple(AGENTS) if selection == "both" else (selection,)
    bundle = payload()
    required = ["cli.py", "installer.py", "layer3/execute.py",
                *(f"{directory}/SKILL.md" for directory in skill_paths().values()),
                *(f"layer1/skills/{name}/skill.json" for name in NAMES)]
    if any(name not in bundle for name in required):
        raise InstallError("The distribution is missing required runtime or skill files.")
    file_hashes = {path: digest(blob) for path, blob in bundle.items()}
    with locked_project(root) as state:
        runtime = state / "runtime"
        targets = links(root, agents)
        for path, target in targets.items():
            if os.path.lexists(path) and not link_matches(path, target):
                raise InstallError(f"Preserving an existing entry at {path}.")
        # A short project-level hint makes ordinary requests route consistently. Existing
        # repository policies stay authoritative, including files that users edit later.
        for path, target in agent_guides(root, agents).items():
            if not os.path.lexists(path) or link_matches(path, target):
                targets[path] = target
        already_installed = os.path.lexists(runtime)
        if already_installed and runtime_receipt(runtime)["files"] != file_hashes:
            raise InstallError("A different release is installed. Run its uninstall command before installing this release.")
        links(root, agents, create_dirs=True)
        created = []
        try:
            if not already_installed:
                with tempfile.TemporaryDirectory(prefix=".install-", dir=state) as temp:
                    stage = Path(temp) / "runtime"
                    for rel, blob in bundle.items():
                        path = stage / rel
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(blob)
                    (stage / RECEIPT).write_text(json.dumps({
                        "product": "Toggle & Roll", "schema": 1, "version": RELEASE,
                        "files": file_hashes,
                    }, sort_keys=True) + "\n")
                    stage.rename(runtime)
            for path, target in targets.items():
                if not link_matches(path, target):
                    path.symlink_to(target, target_is_directory=path.name in skill_paths())
                    created.append(path)
        except BaseException:
            for path in reversed(created):
                path.unlink()
            if not already_installed and runtime.exists():
                shutil.rmtree(runtime)
            raise
    return {"status": "installed", "version": RELEASE, "agents": agents, "skills_per_agent": len(NAMES)+1}


def uninstall(root):
    state = root / ".toggle-roll"
    safe_directory(state)
    if not state.is_dir():
        return {"status": "already_absent"}
    with locked_project(root):
        runtime = state / "runtime"
        if not os.path.lexists(runtime):
            return {"status": "already_absent"}
        runtime_receipt(runtime)
        accessible = accessible_agents(root)
        for path, target in (links(root, accessible) | agent_guides(root, AGENTS)).items():
            if link_matches(path, target):
                path.unlink()
        shutil.rmtree(runtime)
    return {"status": "uninstalled"}


def doctor(root):
    safe_directory(root / ".toggle-roll")
    state = root / ".toggle-roll/runtime"
    record = runtime_receipt(state)
    discovered = {}
    incomplete = []
    accessible = accessible_agents(root)
    for agent in AGENTS:
        if agent not in accessible:
            discovered[agent] = 0
            continue
        expected = {p: t for p, t in links(root, (agent,)).items() if p.name != "cli.py"}
        count = sum(link_matches(p, t) for p, t in expected.items())
        discovered[agent] = count
        if 0 < count < len(expected):
            incomplete.append(agent)
    launcher = link_matches(root / ".toggle-roll/cli.py", "runtime/cli.py")
    return {
        "status": "ready" if launcher and not incomplete and any(discovered.values()) else "needs_repair",
        "version": record["version"], "python": sys.version.split()[0], "skills_by_agent": discovered,
        "planning": "offline", "live_prerequisites": {
            "flagsmith_cli_found": bool(shutil.which(os.getenv("FLAGSMITH_CLI", "flagsmith"))),
            "uv_found": bool(shutil.which("uv")),
            "checkout_config_exists": (root/".toggle-roll/checkout.json").is_file(),
            "management_key_set": bool(os.getenv("TOGGLE_ROLL_MANAGEMENT_KEY")),
            "trusted_origin_set": bool(os.getenv("TOGGLE_ROLL_TRUSTED_ORIGIN")),
        },
    }


def main(argv=None):
    if sys.version_info < (3, 10):
        print("Toggle & Roll requires Python 3.10 or newer.", file=sys.stderr)
        return 2
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    for name in ("install", "doctor", "uninstall"):
        command = sub.add_parser(name)
        command.add_argument("--repo", type=Path, default=Path.cwd(), help="target project directory (default: current directory)")
        if name == "install":
            command.add_argument("--agent", choices=["codex", "claude", "both"], default="both")
    args = cli.parse_args(argv)
    try:
        root = args.repo.resolve(strict=True)
        if not root.is_dir():
            raise InstallError("Choose an existing repository directory.")
        if args.command == "install":
            result = install(root, args.agent)
        else:
            result = (doctor if args.command == "doctor" else uninstall)(root)
    except (OSError, InstallError) as exc:
        result = {"status": "failed", "error": str(exc)}
    print(json.dumps(result, indent=2))
    return int(result["status"] in {"failed", "needs_repair"})


if __name__ == "__main__":
    sys.exit(main())
