import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_DIR = path.resolve(__dirname, "..");
const DESKTOP_CONFIG_PATH = path.join(__dirname, "desktop-config.json");

export function parseEnvFile(filePath) {
  const out = {};
  if (!fs.existsSync(filePath)) return out;
  for (const rawLine of fs.readFileSync(filePath, "utf8").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const eq = line.indexOf("=");
    const key = line.slice(0, eq).trim();
    const value = line.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
    if (key) out[key] = value;
  }
  return out;
}

export function loadFrontendModeEnv(mode, baseDir = FRONTEND_DIR) {
  let clean = (mode || "local").trim().toLowerCase();
  if (!["local", "dev", "prod"].includes(clean)) {
    throw new Error(`Unknown build mode "${mode}". Use local, dev, or prod.`);
  }
  // Treat "prod" as .env.dev when no separate .env.prod exists.
  if (clean === "prod" && !fs.existsSync(path.join(baseDir, ".env.prod"))) {
    clean = "dev";
  }
  const modeFile = clean === "local" ? ".env" : `.env.${clean}`;
  const modePath = path.join(baseDir, modeFile);
  const files = clean === "local" ? [modePath] : [modePath, path.join(baseDir, ".env")];
  const merged = {};
  for (const file of files.reverse()) {
    Object.assign(merged, parseEnvFile(file));
  }
  return { mode: clean, env: merged };
}

export function buildDesktopPayload(env) {
  return {
    apiUrl: env.PROCTOR_API_URL || env.VITE_API_TARGET || "http://127.0.0.1:8000",
    appUrl: env.VITE_APP_URL || env.PROCTOR_DEV_URL || "",
    desktopSecret: env.PROCTOR_DESKTOP_SECRET || "",
  };
}

function runCommand(cmd, args, extraEnv = {}) {
  const result = spawnSync(cmd, args, {
    cwd: FRONTEND_DIR,
    stdio: "inherit",
    shell: process.platform === "win32",
    env: { ...process.env, ...extraEnv },
  });
  if (result.status !== 0) {
    process.exit(result.status ?? 1);
  }
}

function main() {
  const args = process.argv.slice(2);
  if (args.includes("--clean")) {
    fs.rmSync(DESKTOP_CONFIG_PATH, { force: true });
    return;
  }

  const forceSigned = args.includes("--signed");
  const modeArg = args.find((a) => !a.startsWith("-")) || "local";
  const { mode, env } = loadFrontendModeEnv(modeArg);
  const payload = buildDesktopPayload(env);

  fs.writeFileSync(DESKTOP_CONFIG_PATH, JSON.stringify(payload, null, 2), "utf8");
  console.log(`[build-exe] mode=${mode} apiUrl=${payload.apiUrl} appUrl=${payload.appUrl || "(local)"}`);

  try {
    const buildArgs = mode === "local" ? ["run", "build"] : ["run", `build:${mode}`];
    runCommand("npm", buildArgs);

    const signingEnv = {};
    for (const key of ["CSC_LINK", "CSC_KEY_PASSWORD", "CSC_NAME", "WIN_CSC_LINK", "WIN_CSC_KEY_PASSWORD"]) {
      if (env[key] && !process.env[key]) signingEnv[key] = env[key];
    }
    const hasCert = Boolean(
      signingEnv.CSC_LINK || process.env.CSC_LINK || signingEnv.WIN_CSC_LINK || process.env.WIN_CSC_LINK,
    );
    const builderArgs = ["electron-builder", "--win"];
    if (forceSigned || (mode !== "local" && hasCert)) {
      builderArgs.push("-c.forceCodeSigning=true");
      console.log("[build-exe] Code signing enabled.");
    }
    runCommand("npx", builderArgs, signingEnv);
  } finally {
    fs.rmSync(DESKTOP_CONFIG_PATH, { force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    main();
  } catch (err) {
    console.error(err instanceof Error ? err.message : String(err));
    process.exit(1);
  }
}
