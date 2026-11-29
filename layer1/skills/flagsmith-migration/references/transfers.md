# Native transfer options

| Route | What transfers | Important limit |
| --- | --- | --- |
| Flagsmith feature export and import | Flags, environment enabled and value, multivariate values and weights | No feature-based segments, runtime overrides, owners, tags, custom fields or schedules. Download within two weeks. |
| Flagsmith organisation export and import | Projects, flags, segments, identities, integrations, SDK keys | A one-time new organisation, with no merge into an existing one. Users, audit logs, analytics, schedules, change requests, Management API keys, groups and custom roles are excluded. |
| LaunchDarkly import | Environments, flags, supported segments and rules | Import writes immediately. Model differences cause omissions even when the job completes. |

For native feature import, read the source and target environment states before creating an export job. Export creates request state. Use `SKIP` to leave project features whose names already exist alone. `OVERWRITE_DESTRUCTIVE` replaces overlapping target-environment state, including segment and identity overrides. Treat other environment state and project feature definitions separately. Review [bulk import and export](https://docs.flagsmith.com/administration-and-security/data-management/bulk-import-and-export) and the [tagged overwrite implementation](https://github.com/Flagsmith/flagsmith/blob/v2.295.2/api/features/import_export/services.py).

For organisation transfer, use the authorized Flagsmith container and its database connection. On the source use `python manage.py dumporganisationtolocalfs <org-id> <path>`. On the target use `python manage.py loaddata <path>`. Protect the export because it contains SDK keys and identity data. Contact Flagsmith for SaaS-side transfer. Verify the newly created organisation and re-create excluded configuration through an approved plan. [Organisation import and export](https://docs.flagsmith.com/administration-and-security/data-management/organisations-import-export)

For LaunchDarkly use a dedicated target project and an authorized source token. The importer reports gaps such as unsupported prerequisite flags, context targets, nested or negated segment matches and unknown operators. Verify the job status, read recorded gaps, and compare the app's actual context-specific outputs. [LaunchDarkly migration](https://docs.flagsmith.com/administration-and-security/data-management/import-from-launchdarkly) · [Tagged importer](https://github.com/Flagsmith/flagsmith/blob/v2.295.2/api/integrations/launch_darkly/services.py)
