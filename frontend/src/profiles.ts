export type ProfileId = "practice" | "hiring" | "senior" | "licensure";

export type ResponseLevel = "log" | "nudge" | "flag" | "live";

export interface Profile {
  id: ProfileId;
  label: string;
  detail: string;
  durationMs: number;
  allowBreak: boolean;
  lookAwayFirstMs: number;
  lookAwaySecondMs: number;
  faceFirstMs: number;
  facePauseMs: number;
  voiceFirstMs: number;
  voiceSecondMs: number;
  secondFaceMs: number;
  gazeFirstMs: number;
  gazeSecondMs: number;
  livenessMs: number;
  maxStrikes: number;
  lookAway: ResponseLevel;
  faceMissing: ResponseLevel;
  secondFace: ResponseLevel;
  leftExam: ResponseLevel;
  otherVoice: ResponseLevel;
  cameraOff: ResponseLevel;
  microphoneOff: ResponseLevel;
}

export const PROFILES: readonly Profile[] = [
  {
    id: "practice",
    label: "Practice",
    detail: "Short sitting. Voice is logged, not shown.",
    durationMs: 10 * 60 * 1000,
    allowBreak: false,
    lookAwayFirstMs: 500,
    lookAwaySecondMs: 6_000,
    faceFirstMs: 800,
    facePauseMs: 20_000,
    voiceFirstMs: 4_000,
    voiceSecondMs: 10_000,
    secondFaceMs: 1_000,
    gazeFirstMs: 2_000,
    gazeSecondMs: 7_000,
    livenessMs: 35_000,
    maxStrikes: Number.POSITIVE_INFINITY,
    lookAway: "log",
    faceMissing: "nudge",
    secondFace: "nudge",
    leftExam: "nudge",
    otherVoice: "log",
    cameraOff: "flag",
    microphoneOff: "flag",
  },
  {
    id: "hiring",
    label: "Hiring screen",
    detail: "Voice shows a text line after 4 seconds.",
    durationMs: 20 * 60 * 1000,
    allowBreak: false,
    lookAwayFirstMs: 500,
    lookAwaySecondMs: 6_000,
    faceFirstMs: 800,
    facePauseMs: 20_000,
    voiceFirstMs: 4_000,
    voiceSecondMs: 10_000,
    secondFaceMs: 1_000,
    gazeFirstMs: 1_500,
    gazeSecondMs: 6_000,
    livenessMs: 35_000,
    maxStrikes: 5,
    lookAway: "nudge",
    faceMissing: "flag",
    secondFace: "flag",
    leftExam: "flag",
    otherVoice: "nudge",
    cameraOff: "flag",
    microphoneOff: "flag",
  },
  {
    id: "senior",
    label: "Senior case",
    detail: "Longer sitting. Voice waits 8 seconds, and you may take a break.",
    durationMs: 45 * 60 * 1000,
    allowBreak: true,
    lookAwayFirstMs: 800,
    lookAwaySecondMs: 8_000,
    faceFirstMs: 1_000,
    facePauseMs: Number.POSITIVE_INFINITY,
    voiceFirstMs: 8_000,
    voiceSecondMs: 14_000,
    secondFaceMs: 1_000,
    gazeFirstMs: 2_000,
    gazeSecondMs: 7_000,
    livenessMs: 40_000,
    maxStrikes: 6,
    lookAway: "nudge",
    faceMissing: "nudge",
    secondFace: "flag",
    leftExam: "flag",
    otherVoice: "nudge",
    cameraOff: "flag",
    microphoneOff: "flag",
  },
  {
    id: "licensure",
    label: "Licensure",
    detail: "Voice flags at 4 seconds. A reviewer is treated as already watching.",
    durationMs: 30 * 60 * 1000,
    allowBreak: false,
    lookAwayFirstMs: 500,
    lookAwaySecondMs: 6_000,
    faceFirstMs: 800,
    facePauseMs: 20_000,
    voiceFirstMs: 4_000,
    voiceSecondMs: 10_000,
    secondFaceMs: 1_000,
    gazeFirstMs: 1_200,
    gazeSecondMs: 5_000,
    livenessMs: 30_000,
    maxStrikes: 3,
    lookAway: "flag",
    faceMissing: "live",
    secondFace: "live",
    leftExam: "live",
    otherVoice: "flag",
    cameraOff: "live",
    microphoneOff: "live",
  },
];

export function profileById(id: ProfileId): Profile {
  const found = PROFILES.find((profile) => profile.id === id);
  if (!found) throw new Error(`Unknown profile ${id}`);
  return found;
}
