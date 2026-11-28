// Gói Worker tài khoản V2 (adflow-account-v2) để dán vào trình sửa code của Cloudflare.
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";

const brokerRoot = join(dirname(fileURLToPath(import.meta.url)), "..");
const outDir = join(brokerRoot, "dist-deploy-v2");
await mkdir(outDir, { recursive: true });
await esbuild.build({
  absWorkingDir: brokerRoot,
  entryPoints: ["src/v2.ts"],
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
  keep_bindings: ["secret_text"],
  bindings: [
    { type: "d1", name: "LICENSE_DB", id: "6823cc76-1770-4cd7-ae3a-6d17066dc2f2" },
    { type: "plain_text", name: "SELLER_CONTACT", text: "Liên hệ người bán qua Zalo 0775434989 để kích hoạt gói." },
  ],
};
await writeFile(join(outDir, "metadata.json"), JSON.stringify(metadata, null, 2) + "\n");
process.stdout.write("broker/dist-deploy-v2/worker.mjs\n");
