import { createRequire } from "node:module";
import { describe, expect, it } from "vitest";

const require = createRequire(import.meta.url);
const {
  EXPLORER_WINDOWS_KEY,
  detectVirtualEnvironment,
  findProhibitedApps,
  findUnauthorizedApps,
  parseProcessLines,
  parseProcessSnapshot,
  parseTasklistCsv,
} = require("../electron/processGuard.cjs") as {
  EXPLORER_WINDOWS_KEY: string;
  detectVirtualEnvironment: (
    systemText: string,
    sessionName: string,
  ) => { isVirtualMachine: boolean; reason: string | null };
  parseTasklistCsv: (csv: string) => string[];
  parseProcessLines: (text: string) => string[];
  parseProcessSnapshot: (text: string) => {
    rows: Array<{ pid: number; exe: string; hasWindow: boolean; title: string }>;
    explorerFolders: number;
  };
  findProhibitedApps: (names: string[]) => Array<{ exe: string; label: string }>;
  findUnauthorizedApps: (
    processes: Array<{ pid: number; exe: string; hasWindow: boolean; title: string }>,
    selfPid?: number,
    explorerFolders?: number,
  ) => Array<{ exe: string; label: string }>;
};

describe("desktop background process guard", () => {
  it("parses Windows tasklist CSV and process lines", () => {
    const csv = [
      '"System Idle Process","0","Services","0","8 K"',
      '"Chrome.exe","1240","Console","1","120,000 K"',
      '"Discord.exe","8812","Console","1","90,000 K"',
      '"chrome.exe","1244","Console","1","45,000 K"',
    ].join("\r\n");

    expect(parseTasklistCsv(csv)).toEqual(["system idle process", "chrome.exe", "discord.exe"]);
    expect(parseProcessLines("Chrome\r\nDiscord\r\nobs64.exe\r\n")).toEqual(["chrome.exe", "discord.exe", "obs64.exe"]);
  });

  it("identifies prohibited background apps and ignores allowed processes", () => {
    const detected = findProhibitedApps([
      "explorer.exe",
      "svchost.exe",
      "proctor assessment.exe",
      "chrome.exe",
      "OBS64.exe",
      "AnyDesk.exe",
    ]);

    expect(detected).toEqual([
      { exe: "anydesk.exe", label: "AnyDesk" },
      { exe: "chrome.exe", label: "Google Chrome" },
      { exe: "obs64.exe", label: "OBS Studio" },
    ]);
  });

  it("detects all windowed user apps, silent prohibited apps, and open Explorer folders while protecting OS & self", () => {
    const snapshot = [
      "EXPLORER_FOLDERS|2",
      "4|System|0|",
      "100|Proctor Assessment|1|Proctor Assessment",
      "200|svchost|0|",
      "250|python|0|",
      "300|Antigravity|1|Proctor Assessment - Antigravity",
      "400|Notepad|1|notes.txt - Notepad",
      "500|Discord|0|",
      "600|TextInputHost|1|",
    ].join("\r\n");

    const parsed = parseProcessSnapshot(snapshot);
    expect(parsed.explorerFolders).toBe(2);

    const unauthorized = findUnauthorizedApps(parsed.rows, 100, parsed.explorerFolders);
    expect(unauthorized).toEqual([
      { exe: "antigravity.exe", label: "Antigravity" },
      { exe: "discord.exe", label: "Discord" },
      { exe: EXPLORER_WINDOWS_KEY, label: "File Explorer windows" },
      { exe: "notepad.exe", label: "Notepad" },
    ]);
  });

  it("detects VM hardware signatures and RDP sessions while allowing physical hardware", () => {
    expect(detectVirtualEnvironment("VMware, Inc. VMware Virtual Platform", "Console")).toMatchObject({
      isVirtualMachine: true,
    });
    expect(detectVirtualEnvironment("Oracle Corporation VirtualBox", "Console")).toMatchObject({
      isVirtualMachine: true,
    });
    expect(detectVirtualEnvironment("Dell Inc. Latitude 5430", "RDP-Tcp#0")).toMatchObject({
      isVirtualMachine: true,
    });
    expect(detectVirtualEnvironment("LENOVO 20XW003AUS", "Console")).toEqual({
      isVirtualMachine: false,
      reason: null,
    });
  });
});
