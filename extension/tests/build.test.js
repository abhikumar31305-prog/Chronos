const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const test = require("node:test");

const extensionRoot = path.join(__dirname, "..");
const buildScript = path.join(extensionRoot, "build.mjs");

function getTextFiles(directory) {
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const entryPath = path.join(directory, entry.name);
    if (entry.isDirectory()) return getTextFiles(entryPath);
    return /\.(js|html|json|css)$/.test(entry.name) ? [entryPath] : [];
  });
}

test("production build pins the HTTPS API and excludes localhost references", () => {
  const outputDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "chronos-build-test-"));
  try {
    const result = spawnSync(process.execPath, [buildScript], {
      encoding: "utf8",
      env: {
        ...process.env,
        CHRONOS_ENVIRONMENT: "production",
        CHRONOS_API_BASE: "https://api.chronos.example",
        CHRONOS_OUTPUT_DIR: outputDirectory
      }
    });
    assert.equal(result.status, 0, result.stderr);

    const manifest = JSON.parse(
      fs.readFileSync(path.join(outputDirectory, "manifest.json"), "utf8")
    );
    assert.deepEqual(manifest.host_permissions, ["https://api.chronos.example/*"]);
    assert.match(
      fs.readFileSync(path.join(outputDirectory, "api-config.js"), "utf8"),
      /https:\/\/api\.chronos\.example/
    );

    for (const filePath of getTextFiles(outputDirectory)) {
      const contents = fs.readFileSync(filePath, "utf8");
      assert.doesNotMatch(contents, /127\.0\.0\.1|localhost/i, filePath);
    }
  } finally {
    fs.rmSync(outputDirectory, { recursive: true, force: true });
  }
});

test("development build defaults to the local API", () => {
  const outputDirectory = fs.mkdtempSync(path.join(os.tmpdir(), "chronos-build-test-"));
  try {
    const env = { ...process.env, CHRONOS_OUTPUT_DIR: outputDirectory };
    delete env.CHRONOS_API_BASE;
    delete env.CHRONOS_ENVIRONMENT;
    const result = spawnSync(process.execPath, [buildScript], {
      encoding: "utf8",
      env
    });
    assert.equal(result.status, 0, result.stderr);
    assert.match(
      fs.readFileSync(path.join(outputDirectory, "api-config.js"), "utf8"),
      /http:\/\/127\.0\.0\.1:8000/
    );
  } finally {
    fs.rmSync(outputDirectory, { recursive: true, force: true });
  }
});

test("production build rejects a loopback HTTP API", () => {
  const result = spawnSync(process.execPath, [buildScript], {
    encoding: "utf8",
    env: {
      ...process.env,
      CHRONOS_ENVIRONMENT: "production",
      CHRONOS_API_BASE: "http://127.0.0.1:8000"
    }
  });

  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /public HTTPS URL/);
});
