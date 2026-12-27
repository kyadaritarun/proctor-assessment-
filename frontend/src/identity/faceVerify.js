import { envString } from "../app/config";
import { evaluateFaceMatch, FACE_MIN_BOX_PX, FACE_MIN_SCORE } from "./faceMatch";

const LOCAL_MODEL_URI = envString("VITE_FACE_MODEL_URI", "/models");
const CDN_MODEL_URI = "https://cdn.jsdelivr.net/npm/@vladmandic/face-api@1.7.15/model";
const MAX_UPLOAD_BYTES = 12 * 1024 * 1024;
const MAX_REF_DIM = 1280;
const MAX_LIVE_DIM = 480;
const ID_CARD_MIN_SCORE = 0.45;
const ID_CARD_MIN_BOX_PX = 38;

let faceApiPromise = null;
let modelLoadPromise = null;

function getFaceApi() {
  if (!faceApiPromise) {
    faceApiPromise = import("@vladmandic/face-api");
  }
  return faceApiPromise;
}

async function loadFrom(uri) {
  const faceapi = await getFaceApi();
  await Promise.all([
    faceapi.nets.ssdMobilenetv1.loadFromUri(uri),
    faceapi.nets.faceLandmark68Net.loadFromUri(uri),
    faceapi.nets.faceRecognitionNet.loadFromUri(uri),
  ]);
}

/** Loads SSD Mobilenet, 68-point landmark, and 128-D face recognition weights once. */
export function loadFaceModels() {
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

function loadImageElement(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Could not read that image file. Try a PNG or JPG photo."));
    img.src = url;
  });
}

function scaleDimensions(width, height, maxDim) {
  if (width <= maxDim && height <= maxDim) return { width, height };
  const ratio = Math.min(maxDim / width, maxDim / height);
  return {
    width: Math.max(1, Math.round(width * ratio)),
    height: Math.max(1, Math.round(height * ratio)),
  };
}

function canvasFromSource(
  source,
  srcWidth,
  srcHeight,
  maxDim,
) {
  const { width, height } = scaleDimensions(srcWidth, srcHeight, maxDim);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas rendering is unavailable in this browser.");
  ctx.drawImage(source, 0, 0, width, height);
  return canvas;
}

function makeThumbnail(source, maxWidth = 320) {
  const ratio = source.width > maxWidth ? maxWidth / source.width : 1;
  const thumb = document.createElement("canvas");
  thumb.width = Math.max(1, Math.round(source.width * ratio));
  thumb.height = Math.max(1, Math.round(source.height * ratio));
  const ctx = thumb.getContext("2d");
  if (!ctx) return source.toDataURL("image/jpeg", 0.72);
  ctx.drawImage(source, 0, 0, thumb.width, thumb.height);
  return thumb.toDataURL("image/jpeg", 0.72);
}

async function detectSingleDescriptor(
  canvas,
  label,
  options,
) {
  await loadFaceModels();
  const faceapi = await getFaceApi();
  const minConf = options?.isIdCard ? 0.38 : 0.45;
  const detections = await faceapi
    .detectAllFaces(canvas, new faceapi.SsdMobilenetv1Options({ minConfidence: minConf }))
    .withFaceLandmarks()
    .withFaceDescriptors();

  if (detections.length === 0) {
    throw new Error(
      options?.isIdCard
        ? "No clear face found on the PAN/Aadhaar card. Upload a closer, clearer photo of the card showing your face."
        : `No clear face detected in the ${label}. Face the camera in even lighting.`,
    );
  }
  if (!options?.isIdCard && detections.length > 1) {
    throw new Error(`Multiple faces detected in the ${label}. Ensure only you appear in the frame.`);
  }

  // On an ID card (e.g., e-Aadhaar), pick the sharpest/largest detected face if a watermark also triggers.
  const single =
    detections.length === 1
      ? detections[0]
      : [...detections].sort(
          (a, b) =>
            b.detection.box.width * b.detection.box.height * b.detection.score -
            a.detection.box.width * a.detection.box.height * a.detection.score,
        )[0];

  const { score, box } = single.detection;
  const minScore = options?.isIdCard ? ID_CARD_MIN_SCORE : FACE_MIN_SCORE;
  const minBoxPx = options?.isIdCard ? ID_CARD_MIN_BOX_PX : FACE_MIN_BOX_PX;
  if (score < minScore || box.width < minBoxPx || box.height < minBoxPx) {
    throw new Error(
      options?.isIdCard
        ? "The face printed on your ID card is too small or blurry. Upload a closer photo of the card in Step 1."
        : `The face in the ${label} is too small or blurry. Use a closer, sharper photo.`,
    );
  }
  return { descriptor: single.descriptor, score };
}

/** Extracts a 128-D face embedding from a pre-registered reference or Step 1 ID image data URL. */
export async function extractReferenceFromUrl(
  dataUrl,
  options,
) {
  const img = await loadImageElement(dataUrl);
  if (img.naturalWidth === 0 || img.naturalHeight === 0) {
    throw new Error("The reference ID photo could not be decoded.");
  }
  const canvas = canvasFromSource(img, img.naturalWidth, img.naturalHeight, MAX_REF_DIM);
  const { descriptor, score } = await detectSingleDescriptor(canvas, "reference photo", options);
  return {
    previewUrl: canvas.toDataURL("image/jpeg", 0.9),
    shotUrl: makeThumbnail(canvas),
    descriptor,
    score,
  };
}

/** Validates an uploaded reference/ID image and extracts its 128-D face embedding. */
export async function extractReferenceFace(file) {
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
export async function captureLiveFace(video) {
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

export function compareFaceEmbeddings(ref, live) {
  return evaluateFaceMatch(ref.descriptor, live.descriptor);
}
