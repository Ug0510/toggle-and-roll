---
name: flagsmith-feature-flags
description: Create a disabled Flagsmith feature gate, change its enabled state in one environment, and verify the application's fallback. Use for boolean release gates, kill switches, and simple feature toggles.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Feature flags

Find the existing feature call, SDK, and fallback in the application. Resolve the requested default and expected behavior when the flag is missing or the SDK fails. Keep an established fallback unless the task changes it.

## Scope and plan

Run `toggle-roll preflight --origin "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT" --environment-class test` for a test environment. Supply the real classification for other targets and use the returned classification. Use Flagsmith CLI v2 and its host-scoped management key from protected environment settings. Pin the numeric project and the client environment key returned by `flagsmith environment list --project "$PROJECT_ID" --json`. Keep target keys out of evidence. A host-scoped SDK key overrides `--environment` in CLI evaluation, so clear a stale scoped SDK key or use the correct one before verifying.

Read `flagsmith feature list --include-archived --json` and resolve the exact name to one feature. For an existing feature, read `flagsmith flag get "$FLAG_ID" --json` in the selected environment and check overrides and experiment ownership. A default change leaves overrides in place. Include project-wide feature creation in the plan, including the disabled default on other environments. Obtain the human operator's explicit approval for the exact plan before a protected write. Re-read before applying a previously reviewed plan.

## Apply and verify

1. If absent, run `flagsmith feature create "$FLAG" --project "$PROJECT_ID" --json`. Keep creation disabled by omitting `--enabled`. Preserve the returned feature ID and re-read the exact name after an ambiguous result.
2. When the default differs from the requested state, use `flagsmith flag update "$FLAG_ID" --project "$PROJECT_ID" --environment "$ENVIRONMENT_KEY" --enable --yes`, or `--disable`. Supply the resolved origin and `--no-input` with CLI calls. Use `--yes` after scope and authorization have been resolved.
3. Read the flag back, run `flagsmith evaluate "$FLAG" --environment "$ENVIRONMENT_KEY" --json`, and check the app path and fallback with its existing tests. A disabled flag can be absent from SDK output when the environment hides disabled flags. Check management state and the real app fallback in that case.

For rollback, compare the current default to the state applied by this operation. Restore only its previous enabled state and verify it. Retain a newly created disabled definition for review. Return `planned`, `approval_required`, `verified`, or `failed` with target, prior and resulting state, application checks, and any verification limit. [Official CLI reference](https://flagsmith.github.io/flagsmith-cli/flag/update/) · [Basic flag management](https://docs.flagsmith.com/managing-flags/core-management)
