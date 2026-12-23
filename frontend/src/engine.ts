import { envNumber } from "./config";
import type { Profile, ResponseLevel } from "./profiles";

export type SignalId =
  | "reading_aloud"
  | "other_voice"
  | "other_voice_continued"
  | "look_away"
  | "look_away_continued"
  | "gaze_away"
  | "gaze_away_continued"
  | "liveness_check"
  | "liveness_failed"
  | "face_missing"
  | "face_paused"
  | "second_face"
  | "left_exam"
  | "camera_off"
  | "microphone_off"
  | "virtual_camera"
  | "prohibited_object"
  | "flat_mic";

export interface Observation {
  t: number;
  faceCount: number;
  yawDeg: number | null;
  pitchDeg?: number | null;
  gazeAway?: boolean;
  livenessStale?: boolean;
  virtualCamera?: boolean;
  prohibitedObject?: string | null;
  micFlatlined?: boolean;
  mouthOpen: boolean;
  voice: boolean;
  examFocused: boolean;
  onBreak: boolean;
  cameraLive: boolean;
  microphoneLive: boolean;
}

export interface BlendshapeScore {
  categoryName: string;
  score: number;
}

export interface HeadLandmark {
  x: number;
  y: number;
}

export const LOOK_AWAY_DEG = envNumber("VITE_LOOK_AWAY_DEG", 15);
const PITCH_NEUTRAL_RATIO = 0.12;
const PITCH_SCALE_DEG = 120;

/** Horizontal head turn in degrees (0 = facing camera; +/- = left/right). */
export function yawFrom(landmarks: readonly Pick<HeadLandmark, "x">[]): number | null {
  const nose = landmarks[1];
  const left = landmarks[234];
  const right = landmarks[454];
  if (!nose || !left || !right) return null;
  const span = right.x - left.x;
  if (Math.abs(span) < 0.01) return null;
  return ((nose.x - left.x) / span - 0.5) * 90;
}

/** Vertical head tilt in degrees (< 0 = looking up, > 0 = looking down). */
export function pitchFrom(landmarks: readonly Pick<HeadLandmark, "y">[]): number | null {
  const nose = landmarks[1];
  const brow = landmarks[10];
  const chin = landmarks[152];
  const left = landmarks[234];
  const right = landmarks[454];
  if (!nose || !brow || !chin || !left || !right) return null;
  const faceH = chin.y - brow.y;
  if (Math.abs(faceH) < 0.01) return null;
  const earY = (left.y + right.y) / 2;
  return ((nose.y - earY) / faceH - PITCH_NEUTRAL_RATIO) * PITCH_SCALE_DEG;
}

/** True when head yaw or pitch exceeds the allowed screen-facing cone. */
export function isLookingAway(yawDeg: number | null, pitchDeg?: number | null): boolean {
  const sideways = yawDeg !== null && Math.abs(yawDeg) > LOOK_AWAY_DEG;
  const vertical = pitchDeg !== undefined && pitchDeg !== null && Math.abs(pitchDeg) > LOOK_AWAY_DEG;
  return sideways || vertical;
}

const GAZE_THRESHOLD = 0.56;

function blendshape(shapes: readonly BlendshapeScore[], name: string): number {
  return shapes.find((shape) => shape.categoryName === name)?.score ?? 0;
}

/** True when eye blendshapes indicate sustained off-screen sideways, upward, or downward gaze. */
export function gazeAwayFrom(shapes: readonly BlendshapeScore[]): boolean {
  const lookLeft = Math.min(blendshape(shapes, "eyeLookOutLeft"), blendshape(shapes, "eyeLookInRight"));
  const lookRight = Math.min(blendshape(shapes, "eyeLookOutRight"), blendshape(shapes, "eyeLookInLeft"));
  const lookUp = (blendshape(shapes, "eyeLookUpLeft") + blendshape(shapes, "eyeLookUpRight")) / 2;
  const lookDown = (blendshape(shapes, "eyeLookDownLeft") + blendshape(shapes, "eyeLookDownRight")) / 2;
  return lookLeft > GAZE_THRESHOLD || lookRight > GAZE_THRESHOLD || lookUp > GAZE_THRESHOLD || lookDown > 0.6;
}

/** Returns peak blink score across both eyes (0..1). */
export function blinkScoreFrom(shapes: readonly BlendshapeScore[]): number {
  return Math.max(blendshape(shapes, "eyeBlinkLeft"), blendshape(shapes, "eyeBlinkRight"));
}

function lookAwayDetail(yawDeg: number | null, pitchDeg?: number | null): string {
  const sideways = yawDeg !== null && Math.abs(yawDeg) > LOOK_AWAY_DEG;
  const vertical = pitchDeg !== undefined && pitchDeg !== null && Math.abs(pitchDeg) > LOOK_AWAY_DEG;
  if (sideways && vertical) return `Head turned sideways and tilted up/down past ${LOOK_AWAY_DEG} degrees.`;
  if (vertical) {
    return (pitchDeg ?? 0) < 0
      ? `Head tilted up past ${LOOK_AWAY_DEG} degrees.`
      : `Head tilted down past ${LOOK_AWAY_DEG} degrees.`;
  }
  return `Head turned sideways past ${LOOK_AWAY_DEG} degrees.`;
}

export interface ExamEvent {
  id: string;
  at: number;
  signal: SignalId;
  level: ResponseLevel;
  message: string;
  detail: string;
}

export interface EngineFrame {
  banner: string | null;
  pause: boolean;
  status: "clear" | "nudged" | "flagged" | "paused";
  emitted: ExamEvent[];
}

interface Latch {
  since: number | null;
  stage: 0 | 1 | 2;
}

interface BannerCandidate {
  signal: SignalId;
  level: ResponseLevel;
  message: string;
  rank: number;
  levelScore: number;
}

const COPY = {
  otherVoice: "Keep the room quiet.",
  otherVoiceContinued: "Still hearing a voice. Keep the room quiet.",
  lookAway: "Look back at the screen.",
  lookAwayContinued: "Still looking away. Look back at the screen.",
  gazeAway: "Keep your eyes on the exam screen.",
  gazeAwayContinued: "Eyes stayed off-screen. Focus on the exam.",
  livenessCheck: "Blink naturally so the camera confirms a live face.",
  livenessFailed: "No natural blink detected. Keep live camera clear.",
  faceMissing: "Face not in frame. Sit so your face fills the guide.",
  facePaused: "Exam paused. Sit back in frame to continue.",
  secondFace: "Only you should be in frame.",
  leftExam: "Return to the exam to continue.",
  cameraOff: "Camera is off. Turn the camera back on.",
  microphoneOff: "Microphone is off. Turn the microphone back on.",
  virtualCamera: "Virtual camera detected. Use a physical camera.",
  prohibitedObject: "Remove unauthorized items (phone/book) from view.",
  flatMic: "Microphone receives zero audio. Check hardware mute.",
};

const LEVEL_SCORE: Record<ResponseLevel, number> = {
  log: 0,
  nudge: 1,
  flag: 2,
  live: 3,
};

function emptyLatch(): Latch {
  return { since: null, stage: 0 };
}

function escalated(level: ResponseLevel): ResponseLevel | null {
  if (level === "nudge") return "flag";
  return null;
}

function shown(level: ResponseLevel, message: string): string | null {
  if (level === "log") return null;
  if (level === "live") return `A reviewer is watching. ${message}`;
  return message;
}

export class SignalEngine {
  private voice = emptyLatch();
  private reading = emptyLatch();
  private look = emptyLatch();
  private gaze = emptyLatch();
  private liveness = emptyLatch();
  private face = emptyLatch();
  private second = emptyLatch();
  private left = emptyLatch();
  private camera = emptyLatch();
  private microphone = emptyLatch();
  private virtualCam = emptyLatch();
  private objectWatch = emptyLatch();
  private flatMic = emptyLatch();
  private serial = 0;

  constructor(private readonly profile: Profile) {}

  update(obs: Observation): EngineFrame {
    if (obs.onBreak) {
      this.reset();
      return { banner: null, pause: true, status: "paused", emitted: [] };
    }

    const emitted: ExamEvent[] = [];
    const banners: BannerCandidate[] = [];
    const cameraOff = !obs.cameraLive;
    const microphoneOff = !obs.microphoneLive;
    const canSee = obs.cameraLive;
    const readingAloud = canSee && obs.voice && obs.mouthOpen && obs.faceCount === 1;
    const otherVoice = obs.microphoneLive && obs.voice && !readingAloud;
    const lookingAway = canSee && obs.faceCount === 1 && isLookingAway(obs.yawDeg, obs.pitchDeg);
    const gazeAway = canSee && obs.faceCount === 1 && !lookingAway && Boolean(obs.gazeAway);
    const livenessStale = canSee && obs.faceCount === 1 && Boolean(obs.livenessStale);
    const virtualCamera = canSee && Boolean(obs.virtualCamera);
    const prohibitedItem = obs.prohibitedObject ? obs.prohibitedObject.trim() : "";
    const hasObject = canSee && prohibitedItem.length > 0;
    const micFlatlined = obs.microphoneLive && Boolean(obs.micFlatlined);
    const faceMissing = canSee && obs.faceCount === 0;
    const secondFace = canSee && obs.faceCount >= 2;

    this.latch(this.reading, readingAloud, obs.t, 8_000, Number.POSITIVE_INFINITY, () => {
      emitted.push(this.event(obs.t, "reading_aloud", "log", "Reading aloud.", "One voice while the mouth was moving."));
    }, () => undefined);

    this.latch(
      this.voice,
      otherVoice,
      obs.t,
      this.profile.voiceFirstMs,
      this.profile.voiceSecondMs,
      () => {
        emitted.push(
          this.event(obs.t, "other_voice", this.profile.otherVoice, COPY.otherVoice, "Speech while the mouth was still, or more than one voice."),
        );
      },
      () => {
        const next = escalated(this.profile.otherVoice);
        if (!next) return;
        emitted.push(
          this.event(obs.t, "other_voice_continued", next, COPY.otherVoiceContinued, "The other voice was still present at the second mark."),
        );
      },
    );
    this.remember(banners, this.voice, otherVoice, obs.t, this.profile.voiceFirstMs, this.profile.voiceSecondMs, this.profile.otherVoice, "other_voice", COPY.otherVoice, COPY.otherVoiceContinued, 50);

    this.latch(
      this.look,
      lookingAway,
      obs.t,
      this.profile.lookAwayFirstMs,
      this.profile.lookAwaySecondMs,
      () => {
        emitted.push(this.event(obs.t, "look_away", this.profile.lookAway, COPY.lookAway, lookAwayDetail(obs.yawDeg, obs.pitchDeg)));
      },
      () => {
        const next = escalated(this.profile.lookAway);
        if (!next) return;
        emitted.push(this.event(obs.t, "look_away_continued", next, COPY.lookAwayContinued, "The head stayed turned at the second mark."));
      },
    );
    this.remember(banners, this.look, lookingAway, obs.t, this.profile.lookAwayFirstMs, this.profile.lookAwaySecondMs, this.profile.lookAway, "look_away", COPY.lookAway, COPY.lookAwayContinued, 30);

    this.latch(
      this.gaze,
      gazeAway,
      obs.t,
      this.profile.gazeFirstMs,
      this.profile.gazeSecondMs,
      () => {
        emitted.push(this.event(obs.t, "gaze_away", this.profile.lookAway, COPY.gazeAway, "Eyes looked off-screen while head stayed forward."));
      },
      () => {
        const next = escalated(this.profile.lookAway);
        if (!next) return;
        emitted.push(this.event(obs.t, "gaze_away_continued", next, COPY.gazeAwayContinued, "Eyes remained off-screen at the second mark."));
      },
    );
    this.remember(banners, this.gaze, gazeAway, obs.t, this.profile.gazeFirstMs, this.profile.gazeSecondMs, this.profile.lookAway, "gaze_away", COPY.gazeAway, COPY.gazeAwayContinued, 25);

    this.latch(
      this.liveness,
      livenessStale,
      obs.t,
      this.profile.livenessMs,
      this.profile.livenessMs + 15_000,
      () => {
        emitted.push(this.event(obs.t, "liveness_check", "nudge", COPY.livenessCheck, "No blink or facial micro-motion observed."));
      },
      () => {
        emitted.push(this.event(obs.t, "liveness_failed", "flag", COPY.livenessFailed, "Extended lack of blink or live facial motion."));
      },
    );
    this.remember(banners, this.liveness, livenessStale, obs.t, this.profile.livenessMs, this.profile.livenessMs + 15_000, "nudge", "liveness_check", COPY.livenessCheck, COPY.livenessFailed, 20);

    this.latch(this.virtualCam, virtualCamera, obs.t, 0, Number.POSITIVE_INFINITY, () => {
      emitted.push(this.event(obs.t, "virtual_camera", "flag", COPY.virtualCamera, "Virtual camera device detected."));
    }, () => undefined);
    this.remember(banners, this.virtualCam, virtualCamera, obs.t, 0, Number.POSITIVE_INFINITY, "flag", "virtual_camera", COPY.virtualCamera, COPY.virtualCamera, 78);

    this.latch(this.objectWatch, hasObject, obs.t, 1_400, Number.POSITIVE_INFINITY, () => {
      emitted.push(
        this.event(obs.t, "prohibited_object", "flag", `Remove ${prohibitedItem} from view.`, `Detected ${prohibitedItem} in camera frame.`),
      );
    }, () => undefined);
    this.remember(
      banners,
      this.objectWatch,
      hasObject,
      obs.t,
      1_400,
      Number.POSITIVE_INFINITY,
      "flag",
      "prohibited_object",
      prohibitedItem ? `Remove ${prohibitedItem} from camera view.` : COPY.prohibitedObject,
      COPY.prohibitedObject,
      72,
    );

    this.latch(this.flatMic, micFlatlined, obs.t, 6_000, Number.POSITIVE_INFINITY, () => {
      emitted.push(this.event(obs.t, "flat_mic", "nudge", COPY.flatMic, "Microphone produced zero signal across multiple checks."));
    }, () => undefined);
    this.remember(banners, this.flatMic, micFlatlined, obs.t, 6_000, Number.POSITIVE_INFINITY, "nudge", "flat_mic", COPY.flatMic, COPY.flatMic, 15);

    this.latch(
      this.face,
      faceMissing,
      obs.t,
      this.profile.faceFirstMs,
      this.profile.facePauseMs,
      () => {
        emitted.push(this.event(obs.t, "face_missing", this.profile.faceMissing, COPY.faceMissing, "No face in the camera."));
      },
      () => {
        emitted.push(this.event(obs.t, "face_paused", this.profile.faceMissing, COPY.facePaused, "The face stayed missing through the pause mark."));
      },
    );
    this.remember(banners, this.face, faceMissing, obs.t, this.profile.faceFirstMs, this.profile.facePauseMs, this.profile.faceMissing, "face_missing", COPY.faceMissing, COPY.facePaused, 40);

    this.latch(this.second, secondFace, obs.t, this.profile.secondFaceMs, Number.POSITIVE_INFINITY, () => {
      emitted.push(this.event(obs.t, "second_face", this.profile.secondFace, COPY.secondFace, "Two faces stayed in frame for 1 second."));
    }, () => undefined);
    this.remember(banners, this.second, secondFace, obs.t, this.profile.secondFaceMs, Number.POSITIVE_INFINITY, this.profile.secondFace, "second_face", COPY.secondFace, COPY.secondFace, 70);

    this.latch(this.left, !obs.examFocused, obs.t, 0, Number.POSITIVE_INFINITY, () => {
      emitted.push(this.event(obs.t, "left_exam", this.profile.leftExam, COPY.leftExam, "The exam window lost focus or left full screen."));
    }, () => undefined);
    this.remember(banners, this.left, !obs.examFocused, obs.t, 0, Number.POSITIVE_INFINITY, this.profile.leftExam, "left_exam", COPY.leftExam, COPY.leftExam, 60);

    this.latch(this.camera, cameraOff, obs.t, 400, Number.POSITIVE_INFINITY, () => {
      emitted.push(this.event(obs.t, "camera_off", this.profile.cameraOff, COPY.cameraOff, "The camera stopped sending a picture."));
    }, () => undefined);
    this.remember(banners, this.camera, cameraOff, obs.t, 400, Number.POSITIVE_INFINITY, this.profile.cameraOff, "camera_off", COPY.cameraOff, COPY.cameraOff, 80);

    this.latch(this.microphone, microphoneOff, obs.t, 400, Number.POSITIVE_INFINITY, () => {
      emitted.push(this.event(obs.t, "microphone_off", this.profile.microphoneOff, COPY.microphoneOff, "The microphone stopped sending sound."));
    }, () => undefined);
    this.remember(banners, this.microphone, microphoneOff, obs.t, 400, Number.POSITIVE_INFINITY, this.profile.microphoneOff, "microphone_off", COPY.microphoneOff, COPY.microphoneOff, 75);

    const facePause = faceMissing && this.face.since !== null && obs.t - this.face.since >= this.profile.facePauseMs;
    const cameraHeld = cameraOff && this.camera.since !== null && obs.t - this.camera.since >= 400;
    const microphoneHeld = microphoneOff && this.microphone.since !== null && obs.t - this.microphone.since >= 400;
    const pause = cameraHeld || microphoneHeld || facePause;
    const chosen = banners.sort((a, b) => b.levelScore - a.levelScore || b.rank - a.rank)[0];
    const banner = facePause && !cameraOff && !microphoneOff
      ? shown(this.profile.faceMissing, COPY.facePaused) ?? COPY.facePaused
      : chosen?.message ?? null;
    const top = banners.reduce((best, item) => Math.max(best, item.levelScore), 0);

    let status: EngineFrame["status"] = "clear";
    if (pause) status = "paused";
    else if (top >= LEVEL_SCORE.flag) status = "flagged";
    else if (top >= LEVEL_SCORE.nudge) status = "nudged";

    return { banner, pause, status, emitted };
  }

  private reset() {
    this.voice = emptyLatch();
    this.reading = emptyLatch();
    this.look = emptyLatch();
    this.gaze = emptyLatch();
    this.liveness = emptyLatch();
    this.face = emptyLatch();
    this.second = emptyLatch();
    this.left = emptyLatch();
    this.camera = emptyLatch();
    this.microphone = emptyLatch();
    this.virtualCam = emptyLatch();
    this.objectWatch = emptyLatch();
    this.flatMic = emptyLatch();
  }

  private latch(
    latch: Latch,
    active: boolean,
    t: number,
    firstMs: number,
    secondMs: number,
    onFirst: () => void,
    onSecond: () => void,
  ) {
    if (!active) {
      latch.since = null;
      latch.stage = 0;
      return;
    }
    if (latch.since === null) latch.since = t;
    const elapsed = t - latch.since;
    if (latch.stage < 1 && elapsed >= firstMs) {
      latch.stage = 1;
      onFirst();
    }
    if (latch.stage < 2 && elapsed >= secondMs) {
      latch.stage = 2;
      onSecond();
    }
  }

  private remember(
    banners: BannerCandidate[],
    latch: Latch,
    active: boolean,
    t: number,
    firstMs: number,
    secondMs: number,
    base: ResponseLevel,
    signal: SignalId,
    firstMessage: string,
    secondMessage: string,
    rank: number,
  ) {
    if (!active || latch.since === null) return;
    const elapsed = t - latch.since;
    if (elapsed < firstMs) return;
    const continued = elapsed >= secondMs;
    const level = continued ? escalated(base) ?? base : base;
    const text = shown(level, continued ? secondMessage : firstMessage);
    if (!text) return;
    banners.push({ signal, level, message: text, rank, levelScore: LEVEL_SCORE[level] });
  }

  private event(at: number, signal: SignalId, level: ResponseLevel, message: string, detail: string): ExamEvent {
    this.serial += 1;
    return { id: `${signal}-${at}-${this.serial}`, at, signal, level, message, detail };
  }
}
