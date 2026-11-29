---
name: flagsmith-segmentation
description: Target a Flagsmith flag to an identified audience using traits and segment overrides. Use when eligibility depends on account attributes, a beta cohort, or identity context.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Segmentation

Trace the identifier and trait from the application to SDK evaluation. Confirm the trait's owner and runtime type. For permissions or entitlements, enforce authorization server-side and use trusted traits. Client-supplied traits can be changed by a client.

## Plan and apply

Run `toggle-roll preflight --origin "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT" --environment-class test` for a test environment. Supply the correct classification and use the returned classification. Pin origin, project, feature and selected environment. Keep host-scoped credentials in protected environment settings and use a matching SDK key for evaluation.

1. List CLI segments with `flagsmith segment list --project "$PROJECT_ID" --include-feature-specific --json`. Resolve a unique exact name and feature association. Read the flag's default and relevant override precedence. Identity overrides take priority, and the first matching segment override wins. A segment definition is shared across environments that reference it. Name that scope in the plan and obtain explicit human approval for protected writes.
2. For one feature, prefer `flagsmith segment create "$SEGMENT" --project "$PROJECT_ID" --feature "$FLAG_ID" --rules "$RULE"`. For a trait named `tier`, a rule can be `{"type":"ALL","conditions":[{"property":"tier","operator":"EQUAL","value":"beta"}]}`. For an existing matching rule, reuse its segment ID. Before `segment update --rules`, read the raw v1 segment resource, check all referencing environments, and preserve the entire rule tree and metadata. On Flagsmith 2.295.2 the CLI omits metadata from update, and that can clear it. Stop and plan a metadata-preserving API update if metadata exists.
3. Apply the environment override with `flagsmith flag update "$FLAG_ID" --project "$PROJECT_ID" --environment "$ENVIRONMENT_KEY" --segment "$SEGMENT_ID" --enable --yes`, using the selected origin and `--no-input`. Verify its enabled state and intended ordering through `flag get --segment`. A new override appends by default.
4. Evaluate disposable identities with `flagsmith evaluate "$FLAG" --identity "$TEST_ID" --trait tier=beta --json` and a nonmatching trait. Set the reviewed environment and origin, and omit `--persist`. Also check the anonymous fallback and the application's real trait delivery when available.

For recovery, read back after a timeout and compare before rewrites. Restore the prior rule or override only when the current state matches the applied state. A newly added override can be removed with the scoped `flagsmith flag delete "$FLAG_ID" --segment "$SEGMENT_ID" --yes` after reviewing the exact target. Return `planned`, `approval_required`, `verified`, or `failed` with IDs, match and nonmatch evidence, and whether the segment definition is still referenced. [Flagsmith segments](https://docs.flagsmith.com/flagsmith-concepts/segments) · [CLI segment create](https://flagsmith.github.io/flagsmith-cli/segment/create/)
