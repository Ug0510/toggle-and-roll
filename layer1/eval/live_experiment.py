"""Verify native experimentation on a dedicated Flagsmith Layer1 Test environment."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[2]
EVAL_ENVIRONMENT = "Layer1 Test"
PRODUCTION_ENVIRONMENT = "Production"
CONTROL = "control"
TREATMENT = "treatment"
SDK_RESULT = re.compile(r"^(control|variant): (\d+) exposures, (\d+) conversions$", re.M)


class VerificationError(Exception):
    """An acceptance failure safe to print."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def settings(args):
    env = os.environ.copy()
    if args.credential_file:
        file = args.credential_file.expanduser()
        require(not file.stat().st_mode & 0o077, "Credential file must be private (0600).")
        for line in file.read_text(encoding="utf-8").splitlines():
            words = shlex.split(line, comments=True)
            if words[:1] == ["export"]:
                words = words[1:]
            if not words:
                continue
            require(len(words) == 1 and "=" in words[0], "Use simple key=value credential assignments.")
            key, value = words[0].split("=", 1)
            require(re.fullmatch(r"FLAGSMITH_[A-Za-z0-9_]+", key), "Unexpected credential variable name.")
            env[key] = value
    target = urlsplit(args.origin)
    require(
        target.scheme == "https" and target.hostname and target.username is None
        and not target.path and not target.query and not target.fragment,
        "--origin must be a bare HTTPS origin.",
    )
    require(
        env.get("FLAGSMITH_API_URL", args.origin).rstrip("/") == args.origin
        and env.get("FLAGSMITH_PROJECT", str(args.project)) == str(args.project),
        "Credential file origin or project differs from the explicit target.",
    )
    scoped_host = target.netloc.lower().replace("-", "__").replace(".", "_").replace(":", "_")
    admin_key = env.get(f"FLAGSMITH_API_KEY_{scoped_host}")
    require(admin_key, "A host-scoped Flagsmith organisation API key is required.")
    env["FLAGSMITH_NO_INPUT"] = "1"
    return env, admin_key


class Instance:
    def __init__(self, args, env, admin_key):
        self.origin = args.origin
        self.env = env
        self.admin_key = admin_key
        self.opener = build_opener(NoRedirect())
        self.command = [
            args.flagsmith_bin, "--no-input", "--api-url", args.origin,
            "--project", str(args.project),
        ]

    def cli(self, *args, output=True):
        command = [*self.command, *args, *(["--json"] if output else [])]
        result = subprocess.run(
            command, env=self.env, capture_output=True, text=True, timeout=35
        )
        require(result.returncode == 0, f"Official CLI failed during {' '.join(args[:2])}.")
        return json.loads(result.stdout) if output else None

    def request(self, path, body=None, *, post=False, sdk_key=None):
        headers = (
            {"X-Environment-Key": sdk_key}
            if sdk_key
            else {"Authorization": f"Api-Key {self.admin_key}"}
        )
        headers["Accept"] = "application/json"
        headers["Content-Type"] = "application/json"
        request = Request(
            self.origin + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
            method="POST" if post or body is not None else "GET",
        )
        try:
            with self.opener.open(request, timeout=20) as response:
                payload = response.read()
            return json.loads(payload) if payload else None
        except HTTPError as error:
            retry = " Retry after the server's refresh cooldown." if error.code == 429 else ""
            raise VerificationError(f"Flagsmith returned HTTP {error.code}.{retry}") from None
        except URLError:
            raise VerificationError("Could not reach Flagsmith over verified HTTPS.") from None

    def named(self, path, name):
        matches = []
        path += "?" + urlencode({"q": name})
        while path:
            page = self.request(path)
            matches.extend(row for row in page["results"] if row["name"] == name)
            next_url = urlsplit(page["next"]) if page["next"] else None
            path = f"{next_url.path}?{next_url.query}" if next_url else None
        require(len(matches) <= 1, "More than one sample record matched the requested name.")
        return next(iter(matches), None)

    def flag(self, environment, name, identity=None):
        if identity is None:
            flags = self.request("/api/v1/flags/", sdk_key=environment["api_key"])
        else:
            flags = self.request(
                "/api/v1/identities/",
                {"identifier": identity, "transient": True},
                sdk_key=environment["api_key"],
            )["flags"]
        return next((flag for flag in flags if flag["feature"]["name"] == name), None)


def disabled(flag):
    return flag is None or not flag.get("enabled")


def reuse_feature(instance, name):
    feature = next((row for row in instance.cli("feature", "list") if row["name"] == name), None)
    if feature is None:
        feature = instance.cli("feature", "create", name, "--value", CONTROL)
    require(feature["default_value"] == CONTROL and not feature["enabled"], "Unexpected feature defaults.")
    if not feature.get("variants"):
        instance.cli(
            "feature", "variant", "add", name, "--value", TREATMENT,
            "--key", TREATMENT, "--weight", "0", output=False,
        )
    feature = instance.cli("feature", "get", name)
    variants = feature["variants"]
    require(len(variants) == 1, "Expected exactly one keyed treatment.")
    treatment = variants[0]
    require(
        (treatment["key"], treatment["value"], treatment["weight"]) == (TREATMENT, TREATMENT, 0),
        "Unexpected treatment configuration.",
    )
    return feature["id"], treatment["id"]


def verify_assignments(instance, environment, name):
    observed = set()
    for index in range(32):
        identity = f"{name}_stable_{index}"
        flag = instance.flag(environment, name, identity)
        group = flag and flag.get("variant")
        require(
            group in (CONTROL, TREATMENT) and flag["enabled"]
            and flag["metadata"]["experiment"]["in_experiment"],
            "A synthetic identity was not assigned to the running experiment.",
        )
        if group not in observed:
            result = instance.flag(environment, name, identity)
            require(result and result.get("variant") == group, "An identity changed assignment on replay.")
            observed.add(group)
        if len(observed) == 2:
            return
    raise VerificationError("Could not verify repeat assignments in both groups.")


def traffic(args, instance, environment):
    env = {
        name: value for name, value in instance.env.items()
        if not name.startswith("FLAGSMITH_")
    }
    env["FLAGSMITH_BASE_URL"] = instance.origin
    env["FLAGSMITH_ENVIRONMENT_KEY"] = environment["api_key"]
    result = subprocess.run(
        [
            "uv", "run", "--script", str(ROOT / "layer0" / "probe-sdk.py"),
            "experiment", args.name, "--control-value", CONTROL,
            "--variant-value", TREATMENT, "--conversion-event", args.name + "_conversion",
            "--identities", str(args.identities),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    require(result.returncode == 0, "The SDK probe did not confirm event delivery.")
    counts = {
        (CONTROL if kind == "control" else TREATMENT): {
            "exposures": int(n), "conversions": int(converted),
        }
        for kind, n, converted in SDK_RESULT.findall(result.stdout)
    }
    verify_counts(counts, args.identities)
    return counts


def result_counts(result, metric_id):
    if not result or not result.get("payload"):
        return {}
    metric = next(
        (item for item in result["payload"]["metrics"] if item["metric_id"] == metric_id), None
    )
    require(metric is not None, "Computed results omit the selected metric.")
    require(
        all(stats["sum"] == int(stats["sum"]) for stats in metric["variants"].values()),
        "An occurrence metric returned a fractional conversion count.",
    )
    return {
        kind: {"exposures": stats["n"], "conversions": int(stats["sum"])}
        for kind, stats in metric["variants"].items()
        if stats["n"] or stats["sum"]
    }


def verify_counts(counts, expected_identities):
    require(set(counts) == {CONTROL, TREATMENT}, "Both groups must appear in the result.")
    require(
        sum(group["exposures"] for group in counts.values()) == expected_identities,
        "The exposure total differs from the synthetic sample.",
    )
    for kind, group in counts.items():
        n, conversions = group["exposures"], group["conversions"]
        require(n >= 50 and conversions >= 5, "A variant is below the result visibility thresholds.")
        require(conversions == n // (4 if kind == CONTROL else 2), "Conversion totals differ from the sample schedule.")


def await_refresh(instance, path, field):
    instance.request(path + "refresh/", post=True)
    for _ in range(15):
        result = instance.request(path)[field]
        requested_at = result.get("refresh_requested_at") if result else None
        if requested_at:
            require(
                not result.get("last_error_at") or result["last_error_at"] < requested_at,
                "Flagsmith's task worker could not compute the result.",
            )
            if result.get("as_of") and result["as_of"] >= requested_at:
                return result
        time.sleep(2)
    raise VerificationError("The asynchronous experiment computation is still pending.")


def write_evidence(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def retain_verified_traffic(path, result):
    """A readback-only repeat must preserve the original SDK evidence."""
    if result["sdk_sent"] is not None or not path.is_file():
        return
    previous = json.loads(path.read_text(encoding="utf-8"))
    if (
        previous.get("target") == result["target"]
        and previous.get("experiment_id") == result["experiment_id"]
        and previous.get("metric_id") == result["metric_id"]
        and previous.get("sdk_sent") == result["warehouse_results"]
        and previous.get("exact_match_to_sdk") is True
    ):
        result["sdk_sent"] = previous["sdk_sent"]
        result["exact_match_to_sdk"] = True
        result["draft_disabled_verified"] = previous["draft_disabled_verified"]


def run(args, instance):
    environments = {
        row["name"]: row for row in instance.cli("environment", "list")
        if row["project"] == args.project
    }
    require(
        EVAL_ENVIRONMENT in environments and PRODUCTION_ENVIRONMENT in environments,
        "The project must contain the dedicated Layer1 Test and Production environments.",
    )
    test = environments[EVAL_ENVIRONMENT]
    production = environments[PRODUCTION_ENVIRONMENT]
    require(test["api_key"] != production["api_key"], "Environment keys must be distinct.")
    prefix = f"/api/v1/environments/{test['api_key']}/"
    warehouse = instance.request(prefix + "warehouse-connections/")
    require(
        any(
            row["status"] == "connected" and row["warehouse_type"] == "postgres"
            and (row.get("config") or {}).get("source") == "flagsmith_database"
            for row in warehouse
        ),
        "Layer1 Test needs the connected PostgreSQL experiment warehouse.",
    )
    production_before = instance.flag(production, args.name)
    require(disabled(production_before), "A matching Production feature is already enabled.")
    scope = {"project_id": args.project, "environment": EVAL_ENVIRONMENT, "feature": args.name}
    if not args.apply:
        return {
            "status": "planned", "target": scope, "warehouse": "connected",
            "production": "disabled or absent", "writes": False,
        }

    feature_id, variant_id = reuse_feature(instance, args.name)
    metrics_path = prefix + "experiment-metrics/"
    metric_body = {
        "name": args.name + "_conversion", "aggregation": "occurrence", "direction": "up",
        "definition": {"version": 1, "event": args.name + "_conversion"},
    }
    metric = instance.named(metrics_path, metric_body["name"]) or instance.request(metrics_path, metric_body)
    require(all(metric.get(key) == value for key, value in metric_body.items()), "The metric differs from the reviewed definition.")

    experiments_path = prefix + "experiments/"
    rollout = {
        "enabled": False,
        "rollout_percentage": 100,
        "feature_state_value": {"type": "string", "value": CONTROL},
        "multivariate_feature_state_values": [
            {"multivariate_feature_option": variant_id, "percentage_allocation": 50}
        ],
    }
    record = instance.named(experiments_path, args.name)
    if record is None:
        record = instance.request(
            experiments_path,
            {
                "feature": feature_id, "name": args.name,
                "hypothesis": "Synthetic Layer 1 traffic verifies stable assignment and warehouse attribution.",
                "metrics": [{"metric": metric["id"], "expected_direction": "increase"}],
                "experiment_rollout": rollout,
            },
        )
    experiment_path = f"{experiments_path}{record['id']}/"
    experiment = instance.request(experiment_path)
    require(experiment["feature"]["id"] == feature_id, "The existing experiment targets a different feature.")
    require([link["metric"] for link in experiment["metrics"]] == [metric["id"]], "The experiment metric differs.")
    fresh = experiment["status"] == "created"
    observed_rollout = experiment["experiment_rollout"]
    require(
        all(observed_rollout.get(key) == value for key, value in rollout.items() if key != "enabled")
        and not observed_rollout.get("audience", {}).get("segments"),
        "The experiment rollout differs from the reviewed 50/50 split.",
    )
    if fresh:
        require(not observed_rollout["enabled"], "Expected a disabled draft before activation.")
        require(
            disabled(instance.flag(test, args.name))
            and disabled(instance.flag(test, args.name, f"{args.name}_draft")),
            "The staged experiment served an enabled flag before activation.",
        )
        print("Verified the disabled draft before activating the isolated test.", flush=True)
        instance.request(experiment_path + "start/", post=True)
        experiment = instance.request(experiment_path)
    require(experiment["status"] == "running" and experiment["experiment_rollout"]["enabled"], "The experiment was not activated.")
    verify_assignments(instance, test, args.name)
    require(disabled(instance.flag(test, args.name)), "The anonymous Test fallback changed.")

    result_path = experiment_path + "results/"
    result = instance.request(result_path)["results"]
    recorded = result_counts(result, metric["id"])
    sent = None
    if fresh:
        print(f"Sending SDK exposure and conversion events for {args.identities} synthetic identities.", flush=True)
        sent = traffic(args, instance, test)
        result = await_refresh(instance, result_path, "results")
        recorded = result_counts(result, metric["id"])
        require(recorded == sent, "Exact warehouse results differ from SDK counts.")
    else:
        require(recorded, "The existing run has no verified results. Refresh existing events before attempting another run.")
    verify_counts(recorded, args.identities)

    exposures_path = experiment_path + "exposures/"
    exposures = instance.request(exposures_path)["exposures"]
    if not exposures or not exposures.get("payload"):
        exposures = await_refresh(instance, exposures_path, "exposures")
    chart = Counter()
    for point in exposures["payload"]["timeseries"]["points"]:
        chart.update(point["new_identities"])
    require(
        dict(chart) == {kind: value["exposures"] for kind, value in recorded.items()}
        and exposures["payload"]["excluded_identities"] == 0,
        "Exposure chart counts or assignment quarantine differ from results.",
    )
    require(
        disabled(instance.flag(production, args.name))
        and disabled(instance.flag(production, args.name, f"{args.name}_negative")),
        "The sample changed Production flag evaluation.",
    )
    return {
        "status": "verified",
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "target": scope,
        "experiment_id": experiment["id"],
        "metric_id": metric["id"],
        "experiment_status": experiment["status"],
        "draft_disabled_verified": fresh,
        "configured_control_percent": 50,
        "configured_treatment_percent": 50,
        "traffic_is_synthetic": True,
        "stable_assignment_in_both_groups": True,
        "test_anonymous_fallback_disabled": True,
        "production_anonymous_and_identity_disabled": True,
        "production_environment_writes": False,
        "excluded_identities": exposures["payload"]["excluded_identities"],
        "results_as_of": result["as_of"],
        "sdk_sent": sent,
        "warehouse_results": recorded,
        "exact_match_to_sdk": sent == recorded if sent is not None else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, help="Bare HTTPS origin")
    parser.add_argument("--project", type=int, required=True, help="Dedicated evaluation project ID")
    parser.add_argument("--name", required=True, help="Unique sample name beginning with l1ab_")
    parser.add_argument("--credential-file", type=Path, help="Private Flagsmith environment file")
    parser.add_argument("--flagsmith-bin", default="flagsmith", help="Official Flagsmith CLI v2")
    parser.add_argument("--identities", type=int, default=160)
    parser.add_argument("--apply", action="store_true", help="Create and activate the isolated synthetic test")
    parser.add_argument("--evidence", type=Path, help="Output path for redacted verification JSON")
    args = parser.parse_args()
    args.origin = args.origin.rstrip("/")
    if args.project <= 0 or not re.fullmatch(r"l1ab_[a-z0-9_]{3,28}", args.name):
        parser.error("supply a positive project ID and a unique l1ab_ feature name")
    if not 140 <= args.identities <= 400:
        parser.error("use 140–400 synthetic identities")
    if args.evidence and not args.apply:
        parser.error("--evidence requires an actual --apply verification")
    try:
        env, admin_key = settings(args)
        result = run(args, Instance(args, env, admin_key))
        if args.evidence:
            retain_verified_traffic(args.evidence, result)
            write_evidence(args.evidence, result)
        print(json.dumps(result, indent=2))
    except VerificationError as error:
        parser.exit(1, f"{error}\n")
    except (AttributeError, KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Experiment verification could not finish ({type(error).__name__}).\n")


if __name__ == "__main__":
    main()
