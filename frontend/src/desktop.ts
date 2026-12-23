export interface ProhibitedApp {
  exe: string;
  label: string;
}

export interface DesktopEnvironment {
  isPackaged: boolean;
  displayCount: number;
  prohibitedApps: ProhibitedApp[];
  isVirtualMachine?: boolean;
  vmReason?: string | null;
}

export interface ProctorDesktopBridge {
  isDesktop: boolean;
  setExamLock: (locked: boolean) => Promise<{ locked: boolean }>;
  scanEnvironment: () => Promise<DesktopEnvironment>;
  closeProhibitedApps: (exes: string[]) => Promise<{ remaining: ProhibitedApp[] }>;
  closeAllBackgroundApps: () => Promise<{ remaining: ProhibitedApp[] }>;
  onFocusLost: (callback: () => void) => () => void;
}

declare global {
  interface Window {
    proctorDesktop?: ProctorDesktopBridge;
  }
}

export function desktopBridge(): ProctorDesktopBridge | null {
  if (typeof window === "undefined") return null;
  return window.proctorDesktop ?? null;
}
