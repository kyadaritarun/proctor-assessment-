import { describe, expect, it, vi } from "vitest";
import {
  analyzeFrameQuality,
  CAMERA_FREEZE_MS,
  CAMERA_GRACE_MS,
  cameraIsLive,
  isVirtualCameraLabel,
  mediaFailureMessage,
  microphoneIsLive,
  openExamDevices,
  readDecodedFrames,
  type CameraSample,
} from "./media";

const live = { readyState: "live", enabled: true, muted: false };

function sample(patch: Partial<CameraSample> = {}): CameraSample {
  return {
    track: live,
    visible: true,
    now: 5_000,
    watchStartedAt: 4_500,
    decodedFrames: 0,
    lastDecodedFrames: 0,
    lastFrameAt: null,
    ...patch,
  };
}

describe("camera liveness", () => {
  it("marks an ended track off", () => {
    expect(cameraIsLive(sample({ track: { readyState: "ended", enabled: true, muted: false }, decodedFrames: 8, lastDecodedFrames: 7 }))).toBe(false);
  });

  it("marks a muted track off even when a new frame count is present", () => {
    expect(cameraIsLive(sample({ track: { ...live, muted: true }, decodedFrames: 9, lastDecodedFrames: 8, lastFrameAt: 4_900 }))).toBe(false);
  });

  it("marks a disabled track off", () => {
    expect(cameraIsLive(sample({ track: { readyState: "live", enabled: false, muted: false } }))).toBe(false);
  });

  it("marks a frozen picture off once decoded frames stop", () => {
    expect(cameraIsLive(sample({
      now: 5_000,
      decodedFrames: 12,
      lastDecodedFrames: 12,
      lastFrameAt: 5_000 - CAMERA_FREEZE_MS,
    }))).toBe(false);
  });

  it("keeps a fresh picture on", () => {
    expect(cameraIsLive(sample({
      decodedFrames: 13,
      lastDecodedFrames: 12,
      lastFrameAt: 0,
    }))).toBe(true);
  });

  it("allows a startup grace period before the first decoded frame", () => {
    expect(cameraIsLive(sample({ now: 1_000, watchStartedAt: 1_000, lastFrameAt: null }))).toBe(true);
    expect(cameraIsLive(sample({
      now: CAMERA_GRACE_MS,
      watchStartedAt: 0,
      lastFrameAt: null,
    }))).toBe(false);
  });

  it("does not treat a hidden tab as the camera being off", () => {
    expect(cameraIsLive(sample({
      visible: false,
      track: { ...live, muted: true },
      decodedFrames: 4,
      lastDecodedFrames: 4,
      lastFrameAt: 0,
    }))).toBe(true);
  });

  it("reads the larger of playback quality and presented frames", () => {
    expect(readDecodedFrames({ getVideoPlaybackQuality: () => ({ totalVideoFrames: 3 }) }, 8)).toBe(8);
    expect(readDecodedFrames({ getVideoPlaybackQuality: () => ({ totalVideoFrames: 11 }) }, 2)).toBe(11);
    expect(readDecodedFrames({ getVideoPlaybackQuality: () => { throw new Error("no"); } }, 1)).toBe(1);
  });
});

describe("microphone and device open", () => {
  it("explains a denied camera prompt", () => {
    expect(mediaFailureMessage(new DOMException("no", "NotAllowedError"))).toMatch(/Allow the camera/);
  });

  it("explains a missing camera", () => {
    expect(mediaFailureMessage(new DOMException("no", "NotFoundError"))).toMatch(/no camera or microphone/);
  });

  it("marks a muted microphone off and a live one on", () => {
    expect(microphoneIsLive({ ...live, muted: true })).toBe(false);
    expect(microphoneIsLive(live)).toBe(true);
    expect(microphoneIsLive(undefined)).toBe(false);
  });

  it("returns the failure from a mocked getUserMedia", async () => {
    const request = vi.fn().mockRejectedValue(new DOMException("denied", "NotAllowedError"));
    const opened = await openExamDevices(request);
    expect(opened.ok).toBe(false);
    if (!opened.ok) expect(opened.error).toMatch(/Allow the camera/);
    expect(request).toHaveBeenCalledOnce();
  });

  it("rejects a mocked stream whose video track is already ended", async () => {
    const stop = vi.fn();
    const stream = {
      getVideoTracks: () => [{ readyState: "ended", enabled: true, muted: false, stop }],
      getAudioTracks: () => [{ readyState: "live", enabled: true, muted: false, stop }],
      getTracks: () => [{ stop }, { stop }],
    } as unknown as MediaStream;
    const opened = await openExamDevices(async () => stream);
    expect(opened.ok).toBe(false);
    expect(stop).toHaveBeenCalled();
  });

  it("flags virtual camera driver names while allowing physical webcams", () => {
    expect(isVirtualCameraLabel("OBS Virtual Camera")).toBe(true);
    expect(isVirtualCameraLabel("ManyCam Virtual Webcam")).toBe(true);
    expect(isVirtualCameraLabel("Integrated HD Webcam (04f2:b725)")).toBe(false);
    expect(isVirtualCameraLabel(undefined)).toBe(false);
  });
});

function solidFrame(width: number, height: number, value: number): Uint8ClampedArray {
  const buf = new Uint8ClampedArray(width * height * 4);
  for (let i = 0; i < buf.length; i += 4) {
    buf[i] = value;
    buf[i + 1] = value;
    buf[i + 2] = value;
    buf[i + 3] = 255;
  }
  return buf;
}

describe("frame quality analysis", () => {
  it("flags dark, overexposed, and blurry frames while accepting sharp lighting", () => {
    expect(analyzeFrameQuality(solidFrame(16, 16, 10), 16, 16)).toMatchObject({ ok: false, issue: "dark" });
    expect(analyzeFrameQuality(solidFrame(16, 16, 250), 16, 16)).toMatchObject({ ok: false, issue: "bright" });
    expect(analyzeFrameQuality(solidFrame(16, 16, 120), 16, 16)).toMatchObject({ ok: false, issue: "blurry" });

    const sharp = new Uint8ClampedArray(16 * 16 * 4);
    for (let y = 0; y < 16; y += 1) {
      for (let x = 0; x < 16; x += 1) {
        const idx = (y * 16 + x) * 4;
        const val = (x + y) % 2 === 0 ? 70 : 180;
        sharp[idx] = val;
        sharp[idx + 1] = val;
        sharp[idx + 2] = val;
        sharp[idx + 3] = 255;
      }
    }
    expect(analyzeFrameQuality(sharp, 16, 16)).toMatchObject({ ok: true, issue: null });
  });
});
