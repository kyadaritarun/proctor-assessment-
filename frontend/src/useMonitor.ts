import { FaceLandmarker, FilesetResolver, type FaceLandmarker as FaceLandmarkerType, type ObjectDetector } from "@mediapipe/tasks-vision";
import { useCallback, useEffect, useRef, useState } from "react";
import { envString } from "./config";
import {
  blinkScoreFrom,
  gazeAwayFrom,
  isLookingAway,
  pitchFrom,
  SignalEngine,
  yawFrom,
  type EngineFrame,
  type ExamEvent,
} from "./engine";
import {
  analyzeFrameQuality,
  cameraIsLive,
  isVirtualCameraLabel,
  mediaFailureMessage,
  microphoneIsLive,
  openExamDevices,
  readDecodedFrames,
} from "./media";
import { detectProhibitedObject, loadObjectDetector } from "./objectWatch";
import { profileById, type ProfileId } from "./profiles";

export interface LiveMetrics {
  ready: boolean;
  error: string;
  camera: boolean;
  microphone: boolean;
  faceCount: number;
  yawDeg: number | null;
  pitchDeg: number | null;
  gazeAway: boolean;
  virtualCamera: boolean;
  blinkCount: number;
  lightingIssue: string | null;
  prohibitedObject: string | null;
  mouthOpen: boolean;
  voice: boolean;
  voiceLevel: number;
}

export interface DeskEvent extends ExamEvent {
  wall: number;
  shot?: string;
}

export interface MonitorState {
  metrics: LiveMetrics;
  frame: EngineFrame | null;
  events: DeskEvent[];
  attach: (node: HTMLVideoElement | null) => void;
  reset: () => void;
  stream: MediaStream | null;
}

const LOCAL_WASM = envString("VITE_MEDIAPIPE_WASM_URL", "/mediapipe/wasm");
const LOCAL_MODEL = envString("VITE_MEDIAPIPE_MODEL_URL", "/mediapipe/face_landmarker.task");
const CDN_WASM = "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.21/wasm";
const CDN_MODEL =
  "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task";

const INITIAL: LiveMetrics = {
  ready: false,
  error: "",
  camera: false,
  microphone: false,
  faceCount: 0,
  yawDeg: null,
  pitchDeg: null,
  gazeAway: false,
  virtualCamera: false,
  blinkCount: 0,
  lightingIssue: null,
  prohibitedObject: null,
  mouthOpen: false,
  voice: false,
  voiceLevel: 0,
};

function mouthFrom(landmarks: { y: number }[], jawOpen: number): boolean {
  const upper = landmarks[13];
  const lower = landmarks[14];
  const brow = landmarks[10];
  const chin = landmarks[152];
  if (!upper || !lower || !brow || !chin) return jawOpen > 0.18;
  const faceH = Math.abs(chin.y - brow.y) || 1;
  return jawOpen > 0.18 || Math.abs(lower.y - upper.y) / faceH > 0.04;
}

function capture(video: HTMLVideoElement): string | undefined {
  const canvas = document.createElement("canvas");
  canvas.width = 160;
  canvas.height = 120;
  const ctx = canvas.getContext("2d");
  if (!ctx || video.videoWidth === 0) return undefined;
  ctx.drawImage(video, 0, 0, 160, 120);
  return canvas.toDataURL("image/jpeg", 0.62);
}

function sameMetrics(a: LiveMetrics, b: LiveMetrics, checkMode: boolean): boolean {
  if (
    a.ready !== b.ready ||
    a.error !== b.error ||
    a.camera !== b.camera ||
    a.microphone !== b.microphone ||
    a.faceCount !== b.faceCount ||
    a.gazeAway !== b.gazeAway ||
    a.virtualCamera !== b.virtualCamera ||
    a.blinkCount !== b.blinkCount ||
    a.lightingIssue !== b.lightingIssue ||
    a.prohibitedObject !== b.prohibitedObject ||
    a.mouthOpen !== b.mouthOpen ||
    a.voice !== b.voice ||
    isLookingAway(a.yawDeg, a.pitchDeg) !== isLookingAway(b.yawDeg, b.pitchDeg)
  ) {
    return false;
  }
  if (checkMode) {
    return a.voiceLevel === b.voiceLevel;
  }
  return true;
}

function sameFrame(a: EngineFrame | null, b: EngineFrame): boolean {
  return Boolean(a && a.banner === b.banner && a.pause === b.pause && a.status === b.status);
}

async function createLandmarkerWith(wasmPath: string, modelPath: string): Promise<FaceLandmarkerType> {
  const vision = await FilesetResolver.forVisionTasks(wasmPath);
  const options = {
    baseOptions: { modelAssetPath: modelPath },
    runningMode: "VIDEO" as const,
    numFaces: 2,
    outputFaceBlendshapes: true,
  };
  try {
    return await FaceLandmarker.createFromOptions(vision, { ...options, baseOptions: { ...options.baseOptions, delegate: "GPU" } });
  } catch {
    return FaceLandmarker.createFromOptions(vision, { ...options, baseOptions: { ...options.baseOptions, delegate: "CPU" } });
  }
}

async function loadLandmarker(): Promise<FaceLandmarkerType> {
  try {
    return await createLandmarkerWith(LOCAL_WASM, LOCAL_MODEL);
  } catch {
    return createLandmarkerWith(CDN_WASM, CDN_MODEL);
  }
}

export function useMonitor(active: boolean, profileId: ProfileId, mode: "check" | "exam", onBreak: boolean, fullscreenArmed: boolean): MonitorState {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const [stream, setStream] = useState<MediaStream | null>(null);
  const engineRef = useRef<SignalEngine | null>(null);
  const modeRef = useRef(mode);
  const breakRef = useRef(onBreak);
  const fullscreenRef = useRef(fullscreenArmed);
  const [metrics, setMetrics] = useState<LiveMetrics>(INITIAL);
  const [frame, setFrame] = useState<EngineFrame | null>(null);
  const [events, setEvents] = useState<DeskEvent[]>([]);
  const [boot, setBoot] = useState(0);

  modeRef.current = mode;
  breakRef.current = onBreak;
  fullscreenRef.current = fullscreenArmed;

  const attach = useCallback((node: HTMLVideoElement | null) => {
    videoRef.current = node;
    if (node && streamRef.current) {
      if (node.srcObject !== streamRef.current) {
        node.srcObject = streamRef.current;
      }
      if (node.paused) {
        void node.play().catch(() => undefined);
      }
    }
  }, []);

  const reset = useCallback(() => {
    engineRef.current = new SignalEngine(profileById(profileId));
    setEvents([]);
    setFrame(null);
    setBoot((value) => value + 1);
  }, [profileId]);

  useEffect(() => {
    if (mode === "exam") engineRef.current = new SignalEngine(profileById(profileId));
  }, [mode, profileId]);

  useEffect(() => {
    if (!active) {
      setMetrics(INITIAL);
      setFrame(null);
      return;
    }
    let cancelled = false;
    let raf = 0;
    let audio: AudioContext | null = null;
    let landmarker: FaceLandmarkerType | null = null;
    let objectDetector: ObjectDetector | null = null;
    let loadingObjectModel = false;
    let focused = true;
    let lastLoud = 0;
    let lastOpen = 0;
    let lastBlink = performance.now();
    let lastAudioNonZero = performance.now();
    let lastQualityAt = 0;
    let lastObjectAt = 0;
    let blinkCount = 0;
    let eyesClosed = false;
    let lightingIssue: string | null = null;
    let prohibitedObject: string | null = null;
    let lastDetect = 0;
    const noise: number[] = [];
    const qualityCanvas = document.createElement("canvas");
    qualityCanvas.width = 64;
    qualityCanvas.height = 48;
    const qualityCtx = qualityCanvas.getContext("2d", { willReadFrequently: true });

    const onBlur = () => {
      focused = false;
    };
    const onFocus = () => {
      focused = true;
    };
    const onHide = () => {
      if (document.visibilityState === "hidden") focused = false;
      else focused = true;
    };
    window.addEventListener("blur", onBlur);
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onHide);

    const fail = (message: string) => {
      if (!cancelled) setMetrics((prev) => ({ ...prev, ready: false, error: message }));
    };

    const start = async () => {
      try {
        const opened = await openExamDevices((constraints) => navigator.mediaDevices.getUserMedia(constraints));
        if (!opened.ok) {
          fail(opened.error);
          return;
        }
        const stream = opened.stream;
        if (cancelled) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        streamRef.current = stream;
        setStream(stream);
        const node = videoRef.current;
        if (node) {
          if (node.srcObject !== stream) node.srcObject = stream;
          await node.play().catch(() => undefined);
        }
        audio = new AudioContext();
        if (audio.state === "suspended") await audio.resume();
        const analyser = audio.createAnalyser();
        analyser.fftSize = 2048;
        audio.createMediaStreamSource(stream).connect(analyser);
        const bins = new Float32Array(analyser.fftSize);
        const context = audio;
        landmarker = await loadLandmarker();
        if (cancelled) return;
        setMetrics((prev) => ({ ...prev, ready: true, error: "", camera: true, microphone: true }));

        let callbackFrames = 0;
        let lastDecoded = 0;
        let lastFrameAt: number | null = null;
        let watchStartedAt = performance.now();
        let wasVisible = document.visibilityState === "visible";
        let watched: HTMLVideoElement | null = null;
        const followVideo = (video: HTMLVideoElement, now: number) => {
          if (watched === video) return;
          watched = video;
          callbackFrames = 0;
          lastDecoded = 0;
          lastFrameAt = null;
          watchStartedAt = now;
          if (!("requestVideoFrameCallback" in video)) return;
          const mark = () => {
            if (cancelled || videoRef.current !== video) return;
            callbackFrames += 1;
            video.requestVideoFrameCallback(mark);
          };
          video.requestVideoFrameCallback(mark);
        };

        const tick = () => {
          raf = requestAnimationFrame(tick);
          const now = performance.now();
          if (now - lastDetect < 80) return;
          lastDetect = now;
          const video = videoRef.current;
          if (video) followVideo(video, now);
          const visible = document.visibilityState === "visible";
          if (visible && !wasVisible && video) lastFrameAt = now;
          wasVisible = visible;
          const rawFrames = video ? readDecodedFrames(video, callbackFrames) : lastDecoded;
          const decodedFrames = Math.max(rawFrames, lastDecoded);
          const track = stream.getVideoTracks()[0];
          const cameraLive = cameraIsLive({
            track,
            visible,
            now,
            watchStartedAt: video ? watchStartedAt : now,
            decodedFrames,
            lastDecodedFrames: lastDecoded,
            lastFrameAt: video ? lastFrameAt : now,
          });
          if (video && decodedFrames > lastDecoded) {
            lastDecoded = decodedFrames;
            lastFrameAt = now;
          }
          const microphoneLive = microphoneIsLive(stream.getAudioTracks()[0]);
          if (context.state === "suspended") void context.resume();
          let rms = 0;
          if (microphoneLive && context.state === "running") {
            analyser.getFloatTimeDomainData(bins);
            let sum = 0;
            for (let i = 0; i < bins.length; i += 1) sum += bins[i] * bins[i];
            rms = Math.sqrt(sum / bins.length);
            if (noise.length < 12) noise.push(rms);
            const floor = noise.reduce((total, value) => total + value, 0) / Math.max(1, noise.length);
            const threshold = Math.min(0.03, Math.max(0.012, floor * 2.8));
            if (rms > threshold) lastLoud = now;
            if (rms > 1e-6) lastAudioNonZero = now;
          } else if (microphoneLive) {
            lastAudioNonZero = now;
          }
          const voice = microphoneLive && now - lastLoud < 600;
          const micFlatlined = microphoneLive && context.state === "running" && now - lastAudioNonZero > 1_500;

          let faceCount = 0;
          let yawDeg: number | null = null;
          let pitchDeg: number | null = null;
          let gazeAway = false;
          let mouthRaw = false;
          const virtualCamera = isVirtualCameraLabel(track?.label);
          const pictureReady = Boolean(video && video.readyState >= 2 && video.videoWidth > 0);
          if (cameraLive && pictureReady && landmarker && video) {
            try {
              const result = landmarker.detectForVideo(video, now);
              faceCount = result.faceLandmarks.length;
              if (faceCount > 0) {
                const shapes = result.faceBlendshapes?.[0]?.categories ?? [];
                const jaw = shapes.find((shape) => shape.categoryName === "jawOpen")?.score ?? 0;
                const blink = blinkScoreFrom(shapes);
                if (blink >= 0.34 && !eyesClosed) {
                  eyesClosed = true;
                  blinkCount += 1;
                } else if (blink < 0.22) {
                  eyesClosed = false;
                }
                yawDeg = yawFrom(result.faceLandmarks[0]);
                pitchDeg = pitchFrom(result.faceLandmarks[0]);
                gazeAway = gazeAwayFrom(shapes);
                if (blink >= 0.25 || jaw > 0.12) lastBlink = now;
                mouthRaw = mouthFrom(result.faceLandmarks[0], jaw);
              }
            } catch {
              faceCount = 0;
            }
          }
          if (cameraLive && pictureReady && video && qualityCtx && now - lastQualityAt >= 1_200) {
            lastQualityAt = now;
            try {
              qualityCtx.drawImage(video, 0, 0, 64, 48);
              const imgData = qualityCtx.getImageData(0, 0, 64, 48);
              lightingIssue = analyzeFrameQuality(imgData.data, 64, 48).message;
            } catch {
              lightingIssue = null;
            }
          }
          if (modeRef.current === "exam" && cameraLive && pictureReady && video) {
            if (!objectDetector && !loadingObjectModel) {
              loadingObjectModel = true;
              void loadObjectDetector().then((loaded) => {
                if (cancelled) {
                  loaded?.close();
                  return;
                }
                objectDetector = loaded;
              }).finally(() => {
                loadingObjectModel = false;
              });
            }
            if (objectDetector && now - lastObjectAt >= 1_200) {
              lastObjectAt = now;
              prohibitedObject = detectProhibitedObject(objectDetector, video, now);
            }
          } else {
            prohibitedObject = null;
          }
          if (mouthRaw) lastOpen = now;
          const mouthOpen = cameraLive && now - lastOpen < 500;
          const livenessStale = cameraLive && faceCount === 1 && now - lastBlink > 400;
          const examFocused =
            focused &&
            document.visibilityState === "visible" &&
            (!fullscreenRef.current || document.fullscreenElement !== null);
          const nextMetrics: LiveMetrics = {
            ready: true,
            error: "",
            camera: cameraLive,
            microphone: microphoneLive,
            faceCount,
            yawDeg,
            pitchDeg,
            gazeAway,
            virtualCamera,
            blinkCount,
            lightingIssue,
            prohibitedObject,
            mouthOpen,
            voice,
            voiceLevel: Math.round(Math.min(1, rms / 0.08) * 20) / 20,
          };
          let nextFrame: EngineFrame | null = null;
          if (modeRef.current === "exam" && engineRef.current) {
            nextFrame = engineRef.current.update({
              t: now,
              faceCount,
              yawDeg,
              pitchDeg,
              gazeAway,
              livenessStale,
              virtualCamera,
              prohibitedObject,
              micFlatlined,
              mouthOpen,
              voice,
              examFocused,
              onBreak: breakRef.current,
              cameraLive,
              microphoneLive,
            });
            if (nextFrame.emitted.length > 0) {
              const serious = nextFrame.emitted.some((event) => event.level === "flag" || event.level === "live");
              const shot = serious && video ? capture(video) : undefined;
              const wall = Date.now();
              const desk = nextFrame.emitted.map((event) => ({ ...event, wall, shot }));
              setEvents((prev) => [...desk, ...prev].slice(0, 40));
            }
          }
          setMetrics((prev) => (sameMetrics(prev, nextMetrics, modeRef.current === "check") ? prev : nextMetrics));
          if (nextFrame) {
            const committed = nextFrame;
            setFrame((prev) => (sameFrame(prev, committed) ? prev : committed));
          }
        };
        raf = requestAnimationFrame(tick);
      } catch (error) {
        fail(mediaFailureMessage(error));
      }
    };

    void start();
    return () => {
      cancelled = true;
      cancelAnimationFrame(raf);
      window.removeEventListener("blur", onBlur);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onHide);
      landmarker?.close();
      objectDetector?.close();
      void audio?.close();
      streamRef.current?.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
      setStream(null);
    };
  }, [active, boot]);

  return { metrics, frame, events, attach, reset, stream };
}
