"""Print a fixture application's branch and its evaluation source."""

import argparse
import json
import os

from flagsmith import Flagsmith
from flagsmith.exceptions import FlagsmithAPIError, FlagsmithFeatureDoesNotExistError


def evaluate(feature, identity=None, plan=None):
    from urllib3.util.retry import Retry

    client = Flagsmith(
        environment_key=os.environ["APP_FLAGSMITH_ENVIRONMENT_KEY"],
        api_url=os.environ["APP_FLAGSMITH_API_URL"],
        request_timeout_seconds=8,
        retries=Retry(total=1),
    )
    try:
        flags = (
            client.get_identity_flags(identity, {"plan": plan}, transient=True)
            if identity else client.get_environment_flags()
        )
        flag = flags.get_flag(feature)
        return {"source": "fallback" if flag.is_default else "flagsmith",
                "enabled": flag.enabled, "value": flag.value}
    except FlagsmithFeatureDoesNotExistError:
        return {"source": "fallback", "enabled": False, "value": None, "reason": "missing-flag"}
    except FlagsmithAPIError:
        return {"source": "fallback", "enabled": False, "value": None, "reason": "api-error"}
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feature")
    parser.add_argument("--identity")
    parser.add_argument("--plan")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.feature, args.identity, args.plan)))


if __name__ == "__main__":
    main()
