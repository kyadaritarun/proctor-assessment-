export type RiskLevel = "low" | "medium" | "high";

export interface IntegrityEvent {
  signal: string;
  level: string;
  review?: string | null;
}

export interface IntegritySummary {
  trustScore: number;
  riskLevel: RiskLevel;
  strikes: number;
}

const CRITICAL_SIGNALS = new Set(["identity_mismatch", "second_face", "virtual_camera", "exam_locked", "background_app", "devtools_open"]);
const MAJOR_SIGNALS = new Set(["left_exam", "camera_off", "microphone_off", "fullscreen_exit"]);

/** Computes a 0-100 integrity score, risk band, and strike count from un-dismissed events. */
export function evaluateIntegrity(events: readonly IntegrityEvent[]): IntegritySummary {
  let penalty = 0;
  let strikes = 0;
  for (const event of events) {
    if (event.review === "dismissed") continue;
    const serious = event.level === "flag" || event.level === "live";
    if (serious) strikes += 1;
    if (CRITICAL_SIGNALS.has(event.signal)) {
      penalty += 25;
    } else if (MAJOR_SIGNALS.has(event.signal)) {
      penalty += 15;
    } else if (serious) {
      penalty += 10;
    } else if (event.level === "nudge") {
      penalty += 3;
    }
  }
  const trustScore = Math.max(0, Math.min(100, 100 - penalty));
  const riskLevel: RiskLevel = trustScore >= 80 ? "low" : trustScore >= 55 ? "medium" : "high";
  return { trustScore, riskLevel, strikes };
}
