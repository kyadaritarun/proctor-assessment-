import { envString } from "./config";
import {
  evaluateFaceMatch,
  FACE_MIN_BOX_PX,
  FACE_MIN_SCORE,
  type FaceMatchResult,
} from "./faceMatch";

type FaceApi = typeof import("@vladmandic/face-api");

const LOCAL_MODEL_URI = envString("VITE_FACE_MODEL_URI", "/models");
const CDN_MODEL_URI = "https://cdn.jsdelivr.net/npm/@vladmandic/face-api@1.7.15/model";
const MAX_UPLOAD_BYTES = 12 * 1024 * 1024;
const MAX_REF_DIM = 640;
const MAX_LIVE_DIM = 480;

export interface ExtractedFace {
  previewUrl: string;
  shotUrl: string;
  descriptor: Float32Array;
  score: number;
}

let faceApiPromise: Promise<FaceApi> | null = null;
let modelLoadPromise: Promise<void> | null = null;

function getFaceApi(): Promise<FaceApi> {
  if (!faceApiPromise) {
    faceApiPromise = import("@vladmandic/face-api");
  }
  return faceApiPromise;
}

async function loadFrom(uri: string): Promise<void> {
  const faceapi = await getFaceApi();
  await Promise.all([
    faceapi.nets.ssdMobilenetv1.loadFromUri(uri),
    faceapi.nets.faceLandmark68Net.loadFromUri(uri),
    faceapi.nets.faceRecognitionNet.loadFromUri(uri),
  ]);
}

/** Loads SSD Mobilenet, 68-point landmark, and 128-D face recognition weights once. */
export function loadFaceModels(): Promise<void> {
  if (!modelLoadPromise) {
    modelLoadPromise = loadFrom(LOCAL_MODEL_URI)
      .catch(() => loadFrom(CDN_MODEL_URI))
      .catch((error) => {
        modelLoadPromise = null;
        throw error;
      });
  }
  return modelLoadPromise;
}

function loadImageElement(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Could not read that image file. Try a PNG or JPG photo."));
    img.src = url;
  });
}

function scaleDimensions(width: number, height: number, maxDim: number): { width: number; height: number } {
  if (width <= maxDim && height <= maxDim) return { width, height };
  const ratio = Math.min(maxDim / width, maxDim / height);
  return {
    width: Math.max(1, Math.round(width * ratio)),
    height: Math.max(1, Math.round(height * ratio)),
  };
}

function canvasFromSource(
  source: CanvasImageSource,
  srcWidth: number,
  srcHeight: number,
  maxDim: number,
): HTMLCanvasElement {
  const { width, height } = scaleDimensions(srcWidth, srcHeight, maxDim);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas rendering is unavailable in this browser.");
  ctx.drawImage(source, 0, 0, width, height);
  return canvas;
}

function makeThumbnail(source: HTMLCanvasElement, maxWidth = 320): string {
  const ratio = source.width > maxWidth ? maxWidth / source.width : 1;
  const thumb = document.createElement("canvas");
  thumb.width = Math.max(1, Math.round(source.width * ratio));
  thumb.height = Math.max(1, Math.round(source.height * ratio));
  const ctx = thumb.getContext("2d");
  if (!ctx) return source.toDataURL("image/jpeg", 0.72);
  ctx.drawImage(source, 0, 0, thumb.width, thumb.height);
  return thumb.toDataURL("image/jpeg", 0.72);
}

async function detectSingleDescriptor(canvas: HTMLCanvasElement, label: string): Promise<{ descriptor: Float32Array; score: number }> {
  await loadFaceModels();
  const faceapi = await getFaceApi();
  const detections = await faceapi
    .detectAllFaces(canvas, new faceapi.SsdMobilenetv1Options({ minConfidence: 0.45 }))
    .withFaceLandmarks()
    .withFaceDescriptors();

  if (detections.length === 0) {
    throw new Error(`No clear face detected in the ${label}. Face the camera in even lighting.`);
  }
  if (detections.length > 1) {
    throw new Error(`Multiple faces detected in the ${label}. Ensure only you appear in the frame.`);
  }

  const single = detections[0];
  const { score, box } = single.detection;
  if (score < FACE_MIN_SCORE || box.width < FACE_MIN_BOX_PX || box.height < FACE_MIN_BOX_PX) {
    throw new Error(`The face in the ${label} is too small or blurry. Use a closer, sharper photo.`);
  }
  return { descriptor: single.descriptor, score };
}

/** Extracts a 128-D face embedding from a pre-registered reference image data URL. */
export async function extractReferenceFromUrl(dataUrl: string): Promise<ExtractedFace> {
  const img = await loadImageElement(dataUrl);
  if (img.naturalWidth === 0 || img.naturalHeight === 0) {
    throw new Error("The pre-registered reference photo could not be decoded.");
  }
  const canvas = canvasFromSource(img, img.naturalWidth, img.naturalHeight, MAX_REF_DIM);
  const { descriptor, score } = await detectSingleDescriptor(canvas, "reference photo");
  return {
    previewUrl: canvas.toDataURL("image/jpeg", 0.9),
    shotUrl: makeThumbnail(canvas),
    descriptor,
    score,
  };
}

/** Validates an uploaded reference/ID image and extracts its 128-D face embedding. */
export async function extractReferenceFace(file: File): Promise<ExtractedFace> {
  if (!file.type.startsWith("image/")) {
    throw new Error("Please upload a JPG, PNG, or WebP image file.");
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    throw new Error("Image file is too large. Keep uploaded photos under 12 MB.");
  }
  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await loadImageElement(objectUrl);
    if (img.naturalWidth === 0 || img.naturalHeight === 0) {
      throw new Error("The uploaded image could not be decoded.");
    }
    const canvas = canvasFromSource(img, img.naturalWidth, img.naturalHeight, MAX_REF_DIM);
    const { descriptor, score } = await detectSingleDescriptor(canvas, "uploaded photo");
    return {
      previewUrl: canvas.toDataURL("image/jpeg", 0.9),
      shotUrl: makeThumbnail(canvas),
      descriptor,
      score,
    };
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

/** Captures the live webcam frame and extracts its 128-D face embedding. */
export async function captureLiveFace(video: HTMLVideoElement): Promise<ExtractedFace> {
  if (video.readyState < 2 || video.videoWidth === 0 || video.videoHeight === 0) {
    throw new Error("Camera stream is not ready yet. Wait a moment and try again.");
  }
  const canvas = canvasFromSource(video, video.videoWidth, video.videoHeight, MAX_LIVE_DIM);
  const { descriptor, score } = await detectSingleDescriptor(canvas, "live camera photo");
  return {
    previewUrl: canvas.toDataURL("image/jpeg", 0.92),
    shotUrl: makeThumbnail(canvas),
    descriptor,
    score,
  };
}

export function compareFaceEmbeddings(ref: ExtractedFace, live: ExtractedFace): FaceMatchResult {
  return evaluateFaceMatch(ref.descriptor, live.descriptor);
}
