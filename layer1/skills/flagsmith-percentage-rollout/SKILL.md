---
name: flagsmith-percentage-rollout
description: Release an existing Flagsmith feature gradually with a sticky percentage of identified users, change a staged rollout threshold, and verify the cohorts and fallback. Use for canaries and phased feature release. Use experimentation for measuring A/B outcomes.
metadata:
  compatibility: Flagsmith CLI v2+, Toggle & Roll runtime 0.1, authenticated management access, and stable application identities. Verified on self-hosted Flagsmith OSS 2.295.2.
  execution-contract: skill.json
  version: "0.1.0"
---

# Percentage rollout

Inspect the application entry point, existing flag call and tests. Trace the identifier from authentication to evaluation. Confirm the app sends the same nonempty account ID only for signed-in customers. Guests should use the anonymous path. Keep its anonymous and network-failure fallback. If the flag is already serving globally, has identity overrides, or uses competing segments, review precedence with the owner before changing the audience.

## Plan and apply

Run the installed Toggle & Roll utility against the explicitly requested origin, numeric project, and exact environment name. The same utility can be run from its source using Python 3.10+ with `PYTHONPATH=layer1 python3 -m toggle_roll`. Load the host-scoped CLI key through protected environment settings. Resolve missing targeting information before writing.

1. Run `toggle-roll rollout --origin "$ORIGIN" --project "$PROJECT" --environment "$NAME" --environment-class test --feature "$FLAG" --percent 20`. Choose the actual class and percentage. The utility reads the official CLI state, checks the disabled fallback and other overrides, and returns a before-state and digest. It uses a feature-specific segment per environment with `PERCENTAGE_SPLIT` on `$.identity.identifier`. The plan branch makes only reads.
2. Review the returned scope and changes. A protected environment requires explicit operator approval for that exact plan, including the prior state, and a private approval record with keys `plan_sha256` and `approved_by`. Obtain it from the responsible operator. Production or live names remain protected even if passed as test. A missing or stale approval leaves the plan unapplied.
3. Re-run the same arguments with `--mode apply --expected-plan "$DIGEST"` and, when required, the operator's `--approval-file`. The utility uses `flagsmith segment create/update` and `flagsmith flag update --segment`, and checks state again. Preserve the existing segment ID when changing its threshold so previously eligible identities retain assignment during increases.
4. Verify both sides through transient, synthetic identity evaluation plus the application's real evaluation path. Check that enabled identities receive the feature, excluded and anonymous identities receive the fallback, and repeated IDs keep their assignment. An observed small-sample proportion can vary. If the effective server setting hides disabled flags, use the complete SDK response and confirm omitted flags take the disabled fallback. If the app lacks stable IDs or uses a different identity field, record that limitation and correct it before claiming end-to-end verification. Run the existing app tests.

At 0% expect every signed-in evaluation to be disabled. At 100% expect every signed-in evaluation to be enabled. For an intermediate rollout, `verified` requires both signed-in outcomes in the bounded sample. A stable one-sided sample with valid readback and disabled anonymous fallback returns `inconclusive` (exit code 4). Report the readback, counts, and rollback details, and leave the applied configuration in place while gathering behavioral evidence.

## Exact CLI recipe

Planning is read-only. CLI v2.0.0 has no native `--dry-run` for these mutations. For an approved first apply, the utility uses the following verified rule shape and command sequence. Resolve and pin the actual numeric feature/segment IDs and the environment key before running manual commands.

```bash
flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" segment list --include-feature-specific --json
RULE='{"type":"ALL","conditions":[{"property":"$.identity.identifier","operator":"PERCENTAGE_SPLIT","value":"20"}]}'
flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" segment create "$SEGMENT_NAME" --feature "$FLAG_ID" --rules "$RULE"
flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT_KEY" flag update "$FLAG_ID" --segment "$SEGMENT_ID" --enable --yes
flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT_KEY" --sdk-api-url "$ORIGIN" evaluate "$FLAG" --identity "$SYNTHETIC_ID" --json
```

When returning a command array, put each literal command or shell assignment in its own string. Put safeguards and conditions in the separate plan text. Use the numeric segment ID returned by create and skip creation on a verified rerun. For a threshold change, the helper verifies metadata and other environment references before updating that same segment. Avoid duplicating its planning checks with a guessed CLI recipe.

## Recovery and completion

Record the prior threshold and whether the override existed, the segment ID, scope, and test results. Re-plan after a timeout because the server may have accepted the write. Before restoring a threshold, compare current state with the recorded applied state to avoid overwriting intervening work. For a newly added override, preview recovery by reading its current state and recording the proposed removal. The authorized rollback mutation is `flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT_KEY" flag delete "$FLAG_ID" --segment "$SEGMENT_ID" --yes`. Verify the original evaluations afterward. Retain the now-unused segment for review.

On an authentication, namespace, or audience error, use `toggle-roll troubleshoot --capability percentage-rollout 'observable symptom'` and consult only matching entries. Close with plan or approval status, applied changes, actual application and Flagsmith checks, and the rollback path.
