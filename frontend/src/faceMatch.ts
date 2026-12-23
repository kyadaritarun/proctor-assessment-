import { envNumber } from "./config";

export const FACE_MATCH_MAX_DISTANCE = envNumber("VITE_FACE_MATCH_MAX_DISTANCE", 0.54);
export const FACE_MIN_SCORE = 0.6;
export const FACE_MIN_BOX_PX = 56;

const CONFIDENCE_MIDPOINT = 0.65;
const CONFIDENCE_STEEPNESS = 10;

export interface FaceMatchResult {
  matched: boolean;
  distance: number;
  confidence: number;
  thresholdConfidence: number;
  summary: string;
}

/** Euclidean (L2) distance between two equal-length face embedding vectors. */
export function euclideanDistance(a: ArrayLike<number>, b: ArrayLike<number>): number {
  if (a.length === 0 || a.length !== b.length) {
    throw new Error("Face descriptors must have the same non-zero length.");
  }
  let sum = 0;
  for (let i = 0; i < a.length; i += 1) {
    const diff = a[i] - b[i];
    sum += diff * diff;
  }
  return Math.sqrt(sum);
}

/** Converts a 128-D Euclidean face distance into an intuitive 0-100 similarity percentage. */
export function distanceToConfidence(distance: number): number {
  if (!Number.isFinite(distance) || distance < 0) return 0;
  const pct = 100 / (1 + Math.exp((distance - CONFIDENCE_MIDPOINT) * CONFIDENCE_STEEPNESS));
  return Math.max(0, Math.min(99, Math.round(pct)));
}

/** Evaluates whether a reference face embedding and live capture embedding belong to the same person. */
export function evaluateFaceMatch(
  refDescriptor: ArrayLike<number>,
  liveDescriptor: ArrayLike<number>,
  maxDistance = FACE_MATCH_MAX_DISTANCE,
): FaceMatchResult {
  const distance = euclideanDistance(refDescriptor, liveDescriptor);
  const confidence = distanceToConfidence(distance);
  const thresholdConfidence = distanceToConfidence(maxDistance);
  const matched = distance <= maxDistance;
  const summary = matched
    ? `Identity verified (${confidence}% biometric match). You may begin the exam.`
    : `Face mismatch (${confidence}% match; ${thresholdConfidence}%+ required). Retake your live photo in clear lighting or upload a clearer photo of yourself.`;
  return { matched, distance, confidence, thresholdConfidence, summary };
}
