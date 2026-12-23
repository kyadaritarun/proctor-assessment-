import { describe, expect, it } from "vitest";
import {
  distanceToConfidence,
  euclideanDistance,
  evaluateFaceMatch,
  FACE_MATCH_MAX_DISTANCE,
} from "./faceMatch";

function uniformVector(value: number, length = 128): Float32Array {
  return Float32Array.from({ length }, () => value);
}

function offsetVector(base: number, deltaPerDim: number, length = 128): Float32Array {
  return Float32Array.from({ length }, (_, index) => base + (index % 2 === 0 ? deltaPerDim : -deltaPerDim));
}

describe("biometric face matching", () => {
  it("computes Euclidean distance accurately and rejects invalid vectors", () => {
    const a = uniformVector(0.1);
    const b = uniformVector(0.1);
    expect(euclideanDistance(a, b)).toBe(0);
    expect(() => euclideanDistance([], a)).toThrow();
    expect(() => euclideanDistance([1, 2], [1])).toThrow();
  });

  it("matches embeddings within the identity distance threshold", () => {
    const ref = uniformVector(0.2);
    // sqrt(128 * 0.03^2) ~= 0.339 (typical same-person webcam vs ID photo)
    const live = offsetVector(0.2, 0.03);
    const result = evaluateFaceMatch(ref, live);
    expect(result.distance).toBeLessThan(FACE_MATCH_MAX_DISTANCE);
    expect(result.matched).toBe(true);
    expect(result.confidence).toBeGreaterThanOrEqual(result.thresholdConfidence);
    expect(result.summary).toMatch(/Identity verified/);
  });

  it("rejects embeddings past the identity distance threshold", () => {
    const ref = uniformVector(0.2);
    // sqrt(128 * 0.06^2) ~= 0.679 (typical different person)
    const stranger = offsetVector(0.2, 0.06);
    const result = evaluateFaceMatch(ref, stranger);
    expect(result.distance).toBeGreaterThan(FACE_MATCH_MAX_DISTANCE);
    expect(result.matched).toBe(false);
    expect(result.confidence).toBeLessThan(result.thresholdConfidence);
    expect(result.summary).toMatch(/Face mismatch/);
  });

  it("maps Euclidean distance monotonically to confidence percentage", () => {
    expect(distanceToConfidence(0.2)).toBeGreaterThan(distanceToConfidence(0.4));
    expect(distanceToConfidence(0.4)).toBeGreaterThan(distanceToConfidence(FACE_MATCH_MAX_DISTANCE));
    expect(distanceToConfidence(FACE_MATCH_MAX_DISTANCE)).toBeGreaterThan(distanceToConfidence(0.8));
    expect(distanceToConfidence(-1)).toBe(0);
    expect(distanceToConfidence(Number.NaN)).toBe(0);
  });
});
