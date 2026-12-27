export function desktopBridge() {
  if (typeof window === "undefined") return null;
  return window.proctorDesktop ?? null;
}
