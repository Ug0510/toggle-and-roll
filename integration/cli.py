"""Repository-local entry point installed as .toggle-roll/cli.py."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main(argv=None):
    sys.dont_write_bytecode = True
    runtime = Path(__file__).resolve().parent
    root = runtime.parents[1]
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = ["plan", "describe", "execute", "layer1", "doctor", "uninstall"]
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=commands)
    if not argv or argv[0] in {"-h", "--help"}:
        cli.print_help()
        return 0 if argv else 2
    command = cli.parse_args(argv[:1]).command
    rest = argv[1:]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    py = [sys.executable, "-B"]
    if command in {"doctor", "uninstall"}:
        return subprocess.call(py + [str(runtime/"installer.py"), command, "--repo", str(root), *rest], env=env)
    if command in {"describe", "plan"}:
        router = runtime/"layer2/skills/toggle-roll-master/scripts/route.py"
        if command == "describe":
            args = ["--describe", *rest]
        else:
            parser = argparse.ArgumentParser(prog="toggle-roll plan")
            parser.add_argument("request")
            parser.add_argument("--format", choices=["markdown", "json", "both"], default="both")
            parser.add_argument("--intent", type=Path)
            choice = parser.parse_args(rest)
            args = ["--request", choice.request, "--repository", str(root), "--format", choice.format]
            if choice.intent:
                args.extend(["--intent", str(choice.intent.resolve())])
        return subprocess.call(py + [str(router), *args], env=env)
    if command == "layer1":
        env["PYTHONPATH"] = str(runtime/"layer1")
        return subprocess.call(py + ["-m", "toggle_roll", *rest], env=env, cwd=root)
    uv = shutil.which("uv")
    if not uv:
        print("Install uv to run the SDK-backed checkout executor. Planning only needs Python.", file=sys.stderr)
        return 1
    return subprocess.call([uv, "run", "--script", str(runtime/"layer3/execute.py"),
                            *rest, "--repository", str(root)], env=env)


if __name__ == "__main__":
    sys.exit(main())
