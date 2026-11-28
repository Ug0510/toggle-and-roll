"""Verify the trusted checkout fixture against a reviewed percentage rollout."""

from contextlib import ExitStack
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from runpy import run_path
from time import monotonic
from urllib.parse import urlsplit

from toggle_roll.core import SkillError, VerificationError, timed


SDK_VERSION = "6.6.0"
REVIEWED_PERCENTAGE = "10"
FIXTURE = Path("layer1/eval/fixtures/checkout/checkout.py")
FIXTURE_GATE = "checkout_v2"
OFFLINE_API = "http://127.0.0.1:1/api/v1/"


def _sample_ids(report):
    if not isinstance(report, dict) or report.get("stable") is not True or report.get("anonymous_enabled") is not False:
        raise SkillError("Checkout verification requires stable rollout samples and a disabled anonymous default.")
    enabled, disabled = report.get("enabled"), report.get("disabled")
    if type(enabled) is not int or type(disabled) is not int or min(enabled, disabled) < 1:
        raise SkillError("Checkout verification requires a sample from each signed-in cohort.")
    count = enabled + disabled
    indices = report.get("enabled_sample_indices")
    offset = report.get("sample_offset", 0)
    if (
        count > 64 or not isinstance(indices, list) or len(indices) != enabled
        or type(offset) is not int or offset < 0
        or any(type(index) is not int or not 0 <= index < count for index in indices)
        or len(set(indices)) != enabled
    ):
        raise SkillError("Checkout verification received inconsistent rollout sample indices.")
    allowed = set(indices)
    denied = set(range(count)) - allowed
    return f"toggle-roll-check-{offset + min(allowed)}", f"toggle-roll-check-{offset + min(denied)}"


def _verified_scope(origin, feature, result):
    if not isinstance(result, dict) or result.get("status") != "verified":
        raise SkillError("Checkout verification requires a verified rollout.")
    try:
        url = urlsplit(origin)
        loopback = url.hostname in {"127.0.0.1", "localhost", "::1"}
        valid_origin = (
            url.hostname and url.username is None and url.password is None
            and not url.path.rstrip("/") and not url.query and not url.fragment
            and (url.scheme == "https" or (url.scheme == "http" and loopback))
        )
        target = result["target"]
        plan = result["plan"]
        same_target = (
            target == plan["target"] and target["origin"] == origin.rstrip("/")
            and isinstance(target["environment"]["name"], str) and target["environment"]["name"]
            and type(target["project_id"]) is int and target["project_id"] > 0
            and type(target["environment"]["id"]) is int and target["environment"]["id"] > 0
            and isinstance(feature, str) and feature and plan["feature"]["name"] == feature
        )
        hidden = plan["hide_disabled_flags"]
        readback = result["readback"]
        applied = (
            plan["percentage"] == readback["percentage"] == REVIEWED_PERCENTAGE
            and readback["override_enabled"] is True
            and type(readback["segment_id"]) is int and readback["segment_id"] > 0
            and plan["segment"]["id"] in (None, readback["segment_id"])
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        raise SkillError("Checkout verification received an invalid rollout scope.") from None
    if not valid_origin or not same_target or type(hidden) is not bool:
        raise SkillError("Checkout verification requires the exact verified scope and disabled-flag behavior.")
    if not applied:
        raise SkillError("Checkout verification requires a saved 10% rollout and enabled segment override.")
    return hidden


def verify_checkout(
    origin: str, environment_key: str, feature: str, rollout_result: dict, *, verify_unavailable: bool = True
) -> dict:
    """Return redacted observations from the existing fixture using the reviewed flag."""
    started = monotonic()
    hidden = _verified_scope(origin, feature, rollout_result)
    allowed_id, denied_id = _sample_ids(rollout_result.get("verification"))
    if not isinstance(environment_key, str) or not environment_key.strip():
        raise SkillError("Checkout verification requires an SDK environment key.")
    try:
        if version("flagsmith") != SDK_VERSION:
            raise SkillError(f"Checkout verification requires flagsmith=={SDK_VERSION}.")
        from flagsmith import Flagsmith
        from flagsmith.exceptions import FlagsmithAPIError, FlagsmithFeatureDoesNotExistError
        from urllib3.util.retry import Retry
    except (PackageNotFoundError, ImportError):
        raise SkillError(f"Install flagsmith=={SDK_VERSION} to verify checkout.") from None

    class CheckoutFlags:
        def __init__(self, client):
            self.client = client
            self.source = None

        def enabled(self, fixture_gate, customer_id, fallback):
            if fixture_gate != FIXTURE_GATE or fallback is not False:
                raise SkillError("The checkout fixture no longer passes the reviewed gate and fallback.")
            try:
                if customer_id is None:
                    flags = self.client.get_environment_flags()
                else:
                    flags = self.client.get_identity_flags(customer_id, transient=True)
                flag = flags.get_flag(feature)
            except FlagsmithFeatureDoesNotExistError:
                self.source = "omitted"
                return fallback
            except FlagsmithAPIError:
                self.source = "unavailable"
                return fallback
            if flag.is_default or type(flag.enabled) is not bool:
                raise SkillError("The checkout SDK did not return an explicit Boolean evaluation.")
            self.source = "flagsmith"
            return flag.enabled

    observations = {}
    sources = {}
    timings = {}
    disabled_sources = {"flagsmith", "omitted"} if hidden else {"flagsmith"}
    try:
        render_checkout = run_path(str(Path(__file__).resolve().parents[1] / FIXTURE))["render_checkout"]
        with ExitStack() as resources:
            live = Flagsmith(environment_key=environment_key, api_url=origin.rstrip("/") + "/api/v1/",
                             request_timeout_seconds=8, retries=Retry(total=1, allowed_methods={"GET", "POST"},
                                                                     status_forcelist={502, 503, 504}))
            resources.callback(live.close)
            live_flags = CheckoutFlags(live)
            scenarios = [
                ("signed_in_enabled", live_flags, allowed_id, "new-checkout", {"flagsmith"}),
                ("signed_in_disabled", live_flags, denied_id, "classic", disabled_sources),
                ("signed_in_enabled_repeat", live_flags, allowed_id, "new-checkout", {"flagsmith"}),
                ("signed_in_disabled_repeat", live_flags, denied_id, "classic", disabled_sources),
                ("anonymous", live_flags, None, "classic", disabled_sources),
            ]
            if verify_unavailable:
                unavailable = Flagsmith(environment_key="unreachable-fixture-key", api_url=OFFLINE_API,
                                        request_timeout_seconds=1, retries=Retry(total=0))
                resources.callback(unavailable.close)
                scenarios.append(("unavailable", CheckoutFlags(unavailable), allowed_id, "classic", {"unavailable"}))
            for label, adapter, identity, expected, allowed_sources in scenarios:
                adapter.source = None
                with timed(timings, label):
                    observed = render_checkout(adapter, identity)
                observations[label] = observed
                sources[label] = adapter.source
                if adapter.source == "unavailable" and label != "unavailable":
                    raise VerificationError(f"The checkout SDK was unavailable for {label}.",
                                            code="sdk_unavailable", incomplete=True,
                                            evidence={"scenario": label, "source": adapter.source,
                                                      "observed": observations, "evaluation_seconds": timings})
                if observed != expected or adapter.source not in allowed_sources:
                    raise VerificationError(f"Checkout verification did not match the expected {label} behavior.",
                                            code="checkout_mismatch",
                                            evidence={"scenario": label, "source": adapter.source, "expected": expected,
                                                      "observed": observations, "evaluation_seconds": timings})
    except SkillError:
        raise
    except Exception:
        raise SkillError("The checkout fixture or SDK could not be evaluated.") from None
    return {
        "passed": True,
        "sdk": f"flagsmith=={SDK_VERSION}",
        "fixture": FIXTURE.as_posix(),
        "flag_mapping": {"fixture_gate": FIXTURE_GATE, "evaluated_feature": feature},
        "rollout_readback": {"percentage": REVIEWED_PERCENTAGE, "segment_id": rollout_result["readback"]["segment_id"]},
        "observed": observations,
        "evaluation_sources": sources,
        "evaluation_seconds": timings,
        "elapsed_seconds": round(monotonic() - started, 3),
    }
