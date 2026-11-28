"""Operate an environment-owned percentage rollout using the official CLI."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal, InvalidOperation
import json

from .core import SkillError, VerificationError, plan_hash, require_approval, timed, verification_diagnostic, verification_failure


def percentage(value):
    try:
        percent = Decimal(str(value))
        if not percent.is_finite() or not Decimal(0) <= percent <= Decimal(100):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise SkillError("Rollout percentage must be between 0 and 100.") from None
    return format(percent.normalize(), "f") if percent else "0"


def split_rule(percent):
    return {"type": "ALL", "conditions": [
        {"property": "$.identity.identifier", "operator": "PERCENTAGE_SPLIT", "value": percent}
    ]}


def owned_percentage(rule):
    if not isinstance(rule, dict):
        raise SkillError("The existing segment has no supported percentage rule.")
    conditions = rule.get("conditions") or []
    if rule.get("type") != "ALL" or rule.get("rules") or len(conditions) != 1:
        raise SkillError("The existing segment uses a different rule structure.")
    condition = conditions[0]
    if condition.get("operator") != "PERCENTAGE_SPLIT" or condition.get("property") != "$.identity.identifier":
        raise SkillError("The existing segment does not split on the stable identity identifier.")
    return percentage(condition.get("value"))


def feature_state(context, feature_id, environment):
    return context.read(
        "api", f"api/__future__/environments/{environment.key}/features/{feature_id}/",
        "--method", "GET", environment=environment,
    )


def hides_disabled_flags(context):
    environment = context.read("api", f"api/v1/environments/{context.environment.key}/", "--method", "GET")
    hidden = environment["hide_disabled_flags"]
    if hidden is None:
        project = context.read("api", f"api/v1/projects/{context.project_id}/", "--method", "GET")
        hidden = project["hide_disabled_flags"]
    if not isinstance(hidden, bool):
        raise SkillError("The environment's omitted-flag behavior could not be verified.")
    return hidden


def inspect(context, feature_name, requested, *, observe_only=False):
    feature = context.read("feature", "get", feature_name)
    if feature.get("type") != "standard":
        raise VerificationError("This rollout handles standard flags. Use the experimentation skill for variants.",
                                code="configuration_changed", evidence={"observed_feature_type": feature.get("type")})
    identity = feature["id"]
    label = f"rollout-f{identity}-e{context.environment.id}"
    current = feature_state(context, identity, context.environment)
    default = current["environment_default"]
    overrides = current["segment_overrides"]
    if default["enabled"] is not False:
        raise VerificationError("A disabled fallback is required for this rollout.", code="configuration_changed",
                                evidence={"observed_default_enabled": default["enabled"]})
    identity_overrides = context.read("flag", "list", "--feature", str(identity), "--identities")
    if not isinstance(identity_overrides, list):
        raise SkillError("The identity override list could not be verified for this project.")
    if identity_overrides:
        raise VerificationError("Identity overrides need an explicit audience review before rollout.",
                                code="configuration_changed", evidence={"observed_identity_override_count": len(identity_overrides)})
    candidates = [row for row in context.read("segment", "list", "--include-feature-specific")
                  if row["name"] == label]
    if len(candidates) > 1 or (candidates and candidates[0].get("feature") != identity):
        raise VerificationError("The environment-owned rollout segment name has an unexpected owner.",
                                code="configuration_changed", evidence={"observed_segment_ids": [row["id"] for row in candidates]})
    segment = candidates[0] if candidates else None
    segment_id = segment["id"] if segment else None
    try:
        previous = owned_percentage(segment["rules"]) if segment else None
    except SkillError as error:
        raise VerificationError(str(error), code="configuration_changed", evidence={"observed_segment_id": segment_id}) from None
    if len(overrides) > 1 or any(item["segment"]["id"] != segment_id for item in overrides):
        raise VerificationError("Existing segment overrides need an explicit priority and audience review.",
                                code="configuration_changed",
                                evidence={"observed_override_segment_ids": [item["segment"]["id"] for item in overrides]})
    override = overrides[0] if overrides else None
    changes = []
    if segment is None:
        changes.append("create_feature_specific_segment")
    elif previous != requested:
        if not observe_only:
            raw = context.read("api", f"api/v1/projects/{context.project_id}/segments/{segment_id}/", "--method", "GET")
            if raw.get("metadata") != []:
                raise SkillError("The segment metadata requires a preserving update outside this workflow.")
            for environment in context.environments:
                if environment.id == context.environment.id:
                    continue
                state = feature_state(context, identity, environment)
                if any(item["segment"]["id"] == segment_id for item in state["segment_overrides"]):
                    raise SkillError("Another environment uses this rollout segment. Review both audiences before editing.")
        changes.append("update_segment_rule")
    if not override or not override["enabled"]:
        changes.append("enable_environment_override")
    plan = {
        "skill": "flagsmith-percentage-rollout", "target": context.target(),
        "feature": {"id": identity, "name": feature["name"]},
        "segment": {"id": segment_id, "name": label}, "percentage": requested,
        "before": {"percentage": previous, "override_enabled": override["enabled"] if override else None},
        "changes": changes, "hide_disabled_flags": hides_disabled_flags(context),
    }
    return plan, plan_hash({"plan": plan, "state": current})


def evaluate(context, feature, percent, samples, hidden, *, timings=None, sample_offset=0):
    timings = {} if timings is None else timings

    def check(identity=None):
        args = ("--identity", identity) if identity else ()
        if hidden:
            # Named CLI evaluation exits nonzero for a missing flag. Only use
            # omission as disabled when the effective server setting is verified.
            flags = context.read("evaluate", *args)["flags"]
            if not isinstance(flags, dict):
                raise SkillError("Expected a flag map to verify omitted disabled values.")
            entry = flags.get(feature)
            enabled = False if entry is None else entry.get("enabled")
        else:
            enabled = context.read("evaluate", feature, *args)["enabled"]
        if not isinstance(enabled, bool):
            raise SkillError("The SDK evaluation did not return a Boolean flag state.")
        return enabled

    with timed(timings, "anonymous_evaluation"):
        if check():
            raise VerificationError("The anonymous evaluation no longer serves the disabled fallback.",
                                    code="sdk_evaluation_mismatch", evidence={"anonymous_enabled": True})
    identities = [f"toggle-roll-check-{sample_offset + i}" for i in range(samples)]
    with timed(timings, "signed_in_sampling"), ThreadPoolExecutor(max_workers=4) as pool:
        pending = {pool.submit(check, identity): index for index, identity in enumerate(identities)}
        outcomes = [None] * samples
        try:
            for probe in as_completed(pending):
                outcomes[pending[probe]] = probe.result()
        finally:
            for probe in pending:
                probe.cancel()
    with timed(timings, "repeat_sampling"):
        repeated = [check(identity) for identity in identities[:2]]
    stable = repeated == outcomes[:2]
    on = sum(outcomes)
    numeric = Decimal(percent)
    evidence = {"anonymous_enabled": False, "enabled": on, "disabled": samples - on, "stable": stable,
                "enabled_sample_indices": [index for index, enabled in enumerate(outcomes) if enabled]}
    if sample_offset:
        evidence["sample_offset"] = sample_offset
    if not stable or (numeric == 0 and on != 0) or (numeric == 100 and on != samples):
        raise VerificationError("SDK verification disagreed with the rollout or identity stability.",
                                code="sdk_evaluation_mismatch", evidence=evidence)
    status = "inconclusive" if 0 < numeric < 100 and on in (0, samples) else "verified"
    return status, evidence


def configuration(plan, segment, *, observed=False):
    return {"target": plan["target"], "feature": plan["feature"],
            "segment": {**plan["segment"], "id": segment},
            "percentage": plan["before"]["percentage"] if observed else plan["percentage"],
            "override_enabled": plan["before"]["override_enabled"] if observed else True,
            "hide_disabled_flags": plan["hide_disabled_flags"]}


def verify_saved(context, expected, samples, *, sample_offset=0, initial_plan=None, fingerprint=None):
    timings = {}
    plan = initial_plan
    readback = None
    segment = expected["segment"]["id"]
    try:
        with timed(timings, "configuration_readback"):
            after, observed_fingerprint = inspect(context, expected["feature"]["name"], expected["percentage"], observe_only=True)
            plan = plan or after
            fingerprint = fingerprint or observed_fingerprint
            observed = configuration(after, after["segment"]["id"], observed=True)
            if observed != expected or after["changes"]:
                raise VerificationError("Readback did not match the expected rollout configuration.", code="configuration_changed",
                                        evidence={"expected": expected, "observed": observed})
            readback = {"segment_id": segment, **after["before"]}
        status, verification = evaluate(context, expected["feature"]["name"], expected["percentage"], samples,
                                        expected["hide_disabled_flags"], timings=timings, sample_offset=sample_offset)
    except SkillError as error:
        diagnostic = verification_failure(error, next(reversed(timings)), timings)
        fields = {"error": str(error), "recovery": "Inspect current state and generate a fresh plan before retrying."}
        status = error.status
    else:
        phase = "signed_in_sampling" if status == "inconclusive" else "repeat_sampling"
        code = "one_sided_sample" if status == "inconclusive" else "verified"
        diagnostic = verification_diagnostic("incomplete" if status == "inconclusive" else "verified",
                                             code, phase, timings, verification)
        fields = {"verification": verification}
    if readback is not None:
        fields.update(readback=readback, rollback={"segment_id": segment, **plan["before"]})
    return context.result("flagsmith-percentage-rollout", status, plan=plan, plan_sha256=fingerprint,
                          expected_configuration=expected, verification_diagnostic=diagnostic, **fields)


def run(context, args):
    requested = percentage(args.percent)
    plan, fingerprint = inspect(context, args.feature, requested)
    skill = plan["skill"]
    if args.mode == "plan":
        status = "approval_required" if context.classification in {"production", "protected"} and plan["changes"] else "planned"
        return context.result(skill, status, plan=plan, plan_sha256=fingerprint)
    try:
        if plan["changes"]:
            require_approval(context.classification, fingerprint, args.approval_file)
            if args.expected_plan != fingerprint:
                raise SkillError("Read and review a fresh plan. The expected digest is missing or stale.")
        segment = plan["segment"]["id"]
        feature = str(plan["feature"]["id"])
        rules = json.dumps(split_rule(requested), separators=(",", ":"))
        if "create_feature_specific_segment" in plan["changes"]:
            segment = context.command("segment", "create", plan["segment"]["name"],
                                      "--feature", feature, "--rules", rules)["id"]
        elif "update_segment_rule" in plan["changes"]:
            context.command("segment", "update", str(segment), "--rules", rules)
        if "enable_environment_override" in plan["changes"]:
            context.command("flag", "update", feature, "--segment", str(segment), "--enable", "--yes")
    except SkillError as error:
        return context.result(skill, error.status, plan=plan, plan_sha256=fingerprint,
                              error=str(error), recovery="Inspect current state and generate a fresh plan before retrying.")
    expected = configuration(plan, segment)
    written = getattr(args, "on_configuration_written", None)
    if written is not None:
        written(expected)
    return verify_saved(context, expected, args.samples, initial_plan=plan, fingerprint=fingerprint)
