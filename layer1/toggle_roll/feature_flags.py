"""Prepare a standard flag with a disabled default using the official CLI."""

from .core import AmbiguousCommandOutcome, SkillError, plan_hash, require_approval
from .rollout import feature_state


SKILL = "flagsmith-feature-flags"


def inspect(context, feature, *, ownership_marker=None):
    if not isinstance(feature, str) or not feature or feature != feature.strip() or feature.startswith("-"):
        raise SkillError("Provide an exact feature name.")

    inventory = context.read("feature", "list", "--include-archived")
    if not isinstance(inventory, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"]
        or type(row.get("id")) is not int or row["id"] < 1
        for row in inventory
    ):
        raise SkillError("Could not verify the project-wide feature inventory.")
    matches = [row for row in inventory if row["name"].casefold() == feature.casefold()]
    if not matches:
        return {"feature": feature, "state": "missing", "feature_id": None}
    if len(matches) != 1 or matches[0]["name"] != feature:
        raise SkillError("The feature name has a spelling or case collision in the project inventory.")

    entry = matches[0]
    feature_id = entry["id"]
    if entry.get("type") != "standard" or entry.get("enabled") is not False:
        raise SkillError("The project feature must be a standard flag disabled by default.")
    details = context.read("api", f"api/v1/projects/{context.project_id}/features/{feature_id}/", "--method", "GET")
    if (not isinstance(details, dict) or type(details.get("id")) is not int or details["id"] != feature_id
            or details.get("name") != feature or type(details.get("project")) is not int
            or details["project"] != context.project_id or details.get("type") != "STANDARD"
            or details.get("default_enabled") is not False or details.get("is_archived") is not False):
        raise SkillError("Could not verify an active, standard project feature disabled by default.")
    if ownership_marker is not None and (
        entry.get("description") != ownership_marker or details.get("description") != ownership_marker
    ):
        raise SkillError("The existing feature does not have the expected ownership marker.")

    state = feature_state(context, feature_id, context.environment)
    default = state.get("environment_default") if isinstance(state, dict) else None
    if not isinstance(default, dict) or default.get("enabled") is not False:
        raise SkillError("Could not verify the disabled default in the selected environment.")
    return {"feature": feature, "state": "disabled", "feature_id": feature_id}


def ensure_disabled(context, feature, ownership_marker, expected_state, approval_file=None):
    if not isinstance(ownership_marker, str) or not ownership_marker.strip():
        raise SkillError("A stable ownership marker is required for feature creation.")
    before = inspect(context, feature, ownership_marker=ownership_marker)
    if before != expected_state:
        raise SkillError("The feature state changed since planning. Review a fresh plan before writing.")
    if before["state"] == "disabled":
        return context.result(SKILL, "verified", readback=before, writes=0, recovery=None)

    command = ("feature", "create", feature, "--description", ownership_marker)
    fingerprint = plan_hash({"skill": SKILL, "target": context.target(), "before": before, "command": command})
    require_approval(context.classification, fingerprint, approval_file)
    try:
        created = context.command(*command)
    except AmbiguousCommandOutcome:
        created = None

    after = inspect(context, feature, ownership_marker=ownership_marker)
    new_id = created.get("id") if isinstance(created, dict) else None
    known_id = type(new_id) is int and new_id > 0
    if after["state"] != "disabled" or (known_id and after["feature_id"] != new_id):
        raise SkillError("Could not confirm that the created feature matches the read-back flag ID and disabled defaults.")
    recovery = None if known_id else "confirmed_after_ambiguous_create"
    return context.result(SKILL, "verified", readback=after, writes=1, recovery=recovery)
