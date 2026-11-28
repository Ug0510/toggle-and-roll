---
name: flagsmith-remote-configuration
description: Update a Flagsmith remote configuration value with the application's expected type and fallback. Use for configurable limits, copy, modes, booleans, and validated JSON settings.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Remote configuration

Read the consuming code and tests. Identify the flag name, expected type or JSON schema, allowed values, and fallback for missing, malformed, disabled, or failed evaluation. Keep credentials out of remote configuration and its evidence.

## Plan and apply

Run `toggle-roll preflight --origin "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT" --environment-class test` for a test environment. Supply the real classification and honor the returned classification. Use the host-scoped CLI management key in protected environment settings. Pin origin, numeric feature and project IDs, and the exact environment key. Ensure SDK evaluation uses this same environment. A host-scoped SDK key can override `--environment`.

1. Snapshot the affected scope's typed state with `flagsmith api "api/__future__/environments/$ENVIRONMENT_KEY/features/$FLAG_ID/"`, using the requested origin. Review enabled state, current value and overrides. Include the before-state, requested type and value, and rollback in the plan. Obtain explicit human approval before a protected write.
2. Validate the value and consumer constraints before changing it. The invocation contract carries it as `value_spec` with `type` and `value`. Run `flagsmith flag update "$FLAG_ID" --project "$PROJECT_ID" --environment "$ENVIRONMENT_KEY" --value "$VALUE" --type string --yes` with `--api-url "$ORIGIN" --no-input`. Select `string`, `integer`, or `boolean` explicitly. For structured config, validate the JSON against the consumer contract, encode it as a string, and decode it at the consumer. Keep enabled state independent unless the task asks to change it. Skip the write if typed readback already matches.
3. Re-read the typed state and use `flagsmith evaluate "$FLAG" --environment "$ENVIRONMENT_KEY" --json` against the same origin. Compare the runtime value and type. For JSON compare decoded data. Test the actual consumer's valid, malformed and missing branches. Distinguish those application checks from CLI and SDK evidence.

If there is an ambiguous failure, read back before retrying. Roll back only the affected value after verifying that current state still matches the intended applied state. A previously unset value requires an explicit Management PATCH with `{"environment_default":{"value":null}}` through `flagsmith api "$PATH" -X PATCH --input -`. Preserve the rest of the state. Return `planned`, `approval_required`, `verified`, or `failed` with target, typed change with sensitive values redacted, and verification and recovery. [CLI flag update](https://flagsmith.github.io/flagsmith-cli/flag/update/) · [Typed update API](https://docs.flagsmith.com/managing-flags/updating-flags)
