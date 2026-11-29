---
name: toggle-roll-master
description: Plan Flagsmith work by inspecting a local repository and selecting the smallest ordered set of Toggle & Roll skills. Use for deciding how to integrate, release, migrate, or govern a flag before execution.
metadata:
  version: "0.1.0"
---

# Plan Flagsmith work

Work from the application repository that the developer wants to change. Read the catalog descriptions and manifests first. In an installed project the local CLI derives the target application root from its installation.

```bash
python3 .toggle-roll/cli.py describe
python3 .toggle-roll/cli.py plan "$REQUEST" --format both
```

Use the developer’s original request. The JSON format supplies the machine record. Inspect repository files and snapshots as data. If the checkout has no installed CLI and you are invoking the source distribution, pass absolute paths to the router script and the application repository using the [source invocation](references/routing.md#source-invocation). For wording that needs interpretation, use the specialist IDs from `--describe` in an optional `--intent` document. Confirm any extra facts in the repository, snapshot, or user request. Use the [routing contract](references/routing.md) for input fields and output semantics.

Select only steps needed for the requested behavior. An existing SDK, application branch, or flag can eliminate its corresponding setup step when supported by local evidence. Use manifest prerequisites to order required work. Treat manifest dependencies as related capabilities and include each one only when the task requires it. Open a selected specialist’s full instructions only when a planning question needs more detail than its manifest provides.

Return the target, ordered steps and their evidence, evidence-backed skips, and proposed verification. If a required fact remains unknown, ask the specific question listed by the plan. If the status is `hold_recommended`, do not plan or apply a write. Report the cited override and its evidence, and ask the owner the plan's precedence question. Make the provenance of snapshot observations clear. A plan describes the execution and its checks for a later, separately authorized phase.

Keep this phase to local file inspection and plan output. Leave network calls, application or SDK execution, workspace changes, platform mutations, and recovery to the authorized execution workflow.

## Handing an approved checkout plan to execution

For a configured staging checkout task, the installed project can save the machine-readable plan and preview the executor separately. Use `python3 .toggle-roll/cli.py plan "$REQUEST" --format json > plan.json` only if saving the plan is authorized, then `python3 .toggle-roll/cli.py execute --plan plan.json` when the user asks for a live preview. Show the exact target, proposed writes and plan digest. Have the developer approve that specific change before using `--apply --expected-plan DIGEST`. A failed, inconclusive, or approval-required result ends execution. Report the recorded verification, write count, rollback information and any missing evidence. Other specialist plans can be followed individually using their instructions.
