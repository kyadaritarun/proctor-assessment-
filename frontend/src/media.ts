export function mediaFailureMessage(error: unknown): string {
  const name = error instanceof DOMException ? error.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return "Allow the camera and microphone in the browser prompt, then try again.";
  }
  if (name === "NotFoundError" || name === "NotReadableError") {
    return "This computer has no camera or microphone the exam can open.";
  }
  if (error instanceof Error && error.message) return error.message;
  return "The camera check could not start.";
}

export interface TrackState {
  readyState: string;
  enabled: boolean;
  muted?: boolean;
}

export interface CameraSample {
  track: TrackState | undefined;
  visible: boolean;
  now: number;
  watchStartedAt: number;
  decodedFrames: number;
  lastDecodedFrames: number;
  lastFrameAt: number | null;
}

/** A new element may take a moment before the first decoded frame. */
export const CAMERA_GRACE_MS = 1_000;
/** No new decoded frame for this long, while the tab is visible, means the picture is frozen. */
export const CAMERA_FREEZE_MS = 1_200;

/**
 * True only when the camera can still produce a picture.
 * `currentTime` is not used: a MediaStream clock keeps moving after the camera is muted or the picture freezes.
 * Decoded-frame counts come from getVideoPlaybackQuality and requestVideoFrameCallback.
 * A hidden tab does not count as the camera being off.
 */
export function cameraIsLive(sample: CameraSample): boolean {
  if (!sample.visible) return true;
  const track = sample.track;
  if (!track || track.readyState !== "live" || !track.enabled || track.muted === true) return false;
  if (sample.decodedFrames > sample.lastDecodedFrames) return true;
  if (sample.lastFrameAt === null) return sample.now - sample.watchStartedAt < CAMERA_GRACE_MS;
  return sample.now - sample.lastFrameAt < CAMERA_FREEZE_MS;
}

export function microphoneIsLive(track: TrackState | undefined): boolean {
  return Boolean(track && track.readyState === "live" && track.enabled && !track.muted);
}

const VIRTUAL_CAMERA_PATTERN = /\b(obs|virtual|manycam|snap\s*camera|xsplit|camtwist|splitcam|streamlabs|youcam)\b/i;

/** Flags common virtual camera driver names used to replay pre-recorded video. */
export function isVirtualCameraLabel(label: string | undefined): boolean {
  return Boolean(label && VIRTUAL_CAMERA_PATTERN.test(label));
}

export interface FrameQuality {
  ok: boolean;
  brightness: number;
  sharpness: number;
  issue: "dark" | "bright" | "blurry" | null;
  message: string | null;
}

/** Evaluates frame luminance and edge sharpness to catch covered, dark, or blurred webcams. */
export function analyzeFrameQuality(rgba: ArrayLike<number>, width: number, height: number): FrameQuality {
  if (width < 4 || height < 4 || rgba.length < width * height * 4) {
    return { ok: true, brightness: 128, sharpness: 20, issue: null, message: null };
  }
  let lumaSum = 0;
  let gradSum = 0;
  let count = 0;
  const stride = width * 4;
  for (let y = 1; y < height - 1; y += 2) {
    for (let x = 1; x < width - 1; x += 2) {
      const idx = y * stride + x * 4;
      const luma = 0.299 * rgba[idx] + 0.587 * rgba[idx + 1] + 0.114 * rgba[idx + 2];
      const right = 0.299 * rgba[idx + 4] + 0.587 * rgba[idx + 5] + 0.114 * rgba[idx + 6];
      const down = 0.299 * rgba[idx + stride] + 0.587 * rgba[idx + stride + 1] + 0.114 * rgba[idx + stride + 2];
      lumaSum += luma;
      gradSum += Math.abs(luma - right) + Math.abs(luma - down);
      count += 1;
    }
  }
  const brightness = count > 0 ? lumaSum / count : 128;
  const sharpness = count > 0 ? gradSum / count : 20;
  if (brightness < 36) {
    return { ok: false, brightness, sharpness, issue: "dark", message: "Lighting is too dark. Brighten your face." };
  }
  if (brightness > 240) {
    return { ok: false, brightness, sharpness, issue: "bright", message: "Lighting is overexposed. Reduce glare." };
  }
  if (sharpness < 4.5) {
    return { ok: false, brightness, sharpness, issue: "blurry", message: "Camera picture looks covered or too blurry." };
  }
  return { ok: true, brightness, sharpness, issue: null, message: null };
}

export function readDecodedFrames(
  video: { getVideoPlaybackQuality?: () => { totalVideoFrames?: number } },
  callbackFrames: number,
): number {
  let qualityFrames = 0;
  try {
    const reported = video.getVideoPlaybackQuality?.().totalVideoFrames ?? 0;
    qualityFrames = Number.isFinite(reported) && reported > 0 ? reported : 0;
  } catch {
    qualityFrames = 0;
  }
  const callbacks = Number.isFinite(callbackFrames) && callbackFrames > 0 ? callbackFrames : 0;
  return Math.max(qualityFrames, callbacks);
}

const EXAM_DEVICES: MediaStreamConstraints = {
  video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
  audio: { echoCancellation: true, noiseSuppression: true },
};

export async function openExamDevices(
  request: (constraints: MediaStreamConstraints) => Promise<MediaStream>,
): Promise<{ ok: true; stream: MediaStream } | { ok: false; error: string }> {
  try {
    const stream = await request(EXAM_DEVICES);
    const camera = stream.getVideoTracks()[0];
    const microphone = stream.getAudioTracks()[0];
    const cameraReady = Boolean(camera && camera.readyState === "live" && camera.enabled);
    if (!cameraReady || !microphoneIsLive(microphone)) {
      stream.getTracks().forEach((track) => track.stop());
      return { ok: false, error: "This computer has no camera or microphone the exam can open." };
    }
    return { ok: true, stream };
  } catch (error) {
    return { ok: false, error: mediaFailureMessage(error) };
  }
}
