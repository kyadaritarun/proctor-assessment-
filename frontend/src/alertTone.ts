let audioCtx: AudioContext | null = null;
let lastToneAt = 0;

/** Plays a short, unobtrusive alert tone when a proctoring warning or flag appears. */
export function playAlertChime(serious = false): void {
  if (typeof window === "undefined") return;
  const now = performance.now();
  if (now - lastToneAt < 2_500) return;
  lastToneAt = now;
  try {
    const Ctor = window.AudioContext || (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) return;
    if (!audioCtx || audioCtx.state === "closed") audioCtx = new Ctor();
    if (audioCtx.state === "suspended") void audioCtx.resume();

    const start = audioCtx.currentTime;
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(serious ? 660 : 540, start);
    if (serious) osc.frequency.setValueAtTime(520, start + 0.11);

    gain.gain.setValueAtTime(0.001, start);
    gain.gain.exponentialRampToValueAtTime(0.06, start + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.001, start + (serious ? 0.24 : 0.14));

    osc.connect(gain);
    gain.connect(audioCtx.destination);
    osc.start(start);
    osc.stop(start + (serious ? 0.25 : 0.15));
  } catch {
    // Ignore blocked audio contexts cleanly.
  }
}
