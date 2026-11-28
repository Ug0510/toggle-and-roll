---
name: flagsmith-environment-management
description: Find, create, or update a Flagsmith environment with verified scope and safe settings. Use for test environment setup, renaming, descriptions, and SDK environment targeting.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Environment management

Use Flagsmith CLI v2 against the requested origin with a host-scoped management credential from protected settings. Run `toggle-roll preflight --origin "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT" --environment-class test` for an existing test target. Supply the real class and check the returned classification. To create a new environment, preflight a known exact environment in the same project and use `flagsmith environment list --project "$PROJECT_ID" --json` to establish target-name absence. Resolve ambiguity before writing.

## Plan and apply

1. Resolve exact name and project. For an existing environment read `flagsmith environment get "$ENVIRONMENT_KEY" --project "$PROJECT_ID" --json` and raw `flagsmith api "api/v1/environments/$ENVIRONMENT_KEY/"`. Keep environment keys and any raw key list or document out of logs. Classify production, live or unknown targets as protected. For protected changes obtain explicit approval for the exact object, fields and before-state.
2. Create only when the exact name is absent with `flagsmith environment create "$NAME" --project "$PROJECT_ID" --description "$DESCRIPTION"`. An environment inherits feature defaults, so inspect the project defaults before assuming feature gates will be off. For an approved update, set only requested fields, for example `flagsmith environment update "$ENVIRONMENT_KEY" --project "$PROJECT_ID" --description "$DESCRIPTION"`. Use the requested origin and `--no-input` in either case. Skip updates whose settings already match.
3. When metadata exists, retain it in an explicit PATCH through `flagsmith api` or stop for review. The pinned server clears metadata omitted by CLI environment update. Read back the exact name, project, settings and metadata. A rename keeps the API key. Confirm SDK behavior with a known test flag when the setting affects evaluation.

If creation is ambiguous after a timeout, list exact names before retrying. Restore only reviewed settings after checking for drift. For a previously null description, restore with an explicit PATCH and the same metadata protections. A clone copies live non-identity flag states and creates a new environment key. Check intended contents rather than assuming the clone includes identities, server-side keys or a warehouse. Treat deletions and key revocation as separate irreversible operations. Return `planned`, `approval_required`, `verified`, or `failed` with affected settings, readback and recovery without exposing keys. [CLI environment commands](https://flagsmith.github.io/flagsmith-cli/environment/) · [Pinned environment serializer](https://github.com/Flagsmith/flagsmith/blob/v2.295.2/api/environments/serializers.py)
