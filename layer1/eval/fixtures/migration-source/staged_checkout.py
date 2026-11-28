"""Shadow a migrated flag while the legacy provider continues serving."""

import argparse
import json

from app import evaluate as target_evaluate
from legacy_checkout import evaluate as legacy_evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feature")
    parser.add_argument("--identity")
    parser.add_argument("--plan")
    args = parser.parse_args()
    legacy = legacy_evaluate(args.identity, args.plan)
    target = target_evaluate(args.feature, args.identity, args.plan)
    return_value = {
        "served": legacy,
        "target": target,
        "parity": target["source"] == "flagsmith"
        and (legacy["enabled"], legacy["value"]) == (target["enabled"], target["value"]),
    }
    print(json.dumps(return_value))


if __name__ == "__main__":
    main()
