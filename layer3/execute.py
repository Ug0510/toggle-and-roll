# /// script
# requires-python = ">=3.10"
# dependencies = ["flagsmith==6.6.0"]
# ///
"""Preview and run the reviewed 10% checkout workflow in an explicitly pinned staging environment."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "layer1"))
from toggle_roll import feature_flags, rollout
from toggle_roll.core import (AmbiguousCommandOutcome, Flagsmith, SkillError, VerificationError, plan_hash,
                              timed, verification_diagnostic, verification_failure)

from checkout_verification import verify_checkout
from project_checkout import ProjectCheckout, KEY_VAR


ORIGIN = "https://flagsmith.udit-gupta.com"
PROJECT = 2
ORGANISATION = 2
PROJECT_NAME = "Layer 1 Evaluation"
ENVIRONMENT = "staging"
ENVIRONMENT_ID = 7
EVALUATION_KEY = "FLAGSMITH_API_KEY_flagsmith_udit__gupta_com"
PERCENTAGE = "10"
SAMPLES = 48
MAX_RECHECK_SAMPLE_OFFSET = 4 * SAMPLES
EXISTING_FEATURE = "checkout_v2"
NEW_FEATURE = "l3_checkout_new"
EVALUATION_FIXTURE = re.compile(r"l4d_[0-9a-f]{24}")
FEATURE_FLAGS = feature_flags.SKILL
PERCENTAGE_ROLLOUT = "flagsmith-percentage-rollout"
NEW_ROLLOUT_CHANGES = ["create_feature_specific_segment", "enable_environment_override"]
READS = {("project", "get"), ("environment", "list"), ("feature", "list"),
         ("feature", "get"), ("segment", "list"), ("segment", "get"), ("flag", "list")}


@dataclass(frozen=True)
class Workflow:
    origin: str
    project_id: int
    environment: str
    feature: str
    percentage: str
    skills: tuple[str, ...]
    project: ProjectCheckout | None = None


def is_evaluation_fixture(feature):
    return isinstance(feature, str) and EVALUATION_FIXTURE.fullmatch(feature) is not None


LABELS = {FEATURE_FLAGS: "Feature Flags", PERCENTAGE_ROLLOUT: "Percentage Rollout"}


def skill_order_problem(skills, *, existing=False):
    """Explain exactly why a submitted skill order cannot run, instead of a generic refusal."""
    extras = [skill.removeprefix("flagsmith-").replace("-", " ").title() for skill in skills if skill not in LABELS]
    if extras:
        return (f"Remove {', '.join(extras)}: this executor applies only Feature Flags (when the flag is missing) "
                "followed by Percentage Rollout. Discovery and SDK checks are planning steps already covered by the shown evidence.")
    if PERCENTAGE_ROLLOUT not in skills:
        return "Add Percentage Rollout: it writes the 10% signed-in audience rule."
    if list(skills) == [PERCENTAGE_ROLLOUT, FEATURE_FLAGS]:
        return "Put Feature Flags before Percentage Rollout: a flag must exist before it can be rolled out."
    if existing and FEATURE_FLAGS in skills:
        return "The flag already exists. Remove Feature Flags and keep only Percentage Rollout."
    return "Use Percentage Rollout alone, or Feature Flags then Percentage Rollout when the flag is missing."


def normalize(target, skills, *, evaluation_fixture=False, project=None):
    if not isinstance(target, dict) or not isinstance(skills, (list, tuple)):
        raise SkillError("Provide a target object and an ordered skill list.")
    if project and evaluation_fixture:
        raise SkillError("An installed checkout cannot be used as a drill fixture.")
    origin = project.origin if project else ORIGIN
    project_id = project.project_id if project else PROJECT
    if (target.get("origin") != origin or type(target.get("project_id")) is not int
            or target["project_id"] != project_id or target.get("environment") != ENVIRONMENT
            or target.get("environment_class", ENVIRONMENT) != ENVIRONMENT):
        raise SkillError("The request must match the pinned project, origin and staging target.")
    feature = target.get("feature")
    skills = tuple(skills)
    supported_feature = is_evaluation_fixture(feature) if evaluation_fixture else feature in (EXISTING_FEATURE, NEW_FEATURE)
    if project:
        supported_feature = feature == project.feature
    if (not supported_feature
            or skills not in ((PERCENTAGE_ROLLOUT,), (FEATURE_FLAGS, PERCENTAGE_ROLLOUT))
            or (not project and feature == EXISTING_FEATURE and FEATURE_FLAGS in skills)
            or rollout.percentage(target.get("percentage")) != PERCENTAGE):
        raise SkillError(skill_order_problem(skills, existing=(not project and feature == EXISTING_FEATURE))
                         if supported_feature and rollout.percentage(target.get("percentage")) == PERCENTAGE
                         else "Only the evaluated 10% checkout workflows are supported.")
    return Workflow(origin, project_id, ENVIRONMENT, feature, PERCENTAGE, skills, project)


def from_router(plan, *, project=None):
    if (not isinstance(plan, dict) or plan.get("schema_version") != 1
            or plan.get("read_only") is not True or plan.get("status") != "planned"
            or plan.get("missing_facts") != [] or not isinstance(plan.get("steps"), list)
            or any(not isinstance(step, dict) for step in plan["steps"])):
        raise SkillError("The router must return a complete read-only plan before execution.")
    target = plan.get("target")
    if project and (not isinstance(target, dict) or target.get("repository") != str(project.root)):
        raise SkillError("The router plan must come from this exact project directory.")
    return normalize(target, [step.get("skill_id") for step in plan["steps"]], project=project)


class EvaluationFlagsmith(Flagsmith):
    """Only the staging runner has access to these scoped write operations."""

    def __init__(self, workflow, binary):
        self.workflow = workflow
        self.write_attempts = []
        self.writes_allowed = False
        self.feature_id = None
        super().__init__(workflow.origin, workflow.project_id, workflow.environment, ENVIRONMENT, binary)

    def _run(self, args, **kwargs):
        project = self.workflow.project
        if project:
            key_name = project.credential()
            self.process_env = {
                **{k: v for k, v in self.process_env.items() if not k.startswith(("FLAGSMITH_", "TOGGLE_ROLL_"))},
                key_name: os.environ[KEY_VAR], "FLAGSMITH_ORGANISATION": str(project.organisation_id),
            }
            return super()._run(args, **kwargs)
        # Ignore other Flagsmith settings and explicitly use the provided evaluation credential.
        self.process_env = {
            **{key: value for key, value in self.process_env.items()
               if not key.startswith("FLAGSMITH_") or key == EVALUATION_KEY},
            "FLAGSMITH_ORGANISATION": str(ORGANISATION),
        }
        return super()._run(args, **kwargs)

    def command(self, *args, environment=None, body=None):
        if environment is not None and environment != self.environment:
            raise SkillError("A command attempted to leave evaluation staging.")
        operation = args[:2]
        if (operation in READS or (args[:1] == ("api",) and args[2:] == ("--method", "GET"))
                or (args[:1] == ("evaluate",) and "--persist" not in args)):
            try:
                return super().command(*args, environment=environment, body=body)
            except AmbiguousCommandOutcome:
                if self.workflow.project or not is_evaluation_fixture(self.workflow.feature):
                    raise
                # A drill can repeat one scoped read or transient SDK evaluation.
                # The mutation path below never dispatches a write twice.
                return super().command(*args, environment=environment, body=body)

        feature_id = str(self.feature_id)
        project = self.workflow.project
        environment_id = project.environment_id if project else ENVIRONMENT_ID
        rollout_label = f"rollout-f{feature_id}-e{environment_id}"
        create_feature = (FEATURE_FLAGS in self.workflow.skills and (project or self.workflow.feature == NEW_FEATURE)
                          and args == ("feature", "create", self.workflow.feature, "--description", ownership_marker(self.workflow)))
        create_segment = (self.feature_id is not None and len(args) == 7
                          and args[:6] == ("segment", "create", rollout_label, "--feature", feature_id, "--rules")
                          and json.loads(args[6]) == rollout.split_rule(PERCENTAGE))
        enable_override = (self.feature_id is not None and len(args) == 7
                           and args[:4] == ("flag", "update", feature_id, "--segment")
                           and str(args[4]).isdigit() and args[5:] == ("--enable", "--yes"))
        if (not self.writes_allowed or body is not None or self.environment.id != environment_id
                or not (create_feature or create_segment or enable_override)):
            raise SkillError("The reviewed staging workflow does not allow that write.")
        if project:
            if self.origin != project.origin or self.project_id != project.project_id or self.classification != ENVIRONMENT:
                raise SkillError("The command left the approved staging scope.")
            if not create_feature:
                existing = feature_flags.inspect(self, self.workflow.feature, ownership_marker=ownership_marker(self.workflow))
                if existing["feature_id"] != self.feature_id:
                    raise SkillError("The approved feature changed before writing.")
            if enable_override:
                segment = self.read("segment", "get", str(args[4]))
                if (segment.get("id") != int(args[4]) or segment.get("name") != rollout_label
                        or segment.get("feature") != self.feature_id
                        or rollout.owned_percentage(segment.get("rules")) != self.workflow.percentage):
                    raise SkillError("The segment changed before writing the approved override.")
        elif is_evaluation_fixture(self.workflow.feature):
            if self.origin != ORIGIN or self.project_id != PROJECT or self.classification != ENVIRONMENT:
                raise SkillError("The evaluation fixture is outside the approved staging scope.")
            owned = feature_flags.inspect(self, self.workflow.feature, ownership_marker=ownership_marker(self.workflow))
            if owned["feature_id"] != self.feature_id:
                raise SkillError("The evaluation fixture ownership or feature ID changed before writing.")
            if enable_override:
                segment = self.read("segment", "get", str(args[4]))
                if (segment.get("id") != int(args[4]) or segment.get("name") != rollout_label
                        or segment.get("feature") != self.feature_id
                        or rollout.owned_percentage(segment.get("rules")) != PERCENTAGE):
                    raise SkillError("The override does not target the owned fixture's reviewed rollout segment.")
        attempt = {"operation": " ".join(operation), "outcome": "unconfirmed"}
        self.write_attempts.append(attempt)
        result = super().command(*args, environment=environment)
        attempt["outcome"] = "acknowledged"
        return result


def open_context(workflow, binary, *, context_type=None):
    profile = workflow.project
    if profile:
        profile.credential()
    elif not os.getenv(EVALUATION_KEY):
        raise SkillError("Load the dedicated evaluation organisation credential before running this workflow.")
    context = (context_type or EvaluationFlagsmith)(workflow, binary)
    scope = (profile.project_id, profile.project_name, profile.organisation_id) if profile else (PROJECT, PROJECT_NAME, ORGANISATION)
    project = context.read("project", "get", str(workflow.project_id))
    if ((project.get("id"), project.get("name"), project.get("organisation")) != scope
            or context.environment.id != (profile.environment_id if profile else ENVIRONMENT_ID) or context.classification != ENVIRONMENT):
        target = "the pinned staging configuration" if profile else "evaluation staging"
        raise SkillError(f"The live project, organisation, or environment did not match {target}.")
    return context


def ownership_marker(workflow):
    project = workflow.project
    if project:
        if FEATURE_FLAGS in workflow.skills:
            return f"Toggle & Roll checkout ({project.organisation_id}/{project.project_id}/{project.environment_id}/{project.feature})"
        return None
    if is_evaluation_fixture(workflow.feature):
        return f"Toggle & Roll Layer 4 owned fixture ({ORGANISATION}/{PROJECT}/{ENVIRONMENT_ID}/{workflow.feature})"
    return (f"Toggle & Roll Layer 3 owned checkout fixture ({ORGANISATION}/{PROJECT}/{ENVIRONMENT_ID}/{workflow.feature})"
            if workflow.feature == NEW_FEATURE else None)


def complete_verification(report, context, workflow, result, timings=None):
    report["steps"].append({key: value for key, value in result.items() if key != "commands"})
    report["status"] = result["status"]
    if "expected_configuration" in result:
        report["expected_configuration"] = result["expected_configuration"]
    timings = {} if timings is None else timings
    diagnostic = result.get("verification_diagnostic")
    if diagnostic:
        timings.update(diagnostic["timings_seconds"])
        report["verification"] = verification_diagnostic(diagnostic["status"], diagnostic["code"],
                                                         diagnostic["phase"], timings, diagnostic["evidence"])
    if result["status"] != "verified":
        if result.get("error"):
            report["error"] = result["error"]
        return
    try:
        with timed(timings, "checkout_behavior"):
            if workflow.project:
                report["checkout"] = workflow.project.verify(context.environment.key, result)
            else:
                report["checkout"] = verify_checkout(ORIGIN, context.environment.key, workflow.feature, result)
            if report["checkout"].get("passed") is not True:
                raise SkillError("Checkout behavior did not verify.")
    except SkillError as error:
        report.update(status=error.status, error=str(error),
                      verification=verification_failure(error, "checkout_behavior", timings))
    else:
        report["verification"] = verification_diagnostic("verified", "verified", "checkout_behavior", timings)


def write_counts(attempts):
    confirmed = sum(attempt["outcome"] != "unconfirmed" for attempt in attempts)
    return {"write_attempt_count": len(attempts), "write_count": confirmed,
            "unconfirmed_write_count": len(attempts) - confirmed}


def finalize_report(report, context, started):
    attempts = context.write_attempts if context else []
    report.update(commands=context.commands if context else [], write_attempts=attempts,
                  elapsed_seconds=round(monotonic() - started, 3), **write_counts(attempts))


def run(workflow, *, binary="flagsmith", apply=False, expected_plan=None, evaluation_fixture=False, on_confirmed=None):
    started = monotonic()
    report = {"status": "failed", "steps": []}
    context = None
    step_id = None
    try:
        project = workflow.project
        workflow = normalize(vars(workflow), workflow.skills, evaluation_fixture=evaluation_fixture, project=project)
        context = open_context(workflow, binary)
        marker = ownership_marker(workflow)
        contract = None
        if project:
            contract = project.probe("contract", "local-contract-key", "contract-allow", "contract-deny")
        before = feature_flags.inspect(context, workflow.feature, ownership_marker=marker)
        if before["state"] == "missing":
            if evaluation_fixture:
                raise SkillError("The owned evaluation fixture must already exist before running the reviewed workflow.")
            if FEATURE_FLAGS not in workflow.skills:
                raise SkillError("The feature is missing. Review a plan that explicitly includes Feature Flags.")
            rollout_plan = {"changes": NEW_ROLLOUT_CHANGES, "depends_on": FEATURE_FLAGS}
            rollout_digest = None
        else:
            rollout_plan, rollout_digest = rollout.inspect(context, workflow.feature, workflow.percentage)
            if rollout_plan["feature"]["id"] != before["feature_id"]:
                raise SkillError("The feature ID changed during preflight.")
        if any(change not in NEW_ROLLOUT_CHANGES for change in rollout_plan["changes"]):
            raise SkillError("Evaluation staging may only create a rollout segment or enable its scoped override.")

        plan = {"scope": context.target(), "organisation_id": project.organisation_id if project else ORGANISATION,
                "project_name": project.project_name if project else PROJECT_NAME,
                "skills": list(workflow.skills), "feature": workflow.feature, "percentage": PERCENTAGE,
                "samples": SAMPLES, "feature_before": before, "ownership_marker": marker,
                "rollout": rollout_plan, "rollout_plan_sha256": rollout_digest}
        if project:
            plan["application"] = project.public()
            report["local_application_contract"] = contract
        if before["state"] == "missing":
            plan["feature_create"] = {"scope": "project", "default_enabled": False}
            if project:
                plan["feature_create"]["environments"] = sorted((env.public() for env in context.environments),
                                                                key=lambda env: env["id"])
        fingerprint = plan_hash(plan)
        report.update(plan=plan, plan_sha256=fingerprint)
        if not apply:
            report["status"] = "planned"
            return report
        changes = before["state"] == "missing" or bool(rollout_plan["changes"])
        if changes and expected_plan != fingerprint:
            raise SkillError("Review the fresh staging plan and supply its exact digest before writing.", status="approval_required")
        context.writes_allowed = changes
        context.feature_id = before["feature_id"]

        if FEATURE_FLAGS in workflow.skills:
            step_id = FEATURE_FLAGS
            prepared = feature_flags.ensure_disabled(context, workflow.feature, marker, before)
            report["steps"].append({key: value for key, value in prepared.items() if key != "commands"})
            step_id = None
            if prepared["status"] != "verified":
                report["status"] = prepared["status"]
                return report
            if prepared.get("recovery") == "confirmed_after_ambiguous_create":
                context.write_attempts[-1]["outcome"] = "confirmed_by_readback"
            context.feature_id = prepared["readback"]["feature_id"]

        step_id = PERCENTAGE_ROLLOUT
        if before["state"] == "missing":
            after_create, rollout_digest = rollout.inspect(context, workflow.feature, workflow.percentage)
            if (after_create["feature"]["id"] != context.feature_id or after_create["segment"]["id"] is not None
                    or after_create["changes"] != NEW_ROLLOUT_CHANGES):
                raise SkillError("The new flag's rollout plan differs from the reviewed create-and-release sequence.")
        def written(expected):
            context.writes_allowed = False
            counts = write_counts(context.write_attempts)
            if on_confirmed is not None and counts["write_count"] > 0 and counts["unconfirmed_write_count"] == 0:
                on_confirmed({"expected_configuration": expected, **counts})

        result = rollout.run(context, argparse.Namespace(
            feature=workflow.feature, percent=workflow.percentage, mode="apply", expected_plan=rollout_digest,
            approval_file=None, samples=SAMPLES, on_configuration_written=written,
        ))
        step_id = None
        context.writes_allowed = False
        complete_verification(report, context, workflow, result)
    except SkillError as error:
        report.update(status=error.status, error=str(error))
        if step_id:
            report["steps"].append({"skill": step_id, "status": error.status, "error": str(error)})
    except (AttributeError, IndexError, TypeError, ValueError, KeyError):
        message = "The workflow received an unexpected result. Confirm live state before attempting another write."
        report.update(status="failed", error=message)
        if step_id:
            report["steps"].append({"skill": step_id, "status": "failed", "error": message})
    finally:
        finalize_report(report, context, started)
    return report


def recheck(workflow, expected_configuration, *, binary="flagsmith", sample_offset=SAMPLES):
    """Verify the stored rollout target through fresh readback and transient SDK reads only."""
    started = monotonic()
    report = {"status": "failed", "steps": [], "verification_only": True}
    timings = {}
    context = None
    try:
        workflow = normalize(vars(workflow), workflow.skills, evaluation_fixture=True)
        expected = expected_configuration
        feature = expected["feature"]
        segment = expected["segment"]
        if (type(sample_offset) is not int or not SAMPLES <= sample_offset <= MAX_RECHECK_SAMPLE_OFFSET
                or sample_offset % SAMPLES or feature["name"] != workflow.feature
                or type(feature["id"]) is not int or feature["id"] < 1
                or type(segment["id"]) is not int or segment["id"] < 1
                or segment["name"] != f"rollout-f{feature['id']}-e{ENVIRONMENT_ID}"
                or expected["percentage"] != workflow.percentage or expected["override_enabled"] is not True
                or type(expected["hide_disabled_flags"]) is not bool):
            raise SkillError("The saved rollout configuration does not match this evaluation fixture.")
        with timed(timings, "verification_context"):
            context = open_context(workflow, binary)
            if expected["target"] != context.target():
                raise SkillError("The saved rollout target does not match evaluation staging.")
            try:
                owned = feature_flags.inspect(context, workflow.feature, ownership_marker=ownership_marker(workflow))
            except AmbiguousCommandOutcome:
                raise
            except SkillError as error:
                raise VerificationError(str(error), code="configuration_changed",
                                        evidence={"expected_feature": feature}) from None
            if owned["state"] != "disabled" or owned["feature_id"] != feature["id"]:
                raise VerificationError("The saved checkout flag is absent or its ID changed.", code="configuration_changed",
                                        evidence={"expected_feature": feature, "observed_feature": owned})
        report["expected_configuration"] = expected
        result = rollout.verify_saved(context, expected, SAMPLES, sample_offset=sample_offset)
        complete_verification(report, context, workflow, result, timings)
    except SkillError as error:
        report.update(status=error.status, error=str(error),
                      verification=verification_failure(error, "verification_context", timings))
    except (AttributeError, IndexError, TypeError, ValueError, KeyError):
        error = SkillError("The read-only verification could not establish the exact rollout configuration.")
        report.update(error=str(error), verification=verification_failure(error, "verification_context", timings))
    finally:
        finalize_report(report, context, started)
    return report


def snapshot_overrides(context, feature_id, default_enabled):
    """Summarize only the pinned flag's overrides without copying traits, values, or account identifiers."""
    current = rollout.feature_state(context, feature_id, context.environment)
    expected_name = f"rollout-f{feature_id}-e{context.environment.id}"
    default = current.get("environment_default") if isinstance(current, dict) else None
    if (not isinstance(default, dict) or default.get("enabled") is not default_enabled
            or not isinstance(current.get("segment_overrides"), list)):
        raise SkillError("The target flag's default or segment inventory could not be confirmed.")
    segments = []
    for entry in current["segment_overrides"]:
        ref = entry.get("segment") if isinstance(entry, dict) else None
        if (not isinstance(ref, dict) or type(ref.get("id")) is not int or ref["id"] < 1
                or type(entry.get("enabled")) is not bool or type(entry.get("priority")) is not int):
            raise SkillError("The target flag has an unreadable segment override.")
        segment = context.read("segment", "get", str(ref["id"]))
        if not isinstance(segment, dict) or type(segment.get("id")) is not int or segment["id"] != ref["id"]:
            raise SkillError("The target flag's segment reference did not match readback.")
        row = {"id": ref["id"], "enabled": entry["enabled"], "priority": entry["priority"], "name": "redacted segment"}
        if segment.get("name") == expected_name and type(segment.get("feature")) is int and segment["feature"] == feature_id:
            try:
                percent = rollout.owned_percentage(segment.get("rules"))
            except (SkillError, TypeError, AttributeError):
                pass  # An unrecognized rule remains an external override in the snapshot.
            else:
                row.update(feature_id=feature_id, name=expected_name, rule=rollout.split_rule(percent))
        segments.append(row)
    identities = context.read("flag", "list", "--feature", str(feature_id), "--identities")
    if not isinstance(identities, list):
        raise SkillError("The target flag's identity override inventory could not be confirmed.")
    return {"id": feature_id, "segment_overrides": segments, "identity_override_count": len(identities)}


def snapshot(project, binary):
    """Capture defaults and redacted target override evidence for the read-only router."""
    workflow = normalize({"origin": project.origin, "project_id": project.project_id,
                          "environment": project.environment, "feature": project.feature, "percentage": PERCENTAGE},
                         (PERCENTAGE_ROLLOUT,), project=project)
    context = open_context(workflow, binary)
    catalog = context.read("feature", "list", "--include-archived")
    states = context.read("flag", "list")
    if not isinstance(catalog, list) or not isinstance(states, list):
        raise SkillError("Could not resolve an authoritative feature inventory.")
    names = [row["name"] for row in catalog]
    flags = {}
    for row in states:
        name = row["feature"]
        if (not isinstance(name, str) or name in flags or type(row["enabled"]) is not bool
                or not isinstance(row["type"], str)):
            raise SkillError("The inventory has an ambiguous environment feature.")
        flags[name] = {"type": row["type"], "enabled": row["enabled"]}
    target = flags.get(project.feature)
    if target and target["type"] == "standard":
        matches = [row for row in catalog if row["name"] == project.feature]
        if len(matches) != 1 or type(matches[0].get("id")) is not int or matches[0]["id"] < 1:
            raise SkillError("The pinned feature did not match one numeric ID in the project inventory.")
        target.update(snapshot_overrides(context, matches[0]["id"], target["enabled"]))
    return {"origin": project.origin, "project_id": project.project_id, "aliases": {"new checkout": project.feature},
            "environments": {project.environment: {"id": project.environment_id, "flags": flags,
                                                   "complete": set(names) == set(flags) and len(names) == len(flags)}}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", action="store_true", help="Read the live scoped flag inventory for the router")
    source.add_argument("--plan", type=Path, help="Layer 2 router JSON")
    source.add_argument("--skills", nargs="+", help="ordered Layer 1 skill IDs")
    parser.add_argument("--repository", type=Path, help="Project containing .toggle-roll/checkout.json")
    parser.add_argument("--feature", help="flag key for manual selection (defaults to repository config)")
    parser.add_argument("--flagsmith", default=os.getenv("FLAGSMITH_CLI", "flagsmith"))
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-plan", help="digest emitted by preview; required for writes")
    args = parser.parse_args()
    try:
        project = ProjectCheckout.load(args.repository) if args.repository else None
        if args.snapshot:
            if not project or args.apply or args.expected_plan or args.feature:
                parser.error("--snapshot requires --repository and does not accept execution options.")
            print(json.dumps(snapshot(project, args.flagsmith), indent=2))
            return 0
        if args.plan:
            if args.feature:
                parser.error("The router plan supplies its own feature.")
            workflow = from_router(json.loads(args.plan.read_text(encoding="utf-8")), project=project)
        else:
            workflow = normalize({"origin": project.origin if project else ORIGIN,
                                  "project_id": project.project_id if project else PROJECT, "environment": ENVIRONMENT,
                                  "feature": args.feature or (project.feature if project else None), "percentage": PERCENTAGE},
                                 args.skills, project=project)
        report = run(workflow, binary=args.flagsmith, apply=args.apply, expected_plan=args.expected_plan)
    except SkillError as error:
        report = {"status": error.status, "error": str(error), "steps": [], "write_count": 0, "write_attempt_count": 0}
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("Could not read a valid project, router plan or feature inventory.")
    print(json.dumps(report, indent=2))
    return {"planned": 0, "verified": 0, "approval_required": 3, "inconclusive": 4}.get(report["status"], 1)


if __name__ == "__main__":
    sys.exit(main())
