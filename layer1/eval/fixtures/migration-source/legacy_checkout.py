"""Pre-migration checkout evaluation based on the application's legacy tier."""

import argparse
import json


def evaluate(identity, plan):
    if identity and plan == "plus":
        return {"source": "legacy", "enabled": True, "value": "priority"}
    return {"source": "legacy", "enabled": False, "value": "standard"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity")
    parser.add_argument("--plan")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.identity, args.plan)))


if __name__ == "__main__":
    main()
