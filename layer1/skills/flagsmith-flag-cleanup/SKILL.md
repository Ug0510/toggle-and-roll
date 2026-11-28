---
name: flagsmith-flag-cleanup
description: Retire an obsolete Flagsmith gate by checking code references, removing the dead branch, and archiving the reviewed feature. Use for stale flag review and reversible cleanup.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Flag cleanup

Resolve the feature's intended permanent behavior with its owner. Search the repository for the exact name and aliases. Inspect generated flag definitions, dependencies, other environments, active experiments and available code-reference coverage. Treat empty analytics as unknown when tracking was disabled or coverage is incomplete. Static stale detection depends on the edition and feature versioning.

## Plan and apply

Run `toggle-roll preflight --origin "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT" --environment-class test` for a test environment. Supply the intended class, honor the result, and separately review the full project scope. Feature archive affects the project and is visible across its environments. Obtain the human operator's approval for the exact project-wide change if it covers a protected environment. Use a host-scoped CLI credential from protected settings.

1. Read `flagsmith feature list --include-archived --project "$PROJECT_ID" --json`; resolve one exact feature. Pin the numeric ID and use `flagsmith api "api/v1/projects/$PROJECT_ID/features/$FLAG_ID/"` to capture `is_archived`, metadata and dependency context. The CLI's curated feature views omit `is_archived`.
2. When authorized, remove the obsolete branch and test the permanent behavior in the app. Re-run the reference search. On a test fixture without app code, label the result configuration-only.
3. If the feature has no metadata and is not already archived, run `flagsmith feature update "$FLAG_ID" --project "$PROJECT_ID" --archive` with the requested origin and `--no-input`. On Flagsmith 2.295.2 this CLI update omits metadata and can clear existing entries. For a feature with metadata, review a PATCH retaining each `model_field` and `field_value` before applying it. Compare metadata readback as well as archive status.
4. Verify raw `is_archived: true`. Archived flags can still be evaluated by SDKs. Check the expected pre/post SDK behavior when it matters to callers.

Restore archive state with `--unarchive` under the same scope and metadata checks, and restore code through the normal release path if needed. Permanent feature deletion requires separate explicit authorization and complete dependency and reference evidence across all environments. Return `planned`, `approval_required`, `verified`, or `failed` with code and configuration verification, and the recovery path. [Basic flag management](https://docs.flagsmith.com/managing-flags/core-management) · [Code references](https://docs.flagsmith.com/managing-flags/code-references)
