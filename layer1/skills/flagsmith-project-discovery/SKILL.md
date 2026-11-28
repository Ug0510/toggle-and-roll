---
name: flagsmith-project-discovery
description: Inventory an unfamiliar repository for Flagsmith work. Use to identify application runtimes, flag providers, integration points, identity sources, and reachable Flagsmith projects before planning changes.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Discover the project

Run `python3 scripts/inventory.py "$REPOSITORY_ROOT"` from this skill directory with Python 3.11 or later. The inventory includes Git-tracked and unignored local source. It lists package manifests, declared SDK dependencies, lockfiles, script names, and provider evidence by path and line. Treat dynamic imports, generated integrations, and unsupported manifests as inspection gaps.

Inspect the application entry points for each relevant package. Trace the flag provider, the flag and fallback paths, the distinction between browser and server execution, the stable account identifier, and where traits originate. Cite files and tests that prove each point. Read variable names in templates and configuration. Leave secret values, existing configuration, and dependencies untouched.

When the user named an origin and management access is available, confirm it using the [official CLI](https://docs.flagsmith.com/integrating-with-flagsmith/CLI). Load the host-scoped credential from its protected source. Use `--no-input` and explicit scope, including the organisation when necessary.

```bash
flagsmith --no-input --api-url "$ORIGIN" project list --jq '[.[] | {id,name}]'
flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" environment list --jq '[.[] | {id,name}]'
flagsmith --no-input --api-url "$ORIGIN" --project "$PROJECT_ID" feature list --jq '[.[] | {id,name,type}]'
```

Resolve ambiguous names before declaring a match. An empty verified response and unavailable credentials are different findings. `flagsmith init` can log in and writes a repository binding. Keep it out of discovery.

Return the packages and runtime evidence, existing integrations and flag call sites, identity and fallback ownership, applicable tests, and any uniquely verified remote IDs. List evidence gaps with their impact on the requested task.
