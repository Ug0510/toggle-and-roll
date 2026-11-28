#!/usr/bin/env python3
"""Read a repository and plan an ordered sequence of Toggle & Roll skills."""

import argparse
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
from evidence import inspect_repository, key_label


DEFAULT_CATALOG = Path(__file__).resolve().parents[4] / "layer1" / "skills"
PREFIX = "flagsmith-"
PATTERNS = {
    "project-discovery": r"\b(?:inventory|map)\b[^.!?]*\b(?:flagsmith|flag providers?|feature flags?)\b",
    "sdk-integration": r"\b(?:integrate|wire|reconnect|install|set up)\b[^.!?]*\b(?:flagsmith|(?:python|node|browser) sdk)\b",
    "feature-flags": r"\b(?:create|add|enable|disable|toggle)\b[^.!?]*\b(?:feature flag|boolean gate|flag named)\b",
    "remote-configuration": r"\b(?:remote configuration|remote config|remotely managed|remote value)\b",
    "segmentation": r"\b(?:segmented audience|trusted (?:account )?trait|account tier)\b",
    "percentage-rollout": r"\broll[ -]+out\b|\b(?:plan|start|set|increase|decrease|change|verify)\b[^.!?]*\brollout\b",
    "ab-experimentation": r"\ba/b (?:test|experiment)\b|\bcompare\b[^.!?]*\b(?:variants|conversion)\b",
    "safe-rollback": r"\b(?:roll back|restore|rollback)\b[^.!?]*\b(?:flag|known.good|exact state)\b",
    "flag-cleanup": r"\b(?:archive|retire|delete)\b[^.!?]*\bflag\b|\bflag\b[^.!?]*\bobsolete\b",
    "migration": r"\b(?:migrate|transfer|migration)\b[^.!?]*\b(?:flagsmith|flag provider|feature flags)\b",
    "security-audit": r"\b(?:audit|report)\b[^.!?]*\b(?:flagsmith integration|management keys|credentials)\b",
    "environment-management": r"\b(?:create|rename|update)\b[^.!?]*\bflagsmith\b[^.!?]*\benvironment\b",
}
RATE = r"\d+(?:\.\d+)?\s*(?:%|percent\b)"
ENVIRONMENT = re.compile(r'\b(?:in|on|for)\s+(?:the\s+)?(?:["“]([^"”]+)["”]|(staging|development|test|production)\b)', re.I)
ROLLOUT_FEATURE = re.compile(rf"\broll[ -]+out\s+(?:the\s+)?(.+?)(?=\s+to\s+{RATE}|\s+in\s+|[.!?]?$)", re.I)
VALUE_CHANGE = re.compile(
    r"\b(?:set|change|update|raise|lower|increase|reduce|adjust)\s+(?:the\s+)?(?P<feature>[^,.!?]+?)\s+to\s+"
    r'''(?P<value>-?\d+|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|“[^”]*”|‘[^’]*’)'''
    r"(?=\s*(?:\b(?:in|on|for)\s|[.!?]?$))", re.I,
)
AUDIENCE = (
    r"(?P<audience>[a-z][\w-]*(?:\s+[a-z][\w-]*){0,2}?)\s+"
    r"(?:audiences?|cohorts?|users?|customers?|accounts?|staff|employees?|testers?|members?|teams?|tiers?|program)\b"
    r"|VIPs\b"
)
AUDIENCE_TARGET = re.compile(
    r"\b(?:show|limit|restrict|target|enable|serve|roll[ -]+out)\s+(?:the\s+)?(?P<feature>[^,.!?]+?)\s+"
    rf"(?:(?:only|exclusively)\s+)?(?:to|for)\s+(?:only\s+)?(?:the\s+)?(?:{AUDIENCE})", re.I,
)
RATE_AUDIENCE = re.compile(rf"{RATE}\s+(?:of|for)\s+(?:the\s+)?(?:{AUDIENCE})", re.I)
KNOWN_ENVIRONMENTS = {"development", "test", "staging", "production"}


def load_catalog(directory):
    entries = {}
    for action in PATTERNS:
        skill_id = PREFIX + action
        path = directory / skill_id
        manifest = json.loads((path / "skill.json").read_text(encoding="utf-8"))
        with (path / "SKILL.md").open(encoding="utf-8") as file:
            if file.readline().strip() != "---":
                raise ValueError(f"{skill_id} is missing skill frontmatter.")
            header = []
            for line in file:
                if line.strip() == "---":
                    break
                header.append(line)
        description = next((line.partition(":")[2].strip() for line in header
                            if line.startswith("description:")), "")
        if not description or manifest["id"] != skill_id:
            raise ValueError(f"{skill_id} has an invalid skill contract.")
        entries[action] = {"id": skill_id, "description": description, "manifest": manifest}
    return entries


def requested_value(token):
    if token[0] in "\"'“‘":
        value = re.sub(r'''\\(['"\\])''', r"\1", token[1:-1])
        return {"type": "string", "value": value}
    return {"type": "integer", "value": int(token)}


def environment_mentions(request):
    names = []
    for match in ENVIRONMENT.finditer(request):
        names.append(match[1] or match[2])
        alternative = re.match(r"\s+(?:and|or)\s+(staging|development|test|production)\b", request[match.end():], re.I)
        if alternative:
            names.append(alternative[1])
    return list(dict.fromkeys(names))


def interpret(request):
    setting = VALUE_CHANGE.search(request)
    # A quoted value can itself mention an environment or another skill.
    wording = request[:setting.start("value")] + request[setting.end("value"):] if setting else request
    matches = [(match.start(), action) for action, pattern in PATTERNS.items()
               if (match := re.search(pattern, wording, re.I))]
    actions = [action for _, action in sorted(matches)]
    explicit_config = "remote-configuration" in actions or bool(re.search(r"\bflagsmith\b", wording, re.I))
    environments = environment_mentions(wording)
    rate = re.search(rf"(?<![\d.\-])({RATE})", wording, re.I)
    targeting = AUDIENCE_TARGET.search(wording)
    match = targeting or (RATE_AUDIENCE.search(wording) if "percentage-rollout" in actions else None)
    audience = key_label(match["audience"] or "VIP") if match else None
    if audience in {"all", "all signed in", "signed in", "eligible"}:
        audience = None
    if audience:
        if targeting and not rate and "percentage-rollout" in actions:
            actions.remove("percentage-rollout")
        if "segmentation" not in actions:
            actions.append("segmentation")
    if "percentage-rollout" in actions:
        feature = ROLLOUT_FEATURE.search(wording)
        feature = feature[1] if feature else None
        setting = None
    elif audience and targeting:
        feature = targeting["feature"]
    else:
        feature = setting["feature"] if setting else None
    if setting and "remote-configuration" not in actions:
        actions.append("remote-configuration")
    if re.match(r"\s*(?:please\s+)?(?:do not|don't|never)\b", wording, re.I):
        actions = []
    return {
        "actions": actions,
        "environment": environments[0] if len(environments) == 1 else None,
        "ambiguous_environment": len(environments) > 1,
        "feature": ENVIRONMENT.sub("", feature).strip(" `\"'") if feature else None,
        "percentage": re.sub(r"\s*(?:%|percent)$", "", rate[1], flags=re.I) if rate else None,
        "requested_value": requested_value(setting["value"]) if setting else None,
        "explicit_config": explicit_config,
        "audience": audience,
    }


def text_field(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def rate_field(value):
    try:
        rate = Decimal(str(value))
        if rate.is_finite() and 0 <= rate <= 100:
            return str(rate)
    except InvalidOperation:
        pass
    return None


def add_missing(plan, fact, question):
    if not any(item["fact"] == fact for item in plan["missing_facts"]):
        plan["missing_facts"].append({"fact": fact, "question": question})
    plan["status"] = "needs_clarification"


def preserve_confirmed(plan, facts, names):
    confirmed = {name: facts[name]["evidence"] for name in names if facts[name]["state"] == "satisfied"}
    if confirmed:
        plan.setdefault("confirmed_evidence", {}).update(confirmed)


def add_step(plan, entries, action, reason, evidence, checks=()):
    entry = entries[action]
    if not any(step["skill_id"] == entry["id"] for step in plan["steps"]):
        plan["steps"].append({
            "skill_id": entry["id"], "reason": reason, "evidence": evidence,
            "verification": [*checks, *entry["manifest"]["completion_criteria"]],
        })


def skip(plan, actions, action, reason, evidence):
    if action not in actions:
        plan["skipped"].append({"skill_id": PREFIX + action, "reason": reason, "evidence": evidence})


def inspect_guide(catalog, plan, action, pattern, observation):
    skill_id = PREFIX + action
    guide = (catalog / skill_id / "SKILL.md").read_text(encoding="utf-8")
    plan["loaded_instructions"].append(skill_id)
    for line_number, line in enumerate(guide.splitlines(), 1):
        if re.search(pattern, line, re.I):
            return {"source": f"{skill_id}/SKILL.md:{line_number}", "observation": observation}
    raise ValueError(f"The current {skill_id} instructions do not establish the planned workflow.")


def rollout_plan(plan, entries, catalog, actions, facts):
    if "environment" not in facts["scope"] or not {"origin", "project_id"} <= facts["scope"].keys():
        add_missing(plan, "flagsmith_scope", "What Flagsmith origin, project ID and exact environment match the target?")
    if not facts["feature"]:
        add_missing(plan, "feature", "What exact Flagsmith key controls the requested feature?")
    questions = {
        "sdk": "Which application entry point evaluates this flag through the Flagsmith SDK?",
        "identity": "Which stable signed-in account ID reaches Flagsmith at the evaluation site?",
        "gate": "Which application branch uses this flag, and what happens with a disabled or unavailable result?",
        "flag": "Is this standard flag present and default-disabled in the exact environment, or absent from a complete inventory?",
    }
    for fact, question in questions.items():
        if facts[fact]["state"] == "unknown":
            add_missing(plan, fact, question)
    if facts["flag"]["state"] == "enabled":
        add_missing(plan, "flag", "The recorded default is enabled. Which disabled fallback should the rollout use?")
    if "segmentation" in actions:
        add_missing(plan, "audience_design", "Is the percentage split for all signed-in users or a separate trait-defined audience?")
    if "sdk-integration" in actions and facts["sdk"]["state"] == facts["identity"]["state"] == "satisfied":
        add_missing(plan, "sdk_change", "Which SDK change is needed beyond the existing stable evaluation path?")
    if "feature-flags" in actions and facts["flag"]["state"] == "disabled" and facts["gate"]["state"] == "satisfied":
        add_missing(plan, "flag_change", "Which flag change is needed beyond the existing disabled flag and application gate?")
    if facts["overrides"].get("invalid"):
        add_missing(plan, "override_inventory", "Can you refresh the segment and identity override inventory for this flag?")
    if plan["missing_facts"]:
        preserve_confirmed(plan, facts, ("sdk", "identity", "gate"))
        return

    if facts["overrides"]["competing"]:
        hold_plan(plan, catalog, facts)
        return
    skip(plan, actions, "project-discovery", "Repository and target evidence already identify the rollout path.", facts["repository"])
    if facts["sdk"]["state"] == "missing" or facts["identity"]["state"] == "missing":
        add_step(plan, entries, "sdk-integration", "Establish the SDK evaluation path and stable identity before rollout.",
                 facts["sdk"]["evidence"] + facts["identity"]["evidence"])
    else:
        skip(plan, actions, "sdk-integration", "The SDK already evaluates the flag with stable signed-in IDs.",
             facts["sdk"]["evidence"] + facts["identity"]["evidence"])

    if facts["flag"]["state"] == "missing" or facts["gate"]["state"] == "missing":
        guide = inspect_guide(catalog, plan, "feature-flags", r"Keep creation disabled",
                              "Feature Flags covers project-wide creation with a disabled default.")
        reason = ("Create the missing standard flag with a disabled default."
                  if facts["flag"]["state"] == "missing" else "Connect the missing application gate to the existing disabled flag.")
        add_step(plan, entries, "feature-flags", reason,
                 [*facts["flag"]["evidence"], *facts["gate"]["evidence"], guide])
    else:
        skip(plan, actions, "feature-flags", "The existing application gate and disabled flag satisfy this prerequisite.",
             facts["flag"]["evidence"] + facts["gate"]["evidence"])

    guide = inspect_guide(catalog, plan, "percentage-rollout", r"PERCENTAGE_SPLIT",
                          "Percentage Rollout owns the feature-specific stable-identity segment and environment override.")
    add_step(plan, entries, "percentage-rollout",
             f"Plan a {plan['target']['percentage']}% rollout of {facts['feature']} in {plan['target']['environment']}.",
             [*facts["flag"]["evidence"], *facts["identity"]["evidence"], guide],
             ("Recheck the exact environment and any competing overrides before applying the reviewed plan.",
              "Treat an inconclusive sample as incomplete verification."))
    skip(plan, actions, "segmentation", "Percentage Rollout owns its segment. The request has no separate trait audience.", [guide])


def hold_plan(plan, catalog, facts):
    """Know where not to touch: an unreviewed rule already serves this flag, so recommend Hold instead of a rollout."""
    guide = inspect_guide(catalog, plan, "percentage-rollout", r"competing segments",
                          "Percentage Rollout requires an owner precedence review before changing an audience that other overrides already serve.")
    competing = facts["overrides"]["competing"]
    rows = [row for row in competing if row.get("id") is not None]
    names = ", ".join(f"override {row['id']} ({row.get('name') or 'unnamed'})" if row.get("id") is not None
                      else f"{row['count']} identity override(s)" for row in competing)
    plan["status"] = "hold_recommended"
    plan["hold"] = {
        "reason_code": "override_precedence",
        "override_ids": [row["id"] for row in rows],
        "reason": f"Hold: {names} already serves {facts['feature']} in {plan['target']['environment']}. "
                  "A new percentage rollout would compete with it, and no precedence review is recorded.",
        "evidence": [*facts["overrides"]["evidence"], *facts["flag"]["evidence"], guide],
        "question": "Which audience should take priority, and should the existing rule stay, change order, or be retired before this rollout?",
    }


def audience_trait(facts, audience):
    matching = [trait for trait in facts["traits"].values()
                if trait["value_type"] == "boolean" and audience in trait["labels"]]
    return matching[0] if len(matching) == 1 else None


def scoped_plan(plan, entries, catalog, actions, facts, action, *, value_spec, audience):
    config = action == "remote-configuration"
    scope = facts["scope"]
    if "environment" not in scope:
        add_missing(plan, "environment", "Which exact Flagsmith environment should receive this change?")
    if not {"origin", "project_id"} <= scope.keys():
        add_missing(plan, "flagsmith_scope", "What Flagsmith origin and project ID match the target?")

    evidence = facts["config"] if config else audience_trait(facts, audience)
    if config:
        if not evidence["key"]:
            add_missing(plan, "config", "Which Flagsmith configuration key does the application consume?")
        elif evidence["state"] != "satisfied" or evidence["value_type"] not in {None, value_spec["type"]}:
            add_missing(plan, "value_spec", "What value matches the setting's existing type contract?")
        else:
            plan["target"]["value_spec"] = value_spec
    elif evidence is None:
        add_missing(plan, "trait", f"Which trusted Flagsmith trait and value identify the {audience} audience for this flag?")

    if "environment" in scope and facts["flag"]["state"] not in {"disabled", "enabled"}:
        add_missing(plan, "flag", "What is the existing flag state in the exact target environment?")
    if not config and facts["flag"]["state"] == "enabled":
        add_missing(plan, "flag", "The recorded default is enabled. Can the plan use a disabled fallback outside the audience?")
    if plan["missing_facts"]:
        preserve_confirmed(plan, facts, ("config",) if config else ("sdk", "identity", "gate"))
        if not config and evidence:
            plan.setdefault("confirmed_evidence", {})["trait"] = evidence["evidence"]
        return

    if config:
        value_type = value_spec["type"]
        reason = f"Set the existing Flagsmith setting to the requested {value_type} value."
        checks = (f"Check the app receives the requested {value_type} and preserves its fallback for invalid or unavailable values.",)
        if evidence["value_type"] is None:
            checks = (f"Confirm the existing consumer accepts a {value_type} before changing the setting.", *checks)
        guide = inspect_guide(catalog, plan, action, r"Keep enabled state independent",
                              "The typed setting change preserves the existing flag's enabled state.")
    else:
        plan["target"]["segment"] = f"{facts['feature']}-{audience.replace(' ', '-')}"
        plan["target"]["rule"] = {"trait": evidence["key"], "equals": True}
        reason = f"Target the existing flag to the {audience} audience using its trusted account trait."
        checks = ("Verify the scoped trait rule and override, then check matching, nonmatching, and anonymous behavior.",)
        guide = inspect_guide(catalog, plan, action, r"Identity overrides take priority",
                              "The scoped trait plan must account for existing overrides and precedence.")
    add_step(plan, entries, action, reason, [*evidence["evidence"], *facts["flag"]["evidence"], guide], checks)
    skip(plan, actions, "sdk-integration", "The application already uses the relevant Flagsmith SDK path.", evidence["evidence"])
    skip(plan, actions, "feature-flags", "The target flag already exists.", facts["flag"]["evidence"])


def plan_request(request, repository, catalog=DEFAULT_CATALOG, intent=None):
    entries = load_catalog(catalog)
    inferred = interpret(request)
    interpreted = {**inferred, **(intent or {})}
    actions = interpreted["actions"]
    if not isinstance(actions, list) or not all(isinstance(action, str) and action.removeprefix(PREFIX) in entries
                                                 for action in actions):
        raise ValueError("Intent actions must be an ordered list of Layer 1 skill IDs.")
    actions = [action.removeprefix(PREFIX) for action in actions]
    inputs = interpreted.get("inputs", {})
    if not isinstance(inputs, dict):
        raise ValueError("Intent inputs must be an object.")
    root = repository.resolve(strict=True)
    if not root.is_dir() or not request.strip():
        raise ValueError("Provide a target repository directory and a nonempty request.")
    plan = {"schema_version": 1, "status": "planned", "read_only": True, "request": request,
            "target": {"repository": str(root)}, "steps": [], "skipped": [],
            "missing_facts": [], "loaded_instructions": []}
    if not actions:
        plan["status"] = "unrelated"
        return plan

    environment = text_field(interpreted.get("environment") or inputs.get("environment"))
    if inferred["ambiguous_environment"]:
        add_missing(plan, "environment", "The request names multiple environments. Which exact target should receive the change?")
        environment = None
    elif inferred["environment"] and environment != inferred["environment"]:
        add_missing(plan, "environment", "The request and supplied intent name different environments. Which target is correct?")
        environment = None
    feature = text_field(interpreted.get("feature") or inputs.get("feature"))
    raw_rate = interpreted.get("percentage")
    percentage = rate_field(inputs.get("percentage") if raw_rate is None else raw_rate)
    environment_class = text_field(inputs.get("environment_class"))
    if environment and environment.lower() in KNOWN_ENVIRONMENTS:
        environment_class = environment.lower()
    elif environment_class not in KNOWN_ENVIRONMENTS | {"protected"}:
        environment_class = None
    plan["target"].update({key: value for key, value in {
        "environment": environment, "environment_class": environment_class, "percentage": percentage,
    }.items() if value is not None})
    if "percentage-rollout" in actions:
        if not environment:
            add_missing(plan, "environment", "Which exact Flagsmith environment should receive the rollout?")
        elif not environment_class:
            add_missing(plan, "environment_class", "How is the named target classified for rollout approval?")
        if percentage is None:
            add_missing(plan, "percentage", "What rollout percentage between 0 and 100 should the plan use?")
        if inferred["percentage"] and percentage and Decimal(percentage) != Decimal(inferred["percentage"]):
            add_missing(plan, "percentage", "The request and supplied intent give different percentages. Which value is correct?")
            plan["target"].pop("percentage", None)
        if plan["missing_facts"]:
            return plan

    facts = inspect_repository(root, feature, environment)
    value_spec = interpreted["requested_value"]
    if (actions == ["remote-configuration"] and value_spec and value_spec["type"] == "string"
            and not inferred["explicit_config"] and not (intent and "actions" in intent)
            and not facts["feature"]):
        plan.update(status="unrelated", missing_facts=[])
        return plan
    manifest_inputs = [entries[action]["manifest"]["inputs"] for action in actions]
    if environment or any(spec.get("origin", {}).get("required") for spec in manifest_inputs):
        plan["target"].update(facts["scope"])
    if facts["feature"] and any("feature" in spec for spec in manifest_inputs):
        plan["target"]["feature"] = facts["feature"]

    available = {**inputs, **facts["scope"], "repository_root": str(root),
                 "feature": facts["feature"] or feature, "environment": environment,
                 "environment_class": environment_class, "percentage": percentage}
    bundled = {"percentage-rollout", "project-discovery", "sdk-integration", "feature-flags", "segmentation"}
    for action in dict.fromkeys(actions):
        if action == "percentage-rollout":
            rollout_plan(plan, entries, catalog, actions, facts)
            if plan.get("hold"):
                plan["steps"].clear()
                plan["skipped"].clear()
                return plan
        elif (action == "remote-configuration" and value_spec is not None
              or action == "segmentation" and interpreted["audience"] and "percentage-rollout" not in actions):
            scoped_plan(plan, entries, catalog, actions, facts, action,
                        value_spec=value_spec, audience=interpreted["audience"])
        elif "percentage-rollout" in actions and action in bundled and action != "project-discovery":
            continue
        else:
            entry = entries[action]
            for key, spec in entry["manifest"]["inputs"].items():
                if spec["required"] and available.get(key) in (None, ""):
                    add_missing(plan, key, f"What {key.replace('_', ' ')} should {entry['id']} use?")
            if not plan["missing_facts"]:
                add_step(plan, entries, action, entry["description"], facts["repository"])
    if plan["missing_facts"]:
        plan["steps"] = []
        plan["skipped"] = []
    return plan


def render_markdown(plan):
    lines = ["# Toggle & Roll plan", "", f"Status **{plan['status']}** · Read-only", ""]
    target = plan["target"]
    lines.append(f"Repository · {target['repository']}")
    if "environment" in target:
        lines.append(f"Environment · {target['environment']}")
    if "origin" in target and "project_id" in target:
        lines.append(f"Flagsmith · {target['origin']} · project {target['project_id']}")
    if "feature" in target:
        lines.append(f"Feature · {target['feature']}")
    if "percentage" in target:
        lines.append(f"Rollout · {target['percentage']}%")
    if "value_spec" in target:
        lines.append(f"Requested value · {json.dumps(target['value_spec']['value'], ensure_ascii=False)}")
    lines.append("")
    for index, step in enumerate(plan["steps"], 1):
        lines.extend([f"{index}. **{step['skill_id']}**. {step['reason']}"])
        lines.extend(f"   - Evidence · {item['observation']} ({item['source']})" for item in step["evidence"])
        lines.extend(f"   - Verify · {check}" for check in step["verification"])
    if plan.get("hold"):
        hold = plan["hold"]
        lines.extend(["## Hold recommended", "", hold["reason"]])
        lines.extend(f"- Evidence · {item['observation']} ({item['source']})" for item in hold["evidence"])
        lines.extend(["", f"Ask the owner · {hold['question']}", ""])
    for heading, rows in (("Skipped", plan["skipped"]), ("Missing facts", plan["missing_facts"])):
        if rows:
            lines.extend(["", f"## {heading}", ""])
            for row in rows:
                if "skill_id" in row:
                    lines.append(f"- **{row['skill_id']}**. {row['reason']}")
                    lines.extend(f"  - {item['observation']} ({item['source']})" for item in row["evidence"])
                else:
                    lines.append(f"- **{row['fact']}**. {row['question']}")
    if plan["status"] == "unrelated":
        lines.append("No Layer 1 skill applies to this request.")
    if plan.get("confirmed_evidence"):
        lines.extend(["", "## Confirmed evidence", ""])
        for fact, evidence in plan["confirmed_evidence"].items():
            lines.extend(f"- {fact} · {item['observation']} ({item['source']})" for item in evidence)
    if plan["loaded_instructions"]:
        lines.extend(["", "Instructions read · " + ", ".join(plan["loaded_instructions"])])
    return "\n".join(lines).rstrip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request")
    parser.add_argument("--repository", type=Path)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--intent", type=Path)
    parser.add_argument("--format", choices=("json", "markdown", "both"), default="both")
    parser.add_argument("--describe", action="store_true", help="Print the skill descriptions and manifests.")
    args = parser.parse_args()
    try:
        if args.describe:
            print(json.dumps(list(load_catalog(args.catalog).values()), indent=2))
            return 0
        if args.request is None or args.repository is None:
            parser.error("--request and --repository are required for planning")
        intent = json.loads(args.intent.read_text(encoding="utf-8")) if args.intent else None
        if args.intent and not isinstance(intent, dict):
            raise ValueError("Intent must be an object.")
        plan = plan_request(args.request, args.repository, args.catalog, intent)
    except (OSError, TypeError, ValueError, KeyError) as error:
        parser.error(str(error))
    if args.format in {"markdown", "both"}:
        print(render_markdown(plan))
    if args.format in {"json", "both"}:
        encoded = json.dumps(plan, indent=2)
        fence = "```"
        print(f"\n{fence}json\n{encoded}\n{fence}" if args.format == "both" else encoded)
    return 2 if plan["status"] in {"needs_clarification", "hold_recommended"} else 0


if __name__ == "__main__":
    sys.exit(main())
