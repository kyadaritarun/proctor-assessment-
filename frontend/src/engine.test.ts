import { describe, expect, it } from "vitest";
import {
  blinkScoreFrom,
  gazeAwayFrom,
  LOOK_AWAY_DEG,
  pitchFrom,
  SignalEngine,
  yawFrom,
} from "./engine";
import { profileById, type ProfileId } from "./profiles";
import type { Observation } from "./engine";

function obs(t: number, patch: Partial<Observation> = {}): Observation {
  return {
    t,
    faceCount: 1,
    yawDeg: 0,
    pitchDeg: 0,
    mouthOpen: false,
    voice: false,
    examFocused: true,
    onBreak: false,
    cameraLive: true,
    microphoneLive: true,
    ...patch,
  };
}

function run(profile: ProfileId, frames: Observation[]) {
  const engine = new SignalEngine(profileById(profile));
  return frames.map((frame) => engine.update(frame));
}

describe("voice is judged before a glance becomes a banner", () => {
  it("ignores reading aloud under 8 seconds", () => {
    const frames = run("hiring", [obs(0, { voice: true, mouthOpen: true }), obs(7_000, { voice: true, mouthOpen: true })]);
    expect(frames[1].emitted).toHaveLength(0);
    expect(frames[1].banner).toBeNull();
  });

  it("logs reading aloud once the mouth has been moving for 8 seconds", () => {
    const frames = run("hiring", [obs(0, { voice: true, mouthOpen: true }), obs(8_000, { voice: true, mouthOpen: true })]);
    expect(frames[1].emitted.map((event) => event.signal)).toEqual(["reading_aloud"]);
    expect(frames[1].emitted[0].level).toBe("log");
    expect(frames[1].banner).toBeNull();
  });

  it("shows a text line for another voice on a hiring exam", () => {
    const frames = run("hiring", [obs(0, { voice: true }), obs(4_000, { voice: true })]);
    expect(frames[1].emitted[0]).toMatchObject({ signal: "other_voice", level: "nudge", message: "Keep the room quiet." });
    expect(frames[1].banner).toBe("Keep the room quiet.");
  });

  it("keeps a practice voice event off the exam screen", () => {
    const frames = run("practice", [obs(0, { voice: true }), obs(4_000, { voice: true })]);
    expect(frames[1].emitted[0].level).toBe("log");
    expect(frames[1].banner).toBeNull();
  });

  it("waits 8 seconds before a senior-case voice line", () => {
    const early = run("senior", [obs(0, { voice: true }), obs(7_900, { voice: true })]);
    expect(early[1].emitted).toHaveLength(0);
    const later = run("senior", [obs(0, { voice: true }), obs(8_000, { voice: true })]);
    expect(later[1].banner).toBe("Keep the room quiet.");
  });

  it("flags a licensure voice at 4 seconds with a written line", () => {
    const frames = run("licensure", [obs(0, { voice: true }), obs(4_000, { voice: true })]);
    expect(frames[1].emitted[0].level).toBe("flag");
    expect(frames[1].banner).toBe("Keep the room quiet.");
  });

  it("raises the reviewer level when the other voice continues", () => {
    const frames = run("hiring", [obs(0, { voice: true }), obs(4_000, { voice: true }), obs(10_000, { voice: true })]);
    expect(frames[2].emitted.map((event) => event.signal)).toEqual(["other_voice_continued"]);
    expect(frames[2].emitted[0].level).toBe("flag");
    expect(frames[2].banner).toBe("Still hearing a voice. Keep the room quiet.");
  });

  it("lets a voice episode fire again after the room goes quiet", () => {
    const engine = new SignalEngine(profileById("hiring"));
    engine.update(obs(0, { voice: true }));
    engine.update(obs(4_000, { voice: true }));
    engine.update(obs(5_000, { voice: false }));
    const again = engine.update(obs(12_000, { voice: true }));
    expect(again.emitted).toHaveLength(0);
    const fired = engine.update(obs(16_000, { voice: true }));
    expect(fired.emitted[0].signal).toBe("other_voice");
  });
});

describe("face and focus rules", () => {
  it("ignores a short glance", () => {
    const frames = run("hiring", [obs(0, { yawDeg: 40 }), obs(400, { yawDeg: 40 })]);
    expect(frames[1].emitted).toHaveLength(0);
    expect(frames[1].banner).toBeNull();
  });

  it("nudges a hiring candidate who keeps looking away", () => {
    const frames = run("hiring", [obs(0, { yawDeg: 40 }), obs(5_000, { yawDeg: 40 })]);
    expect(frames[1].banner).toBe("Look back at the screen.");
  });

  it("nudges on looking left/right, up, or down after 500 ms and escalates at 6 seconds", () => {
    const up = run("hiring", [obs(0, { pitchDeg: -20 }), obs(500, { pitchDeg: -20 }), obs(6_000, { pitchDeg: -20 })]);
    expect(up[1].emitted[0]).toMatchObject({ signal: "look_away", level: "nudge", detail: `Head tilted up past ${LOOK_AWAY_DEG} degrees.` });
    expect(up[1].banner).toBe("Look back at the screen.");
    expect(up[2].emitted[0]).toMatchObject({ signal: "look_away_continued", level: "flag" });
    expect(up[2].banner).toBe("Still looking away. Look back at the screen.");

    const down = run("hiring", [obs(0, { pitchDeg: 20 }), obs(500, { pitchDeg: 20 })]);
    expect(down[1].emitted[0]).toMatchObject({ signal: "look_away", detail: `Head tilted down past ${LOOK_AWAY_DEG} degrees.` });
    expect(down[1].banner).toBe("Look back at the screen.");
  });

  it("ignores normal screen-reading movement within the cone", () => {
    const frames = run("hiring", [obs(0, { yawDeg: 10, pitchDeg: -10 }), obs(6_000, { yawDeg: -12, pitchDeg: 12 })]);
    expect(frames[1].emitted).toHaveLength(0);
    expect(frames[1].banner).toBeNull();
  });

  it("computes yaw and pitch from face landmarks", () => {
    const landmarks = Array.from({ length: 460 }, () => ({ x: 0.5, y: 0.5 }));
    landmarks[10] = { x: 0.5, y: 0.2 };
    landmarks[152] = { x: 0.5, y: 0.7 };
    landmarks[234] = { x: 0.3, y: 0.42 };
    landmarks[454] = { x: 0.7, y: 0.42 };
    landmarks[1] = { x: 0.5, y: 0.48 };
    expect(yawFrom(landmarks)).toBeCloseTo(0, 5);
    expect(pitchFrom(landmarks)).toBeCloseTo(0, 5);

    landmarks[1] = { x: 0.65, y: 0.35 };
    expect(yawFrom(landmarks)!).toBeGreaterThan(LOOK_AWAY_DEG);
    expect(pitchFrom(landmarks)!).toBeLessThan(-LOOK_AWAY_DEG);

    landmarks[1] = { x: 0.35, y: 0.60 };
    expect(yawFrom(landmarks)!).toBeLessThan(-LOOK_AWAY_DEG);
    expect(pitchFrom(landmarks)!).toBeGreaterThan(LOOK_AWAY_DEG);

    expect(yawFrom([])).toBeNull();
    expect(pitchFrom([])).toBeNull();
  });

  it("flags sustained off-screen eye gaze and escalates", () => {
    const frames = run("hiring", [
      obs(0, { gazeAway: true }),
      obs(1_500, { gazeAway: true }),
      obs(6_000, { gazeAway: true }),
    ]);
    expect(frames[1].emitted[0]).toMatchObject({ signal: "gaze_away", level: "nudge" });
    expect(frames[1].banner).toBe("Keep your eyes on the exam screen.");
    expect(frames[2].emitted[0]).toMatchObject({ signal: "gaze_away_continued", level: "flag" });
  });

  it("extracts eye gaze and blink scores from MediaPipe blendshapes", () => {
    expect(
      gazeAwayFrom([
        { categoryName: "eyeLookOutLeft", score: 0.7 },
        { categoryName: "eyeLookInRight", score: 0.65 },
      ]),
    ).toBe(true);
    expect(
      gazeAwayFrom([
        { categoryName: "eyeLookOutLeft", score: 0.2 },
        { categoryName: "eyeLookInRight", score: 0.2 },
      ]),
    ).toBe(false);
    expect(blinkScoreFrom([{ categoryName: "eyeBlinkLeft", score: 0.62 }])).toBe(0.62);
  });

  it("triggers liveness check when no blink occurs for 35 seconds", () => {
    const frames = run("hiring", [
      obs(0, { livenessStale: true }),
      obs(35_000, { livenessStale: true }),
      obs(50_000, { livenessStale: true }),
    ]);
    expect(frames[1].emitted[0]).toMatchObject({ signal: "liveness_check", level: "nudge" });
    expect(frames[2].emitted[0]).toMatchObject({ signal: "liveness_failed", level: "flag" });
  });

  it("flags virtual camera devices immediately", () => {
    const frames = run("hiring", [obs(0, { virtualCamera: true })]);
    expect(frames[0].emitted[0]).toMatchObject({ signal: "virtual_camera", level: "flag" });
    expect(frames[0].banner).toBe("Virtual camera detected. Use a physical camera.");
  });

  it("flags a second face ahead of a voice line", () => {
    const frames = run("hiring", [obs(0, { faceCount: 2, voice: true }), obs(1_000, { faceCount: 2, voice: true })]);
    expect(frames[1].banner).toBe("Only you should be in frame.");
    expect(frames[1].emitted.some((event) => event.signal === "second_face")).toBe(true);
  });

  it("pauses a hiring exam when the face stays missing", () => {
    const frames = run("hiring", [obs(0, { faceCount: 0 }), obs(8_000, { faceCount: 0 }), obs(20_000, { faceCount: 0 })]);
    expect(frames[1].banner).toBe("Face not in frame. Sit so your face fills the guide.");
    expect(frames[2].pause).toBe(true);
    expect(frames[2].banner).toBe("Exam paused. Sit back in frame to continue.");
  });

  it("does not auto-pause a senior case for a missing face", () => {
    const frames = run("senior", [obs(0, { faceCount: 0 }), obs(20_000, { faceCount: 0 })]);
    expect(frames[1].pause).toBe(false);
    expect(frames[1].banner).toBe("Face not in frame. Sit so your face fills the guide.");
  });

  it("asks the candidate back when the exam loses focus", () => {
    const frames = run("hiring", [obs(0, { examFocused: false })]);
    expect(frames[0].banner).toBe("Return to the exam to continue.");
    expect(frames[0].emitted[0].level).toBe("flag");
  });

  it("shows a camera-off line and pauses once the picture has been gone", () => {
    const frames = run("hiring", [obs(0, { cameraLive: false, faceCount: 0 }), obs(400, { cameraLive: false, faceCount: 0 })]);
    expect(frames[0].banner).toBeNull();
    expect(frames[1].banner).toBe("Camera is off. Turn the camera back on.");
    expect(frames[1].pause).toBe(true);
    expect(frames[1].emitted[0]).toMatchObject({ signal: "camera_off", level: "flag" });
  });

  it("clears the camera banner when the picture returns, then can flag again", () => {
    const engine = new SignalEngine(profileById("hiring"));
    engine.update(obs(0, { cameraLive: false, faceCount: 0 }));
    const off = engine.update(obs(400, { cameraLive: false, faceCount: 0 }));
    expect(off.pause).toBe(true);
    const back = engine.update(obs(1_000, { cameraLive: true, faceCount: 1 }));
    expect(back.banner).toBeNull();
    expect(back.pause).toBe(false);
    engine.update(obs(1_200, { cameraLive: false, faceCount: 0 }));
    const again = engine.update(obs(1_600, { cameraLive: false, faceCount: 0 }));
    expect(again.banner).toBe("Camera is off. Turn the camera back on.");
    expect(again.pause).toBe(true);
    expect(again.emitted.map((event) => event.signal)).toEqual(["camera_off"]);
  });

  it("shows a microphone-off line and still reports a voice when the camera is off", () => {
    const mic = run("hiring", [obs(0, { microphoneLive: false }), obs(400, { microphoneLive: false })]);
    expect(mic[1].banner).toBe("Microphone is off. Turn the microphone back on.");
    expect(mic[1].pause).toBe(true);
    const speaking = run("hiring", [
      obs(0, { cameraLive: false, faceCount: 0, voice: true }),
      obs(4_000, { cameraLive: false, faceCount: 0, voice: true }),
    ]);
    expect(speaking[1].banner).toBe("Camera is off. Turn the camera back on.");
    expect(speaking[1].emitted.some((event) => event.signal === "other_voice")).toBe(true);
  });

  it("drops open episodes during an allowed break", () => {
    const engine = new SignalEngine(profileById("senior"));
    engine.update(obs(0, { voice: true }));
    const onBreak = engine.update(obs(9_000, { voice: true, onBreak: true }));
    expect(onBreak.emitted).toHaveLength(0);
    expect(onBreak.pause).toBe(true);
    const resumed = engine.update(obs(10_000, { voice: true, onBreak: false }));
    expect(resumed.emitted).toHaveLength(0);
  });

  it("flags a prohibited object after the 1.4s dwell threshold", () => {
    const frames = run("hiring", [
      obs(0, { prohibitedObject: "cell phone" }),
      obs(1_300, { prohibitedObject: "cell phone" }),
      obs(1_400, { prohibitedObject: "cell phone" }),
    ]);
    expect(frames[1].emitted).toHaveLength(0);
    expect(frames[2].emitted[0]).toMatchObject({ signal: "prohibited_object", level: "flag" });
    expect(frames[2].banner).toBe("Remove cell phone from camera view.");
  });

  it("nudges when the microphone stream stays flatlined for 6 seconds", () => {
    const frames = run("hiring", [
      obs(0, { micFlatlined: true }),
      obs(5_900, { micFlatlined: true }),
      obs(6_000, { micFlatlined: true }),
    ]);
    expect(frames[1].emitted).toHaveLength(0);
    expect(frames[2].emitted[0]).toMatchObject({ signal: "flat_mic", level: "nudge" });
  });
});
