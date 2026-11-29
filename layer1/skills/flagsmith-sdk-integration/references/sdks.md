# SDK setup and verification

Choose a package compatible with the app and pin the resolved version using its package manager. SDK versions below were reviewed with Flagsmith OSS 2.295.2. The tagged manifests give the current runtime floors.

| Runtime | Package and initialization | Evidence of live result |
| --- | --- | --- |
| Python 3.10+ | `flagsmith==6.6.0`, `Flagsmith(environment_key=key, api_url=api_url, request_timeout_seconds=timeout)` | `get_environment_flags().get_flag(name)` and `flag.is_default == False` |
| Node.js 20+ | `@flagsmith/nodejs@9.5.0`, `new Flagsmith({ environmentKey, apiUrl, requestTimeoutSeconds })` | `(await client.getEnvironmentFlags()).getFlag(name)` and `flag.isDefault === false` |
| Browser JavaScript | `@flagsmith/flagsmith@12.6.0`, `await flagsmith.init({ environmentID, api, defaultFlags, onChange })` | A server-sourced update with the named flag. Check `onChange` metadata and `getAllFlags()`, then read `hasFeature` or `getValue`. |

For Python missing flags expect `FlagsmithFeatureDoesNotExistError` without a handler. API failures raise `FlagsmithAPIError` unless configured fallback takes over. Use `DefaultFlag` when setting a handler. Node returns a disabled default result for a missing flag without a handler. API failures throw unless a fallback is configured. In a test, require a live result before asserting the expected enabled value. Await browser initialization and handle rejection when neither defaults nor cache are available.

Use `get_identity_flags(identifier, traits, transient=True)` for a synthetic Python integration check. Its remote default can persist identity and traits. For Node, use `getIdentityFlags(identifier, traits, true)` for temporary identified evaluation. Confirm the selected SDK version signature. Use a stable pseudonymous application identifier in normal use and let server-derived traits drive behavior where needed. Local evaluation needs a secret `ser.` environment key and has environment-document refresh latency. Close the clients on shutdown when the runtime supports it. Preserve request isolation in server-rendered applications.

Browser SDK requests with a different origin need that origin allowed, including preflight for `X-Environment-Key`. Test the actual browser request and a fresh session so cached values cannot conceal a bad endpoint or key. A read-only `OPTIONS` preflight with the real app origin can diagnose CORS. An HTTP success status alone does not prove the browser received permission.

Use the official CLI in the same environment to compare the expected result with the SDK. `flagsmith evaluate "$FEATURE" --json` uses the SDK API. Set the self-hosted SDK origin explicitly with `--sdk-api-url`. Keep the output scoped and omit keys, identifiers, and private flag values.

- [Server SDK guide](https://docs.flagsmith.com/integrating-with-flagsmith/sdks/server-side) · [Python 6.6.0 implementation](https://github.com/Flagsmith/flagsmith-python-client/blob/v6.6.0/flagsmith/flagsmith.py) · [Node 9.5.0 implementation](https://github.com/Flagsmith/flagsmith-nodejs-client/blob/v9.5.0/sdk/index.ts) · [Node 9.5.0 manifest](https://github.com/Flagsmith/flagsmith-nodejs-client/blob/v9.5.0/package.json)
- [JavaScript SDK guide](https://docs.flagsmith.com/integrating-with-flagsmith/sdks/client-side-sdks/javascript) · [Browser 12.6.0 implementation](https://github.com/Flagsmith/flagsmith-js-client/blob/v12.6.0/flagsmith-core.ts) · [Self-hosted CORS settings at 2.295.2](https://github.com/Flagsmith/flagsmith/blob/v2.295.2/api/app/settings/common.py#L1276)
