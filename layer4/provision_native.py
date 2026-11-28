# /// script
# requires-python = ">=3.10"
# dependencies = ["flagsmith==6.6.0"]
# ///

"""Provision named Ship or Hold experiments in the dedicated evaluation staging environment."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from native import ARMS, COHORT_FLAGS, CONVERSION, ENVIRONMENT_ID, ORIGIN, PROJECT_ID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "layer1" / "eval"))
from live_experiment import Instance, VerificationError, disabled, require, settings


ORGANISATION = 2
PRODUCTION_ID = 4
PRIVATE = Path.home() / ".config" / "toggle-and-roll"
CONFIG = {"pilot": "layer4-pilot", "recovery_pilot": "layer4-recovery-pilot", "human": "layer4-human", "simulated": "layer4-simulated"}
HYPOTHESES = {
    "pilot": "Pilot the Ship or Hold drill flow and event reconciliation. Pilot outcomes are excluded from human study results.",
    "recovery_pilot": "Verify read-only recovery after the Ship or Hold rollout writes. This pilot is excluded from human study results.",
    "human": "Assisted increases the rate of passing the timed Ship or Hold drill relative to Manual.",
    "simulated": "Simulated drills verify instrumentation and are excluded from human study results.",
}
METRIC = {
    "name": CONVERSION, "aggregation": "occurrence", "direction": "up",
    "definition": {"version": 1, "event": CONVERSION},
}


class BootstrapInstance(Instance):
    def request(self, path, body=None, *, post=False, sdk_key=None):
        send = super().request
        read_only = not post and (
            body is None or (sdk_key and path == "/api/v1/identities/" and body.get("transient") is True)
        )
        try:
            return send(path, body, post=post, sdk_key=sdk_key)
        except TimeoutError:
            if not read_only:
                raise
            return send(path, body, post=post, sdk_key=sdk_key)


def scope(instance):
    project = instance.cli("project", "get", str(PROJECT_ID))
    require((project.get("id"), project.get("name"), project.get("organisation"))
            == (PROJECT_ID, "Layer 1 Evaluation", ORGANISATION), "The evaluation project scope differs.")
    staging = instance.cli("environment", "get", "staging")
    production = instance.cli("environment", "get", "Production")
    for row, name, environment_id in ((staging, "staging", ENVIRONMENT_ID), (production, "Production", PRODUCTION_ID)):
        require((row.get("name"), row.get("id"), row.get("project")) == (name, environment_id, PROJECT_ID),
                "The expected environment scope differs.")
    require(staging["api_key"] != production["api_key"], "The staging key must differ from Production.")
    return staging, production


def warehouse(instance, prefix):
    path = prefix + "warehouse-connections/"
    rows = instance.request(path)
    if not rows:
        instance.request(path, {"warehouse_type": "postgres", "config": {"source": "flagsmith_database"}})
        rows = instance.request(path)
    require(len(rows) == 1 and rows[0]["status"] == "connected" and rows[0]["warehouse_type"] == "postgres"
            and (rows[0].get("config") or {}).get("source") == "flagsmith_database",
            "Staging requires one connected built-in Flagsmith warehouse.")
    return rows[0]["id"]


def provision_feature(instance, cohort):
    name = COHORT_FLAGS[cohort]
    marker = (f"Toggle & Roll Layer 4 owned Ship or Hold {cohort} "
              f"(organisation {ORGANISATION}, project {PROJECT_ID}, staging {ENVIRONMENT_ID})")
    existing = [row for row in instance.cli("feature", "list") if row["name"] == name]
    require(len(existing) <= 1, "The exact feature name matched more than one project record.")
    if not existing:
        instance.cli("feature", "create", name, "--description", marker, "--value", ARMS["control"][0])
    feature = instance.cli("feature", "get", name)
    require(feature["description"] == marker and not feature["enabled"] and feature["default_value"] == ARMS["control"][0],
            "An existing feature differs from the reviewed defaults or ownership.")
    if not feature.get("variants"):
        instance.cli("feature", "variant", "add", name, "--value", ARMS["treatment"][0],
                     "--key", "treatment", "--weight", "0", output=False)
        feature = instance.cli("feature", "get", name)
    variants = feature["variants"]
    require(len(variants) == 1 and (variants[0]["key"], variants[0]["value"], variants[0]["weight"])
            == ("treatment", ARMS["treatment"][0], 0), "An existing feature has different treatment variants.")
    return feature["id"], variants[0]["id"]


def write_config(cohort, environment_key, experiment_id, metric_id):
    folder = PRIVATE / CONFIG[cohort]
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(not folder.is_symlink() and not folder.stat().st_mode & 0o077,
            "The native config directory must be private.")
    path = folder / "native.json"
    config = {"cohort": cohort, "experiment_id": experiment_id, "metric_id": metric_id, "environment_key": environment_key}
    if path.exists():
        require(not path.is_symlink() and not path.stat().st_mode & 0o077 and json.loads(path.read_text()) == config,
                "The existing private native config differs from live readback.")
        return
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(config, file)
        file.write("\n")


def check_assignments(instance, staging, name, experiment_id):
    observed = set()
    for index in range(32):
        identity = f"l4-bootstrap-{name}-{index}"
        flag = instance.flag(staging, name, identity) or {}
        variant = flag.get("variant")
        experiment = (flag.get("metadata") or {}).get("experiment") or {}
        require(variant in ARMS and flag.get("feature_state_value") == ARMS[variant][0] and flag.get("enabled")
                and experiment.get("in_experiment") and experiment.get("id") == experiment_id,
                "A transient assignment did not enroll in the reviewed arm.")
        if variant not in observed:
            replay = instance.flag(staging, name, identity) or {}
            require(replay.get("variant") == variant, "A transient identity changed arm on replay.")
            observed.add(variant)
        if observed == ARMS.keys():
            return
    raise VerificationError("The readback sample did not find both native arms.")


def provision_experiment(instance, staging, prefix, cohort, metric_id, *, start):
    name = COHORT_FLAGS[cohort]
    feature_id, treatment_id = provision_feature(instance, cohort)
    allocation = {
        "rollout_percentage": 100,
        "feature_state_value": {"type": "string", "value": ARMS["control"][0]},
        "multivariate_feature_state_values": [{"multivariate_feature_option": treatment_id, "percentage_allocation": 50}],
    }
    path = prefix + "experiments/"
    record = instance.named(path, name) or instance.request(path, {
        "feature": feature_id, "name": name, "hypothesis": HYPOTHESES[cohort],
        "metrics": [{"metric": metric_id, "expected_direction": "increase"}],
        "experiment_rollout": {"enabled": False, **allocation},
    })
    experiment_id = record["id"]
    path += f"{experiment_id}/"
    experiment = instance.request(path)
    rollout = experiment.get("experiment_rollout") or {}
    require(experiment["status"] in {"created", "running"} and experiment["name"] == name
            and experiment["feature"]["id"] == feature_id and experiment["hypothesis"] == HYPOTHESES[cohort]
            and [(row["metric"], row["expected_direction"]) for row in experiment["metrics"]] == [(metric_id, "increase")]
            and all(rollout.get(key) == value for key, value in allocation.items())
            and not (rollout.get("audience") or {}).get("segment_ids"),
            "An existing experiment differs from the reviewed definition.")
    if experiment["status"] == "created":
        require(not rollout["enabled"] and disabled(instance.flag(staging, name))
                and disabled(instance.flag(staging, name, f"l4-bootstrap-draft-{cohort}")),
                "The draft must evaluate disabled before activation.")
        if start:
            instance.request(path + "start/", post=True)
            experiment = instance.request(path)
    if start or experiment["status"] == "running":
        require(experiment["status"] == "running" and experiment["experiment_rollout"]["enabled"],
                "The scoped experiment did not start.")
        check_assignments(instance, staging, name, experiment_id)
    require(disabled(instance.flag(staging, name)), "The staging anonymous fallback changed.")
    write_config(cohort, staging["api_key"], experiment_id, metric_id)
    return {"cohort": cohort, "feature_id": feature_id, "experiment_id": experiment_id, "metric_id": metric_id}


def run(args, instance):
    staging, production = scope(instance)
    for cohort in args.cohort:
        require(disabled(instance.flag(production, COHORT_FLAGS[cohort])), "The exact Production default must be disabled.")
    if not args.apply:
        return {"status": "planned", "project_id": PROJECT_ID, "environment_id": ENVIRONMENT_ID, "cohorts": args.cohort}

    prefix = f"/api/v1/environments/{staging['api_key']}/"
    warehouse_id = warehouse(instance, prefix)
    metric_path = prefix + "experiment-metrics/"
    metric = instance.named(metric_path, METRIC["name"]) or instance.request(metric_path, METRIC)
    require(all(metric.get(key) == value for key, value in METRIC.items()), "The existing drill metric definition differs.")
    cohorts = []
    for cohort in args.cohort:
        cohorts.append(provision_experiment(instance, staging, prefix, cohort, metric["id"], start=args.start))
        require(disabled(instance.flag(production, COHORT_FLAGS[cohort], f"l4-bootstrap-production-{cohort}")),
                "The Production identity fallback changed.")
    return {"organisation_id": ORGANISATION, "project_id": PROJECT_ID, "environment_id": ENVIRONMENT_ID,
            "warehouse_id": warehouse_id, "cohorts": cohorts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", required=True, choices=COHORT_FLAGS, action="append")
    parser.add_argument("--credential-file", type=Path, default=PRIVATE / "layer1-evaluation" / "flagsmith.env")
    parser.add_argument("--flagsmith-bin", default="flagsmith")
    parser.add_argument("--apply", action="store_true", help="Create missing reviewed experiment definitions and private configs.")
    parser.add_argument("--start", action="store_true", help="Activate the verified isolated drafts.")
    args = parser.parse_args()
    if args.start and not args.apply:
        parser.error("--start requires --apply")
    if len(set(args.cohort)) != len(args.cohort):
        parser.error("provide each cohort once")
    args.origin, args.project = ORIGIN, PROJECT_ID
    try:
        protocol = json.loads((ROOT / "layer4" / "protocol.json").read_text())
        require(protocol["allocation_percent_assisted"] == 50 and protocol["conversion_event"] == CONVERSION,
                "The frozen protocol does not match the native experiment definition.")
        env, key = settings(args)
        env["FLAGSMITH_ORGANISATION"] = str(ORGANISATION)
        print(json.dumps(run(args, BootstrapInstance(args, env, key)), indent=2))
    except VerificationError as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"The scoped bootstrap stopped ({type(error).__name__}). Read back before rerunning.\n")


if __name__ == "__main__":
    main()
