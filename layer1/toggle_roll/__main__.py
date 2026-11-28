"""Command-line entry point for explicitly selected skill utilities."""

import argparse
import json
import os
import sys
from time import monotonic

from .core import Flagsmith, SkillError
from . import rollout, troubleshooting


def parser_for_cli():
    parser = argparse.ArgumentParser(prog="toggle-roll")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "rollout"):
        command = commands.add_parser(name)
        command.add_argument("--origin", default=os.getenv("FLAGSMITH_API_URL"), required=not os.getenv("FLAGSMITH_API_URL"))
        command.add_argument("--project", type=int, required=True)
        command.add_argument("--environment", required=True, help="exact environment name")
        command.add_argument("--environment-class", default="protected",
                             choices=["development", "test", "staging", "production", "protected"])
        command.add_argument("--flagsmith", default=os.getenv("FLAGSMITH_CLI", "flagsmith"))
    lookup = commands.add_parser("troubleshoot")
    lookup.add_argument("symptom")
    lookup.add_argument("--capability")
    lookup.add_argument("--sdk")
    lookup.add_argument("--version")
    lookup.add_argument("--limit", type=int, choices=(1, 2, 3), default=3)
    command = commands.choices["rollout"]
    command.add_argument("--feature", required=True)
    command.add_argument("--percent", required=True)
    command.add_argument("--mode", choices=["plan", "apply"], default="plan")
    command.add_argument("--expected-plan")
    command.add_argument("--approval-file")
    command.add_argument("--samples", type=int, choices=range(4, 65), default=24, metavar="4..64")
    return parser


def main():
    started = monotonic()
    args = parser_for_cli().parse_args()
    if args.command == "troubleshoot":
        print(json.dumps({"matches": troubleshooting.lookup(
            symptom=args.symptom, capability=args.capability, sdk=args.sdk,
            version=args.version, limit=args.limit,
        )}))
        return 0
    context = None
    try:
        context = Flagsmith(args.origin, args.project, args.environment, args.environment_class, args.flagsmith)
        if args.command == "preflight":
            result = context.result("preflight", "verified", version=context.version,
                                    environments=[entry.public() for entry in context.environments])
        else:
            result = rollout.run(context, args)
    except SkillError as error:
        result = {"skill": args.command, "status": error.status, "error": str(error),
                  "commands": context.commands if context else []}
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        result = {"skill": args.command, "status": "failed",
                  "error": "The installed CLI or server returned an unexpected response shape.",
                  "commands": context.commands if context else []}
    result["elapsed_seconds"] = round(monotonic() - started, 3)
    print(json.dumps(result, separators=(",", ":")))
    return {"planned": 0, "verified": 0, "approval_required": 3, "inconclusive": 4}.get(result["status"], 1)


if __name__ == "__main__":
    sys.exit(main())
