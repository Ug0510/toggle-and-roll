---
name: flagsmith-sdk-integration
description: Integrate the Flagsmith SDK into an application and verify real flag evaluation, identity handling, and failure fallback. Use when adding or repairing an app-side Flagsmith integration.
metadata:
  execution-contract: skill.json
  version: "0.1.0"
---

# Integrate the SDK

Find the application entry point, execution environment, existing evaluator and package-manager lockfile. Confirm the target origin and environment, a flag that exists there, and the behavior on missing configuration or network failure. Reuse the existing provider or app wrapper where it meets the request. Preserve the rest of the application behavior.

Choose the matching section of [SDK setup and verification](references/sdks.md). Confirm runtime requirements from the selected package metadata. Configure self-hosted flags at `<origin>/api/v1/`. Use only the public environment key in a browser. Keep server SDK and Management API credentials in the trusted runtime and out of browser bundles. Use stable application IDs and only the traits needed for evaluation. Keep authorization in the application.

Make one client per appropriate app lifetime. Wire the first real flag at its normal consumption point. Keep the existing branch or an explicitly reviewed safe fallback when the flag is missing, stale or malformed, or the SDK cannot initialize. Place experiment and flag analytics behind their own requested integration. Keep identity evaluation transient in smoke tests unless the test plan authorizes persistence.

Test the named, enabled and disabled flags through the application, with evidence of actual SDK output in the chosen environment. Test an unavailable endpoint and a missing configured flag separately. Prove a frontend integration in a browser with the real app origin. If self-hosted CORS blocks it, report the denied origin or use an existing same-origin server boundary. Treat any origin allowlist change as a separate deployment change.

Return the touched app paths and dependencies, target environment, live and fallback results, any browser coverage gap, and how to restore the prior evaluator. Use `verified` only for checks actually run.
