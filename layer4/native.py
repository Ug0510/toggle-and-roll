"""Flagsmith native assignment, events, and reconciliation for Ship or Hold."""

from collections import Counter
import json
import logging
import os
from pathlib import Path
import re
import stat
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from flagsmith import EventProcessorConfig, Flagsmith
from flagsmith.exceptions import FlagsmithClientError
from requests import RequestException
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


ORIGIN = "https://flagsmith.udit-gupta.com"
PROJECT_ID = 2
ENVIRONMENT_ID = 7
ADMIN_KEY_ENV = "FLAGSMITH_API_KEY_flagsmith_udit__gupta_com"
CONVERSION = "release_drill_passed"
COHORT_FLAGS = {
    "pilot": "ship_or_hold_pilot_v1",
    "recovery_pilot": "ship_or_hold_recovery_pilot_v2",
    "human": "ship_or_hold_human_v1",
    "simulated": "ship_or_hold_sim_v1",
}
ARMS = {"control": ("Manual", "manual"), "treatment": ("Assisted", "assisted")}
EVENT_LOCK = Lock()


class NativeExperimentError(RuntimeError):
    """The requested native operation could not be verified."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DeliveryCheck(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.uncertain = False

    def emit(self, record):
        self.uncertain = True


class SingleEventClient(Flagsmith):
    def _initialise_events(self, environment_key, enable_events, event_processor_config):
        super()._initialise_events(environment_key, enable_events, event_processor_config)
        if not enable_events:
            return
        # The pinned SDK retries timeouts and selected HTTP statuses internally.
        # Use its event format, queue, and flush with a single transport attempt.
        session = self._event_processor._session
        session.mount(f"{ORIGIN}/", HTTPAdapter(max_retries=0))
        post = session.post

        def send_once(*args, **kwargs):
            kwargs["allow_redirects"] = False
            try:
                response = post(*args, **kwargs)
                if response.status_code == 202:
                    receipt = response.json()
                    if isinstance(receipt, dict) and receipt.get("accepted") == 1 and receipt.get("rejected") == []:
                        return response
            except RequestException:
                pass
            # The SDK drops a generic RequestException instead of retrying it.
            raise RequestException("The single event POST did not return an accepted receipt.")

        session.post = send_once


class NativeExperiment:
    def __init__(self, config, binary=None):
        try:
            self.cohort = config["cohort"]
            self.flag = COHORT_FLAGS[self.cohort]
            self.experiment_id = config["experiment_id"]
            self.metric_id = config["metric_id"]
            self._environment_key = config["environment_key"]
            valid = (
                all(type(value) is int and value > 0 for value in (self.experiment_id, self.metric_id))
                and re.fullmatch(r"[A-Za-z0-9_-]{10,80}", self._environment_key)
                and config.get("flag", self.flag) == self.flag
                and config.get("origin", ORIGIN) == ORIGIN
                and config.get("project_id", PROJECT_ID) == PROJECT_ID
                and config.get("environment_id", ENVIRONMENT_ID) == ENVIRONMENT_ID
            )
        except (KeyError, TypeError):
            valid = False
        if not valid:
            raise NativeExperimentError("Native experiment configuration does not match Ship or Hold staging scope.")

    @classmethod
    def from_file(cls, path, binary=None):
        try:
            path = Path(path).expanduser()
            with path.open(encoding="utf-8") as file:
                mode = os.fstat(file.fileno()).st_mode
                if not stat.S_ISREG(mode) or mode & 0o077:
                    raise NativeExperimentError("Use a private 0600 native experiment configuration.")
                config = json.load(file)
        except (OSError, ValueError):
            raise NativeExperimentError("Could not read the native experiment configuration.") from None
        return cls(config, binary=binary)

    @property
    def dashboard_url(self):
        return f"{ORIGIN}/project/{PROJECT_ID}/environment/{self._environment_key}/experiments/{self.experiment_id}"

    def _client(self, *, events=False):
        client = SingleEventClient if events else Flagsmith
        return client(
            environment_key=self._environment_key,
            api_url=f"{ORIGIN}/api/v1/",
            request_timeout_seconds=6,
            retries=Retry(total=1, allowed_methods={"POST"}, status_forcelist=(502, 503, 504),
                          respect_retry_after_header=False),
            enable_events=events,
            event_processor_config=(EventProcessorConfig(events_api_url=f"{ORIGIN}/api/") if events else None),
        )

    @staticmethod
    def _check_identity(identity):
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", identity):
            raise NativeExperimentError("Use a stable opaque drill participant identifier.")

    def _assignment(self, identity):
        self._check_identity(identity)
        client = self._client()
        try:
            flag = client.get_identity_flags(identity, transient=True).get_flag(self.flag)
        except FlagsmithClientError:
            raise NativeExperimentError("Flagsmith could not evaluate the enrolled assignment.") from None
        finally:
            client.close()
        experiment = getattr(flag, "experiment", None)
        variant = getattr(flag, "variant", None)
        if (not experiment or not experiment.in_experiment or experiment.id != self.experiment_id
                or not flag.enabled or variant not in ARMS or flag.value != ARMS[variant][0]):
            raise NativeExperimentError("The participant was not enrolled in the expected native experiment arm.")
        return variant, ARMS[variant][1]

    def assignment(self, identity):
        """Read the assigned arm without persisting the identity or emitting exposure."""
        return self._assignment(identity)[1]

    def _send(self, send):
        # SDK 6.6.0 reports uncertain delivery through the analytics logger.
        # A short-lived client flushes one event and avoids retaining failed batches.
        with EVENT_LOCK:
            delivery = DeliveryCheck()
            logger = logging.getLogger("flagsmith.analytics")
            previous_level, previous_propagation = logger.level, logger.propagate
            logger.setLevel(logging.WARNING)
            logger.propagate = False
            logger.addHandler(delivery)
            try:
                client = self._client(events=True)
                try:
                    send(client)
                finally:
                    client.close(timeout_seconds=15)
            except (FlagsmithClientError, ValueError, OSError):
                raise NativeExperimentError("Flagsmith event delivery could not be confirmed.") from None
            finally:
                logger.removeHandler(delivery)
                logger.setLevel(previous_level)
                logger.propagate = previous_propagation
        if delivery.uncertain:
            raise NativeExperimentError("Flagsmith event delivery could not be confirmed.")

    def expose(self, identity, arm):
        """Emit the SDK native exposure event for the already assigned arm."""
        variant, assigned = self._assignment(identity)
        if arm != assigned:
            raise NativeExperimentError("The rendered arm differs from the enrolled Flagsmith assignment.")
        self._send(lambda client: client.track_exposure_event(
            self.flag, identifier=identity, value=variant, metadata={"experiment_id": self.experiment_id},
        ))

    def pass_event(self, identity):
        """Emit the pass event once the application's database has claimed it."""
        self._assignment(identity)
        self._send(lambda client: client.track_event(CONVERSION, identifier=identity))

    def reconcile(self, expected=None, *, refresh=False, admin_key=None):
        """Read both native result views and compare against a local cohort summary."""
        admin_key = admin_key or os.environ.get(ADMIN_KEY_ENV)
        if not admin_key:
            raise NativeExperimentError("Reconciliation requires the scoped operator Flagsmith credential.")
        opener = build_opener(NoRedirect())
        path = f"/api/v1/environments/{self._environment_key}/experiments/{self.experiment_id}/"

        def request(endpoint, *, post=False):
            request = Request(
                ORIGIN + path + endpoint, method="POST" if post else "GET",
                headers={"Authorization": f"Api-Key {admin_key}", "Accept": "application/json"},
            )
            try:
                with opener.open(request, timeout=10) as response:
                    return None if post else json.load(response)
            except HTTPError as error:
                if post and error.code == 429:
                    return "cooldown"
                raise NativeExperimentError(f"Flagsmith reconciliation returned HTTP {error.code}.") from None
            except (URLError, OSError, ValueError):
                raise NativeExperimentError("Could not read the Flagsmith warehouse result.") from None

        experiment = request("")
        if (experiment.get("name") != self.flag or experiment.get("feature", {}).get("name") != self.flag
                or [row.get("metric") for row in experiment.get("metrics", [])] != [self.metric_id]):
            raise NativeExperimentError("Native reconciliation rejected a mismatched experiment or metric.")
        views = ("results", "exposures")
        before = {view: request(f"{view}/").get(view) or {} for view in views}
        data = before
        refresh_status = None
        if refresh:
            requests = {view: request(f"{view}/refresh/", post=True) for view in views}
            deadline = time.monotonic() + 25
            while True:
                data = {view: request(f"{view}/").get(view) or {} for view in views}
                statuses = {view: refresh_state(data[view], before[view], requests[view]) for view in views}
                if "pending" not in statuses.values() or time.monotonic() >= deadline:
                    break
                time.sleep(2)
            refresh_status = statuses

        counts = result_counts(data["results"], self.metric_id)
        chart = chart_counts(data["exposures"])
        consistent = counts is not None and chart is not None and (
            chart["excluded_identities"] == 0
            and chart["counts"] == {arm: group["exposures"] for arm, group in counts.items()}
        )
        exact = None if expected is None or counts is None else counts == expected
        fresh = refresh_status is None or set(refresh_status.values()) == {"current"}
        status = "inconclusive"
        if fresh and counts is not None and chart is not None:
            status = "matched" if consistent and exact is not False else "mismatch"
        return {
            "status": status,
            "experiment_status": experiment.get("status"),
            "cohort": self.cohort,
            "experiment_id": self.experiment_id,
            "metric_id": self.metric_id,
            "dashboard_url": self.dashboard_url,
            "counts": counts,
            "exposure_chart": chart,
            "exact_match": exact,
            "refresh": refresh_status,
            "as_of": {view: data[view].get("as_of") for view in views},
        }


def refresh_state(current, before, request_status):
    requested = current.get("refresh_requested_at")
    if not requested:
        return "cooldown" if request_status else "pending"
    if current.get("last_error_at") and current["last_error_at"] >= requested:
        return "failed"
    if request_status and requested <= (before.get("refresh_requested_at") or ""):
        return "cooldown"
    if requested <= (before.get("refresh_requested_at") or "") or (current.get("as_of") or "") < requested:
        return "pending"
    return "current"


def result_counts(result, metric_id):
    payload = result.get("payload") or {}
    metric = next((row for row in payload.get("metrics", []) if row.get("metric_id") == metric_id), None)
    if metric is None:
        return None
    variants = metric.get("variants", {})
    if variants.keys() - ARMS.keys():
        raise NativeExperimentError("Warehouse results include an unexpected variant.")
    counts = {}
    for variant, (_, arm) in ARMS.items():
        group = variants.get(variant, {"n": 0, "sum": 0})
        n, total = group.get("n"), group.get("sum")
        if (type(n) is not int or type(total) not in (int, float) or not 0 <= total <= n
                or int(total) != total):
            raise NativeExperimentError("Warehouse results did not include valid occurrence counts.")
        counts[arm] = {"exposures": n, "conversions": int(total)}
    return counts


def chart_counts(exposures):
    payload = exposures.get("payload") or {}
    points = payload.get("timeseries", {}).get("points")
    if points is None or "excluded_identities" not in payload:
        return None
    counts = Counter()
    for point in points:
        counts.update(point["new_identities"])
    if counts.keys() - ARMS.keys():
        raise NativeExperimentError("The exposure chart includes an unexpected variant.")
    return {
        "counts": {arm: counts[variant] for variant, (_, arm) in ARMS.items()},
        "excluded_identities": payload["excluded_identities"],
    }
