"""Provision and observe disposable checkout fixtures in evaluation staging."""

import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SOURCE_FIXTURE = ROOT / "layer2/eval/fixtures/existing-checkout"
sys.path.insert(0, str(ROOT / "layer3"))
sys.path.insert(0, str(ROOT / "layer2/skills/toggle-roll-master/scripts"))
import execute
import route
from toggle_roll import feature_flags, rollout
from toggle_roll.core import Flagsmith, SkillError


REQUEST = "Roll out the new checkout to 10% of signed-in users in staging."
PILOT_RULE = {"type": "ALL", "conditions": [{"property": "pilot", "operator": "EQUAL", "value": "true"}]}
REPOSITORY_SUMMARY = "The Python checkout uses Flagsmith with a stable signed-in account ID and classic checkout fallback."


def workflow_for(feature, skills):
    return execute.normalize({"origin": execute.ORIGIN, "project_id": execute.PROJECT,
                              "environment": execute.ENVIRONMENT, "feature": feature,
                              "percentage": execute.PERCENTAGE}, skills, evaluation_fixture=True)


def positive_id(value):
    return type(value) is int and value > 0


def checkout_source(feature):
    source = (SOURCE_FIXTURE / "checkout.py").read_text(encoding="utf-8")
    if source.count('"checkout_v2"') != 1:
        raise SkillError("The checkout fixture did not contain exactly one known feature gate.")
    return source.replace('"checkout_v2"', json.dumps(feature))


def matches_pilot(segment, feature_id, name):
    rules = segment.get("rules") if isinstance(segment, dict) else None
    return (isinstance(rules, dict) and rules.get("type") == PILOT_RULE["type"]
            and rules.get("conditions") == PILOT_RULE["conditions"] and not rules.get("rules")
            and segment.get("feature") == feature_id and segment.get("name") == name)


class FixtureSetup(execute.EvaluationFlagsmith):
    """Only fresh evaluation flags and their single predefined pilot can be set up."""

    def assert_scope(self):
        if (not self.writes_allowed or not execute.is_evaluation_fixture(self.workflow.feature)
                or self.origin != execute.ORIGIN or self.project_id != execute.PROJECT
                or self.environment.id != execute.ENVIRONMENT_ID or self.classification != execute.ENVIRONMENT):
            raise SkillError("Fixture setup requires the dedicated evaluation staging target.")

    def command(self, *args, environment=None, body=None):
        marker = execute.ownership_marker(self.workflow)
        if args == ("feature", "create", self.workflow.feature, "--description", marker):
            self.assert_scope()
            if environment is not None or body is not None:
                raise SkillError("Feature setup operates on the pinned evaluation project.")
            before = feature_flags.inspect(self, self.workflow.feature, ownership_marker=marker)
            if before["state"] != "missing":
                raise SkillError("The evaluation fixture name is no longer fresh.")
            return Flagsmith.command(self, *args)
        return super().command(*args, environment=environment, body=body)

    def assert_owned_default(self, feature_id):
        self.assert_scope()
        owned = feature_flags.inspect(self, self.workflow.feature, ownership_marker=execute.ownership_marker(self.workflow))
        if owned["state"] != "disabled" or owned["feature_id"] != feature_id:
            raise SkillError("The evaluation flag ownership, ID, or defaults did not match.")
        state = rollout.feature_state(self, feature_id, self.environment)
        identities = self.read("flag", "list", "--feature", str(feature_id), "--identities")
        if not isinstance(state, dict) or state.get("segment_overrides") != [] or identities != []:
            raise SkillError("The fresh evaluation flag already has overrides.")

    def add_pilot(self, feature_id):
        self.assert_owned_default(feature_id)
        name = self.workflow.feature + "_pilot"
        segments = self.read("segment", "list", "--include-feature-specific")
        if (not isinstance(segments, list)
                or any(not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in segments)
                or any(row["name"].casefold() == name.casefold() for row in segments)):
            raise SkillError("Could not establish that the evaluation segment name is fresh.")
        created = Flagsmith.command(self, "segment", "create", name, "--feature", str(feature_id),
                                    "--rules", json.dumps(PILOT_RULE, separators=(",", ":")))
        segment_id = created.get("id") if isinstance(created, dict) else None
        if not positive_id(segment_id):
            raise SkillError("Could not verify the newly created evaluation segment ID.")
        self.assert_owned_default(feature_id)
        segment = self.read("segment", "get", str(segment_id))
        if not matches_pilot(segment, feature_id, name) or segment.get("id") != segment_id:
            raise SkillError("The evaluation segment readback did not match its scoped pilot rule.")
        Flagsmith.command(self, "flag", "update", str(feature_id), "--segment", str(segment_id), "--enable", "--yes")
        return segment_id


def known_rule(segment, feature_id, feature, name):
    if matches_pilot(segment, feature_id, feature + "_pilot"):
        return {"type": PILOT_RULE["type"], "conditions": [dict(condition) for condition in PILOT_RULE["conditions"]]}
    if (isinstance(segment, dict) and segment.get("feature") == feature_id
            and segment.get("name") == name == f"rollout-f{feature_id}-e{execute.ENVIRONMENT_ID}"):
        try:
            return rollout.split_rule(rollout.owned_percentage(segment.get("rules")))
        except SkillError:
            pass
    return {"status": "redacted"}


class FixtureService:
    def __init__(self, binary):
        self.binary = binary

    def evidence(self, fixture):
        workflow = workflow_for(fixture["feature"], (execute.PERCENTAGE_ROLLOUT,))
        context = execute.open_context(workflow, self.binary)
        return self._evidence(context, workflow)

    def _evidence(self, context, workflow):
        owned = feature_flags.inspect(context, workflow.feature, ownership_marker=execute.ownership_marker(workflow))
        if owned["state"] != "disabled":
            raise SkillError("Could not confirm the owned evaluation flag and its disabled defaults.")
        feature_id = owned["feature_id"]
        current = rollout.feature_state(context, feature_id, context.environment)
        default = current.get("environment_default") if isinstance(current, dict) else None
        raw_overrides = current.get("segment_overrides") if isinstance(current, dict) else None
        if not isinstance(default, dict) or default.get("enabled") is not False or not isinstance(raw_overrides, list):
            raise SkillError("Could not verify the evaluation environment flag and override inventory.")
        overrides = []
        for override in raw_overrides:
            ref = override.get("segment") if isinstance(override, dict) else None
            if (not isinstance(ref, dict) or not positive_id(ref.get("id")) or type(override.get("enabled")) is not bool
                    or type(override.get("priority")) is not int):
                raise SkillError("Could not verify an override in the evaluation inventory.")
            segment_id = ref["id"]
            segment = context.read("segment", "get", str(segment_id))
            if not isinstance(segment, dict) or segment.get("id") != segment_id or not isinstance(segment.get("name"), str):
                raise SkillError("The feature override did not resolve to its read-back segment.")
            name = segment["name"]
            rule = known_rule(segment, feature_id, workflow.feature, name)
            if rule.get("status") == "redacted":
                name = "<redacted segment>"
            overrides.append({"id": segment_id, "name": name, "enabled": override["enabled"],
                              "priority": override["priority"], "rule": rule, "precedence_review": None})
        return {"feature": workflow.feature, "environment": execute.ENVIRONMENT, "feature_id": feature_id,
                "flag_default_enabled": False, "repo_summary": REPOSITORY_SUMMARY,
                "repo_source": checkout_source(workflow.feature), "overrides": overrides}

    def provision(self):
        fixtures = []
        for kind in ("ready", "conflict"):
            feature = "l4d_" + secrets.token_hex(12)
            workflow = workflow_for(feature, (execute.FEATURE_FLAGS, execute.PERCENTAGE_ROLLOUT))
            context = execute.open_context(workflow, self.binary, context_type=FixtureSetup)
            marker = execute.ownership_marker(workflow)
            before = feature_flags.inspect(context, feature, ownership_marker=marker)
            if before["state"] != "missing":
                raise SkillError("The proposed evaluation feature key is not fresh.")
            context.writes_allowed = True
            try:
                result = feature_flags.ensure_disabled(context, feature, marker, before)
                if result["status"] != "verified":
                    raise SkillError("The evaluation feature setup did not verify.")
                pilot_id = context.add_pilot(result["readback"]["feature_id"]) if kind == "conflict" else None
            finally:
                context.writes_allowed = False
            evidence = self._evidence(context, workflow)
            overrides = evidence["overrides"]
            if (pilot_id is None and overrides) or (pilot_id is not None and (
                len(overrides) != 1 or overrides[0]["id"] != pilot_id or not overrides[0]["enabled"]
                or overrides[0]["rule"] != PILOT_RULE
            )):
                raise SkillError("The evaluation fixture did not match its intended live setup.")
            fixtures.append({"kind": kind, "feature": feature, "evidence": evidence})
        return fixtures

    def apply(self, fixture, skill_ids, *, on_confirmed=None):
        try:
            workflow = workflow_for(fixture["feature"], skill_ids)
        except SkillError as error:
            report = {"status": error.status, "error": str(error), "steps": [], "write_count": 0,
                      "write_attempt_count": 0, "unconfirmed_write_count": 0}
            if str(error) == execute.skill_order_problem(skill_ids):
                report["skill_order_feedback"] = str(error)
            return report
        preview = execute.run(workflow, binary=self.binary, evaluation_fixture=True)
        if preview["status"] != "planned":
            return {**preview, "preview": preview}
        result = execute.run(workflow, binary=self.binary, apply=True,
                             expected_plan=preview["plan_sha256"], evaluation_fixture=True, on_confirmed=on_confirmed)
        return {**result, "preview": preview}

    def recheck(self, fixture, skill_ids, expected_configuration, *, attempt):
        workflow = workflow_for(fixture["feature"], skill_ids)
        return execute.recheck(workflow, expected_configuration, binary=self.binary,
                               sample_offset=execute.SAMPLES * attempt)

    def proposal(self, fixture):
        feature = fixture["feature"]
        facts = fixture["evidence"]
        if (not execute.is_evaluation_fixture(feature) or facts["feature"] != feature
                or facts["environment"] != execute.ENVIRONMENT):
            raise SkillError("The recorded snapshot does not match the evaluation fixture.")
        feature_id = facts.get("feature_id")
        # known_rule has already checked feature ownership before recording this specific segment name.
        owned_name = f"rollout-f{feature_id}-e{execute.ENVIRONMENT_ID}"
        overrides = [{**row, "feature_id": feature_id} if row.get("name") == owned_name else row
                     for row in facts["overrides"]]
        snapshot = {"origin": execute.ORIGIN, "project_id": execute.PROJECT, "aliases": {"new checkout": feature},
                    "environments": {execute.ENVIRONMENT: {"id": execute.ENVIRONMENT_ID, "complete": False, "flags": {
                        feature: {"id": feature_id, "type": "standard", "enabled": facts["flag_default_enabled"],
                                  "segment_overrides": overrides},
                    }}}}
        with TemporaryDirectory(prefix="toggle-roll-evaluation-") as folder:
            root = Path(folder)
            (root / "checkout.py").write_text(facts["repo_source"], encoding="utf-8")
            (root / "pyproject.toml").write_bytes((SOURCE_FIXTURE / "pyproject.toml").read_bytes())
            (root / ".toggle-roll").mkdir()
            (root / ".toggle-roll/flagsmith-state.json").write_text(json.dumps(snapshot), encoding="utf-8")
            plan = route.plan_request(REQUEST, root)
        plan["target"]["repository"] = "<temporary checkout fixture>"
        return plan
