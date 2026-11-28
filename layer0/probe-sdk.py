# /// script
# requires-python = ">=3.10"
# dependencies = ["flagsmith==6.6.0"]
# ///

"""Verify Flagsmith SDK evaluation or send traffic to a Development A/B test."""

import argparse
import json
import logging
import os
from urllib.parse import urlsplit
from uuid import uuid4

from flagsmith import EventProcessorConfig, Flagsmith
from flagsmith.exceptions import FlagsmithAPIError, FlagsmithFeatureDoesNotExistError


class ProbeError(Exception):
    """A failed acceptance check with a message safe to print."""


class EventDeliveryCheck(logging.Handler):
    """The SDK reports event delivery failures through logging."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.failed = False

    def emit(self, record):
        self.failed = True


def parse_traits(value):
    try:
        traits = json.loads(value)
    except ValueError:
        raise argparse.ArgumentTypeError("traits must be a JSON object") from None
    if not isinstance(traits, dict) or any(
        type(trait) not in (str, int, float, bool) for trait in traits.values()
    ):
        raise argparse.ArgumentTypeError("traits must be a JSON object of scalar values")
    return traits


def read_settings():
    base_url = os.environ.get("FLAGSMITH_BASE_URL", "").strip().rstrip("/")
    environment_key = os.environ.get("FLAGSMITH_ENVIRONMENT_KEY", "").strip()
    if not base_url or not environment_key:
        raise ProbeError("Set FLAGSMITH_BASE_URL and FLAGSMITH_ENVIRONMENT_KEY.")
    try:
        origin = urlsplit(base_url)
        origin.port  # Reject invalid port numbers.
    except ValueError:
        raise ProbeError("FLAGSMITH_BASE_URL must be a bare HTTPS origin.") from None
    local_http = origin.scheme == "http" and origin.hostname in {
        "127.0.0.1",
        "localhost",
        "::1",
    }
    if (
        (origin.scheme != "https" and not local_http)
        or not origin.hostname
        or origin.username is not None
        or any(mark in base_url for mark in ("?", "#"))
        or origin.path
    ):
        raise ProbeError("FLAGSMITH_BASE_URL must be a bare HTTPS origin, or loopback HTTP.")
    return base_url, environment_key


def check_flag(base_url, environment_key, args):
    client = Flagsmith(environment_key=environment_key, api_url=f"{base_url}/api/v1/")
    try:
        state = client.get_environment_flags().get_flag(args.flag).enabled
        if state != (args.expect == "enabled"):
            raise ProbeError(f"Environment flag state was expected to be {args.expect}.")
        print(f"SDK verified the environment flag is {args.expect}.")

        if args.identity:
            identity_flags = client.get_identity_flags(
                args.identity, args.traits, transient=True
            )
            state = identity_flags.get_flag(args.flag).enabled
            if state != (args.identity_expect == "enabled"):
                raise ProbeError(
                    f"Identity flag state was expected to be {args.identity_expect}."
                )
            print(f"SDK verified the identity flag is {args.identity_expect}.")
    finally:
        client.close()


def send_experiment_events(base_url, environment_key, args):
    # Use a buffer larger than the test batch so exposures and conversions can
    # queue together without the background worker dropping older events.
    client = Flagsmith(
        environment_key=environment_key,
        api_url=f"{base_url}/api/v1/",
        enable_events=True,
        event_processor_config=EventProcessorConfig(
            events_api_url=f"{base_url}/api/",
            max_buffer_items=2 * args.identities,
        ),
    )
    groups = {args.control_value: "control", args.variant_value: "variant"}
    conversions_every = {"control": 4, "variant": 2}
    exposures = {"control": 0, "variant": 0}
    conversions = {"control": 0, "variant": 0}
    batch_id = uuid4().hex

    event_logger = logging.getLogger("flagsmith.analytics")
    original_propagation = event_logger.propagate
    delivery_check = EventDeliveryCheck()
    event_logger.addHandler(delivery_check)
    event_logger.propagate = False
    try:
        for index in range(args.identities):
            identity = f"layer0-{batch_id}-{index}"
            flag = client.get_experiment_flag(args.flag, identifier=identity)
            if (
                not flag.enabled
                or not flag.experiment
                or not flag.experiment.in_experiment
                or not flag.variant
            ):
                raise ProbeError("An identity was not enrolled. Check the running rollout.")
            group = groups.get(flag.value)
            if group is None:
                raise ProbeError(
                    "SDK returned a value outside the expected control and variant."
                )
            exposures[group] += 1
            if exposures[group] % conversions_every[group] == 0:
                client.track_event(args.conversion_event, identifier=identity)
                conversions[group] += 1
    finally:
        try:
            client.close(timeout_seconds=30)
        finally:
            event_logger.removeHandler(delivery_check)
            event_logger.propagate = original_propagation

    if not all(exposures.values()) or not all(conversions.values()):
        raise ProbeError("Expected SDK exposures and conversions for both variations.")
    if delivery_check.failed:
        raise ProbeError(
            "The SDK reported an event delivery issue. Check Flagsmith event ingestion."
        )

    print("SDK sent synthetic traffic to the Development experiment.")
    for group in exposures:
        print(f"{group}: {exposures[group]} exposures, {conversions[group]} conversions")
    print("Refresh experiment results in Flagsmith to verify the recorded counts.")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Set FLAGSMITH_BASE_URL and the Development FLAGSMITH_ENVIRONMENT_KEY.",
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    flag = modes.add_parser("flag", help="Check environment and optional identity flag state")
    flag.add_argument("flag")
    flag.add_argument("--expect", choices=("enabled", "disabled"), required=True)
    flag.add_argument("--identity", help="Existing identity or a transient test identifier")
    flag.add_argument("--identity-expect", choices=("enabled", "disabled"))
    flag.add_argument(
        "--traits", type=parse_traits, help='Trait values as JSON, e.g. {"group":"beta"}'
    )

    experiment = modes.add_parser(
        "experiment", help="Send synthetic traffic to a running A/B test"
    )
    experiment.add_argument("flag")
    experiment.add_argument("--control-value", required=True)
    experiment.add_argument("--variant-value", required=True)
    experiment.add_argument("--conversion-event", required=True)
    experiment.add_argument(
        "--identities",
        type=int,
        default=300,
        help="Synthetic identities (default: 300, limit: 400)",
    )

    args = parser.parse_args()
    if args.mode == "flag":
        if bool(args.identity) != bool(args.identity_expect) or (
            args.traits is not None and not args.identity
        ):
            parser.error(
                "--identity and --identity-expect are required together with identity options"
            )
    else:
        if not 6 <= args.identities <= 400:
            parser.error("--identities must be between 6 and 400")
        if args.control_value == args.variant_value:
            parser.error("control and variant values must differ")
        if not args.conversion_event or args.conversion_event.startswith("$"):
            parser.error("provide a nonempty custom conversion event name")

    try:
        base_url, environment_key = read_settings()
        if args.mode == "flag":
            check_flag(base_url, environment_key, args)
        else:
            send_experiment_events(base_url, environment_key, args)
    except ProbeError as error:
        parser.exit(1, f"{error}\n")
    except FlagsmithFeatureDoesNotExistError:
        parser.exit(1, "Flagsmith did not return the requested feature.\n")
    except FlagsmithAPIError as error:
        status = getattr(getattr(error.__cause__, "response", None), "status_code", None)
        detail = f" (HTTP {status})" if status is not None else ""
        parser.exit(1, f"Flagsmith SDK could not retrieve flags{detail}.\n")


if __name__ == "__main__":
    main()
