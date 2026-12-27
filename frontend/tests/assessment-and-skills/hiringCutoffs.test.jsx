import { describe, expect, it } from "vitest";
import {
  formatPercentileRank,
  ordinalSuffix,
  verdictBadgeMeta,
  writtenMaxPoints,
} from "../../src/assessment/hiringVerdict";

describe("hiring verdict and scorecard helpers", () => {
  it("maps backend verdicts to UI labels and pill tones", () => {
    expect(verdictBadgeMeta({ verdict: "passed", verdictLabel: "Shortlisted" })).toEqual({
      code: "passed",
      label: "Shortlisted",
      tone: "live",
    });
    expect(verdictBadgeMeta({ verdict: "flagged", verdictLabel: "Flagged · Integrity" })).toEqual({
      code: "flagged",
      label: "Flagged · Integrity",
      tone: "danger",
    });
    expect(verdictBadgeMeta({ verdict: "failed" })).toEqual({
      code: "failed",
      label: "Did not pass",
      tone: "warn",
    });
    expect(verdictBadgeMeta({ status: "in_progress" })).toEqual({
      code: "in_progress",
      label: "Live now",
      tone: "done",
    });
  });

  it("computes written max points dynamically and formats cohort percentiles", () => {
    expect(writtenMaxPoints({ writtenCount: 3 })).toBe(30);
    expect(writtenMaxPoints({ answerSheet: [{ kind: "written" }, { kind: "choice" }, { kind: "written" }] })).toBe(20);
    expect(ordinalSuffix(1)).toBe("1st");
    expect(ordinalSuffix(12)).toBe("12th");
    expect(ordinalSuffix(83)).toBe("83rd");
    expect(formatPercentileRank(null)).toBe("—");
    expect(formatPercentileRank(91.6)).toBe("92nd pct");
  });
});
