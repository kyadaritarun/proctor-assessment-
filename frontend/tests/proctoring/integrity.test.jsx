import { describe, expect, it } from "vitest";
import { evaluateIntegrity } from "../../src/proctoring/integrity";

describe("integrity trust score", () => {
  it("starts at 100 low risk with no flags", () => {
    expect(evaluateIntegrity([])).toEqual({ trustScore: 100, riskLevel: "low", strikes: 0 });
  });

  it("deducts by severity and ignores dismissed events", () => {
    const events = [
      { signal: "look_away", level: "nudge", review: null },
      { signal: "left_exam", level: "flag", review: null },
      { signal: "identity_mismatch", level: "flag", review: null },
      { signal: "second_face", level: "flag", review: "dismissed" },
    ];
    // 100 - 3 (nudge) - 15 (left_exam) - 25 (identity_mismatch) = 57 (medium risk), 2 non-dismissed flags
    expect(evaluateIntegrity(events)).toEqual({ trustScore: 57, riskLevel: "medium", strikes: 2 });
  });

  it("clamps at 0 and marks high risk below 55", () => {
    const severe = [
      { signal: "identity_mismatch", level: "flag" },
      { signal: "second_face", level: "flag" },
      { signal: "virtual_camera", level: "flag" },
      { signal: "left_exam", level: "flag" },
      { signal: "exam_locked", level: "flag" },
    ];
    expect(evaluateIntegrity(severe)).toEqual({ trustScore: 0, riskLevel: "high", strikes: 5 });
  });
});
