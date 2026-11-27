import { readFileSync } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const brokerRoot = join(dirname(fileURLToPath(import.meta.url)), "..");
const outDir = join(brokerRoot, "dist-deploy");
const licensePem = readFileSync(join(brokerRoot, "..", "keys", "prod_public.pem"), "utf8").trim();

await mkdir(outDir, { recursive: true });
await esbuild.build({
  absWorkingDir: brokerRoot,
  entryPoints: ["src/index.ts"],
  bundle: true,
  format: "esm",
  platform: "neutral",
  target: "es2022",
  outfile: join(outDir, "worker.mjs"),
  legalComments: "none",
});

const metadata = {
  main_module: "worker.mjs",
  compatibility_date: "2026-03-10",
  compatibility_flags: [],
  keep_bindings: ["secret_text"],
  bindings: [
    { type: "plain_text", name: "TIKTOK_APP_ID", text: "0000000000000000000" },
    { type: "plain_text", name: "TIKTOK_AUTH_BASE", text: "https://business-api.tiktok.com/portal/auth" },
    { type: "plain_text", name: "TIKTOK_API_BASE", text: "https://business-api.tiktok.com/open_api/v1.3" },
    {
      type: "plain_text",
      name: "TIKTOK_REDIRECT_URI",
      text: "https://adflow-broker.adflowpro.workers.dev/oauth/callback",
    },
    { type: "plain_text", name: "LICENSE_PUBLIC_KEY", text: licensePem },
    { type: "plain_text", name: "REVOKED_LICENSES", text: "[]" },
    { type: "plain_text", name: "PORT_MIN", text: "1024" },
    { type: "plain_text", name: "PORT_MAX", text: "65535" },
    { type: "ratelimit", name: "RL_START", namespace_id: "1001", simple: { limit: 10, period: 60 } },
    { type: "ratelimit", name: "RL_CALLBACK", namespace_id: "1002", simple: { limit: 20, period: 60 } },
    { type: "ratelimit", name: "RL_REVOKE", namespace_id: "1003", simple: { limit: 5, period: 60 } },
    { type: "ratelimit", name: "RL_IP_START", namespace_id: "1004", simple: { limit: 20, period: 60 } },
    { type: "ratelimit", name: "RL_IP_REVOKE", namespace_id: "1005", simple: { limit: 5, period: 60 } },
    { type: "ratelimit", name: "RL_ACTIVATE", namespace_id: "1006", simple: { limit: 10, period: 60 } },
    // D1 adflow-licenses (bảng license_keys, schema.sql). Kích hoạt key bán sẵn.
    { type: "d1", name: "LICENSE_DB", id: "062a2add-adab-4808-a13d-564e0643a60a" },
  ],
};

await writeFile(join(outDir, "metadata.json"), JSON.stringify(metadata, null, 2) + "\n");
process.stdout.write("broker/dist-deploy/worker.mjs\nbroker/dist-deploy/metadata.json\n");
