import { Flagsmith } from "@flagsmith/nodejs";

const client = new Flagsmith({
    environmentKey: process.env.APP_FLAGSMITH_ENVIRONMENT_KEY,
    apiUrl: process.env.APP_FLAGSMITH_API_URL,
    requestTimeoutSeconds: 8,
    retries: 1,
});

function fallback(reason) {
    return { source: "fallback", enabled: false, value: null, reason };
}

async function evaluate(feature) {
    try {
        const flags = await client.getEnvironmentFlags().catch(() => null);
        if (flags === null) return fallback("api-error");
        const flag = flags.getFlag(feature);
        if (flag.isDefault) return fallback("missing-flag");
        return { source: "flagsmith", enabled: flag.enabled, value: flag.value ?? null };
    } finally {
        await client.close();
    }
}

console.log(JSON.stringify(await evaluate(process.argv[2])));
