---
name: flagsmith-migration
description: Stage a move from an existing flag source or provider to Flagsmith with evaluation parity and rollback. Use for legacy gates, provider or instance migrations, and feature import planning.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Migrate flags

Identify the source provider and every app entry point that reads it. Inventory source and target before writing. For each flag record its environment, enabled state, value type, fallback, identity and trait inputs, override order, rollout assignments, and destination conflict. Preserve explicit false, zero, empty and null values where the application treats them differently. Record unsupported mapping and cohort drift as unresolved.

Choose the narrowest applicable workflow.

- **Code, environment switches or another provider.** Map each existing behavior to a target flag specification. Keep the source authoritative while a staging app compares evaluations at the same call site. Compare anonymous users, representative known cohorts, malformed data and network failure. Percentage assignments can change across flag engines even when weights agree.
- **Flagsmith to Flagsmith or LaunchDarkly import.** Read [native transfer options](references/transfers.md). Verify the installed release, permissions and data scope. Use a new approved destination or an explicitly reviewed non-overwriting merge.

Return a read-only plan with exact scope, additions, conflicts, parity acceptance, and a rollback path. Apply only the requested phase. Uses of `flagsmith feature create` create a project feature; omit a global enable default and update the selected staging environment separately using `flagsmith flag update`. Use the official CLI for these supported writes. Re-read the feature and serving state after an ambiguous failure before retrying. If a reviewed import would replace an existing destination, get explicit authorization for that scope.

Use synthetic identities for comparison and verify application outputs from both sources. Preserve the original provider or code path until staging parity is proved, missing cases are accepted, and the actual cutover is authorized. Roll back by restoring the previous app selector or deployment. Leave original source state available until retirement is separately decided.

Report the mapping, losses, approval status, applied changes, exact checks performed, and the tested or proposed rollback path. [Flagsmith targeting semantics](https://docs.flagsmith.com/flagsmith-concepts/targeting-and-rollouts) · [Official CLI](https://docs.flagsmith.com/integrating-with-flagsmith/CLI)
