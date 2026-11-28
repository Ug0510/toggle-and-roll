---
name: flagsmith-ab-experimentation
description: Plan, instrument, run, and verify a native Flagsmith A/B experiment with a multivariate flag, stable exposure and conversion events, and warehouse results. Use for hypotheses and outcome comparisons. Use percentage rollout for releasing a feature gradually without measuring an experiment.
metadata:
  compatibility: Flagsmith CLI v2, an experimentation-enabled Flagsmith instance with a connected warehouse, and a supported application SDK. Verified on self-hosted Flagsmith OSS 2.295.2.
  execution-contract: skill.json
  version: "0.1.0"
---

# A/B experimentation

Agree on the hypothesis, control and treatment, primary metric and exact conversion event, and traffic enrollment and allocation. Find where the app shows the variation and where the outcome occurs. Confirm both use the same stable identifier and that the local SDK supports native experimentation.

## Plan and stage

Pin the Flagsmith origin, project ID, and exact environment. Resolve the SDK and Admin API credentials from protected local settings. Inspect the warehouse connection, feature defaults and overrides, keyed variants, and active experiments. Record the before-state and the requested mode. A plan uses read-only inspection.

The create endpoint immediately writes the environment rollout override and resets existing default variant allocations to control. Use a dedicated default-disabled flag for a new test unless the owner explicitly approves the impact on an existing flag. A remote draft still requires authority to change configuration. A draft on a new disabled flag uses a disabled rollout, and the start action enables it. Inspect the saved rollout before starting. Protected environments require explicit operator approval for the exact scope, before-state and proposed writes. An existing active experiment with different configuration needs review before any change.

Follow [the CLI and API recipe](references/cli-and-api.md) for readback and authorized writes. Use official CLI v2 commands for features and variants, and `flagsmith api` for the experiment and metric endpoints. Preserve the application fallback while adding instrumentation. Run app tests before starting. Start only when the request explicitly authorizes activation.

## Verify and recover

Use the SDK's experiment evaluation where the app actually shows the variation. Track the exact metric event after exposure and flush events on short-lived processes. For self-hosted PostgreSQL ingestion, set the SDK API to `<origin>/api/v1/` and its events base to `<origin>/api/`.

Use transient synthetic identity evaluations to check both groups and stable replay. If synthetic traffic is authorized, verify both exposure and conversion totals in the warehouse-backed result. Label synthetic evidence and keep the experiment's real outcome decision separate. Report the experiment status, result timestamp and link. Treat counts below the platform thresholds, unavailable inference, or sample-ratio mismatch as limitations.

After an ambiguous write, read the keyed feature, metric, experiment and rollout back before retrying. Reuse matching objects and stop on drift. If ingest fails, check identity, keyed variants, warehouse state, self-hosted events URL, exact event name, and SDK flush. Refresh results once and poll the GET endpoint. Pause changes experiment status and exposure recording in the verified release. A completion action changes the served value or disables the flag, so obtain the chosen disposition and approval before running it. Report which steps were actually observed and which remain pending.
