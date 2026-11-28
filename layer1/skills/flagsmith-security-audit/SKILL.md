---
name: flagsmith-security-audit
description: Audit Flagsmith credential exposure, client and server boundaries, flag-based authorization, and environment posture. Use for a read-only review of an owned application or self-hosted instance.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Audit Flagsmith security

Establish the owned repository, allowed origin and environments. Run `python3 scripts/check_credentials.py "$REPOSITORY_ROOT"` from this skill directory. It reports only file, line and finding type. It covers Git-tracked and unignored app source and config, with bounded file sizes. Review ignored config or historical commits only within the requested scope and avoid printing matched values. Detection is a heuristic, so inspect each location without revealing credentials.

Classify the keys before grading their placement. The public client-side environment key is meant for SDK evaluation. Management API keys confer organisation access. Server-side SDK keys can authorize access to a local evaluation environment document. Check client-public env prefixes, bundle or runtime configuration, service logs, CI, and app paths which return configuration. Report management or server-side key exposure without reproducing the value. [API authentication](https://docs.flagsmith.com/integrating-with-flagsmith/flagsmith-api-overview/management-api/authentication) · [SDK key boundaries](https://docs.flagsmith.com/integrating-with-flagsmith/sdks)

With authorization for network verification, use a bounded, no-credential HTTPS GET to an existing Management API route such as `/api/v1/projects/<project-id>/`. A 401 or 403 confirms denial for that route. A redirected response, DNS or TLS failure, or unknown route does not establish authorization behavior. Verify CORS against actual app origins when relevant. With authenticated read access, review exact environment settings, the expected roles and recent audit records. Some granular API token features require an eligible plan. If a source of evidence is unavailable, record it as unverified.

Inspect whether flag UI paths rely on client-supplied traits for authorization. App authorization should be enforced by the server. In Flagsmith, inspect the per-environment `allow_client_traits` setting and whether sensitive flags use trusted SDK keys. `hide_sensitive_data` removes some SDK response metadata. Check flag values and identity data independently. [Flagsmith security controls](https://docs.flagsmith.com/administration-and-security/governance-and-compliance/security) · [Audit logs](https://docs.flagsmith.com/administration-and-security/governance-and-compliance/audit-logs)

Return severity, scope, location, evidence, and a remedial action per finding. Report completed and unavailable checks individually. Keep the review read-only, including when it identifies credentials that need rotation.
