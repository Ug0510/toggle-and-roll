# Routing contract

## Inputs

- `--repository` selects the application checkout to inspect. `--request` is the user’s original task.
- `--catalog` selects a Layer 1 skills directory. The default is this checkout’s `layer1/skills`. The catalog consists of each skill’s frontmatter and `skill.json` execution contract.
- `--describe` lists `id`, `description`, and `manifest` for catalog entries. Use it to interpret a request before loading specialist instructions. It runs without a target repository.
- `--intent PATH` reads a JSON document expressing the caller’s interpretation. Supply only known facts. Skill IDs in `actions` may use their short suffix, such as `percentage-rollout`. Additional manifest inputs go in `inputs`. The router still checks local evidence and prerequisites.

```json
{
  "actions": ["percentage-rollout"],
  "feature": "checkout_v2",
  "environment": "staging",
  "percentage": 10
}
```

The optional repository file `.toggle-roll/flagsmith-state.json` provides redacted observations about a known Flagsmith target. Use a tenant origin, numeric project ID, names, and observed states. Keep keys and tokens outside it. Treat `complete: true` as the assertion that the listed flags cover that environment at capture time. Omitting a flag from a partial snapshot leaves its existence unresolved.

```json
{
  "origin": "https://flagsmith.example.com",
  "project_id": 42,
  "aliases": {"new checkout": "checkout_v2"},
  "environments": {
    "staging": {
      "complete": true,
      "flags": {"checkout_v2": {"type": "standard", "enabled": false}}
    }
  }
}
```

## Output

The JSON plan has `schema_version` 1, `read_only` set to `true`, and these fields.

| Field | Meaning |
| --- | --- |
| `status` | `planned` for a ready plan, `needs_clarification` when required facts remain unresolved, `hold_recommended` when an enabled, unreviewed segment or identity override already serves the target flag, or `unrelated` for requests outside Flagsmith routing. |
| `request`, `target` | Original user request and resolved target details. |
| `steps` | Ordered entries with `skill_id`, `reason`, `evidence`, and `verification` strings to run during execution. |
| `skipped` | Entries with `skill_id`, `reason`, and supporting `evidence`. |
| `missing_facts` | Entries with the `fact` needed and a specific `question` to resolve it. |
| `loaded_instructions` | IDs of specialists whose instructions the router loaded. |
| `hold` | Present only with `hold_recommended`: `reason_code` (`override_precedence`), cited `override_ids`, a plain-language `reason`, its `evidence`, and the owner `question` to resolve before any write. |

Evidence entries contain `source` and `observation`. A snapshot observation describes recorded state. Verification in the plan lists checks for a later executor.

When a plan is blocked, `confirmed_evidence` can retain application facts such as the SDK call site, stable identity, returned gate, configuration read, or trusted trait. An omitted flag in a partial inventory can then require only flag readback. The router recognizes exact configuration reads and preserves quoted string values as text. It checks known consumer types and asks when a proposed value conflicts with them. Without static type evidence, the plan calls for checking the consumer contract before a change.

Audience targeting requires an exact environment and a trusted trait for the requested audience. For example, an authenticated account predicate that sends `enterprise` only when the account tier equals `enterprise` can support a matching Segmentation plan. A generic tier value or competing trait mappings require clarification.

For the pinned standard flag, `execute --snapshot` records segment override IDs, enabled states and priorities, plus the number of identity overrides. It redacts external segment names and rule values. A hand-recorded snapshot can also supply `precedence_review` on each segment row and an `identity_overrides` list. An enabled segment with unresolved precedence or any identity override produces a Hold recommendation. Malformed inventory requires clarification.

The router recognizes its existing rollout when the environment and flag have numeric `id` fields, the segment's `feature_id` matches that flag, its name is `rollout-f<flag_id>-e<environment_id>`, and its only rule is a valid percentage split on the stable identity identifier. Older snapshots that lack these ownership fields can still cite conflicts. Disabled or reviewed segment rows leave the decision to the executor's live preflight.

Use `--format json`, `markdown` or `both`. The default is `both`. Exit status is zero for `planned` and `unrelated`, and two for `needs_clarification`, `hold_recommended` or an invalid invocation.

## Source invocation

Set `APPLICATION_ROOT` to the absolute path of the target app and `ROUTER` to the absolute path of this skill’s `scripts/route.py`. Execute from the app directory. A copied skill outside the standard distribution can pass `--catalog /absolute/path/to/layer1/skills`.

```sh
python3 -B "$ROUTER" --describe
python3 -B "$ROUTER" --repository "$APPLICATION_ROOT" --request "$REQUEST" --format both
```
