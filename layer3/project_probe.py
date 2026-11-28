"""Private subprocess protocol for exercising a repository's real checkout function."""

from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import version
import json
import os
import sys
from time import monotonic
from types import SimpleNamespace


def probe(request):
    import flagsmith
    from flagsmith.exceptions import FlagsmithAPIError, FlagsmithFeatureDoesNotExistError
    from urllib3.util.retry import Retry

    if version("flagsmith") != "6.6.0":
        raise ValueError("Unsupported SDK version")
    key, feature = request["environment_key"], request["feature"]
    url = request["origin"] + "/api/v1/"
    os.environ.update(APP_FLAGSMITH_API_URL=url, APP_FLAGSMITH_ENVIRONMENT_KEY=key)
    real_client = flagsmith.Flagsmith
    live = request["mode"] == "live"
    state = {}

    class CheckedFlags:
        def __init__(self, resolved):
            self.resolved = resolved

        def is_feature_enabled(self, feature_name):
            if feature_name != feature or state["lookups"] != 0:
                raise ValueError("Unexpected feature or duplicate lookup")
            state["lookups"] += 1
            if self.resolved is None:
                return state["expect_enabled"]
            try:
                flag = self.resolved.get_flag(feature_name)
            except FlagsmithFeatureDoesNotExistError:
                state["source"] = "omitted"
                raise
            if flag.is_default or type(flag.enabled) is not bool:
                raise ValueError("Expected explicit feature value")
            return self.resolved.is_feature_enabled(feature_name)

    class ObservedSDK:
        def __init__(self, *, environment_key, api_url):
            if environment_key != key or api_url.rstrip("/") != url.rstrip("/"):
                raise ValueError("Application SDK scope mismatch")
            self.client = real_client(environment_key=key, api_url=url, request_timeout_seconds=8,
                                      retries=Retry(total=0)) if live and not state["offline"] else None

        def resolve(self, identity, transient):
            if identity != state["id"] or transient is not True or state["fetches"] != 0:
                raise ValueError("Unexpected identity, persistent request or duplicate fetch")
            state["fetches"] += 1
            if state["offline"]:
                state["source"] = "unavailable"
                raise FlagsmithAPIError("Offline fallback probe")
            try:
                state["source"] = "flagsmith" if live else "local_contract"
                if not self.client:
                    return CheckedFlags(None)
                flags = (self.client.get_environment_flags() if identity is None else
                         self.client.get_identity_flags(identity, transient=True))
                return CheckedFlags(flags)
            except FlagsmithAPIError:
                state["source"] = "unavailable"
                raise

        def get_environment_flags(self):
            return self.resolve(None, True)

        def get_identity_flags(self, identifier, *, transient=False):
            return self.resolve(identifier, transient)

        def close(self):
            if self.client:
                self.client.close()

    flagsmith.Flagsmith = ObservedSDK
    try:
        # Do not return arbitrary application output or exception contents to the operator.
        namespace = {"__name__": "release_checkout_probe"}
        exec(compile(request["source"], "reviewed_checkout.py", "exec"), namespace)
        render = namespace["render_checkout"]
        observations, timings, sources = {}, {}, {}
        allowed, denied = request["enabled_id"], request["disabled_id"]
        for label, identity, expected in [
            ("signed_in_enabled", allowed, True), ("signed_in_disabled", denied, False),
            ("signed_in_enabled_repeat", allowed, True), ("signed_in_disabled_repeat", denied, False),
            ("anonymous", None, False), ("unavailable", allowed, False),
        ]:
            started = monotonic()
            state.update(id=identity, expect_enabled=expected, offline=label=="unavailable",
                         source="application_guest_default", fetches=0, lookups=0)
            try:
                observed = render(SimpleNamespace(id=identity, is_authenticated=identity is not None))
            except Exception:
                observed = None
            source = state["source"]
            if source == "unavailable" and label != "unavailable":
                return {"status": "failed", "code": "sdk_unavailable", "scenario": label}
            expected_source = "flagsmith" if live else "local_contract"
            verified_fetch = (state["lookups"] == 1 and source == expected_source or
                              state["lookups"] == 1 and source == "omitted" and request["hide_disabled_flags"] and not expected)
            if label == "unavailable":
                verified_fetch = source == "unavailable" and state["fetches"] == 1
            if label == "anonymous" and source == "application_guest_default":
                verified_fetch = state["fetches"] == 0
            if observed != ("new-checkout" if expected else "classic") or not verified_fetch:
                return {"status": "failed", "code": "checkout_mismatch", "scenario": label}
            observations[label], sources[label] = observed, source
            timings[label] = round(monotonic() - started, 3)
        return {"status":"verified", "observed":observations, "sources":sources, "timings":timings}
    finally:
        flagsmith.Flagsmith = real_client


if __name__ == "__main__":
    request = json.load(sys.stdin)
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        result = probe(request)
    print(json.dumps(result))
