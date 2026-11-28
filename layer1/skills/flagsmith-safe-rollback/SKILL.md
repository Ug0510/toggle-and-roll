---
name: flagsmith-safe-rollback
description: Restore a reviewed known-good Flagsmith state after a flag, remote configuration, or targeting change. Use when rollback must preserve concurrent or unrelated changes and verify recovered behavior.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Safe rollback

Run `toggle-roll preflight --origin "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT" --environment-class test` for a test environment. Supply the target's real class and honor the returned classification. Use a protected, host-scoped management key. Locate the known-good snapshot and the state first applied by the change. Both must refer to the same origin, project, numeric feature ID, exact environment, and override if relevant.

## Compare and restore

1. Read `flagsmith flag get "$FLAG_ID" --environment "$ENVIRONMENT_KEY" --json` and the typed state via `flagsmith api "api/__future__/environments/$ENVIRONMENT_KEY/features/$FLAG_ID/"`. This typed endpoint includes environment defaults and segment overrides. Inspect identity overrides separately with `flag get --identifier` and the owning workflow. Read raw project segment rules when the change modified them.
2. Preview only the affected fields. When the current state already matches known-good, verify and report an idempotent result. If it differs from the recorded applied state, stop and review the intervening change with the operator. Re-read before the mutation and obtain explicit human approval for the exact protected rollback. The API has no compare-and-swap contract, so coordinate when concurrent writes are possible.
3. Restore a simple enabled state with `flagsmith flag update "$FLAG_ID" --enable --yes` or `--disable`, scoped to the exact environment and origin. For typed values use `--value` plus `--type`. To restore a nullable default, project the known-good fields into a body like `{"environment_default":{"enabled":false,"value":null}}` and run `flagsmith api "$PATH" -X PATCH --input -`. Submit the fields the change affected. A segment override added by the change can be removed with `flagsmith flag delete "$FLAG_ID" --segment "$SEGMENT_ID" --yes`. Use the owning experiment workflow for system-managed segments and locked experiments.
4. Re-read and compare the restored fields and adjacent scope, then evaluate the same representative, synthetic identities or app path used before the change. An environment default alone cannot alter existing identity or segment overrides.

On an ambiguous failure, re-read and choose an action based on current state. Keep the before-state and rollback evidence private if they contain sensitive values. Return `planned`, `approval_required`, `verified`, or `failed` with scope, fields restored, parity checks and any blocked portion. [Update API](https://docs.flagsmith.com/managing-flags/updating-flags) · [Feature versioning](https://docs.flagsmith.com/managing-flags/feature-versioning)
