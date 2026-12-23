import { FilesetResolver, ObjectDetector } from "@mediapipe/tasks-vision";
import { envString } from "./config";

const LOCAL_WASM = envString("VITE_MEDIAPIPE_WASM_URL", "/mediapipe/wasm");
const CDN_WASM = "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.21/wasm";
const LOCAL_OBJ_MODEL = "/mediapipe/efficientdet_lite0.tflite";
const CDN_OBJ_MODEL =
  "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/int8/latest/efficientdet_lite0.tflite";

const WATCHED_CATEGORIES = ["cell phone", "book", "laptop"];

async function createWith(wasmPath: string, modelPath: string): Promise<ObjectDetector> {
  const vision = await FilesetResolver.forVisionTasks(wasmPath);
  const options = {
    baseOptions: { modelAssetPath: modelPath },
    runningMode: "VIDEO" as const,
    scoreThreshold: 0.48,
    maxResults: 3,
    categoryAllowlist: WATCHED_CATEGORIES,
  };
  try {
    return await ObjectDetector.createFromOptions(vision, { ...options, baseOptions: { ...options.baseOptions, delegate: "GPU" } });
  } catch {
    return ObjectDetector.createFromOptions(vision, { ...options, baseOptions: { ...options.baseOptions, delegate: "CPU" } });
  }
}

/** Loads the lightweight MediaPipe ObjectDetector for phone/book screening during the exam. */
export async function loadObjectDetector(): Promise<ObjectDetector | null> {
  try {
    return await createWith(LOCAL_WASM, LOCAL_OBJ_MODEL);
  } catch {
    try {
      return await createWith(CDN_WASM, CDN_OBJ_MODEL);
    } catch {
      return null;
    }
  }
}

export function detectProhibitedObject(detector: ObjectDetector, video: HTMLVideoElement, timestampMs: number): string | null {
  try {
    const result = detector.detectForVideo(video, timestampMs);
    const match = result.detections[0]?.categories[0];
    if (!match || match.score < 0.48) return null;
    return match.categoryName || null;
  } catch {
    return null;
  }
}
