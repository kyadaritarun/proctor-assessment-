const { execFile } = require("node:child_process");

const EXPLORER_WINDOWS_KEY = "__explorer_windows__";

const PROHIBITED_APPS = new Map([
  ["chrome.exe", "Google Chrome"],
  ["msedge.exe", "Microsoft Edge"],
  ["firefox.exe", "Mozilla Firefox"],
  ["brave.exe", "Brave Browser"],
  ["opera.exe", "Opera Browser"],
  ["vivaldi.exe", "Vivaldi Browser"],
  ["arc.exe", "Arc Browser"],
  ["obs64.exe", "OBS Studio"],
  ["obs32.exe", "OBS Studio"],
  ["streamlabs desktop.exe", "Streamlabs"],
  ["manycam.exe", "ManyCam"],
  ["bandicam.exe", "Bandicam"],
  ["sharex.exe", "ShareX"],
  ["snippingtool.exe", "Snipping Tool"],
  ["screenclippinghost.exe", "Screen Snipping"],
  ["teamviewer.exe", "TeamViewer"],
  ["anydesk.exe", "AnyDesk"],
  ["rustdesk.exe", "RustDesk"],
  ["parsec.exe", "Parsec"],
  ["mstsc.exe", "Remote Desktop"],
  ["discord.exe", "Discord"],
  ["slack.exe", "Slack"],
  ["teams.exe", "Microsoft Teams"],
  ["ms-teams.exe", "Microsoft Teams"],
  ["telegram.exe", "Telegram"],
  ["whatsapp.exe", "WhatsApp"],
  ["chatgpt.exe", "ChatGPT"],
  ["claude.exe", "Claude"],
]);

/** Processes essential to Windows desktop, drivers, audio/video, or Proctor Assessment itself. */
const PROTECTED_SYSTEM_EXES = new Set([
  "electron.exe",
  "proctor assessment.exe",
  "proctor-assessment.exe",
  "system",
  "idle",
  "registry",
  "memory compression",
  "smss.exe",
  "csrss.exe",
  "wininit.exe",
  "services.exe",
  "lsass.exe",
  "svchost.exe",
  "fontdrvhost.exe",
  "winlogon.exe",
  "dwm.exe",
  "sihost.exe",
  "taskhostw.exe",
  "explorer.exe",
  "ctfmon.exe",
  "conhost.exe",
  "runtimebroker.exe",
  "dllhost.exe",
  "spoolsv.exe",
  "wudfhost.exe",
  "applicationframehost.exe",
  "shellexperiencehost.exe",
  "startmenuexperiencehost.exe",
  "searchhost.exe",
  "searchapp.exe",
  "textinputhost.exe",
  "lockapp.exe",
  "systemsettings.exe",
  "widgetservice.exe",
  "widgets.exe",
  "phoneexperiencehost.exe",
  "securityhealthsystray.exe",
  "securityhealthservice.exe",
  "msedgewebview2.exe",
  "webviewhost.exe",
  "smartscreen.exe",
  "audiodg.exe",
  "nvcontainer.exe",
  "nvdisplay.container.exe",
  "igfxem.exe",
  "igfxhk.exe",
  "igfxsrvc.exe",
  "rtkauduservice64.exe",
]);

function normalizeExe(name) {
  const clean = String(name || "").trim().toLowerCase();
  if (!clean) return "";
  return clean.endsWith(".exe") ? clean : `${clean}.exe`;
}

function formatAppLabel(exe) {
  const known = PROHIBITED_APPS.get(exe);
  if (known) return known;
  const stem = exe.replace(/\.exe$/i, "");
  return stem ? stem.charAt(0).toUpperCase() + stem.slice(1) : exe;
}

/** Extracts unique lowercase executable names from `tasklist /FO CSV /NH` output. */
function parseTasklistCsv(csvText) {
  const names = new Set();
  for (const rawLine of String(csvText || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line.startsWith('"')) continue;
    const endQuote = line.indexOf('"', 1);
    if (endQuote <= 1) continue;
    names.add(line.slice(1, endQuote).toLowerCase());
  }
  return Array.from(names);
}

/** Normalizes process lines from .NET GetProcesses() (`chrome`) or executable names (`chrome.exe`). */
function parseProcessLines(text) {
  const names = new Set();
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const exe = normalizeExe(rawLine);
    if (exe) names.add(exe);
  }
  return Array.from(names);
}

/** Parses `pid|name|hasWindow|title` rows from PowerShell snapshot output. */
function parseProcessSnapshot(text) {
  const rows = [];
  let explorerFolders = 0;
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    if (line.startsWith("EXPLORER_FOLDERS|")) {
      explorerFolders = Math.max(0, Number.parseInt(line.split("|")[1] || "0", 10) || 0);
      continue;
    }
    const parts = line.split("|");
    if (parts.length < 3) continue;
    const pid = Number.parseInt(parts[0], 10);
    const exe = normalizeExe(parts[1]);
    const hasWindow = parts[2] === "1";
    const title = parts.slice(3).join("|").trim();
    if (!Number.isFinite(pid) || !exe) continue;
    rows.push({ pid, exe, hasWindow, title });
  }
  return { rows, explorerFolders };
}

/** Matches running process names against known prohibited exam background apps. */
function findProhibitedApps(processNames) {
  const found = [];
  const seen = new Set();
  for (const name of processNames) {
    const exe = normalizeExe(name);
    const label = PROHIBITED_APPS.get(exe);
    if (!label || seen.has(exe)) continue;
    seen.add(exe);
    found.push({ exe, label });
  }
  return found.sort((a, b) => a.label.localeCompare(b.label));
}

/** Identifies all open windowed desktop apps plus known silent prohibited apps. */
function findUnauthorizedApps(processes, selfPid = -1, explorerFolders = 0) {
  const byExe = new Map();
  for (const proc of processes) {
    const exe = normalizeExe(proc.exe);
    if (!exe || proc.pid === selfPid || PROTECTED_SYSTEM_EXES.has(exe)) continue;
    const prohibited = PROHIBITED_APPS.has(exe);
    const windowed = Boolean(proc.hasWindow && proc.title);
    if (!prohibited && !windowed) continue;
    if (!byExe.has(exe)) {
      byExe.set(exe, { exe, label: formatAppLabel(exe) });
    }
  }
  if (explorerFolders > 0) {
    byExe.set(EXPLORER_WINDOWS_KEY, { exe: EXPLORER_WINDOWS_KEY, label: "File Explorer windows" });
  }
  return Array.from(byExe.values()).sort((a, b) => a.label.localeCompare(b.label));
}

function runCommand(file, args) {
  return new Promise((resolve) => {
    execFile(file, args, { windowsHide: true, timeout: 4500 }, (error, stdout) => {
      if (error) {
        resolve("");
        return;
      }
      resolve(stdout || "");
    });
  });
}

async function scanProhibitedApps() {
  if (process.platform !== "win32") return [];
  const script = [
    "$f=0; try { $f=@((New-Object -ComObject Shell.Application).Windows()).Count } catch {}; Write-Output \"EXPLORER_FOLDERS|$f\"",
    "[System.Diagnostics.Process]::GetProcesses() | ForEach-Object { $w = ($_.MainWindowHandle -ne [IntPtr]::Zero -and $_.MainWindowTitle.Trim().Length -gt 0); Write-Output \"$($_.Id)|$($_.ProcessName)|$(if($w){1}else{0})|$($_.MainWindowTitle)\" }",
  ].join("; ");
  const stdout = await runCommand("powershell", ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]);
  if (stdout) {
    const { rows, explorerFolders } = parseProcessSnapshot(stdout);
    return findUnauthorizedApps(rows, process.pid, explorerFolders);
  }
  const csv = await runCommand("tasklist", ["/FO", "CSV", "/NH"]);
  return findProhibitedApps(parseTasklistCsv(csv));
}

async function closeProhibitedApps(exes) {
  if (process.platform !== "win32") return [];
  const current = await scanProhibitedApps();
  const requested = exes && exes.length > 0
    ? new Set(exes.map((item) => String(item).toLowerCase()))
    : new Set(current.map((item) => item.exe));

  const hasExplorer = requested.has(EXPLORER_WINDOWS_KEY) || current.some((item) => item.exe === EXPLORER_WINDOWS_KEY);
  if (hasExplorer) {
    await runCommand("powershell", [
      "-NoLogo",
      "-NoProfile",
      "-NonInteractive",
      "-Command",
      "try { (New-Object -ComObject Shell.Application).Windows() | ForEach-Object { $_.Quit() } } catch {}",
    ]);
  }

  const exeTargets = Array.from(requested)
    .map(normalizeExe)
    .filter((exe) => exe && exe !== EXPLORER_WINDOWS_KEY && !PROTECTED_SYSTEM_EXES.has(exe));

  await Promise.all(exeTargets.map((exe) => runCommand("taskkill", ["/F", "/IM", exe])));
  return scanProhibitedApps();
}

const VM_PATTERN = /\b(vmware|virtualbox|vbox|qemu|kvm|bochs|xen|parallels)\b|virtual\s*machine/i;

/** Detects virtual machine hardware signatures or Windows RDP remote sessions. */
function detectVirtualEnvironment(systemText, sessionName) {
  if (sessionName && /^rdp-/i.test(String(sessionName).trim())) {
    return { isVirtualMachine: true, reason: "Remote Desktop (RDP) session detected." };
  }
  if (systemText && VM_PATTERN.test(String(systemText))) {
    return { isVirtualMachine: true, reason: "Virtual machine environment detected." };
  }
  return { isVirtualMachine: false, reason: null };
}

async function checkVirtualEnvironment() {
  if (process.platform !== "win32") return { isVirtualMachine: false, reason: null };
  const stdout = await runCommand("powershell", [
    "-NoLogo",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    "try { $c = Get-CimInstance Win32_ComputerSystem; Write-Output \"$($c.Manufacturer) $($c.Model)\" } catch {}",
  ]);
  return detectVirtualEnvironment(stdout, process.env.SESSIONNAME || "");
}

module.exports = {
  EXPLORER_WINDOWS_KEY,
  PROHIBITED_APPS,
  PROTECTED_SYSTEM_EXES,
  parseTasklistCsv,
  parseProcessLines,
  parseProcessSnapshot,
  findProhibitedApps,
  findUnauthorizedApps,
  detectVirtualEnvironment,
  checkVirtualEnvironment,
  scanProhibitedApps,
  closeProhibitedApps,
};
