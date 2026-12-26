type KeyboardLockApi = {
  lock: (keyCodes?: string[]) => Promise<void>;
  unlock: () => void;
};

type ScreenDetailsApi = {
  screens: unknown[];
};

let wakeLock: WakeLockSentinel | null = null;

function keyboardApi(): KeyboardLockApi | null {
  const keyboard = (navigator as Navigator & { keyboard?: KeyboardLockApi }).keyboard;
  return keyboard ?? null;
}

export function blockedShortcutLabel(event: KeyboardEvent): string | null {
  const key = event.key;
  const upper = key.toUpperCase();
  if (key === "F12" || key === "F11" || key === "F5" || key === "PrintScreen") return key;
  if (event.altKey && (upper === "F4" || upper === "TAB" || key === "ArrowLeft" || key === "ArrowRight")) {
    return `Alt+${key}`;
  }
  if ((event.ctrlKey || event.metaKey) && event.shiftKey && (upper === "I" || upper === "J" || upper === "C")) {
    return `DevTools (${upper})`;
  }
  if ((event.ctrlKey || event.metaKey) && ["T", "N", "W", "R", "U", "S", "P"].includes(upper)) {
    return `Browser shortcut (${upper})`;
  }
  if ((event.ctrlKey || event.metaKey) && (key === "Tab" || upper === "TAB")) {
    return "Browser shortcut (Tab)";
  }
  return null;
}

export function fallbackDisplayCount(): number {
  const extScreen = window.screen as Screen & { isExtended?: boolean };
  return extScreen.isExtended === true ? 2 : 1;
}

export async function requestDisplayCount(): Promise<number> {
  const getter = (window as Window & { getScreenDetails?: () => Promise<ScreenDetailsApi> }).getScreenDetails;
  if (!getter) return fallbackDisplayCount();
  try {
    const details = await getter.call(window);
    return Math.max(1, details.screens.length);
  } catch {
    return fallbackDisplayCount();
  }
}

export function devtoolsLikely(): boolean {
  return window.outerWidth - window.innerWidth > 180 || window.outerHeight - window.innerHeight > 180;
}

export async function enterBrowserExamLock(): Promise<boolean> {
  let fullscreen = document.fullscreenElement !== null;
  if (!fullscreen && document.documentElement.requestFullscreen) {
    try {
      await document.documentElement.requestFullscreen();
      fullscreen = document.fullscreenElement !== null;
    } catch {
      fullscreen = false;
    }
  }
  const keyboard = keyboardApi();
  if (fullscreen && keyboard) {
    await keyboard.lock().catch(() => undefined);
  }
  try {
    wakeLock = (await navigator.wakeLock?.request("screen")) ?? null;
  } catch {
    wakeLock = null;
  }
  try {
    await navigator.clipboard.writeText("");
  } catch {
    // Clipboard write can be blocked until the page is focused.
  }
  document.documentElement.classList.add("exam-browser-lock");
  return fullscreen;
}

export async function leaveBrowserExamLock(): Promise<void> {
  keyboardApi()?.unlock();
  if (wakeLock) {
    await wakeLock.release().catch(() => undefined);
    wakeLock = null;
  }
  document.documentElement.classList.remove("exam-browser-lock");
  if (document.fullscreenElement) {
    await document.exitFullscreen().catch(() => undefined);
  }
}

export function bindExamPageGuards(
  onBlock: (signal: string, message: string, detail: string) => void,
): () => void {
  const onDrag = (event: Event) => {
    event.preventDefault();
  };
  const onPrint = (event: Event) => {
    event.preventDefault();
    onBlock("print_blocked", "Print is not allowed during the exam.", "The exam blocked printing.");
  };
  const onLeave = (event: BeforeUnloadEvent) => {
    event.preventDefault();
    event.returnValue = "";
  };
  document.addEventListener("dragstart", onDrag);
  document.addEventListener("drop", onDrag);
  window.addEventListener("beforeprint", onPrint);
  window.addEventListener("beforeunload", onLeave);
  return () => {
    document.removeEventListener("dragstart", onDrag);
    document.removeEventListener("drop", onDrag);
    window.removeEventListener("beforeprint", onPrint);
    window.removeEventListener("beforeunload", onLeave);
  };
}
