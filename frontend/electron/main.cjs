const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { app, BrowserWindow, clipboard, desktopCapturer, ipcMain, Menu, screen, session } = require("electron");
const { isAllowedAppPermission, proxyApiRequest } = require("./apiProxy.cjs");
const { checkVirtualEnvironment, closeProhibitedApps, scanProhibitedApps } = require("./processGuard.cjs");

function loadEnvFiles() {
  const envMode = (process.env.PROCTOR_ENV || "").trim();
  const names = envMode ? [`.env.${envMode}`, ".env"] : [".env"];
  const candidates = names.flatMap((name) => [
    path.join(path.dirname(process.execPath), name),
    ...(process.resourcesPath ? [path.join(process.resourcesPath, name)] : []),
    path.resolve(__dirname, "..", name),
  ]);
  for (const envFile of candidates) {
    try {
      if (!fs.existsSync(envFile)) continue;
      for (const rawLine of fs.readFileSync(envFile, "utf8").split(/\r?\n/)) {
        const line = rawLine.trim();
        if (!line || line.startsWith("#") || !line.includes("=")) continue;
        const eq = line.indexOf("=");
        const key = line.slice(0, eq).trim();
        const value = line.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
        if (key && !(key in process.env)) {
          process.env[key] = value;
        }
      }
    } catch {
      // Ignore unreadable optional .env file.
    }
  }
}

loadEnvFiles();

const DEV_URL = process.env.PROCTOR_DEV_URL || `http://127.0.0.1:${process.env.VITE_DEV_PORT || 5173}`;
const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".wasm": "application/wasm",
  ".task": "application/octet-stream",
  ".bin": "application/octet-stream",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".ico": "image/x-icon",
};

let mainWindow = null;
let localServer = null;
let examLocked = false;
let allowClose = false;

function readProctorConfig() {
  const names = ["proctor-config.json", "desktop-config.json"];
  const candidates = [
    ...names.map((name) => path.join(path.dirname(process.execPath), name)),
    ...(process.resourcesPath ? names.map((name) => path.join(process.resourcesPath, name)) : []),
    ...names.map((name) => path.join(__dirname, name)),
    ...names.map((name) => path.join(__dirname, "..", name)),
  ];
  for (const candidate of candidates) {
    try {
      if (!fs.existsSync(candidate)) continue;
      return JSON.parse(fs.readFileSync(candidate, "utf8"));
    } catch {
      // Ignore malformed optional config file.
    }
  }
  return null;
}

function resolveBackendUrl() {
  if (process.env.PROCTOR_API_URL) return process.env.PROCTOR_API_URL;
  const parsed = readProctorConfig();
  if (parsed && typeof parsed.apiUrl === "string" && parsed.apiUrl.trim()) {
    return parsed.apiUrl.trim();
  }
  return "http://127.0.0.1:8000";
}

function resolveDesktopSecret() {
  const envSecret = (process.env.PROCTOR_DESKTOP_SECRET || "").trim();
  if (envSecret) return envSecret;
  const parsed = readProctorConfig();
  if (parsed && typeof parsed.desktopSecret === "string" && parsed.desktopSecret.trim()) {
    return parsed.desktopSecret.trim();
  }
  return "";
}

function startDistServer(distDir, apiBase) {
  const clientVersion = app.getVersion();
  const desktopSecret = resolveDesktopSecret();
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const reqPath = (req.url || "/").split("?")[0];
      if (reqPath.startsWith("/api")) {
        proxyApiRequest(req, res, apiBase, { clientVersion, desktopSecret });
        return;
      }
      const relative = reqPath === "/" ? "index.html" : reqPath.replace(/^\/+/, "");
      const candidate = path.resolve(distDir, relative);
      const safePath = (candidate === distDir || candidate.startsWith(distDir + path.sep))
        && fs.existsSync(candidate)
        && fs.statSync(candidate).isFile()
        ? candidate
        : path.join(distDir, "index.html");
      const ext = path.extname(safePath).toLowerCase();
      const cacheable = reqPath.startsWith("/assets/") || reqPath.startsWith("/models/") || reqPath.startsWith("/mediapipe/");
      res.writeHead(200, {
        "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
        ...(cacheable ? { "Cache-Control": "public, max-age=3600" } : {}),
      });
      fs.createReadStream(safePath).pipe(res);
    });
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, url: `http://127.0.0.1:${addr.port}` });
    });
  });
}

function isBlockedNavKey(input) {
  const key = (input.key || "").toUpperCase();
  if (key === "F12" || key === "F11" || key === "PRINTSCREEN") return true;
  if (examLocked && (key === "F5" || (input.alt && (key === "F4" || key === "ARROWLEFT" || key === "ARROWRIGHT")))) {
    return true;
  }
  const mod = input.control || input.meta;
  if (mod && input.shift && (key === "I" || key === "J" || key === "C")) return true;
  if (mod && ["T", "N", "W", "R", "U", "S", "P"].includes(key)) return true;
  if (mod && key === "TAB") return true;
  return false;
}

function setLockMode(locked) {
  examLocked = Boolean(locked);
  if (!mainWindow || mainWindow.isDestroyed()) return { locked: examLocked };
  mainWindow.setKiosk(examLocked);
  mainWindow.setAlwaysOnTop(examLocked, "screen-saver");
  mainWindow.setContentProtection(examLocked);
  mainWindow.setClosable(!examLocked);
  if (examLocked) {
    clipboard.clear();
    mainWindow.focus();
  }
  return { locked: examLocked };
}

async function createWindow() {
  Menu.setApplicationMenu(null);

  const useDevServer = !app.isPackaged && process.env.PROCTOR_USE_DIST !== "1";
  let appUrl = DEV_URL;
  if (!useDevServer) {
    const distDir = path.resolve(__dirname, "..", "dist");
    const started = await startDistServer(distDir, resolveBackendUrl());
    localServer = started.server;
    appUrl = started.url;
  }
  const allowedOrigin = new URL(appUrl).origin;

  session.defaultSession.setPermissionCheckHandler((webContents, permission, requestingOrigin) => {
    const rawOrigin = requestingOrigin || (webContents && typeof webContents.getURL === "function" ? webContents.getURL() : "");
    return isAllowedAppPermission(permission, rawOrigin, allowedOrigin);
  });
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
    const rawUrl = (details && details.requestingUrl) || (webContents && typeof webContents.getURL === "function" ? webContents.getURL() : "");
    callback(isAllowedAppPermission(permission, rawUrl, allowedOrigin));
  });
  if (typeof session.defaultSession.setDisplayMediaRequestHandler === "function") {
    session.defaultSession.setDisplayMediaRequestHandler(async (_request, callback) => {
      try {
        const sources = await desktopCapturer.getSources({ types: ["screen"] });
        if (sources.length > 0) {
          callback({ video: sources[0] });
          return;
        }
      } catch {
        // Deny cleanly if no screen source is accessible.
      }
      callback({ video: null });
    });
  }

  mainWindow = new BrowserWindow({
    width: 1280,
    height: 820,
    minWidth: 960,
    minHeight: 680,
    show: false,
    backgroundColor: "#e7edf3",
    title: "Proctor Assessment",
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      devTools: !app.isPackaged,
    },
  });
  mainWindow.once("ready-to-show", () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.maximize();
      mainWindow.show();
    }
  });

  mainWindow.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  mainWindow.webContents.on("will-navigate", (event, targetUrl) => {
    if (!targetUrl.startsWith(allowedOrigin)) {
      event.preventDefault();
    }
  });
  mainWindow.webContents.on("before-input-event", (event, input) => {
    if (isBlockedNavKey(input)) {
      event.preventDefault();
    }
  });
  mainWindow.on("focus", () => {
    if (examLocked) clipboard.clear();
  });
  mainWindow.on("blur", () => {
    if (!examLocked || !mainWindow || mainWindow.isDestroyed()) return;
    mainWindow.webContents.send("proctor:focus-lost");
    setTimeout(() => {
      if (examLocked && mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.setAlwaysOnTop(true, "screen-saver");
        mainWindow.focus();
      }
    }, 60);
  });
  mainWindow.on("close", (event) => {
    if (examLocked && !allowClose) {
      event.preventDefault();
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send("proctor:focus-lost");
      }
    }
  });

  await mainWindow.loadURL(appUrl);
}

const gotSingleLock = app.requestSingleInstanceLock();
if (!gotSingleLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (!mainWindow) return;
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  });

  ipcMain.handle("proctor:set-exam-lock", (_event, locked) => setLockMode(locked));
  ipcMain.handle("proctor:scan-environment", async () => {
    const [prohibitedApps, vm] = await Promise.all([scanProhibitedApps(), checkVirtualEnvironment()]);
    return {
      isPackaged: app.isPackaged,
      displayCount: screen.getAllDisplays().length,
      prohibitedApps,
      isVirtualMachine: vm.isVirtualMachine,
      vmReason: vm.reason,
    };
  });
  ipcMain.handle("proctor:close-prohibited-apps", async (_event, exes) => ({
    remaining: await closeProhibitedApps(exes),
  }));

  app.whenReady().then(createWindow);

  app.on("before-quit", () => {
    allowClose = true;
    setLockMode(false);
    localServer?.close();
  });

  app.on("window-all-closed", () => {
    app.quit();
  });
}
