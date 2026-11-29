# Flagsmith CLI and API recipe

Verified with CLI v2.0.0 and Flagsmith OSS v2.295.2. Populate a Bash array once after validating the origin, project, and exact environment. Keep the host-scoped Admin API key in a protected environment variable. Use the environment's SDK key for SDK evaluation.

```bash
CLI=(flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" --environment "$ENVIRONMENT_KEY")
ENV_PATH="api/v1/environments/$ENVIRONMENT_KEY"
"${CLI[@]}" environment list --json
"${CLI[@]}" feature list --json
"${CLI[@]}" api "$ENV_PATH/warehouse-connections/"
"${CLI[@]}" api "$ENV_PATH/experiment-metrics/"
"${CLI[@]}" api "$ENV_PATH/experiments/"
```

After read-only review and authorization, create a new disabled flag as needed and explicitly key its treatment variant. The reserved `control` variant comes from the flag value. The treatment gets weight zero outside the experiment rollout. Read the actual flag and treatment IDs from `feature get`.

```bash
"${CLI[@]}" feature create "$FLAG" --value control --json
"${CLI[@]}" feature variant add "$FLAG" --value treatment --key treatment --weight 0
"${CLI[@]}" feature get "$FLAG" --json
```

Send a reviewed metric payload to `"${CLI[@]}" api -X POST "$ENV_PATH/experiment-metrics/" --input -` and record the returned metric ID. This example measures distinct exposed identities that convert.

```json
{
  "name": "Checkout completion",
  "aggregation": "occurrence",
  "direction": "up",
  "definition": {"version": 1, "event": "experiment_checkout_completed"}
}
```

Send the reviewed experiment payload to `"${CLI[@]}" api -X POST "$ENV_PATH/experiments/" --input -`. Substitute the three numeric IDs from the readbacks. This example enrolls all eligible identities, gives half the enrolled traffic to treatment, and preserves a disabled new flag while staged.

```json
{
  "feature": 123,
  "name": "Checkout treatment",
  "hypothesis": "The updated checkout increases completion.",
  "metrics": [{"metric": 456, "expected_direction": "increase"}],
  "experiment_rollout": {
    "enabled": false,
    "rollout_percentage": 100,
    "feature_state_value": {"type": "string", "value": "control"},
    "multivariate_feature_state_values": [
      {"multivariate_feature_option": 789, "percentage_allocation": 50}
    ]
  }
}
```

Read the experiment detail and compare `experiment_rollout`, status, feature and metric with the approved plan. Check the base flag and anonymous path. Start only after the application instrumentation is ready and activation is authorized. The running flag can be locked against ordinary edit commands.

```bash
EXP_PATH="$ENV_PATH/experiments/$EXPERIMENT_ID"
"${CLI[@]}" api "$EXP_PATH/"
"${CLI[@]}" api -X POST "$EXP_PATH/start/"
"${CLI[@]}" api "$EXP_PATH/"
"${CLI[@]}" --sdk-api-url "$ORIGIN" evaluate "$FLAG" --identity "$SYNTHETIC_ID" --json
```

CLI `evaluate` checks assignment without recording exposure. Use the SDK to record exposure from actual rendering and conversion at the success point. In Python SDK 6.6.0, call `get_experiment_flag(flag, identifier=id)`, then `track_event(event, identifier=id)` for converters. Give the SDK a buffer appropriate for the workload and call `close()` to flush. Check the [official SDK examples](https://docs.flagsmith.com/experimentation/run-an-experiment) for other runtimes.

After SDK flush, request results once and poll the GET view until `results.as_of` reflects the refresh. The refresh returns HTTP 202 and is rate limited to once every five minutes. Check `results.last_error_at` before reporting a fresh result.

```bash
"${CLI[@]}" api -X POST "$EXP_PATH/results/refresh/"
"${CLI[@]}" api "$EXP_PATH/results/"
```

For occurrence metrics use `results.payload.metrics[].variants.<key>.n` for exposures and `.sum` for conversions. Match the metric by ID. The separate `exposures/refresh/` and `exposures/` endpoints populate the dashboard chart when needed. Keep live results distinct from a synthetic plumbing check. A fresh result below 50 identities or five conversions per group can still show Collecting data. For completion, `POST .../complete/` takes `{"decision":"control"}`, `{"decision":"disable"}`, or `{"decision":"variant","rollout_variant":789}`, with prior operator approval.

- [Official coding-agent experiment setup](https://docs.flagsmith.com/experimentation/set-up-with-a-coding-agent)
- [Self-hosted warehouse setup](https://docs.flagsmith.com/experimentation/self-hosting)
- [Results and interpretation](https://docs.flagsmith.com/experimentation/analyse-an-experiment)
