import { cp, mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const extensionRoot = path.dirname(fileURLToPath(import.meta.url));
const outputDirectory = path.resolve(
  process.env.CHRONOS_OUTPUT_DIR || path.join(extensionRoot, "dist")
);
const configuredBase = process.env.CHRONOS_API_BASE || "http://127.0.0.1:8000";
const apiUrl = new URL(configuredBase);
const isLoopback = ["127.0.0.1", "localhost", "[::1]"].includes(apiUrl.hostname);
const requestedEnvironment = (process.env.CHRONOS_ENVIRONMENT || "development")
  .trim()
  .toLowerCase();
if (!["development", "production"].includes(requestedEnvironment)) {
  throw new Error("CHRONOS_ENVIRONMENT must be development or production.");
}
const production = requestedEnvironment === "production" || !isLoopback;

if (
  apiUrl.username ||
  apiUrl.password ||
  apiUrl.search ||
  apiUrl.hash ||
  (production && isLoopback) ||
  (production && apiUrl.protocol !== "https:") ||
  (!production && apiUrl.protocol !== "http:" && apiUrl.protocol !== "https:")
) {
  throw new Error("CHRONOS_API_BASE must be a public HTTPS URL for production or a development URL.");
}

apiUrl.pathname = apiUrl.pathname.replace(/\/+$/, "");
const apiBase = apiUrl.toString().replace(/\/$/, "");
const manifest = JSON.parse(
  await readFile(path.join(extensionRoot, "manifest.json"), "utf8")
);
manifest.host_permissions = [`${apiUrl.origin}/*`];

await mkdir(outputDirectory, { recursive: true });
for (const file of [
  "background.js",
  "manifest.json",
  "sidepanel.css",
  "sidepanel.html",
  "sidepanel.js"
]) {
  const contents = file === "manifest.json"
    ? `${JSON.stringify(manifest, null, 2)}\n`
    : await readFile(path.join(extensionRoot, file));
  await writeFile(path.join(outputDirectory, file), contents);
}
await cp(path.join(extensionRoot, "vendor"), path.join(outputDirectory, "vendor"), {
  recursive: true,
  force: true
});
await writeFile(
  path.join(outputDirectory, "api-config.js"),
  `globalThis.CHRONOS_API_BASE = ${JSON.stringify(apiBase)};\n`
);

console.log(`Built ${production ? "production" : "development"} extension at ${outputDirectory}`);
