import { describe, expect, it } from "vitest";
import { formatAnswerSheetCsv, summarizeAnswerSheet } from "./answerSheet";
import type { AttemptRecord } from "./api";

const SAMPLE_ATTEMPT: AttemptRecord = {
  id: "PA-SHEET1",
  candidateName: "Ada Lovelace",
  profileId: "hiring",
  skill: "Python",
  examTitle: "Operations judgment",
  durationMs: 1_200_000,
  status: "submitted",
  startedAt: "2026-12-22T10:00:00Z",
  submittedAt: "2026-12-22T10:05:00Z",
  correct: 1,
  choiceCount: 3,
  writtenScore: 8,
  writtenScores: { q4: 8 },
  flagCount: 0,
  openFlagCount: 0,
  leftCount: 0,
  eventCount: 0,
  trustScore: 100,
  riskLevel: "low",
  serverNow: "2026-12-22T10:05:00Z",
  deadlineAt: "2026-12-22T10:20:00Z",
  remainingMs: 0,
  latestShot: null,
  answers: { q1: "b", q2: "a", q4: "Indexes speed lookups." },
  events: [],
  answerSheet: [
    {
      number: 1,
      questionId: "q1",
      skill: "Python",
      kind: "choice",
      prompt: "Which keyword defines a function?",
      selectedId: "b",
      selectedText: "B. def",
      correctId: "b",
      correctText: "B. def",
      result: "correct",
    },
    {
      number: 2,
      questionId: "q2",
      skill: "Python",
      kind: "choice",
      prompt: "Which type maps keys to values?",
      selectedId: "a",
      selectedText: "A. list",
      correctId: "b",
      correctText: "B. dict",
      result: "wrong",
    },
    {
      number: 3,
      questionId: "q3",
      skill: "Python",
      kind: "choice",
      prompt: "Which loop repeats while true?",
      selectedId: null,
      selectedText: "Not answered",
      correctId: "a",
      correctText: "A. while",
      result: "unanswered",
    },
    {
      number: 4,
      questionId: "q4",
      skill: "Python",
      kind: "written",
      prompt: "Explain indexing.",
      selectedId: "Indexes speed lookups.",
      selectedText: "Indexes speed lookups.",
      correctId: null,
      correctText: "Proctor review",
      result: "written",
      writtenScore: 8,
    },
  ],
};

describe("checked answer sheet summary and CSV", () => {
  it("counts correct, wrong, unanswered, and written items accurately", () => {
    const summary = summarizeAnswerSheet(SAMPLE_ATTEMPT.answerSheet ?? []);
    expect(summary).toEqual({
      totalQuestions: 4,
      choiceCount: 3,
      correctCount: 1,
      wrongCount: 1,
      unansweredCount: 1,
      writtenCount: 1,
      accuracyPercent: 33,
    });
  });

  it("formats a printable CSV sheet containing questions, student answers, and correct keys", () => {
    const csv = formatAnswerSheetCsv(SAMPLE_ATTEMPT);
    expect(csv).toContain("Candidate,Ada Lovelace");
    expect(csv).toContain("Correct,1/3 (33%)");
    expect(csv).toContain("1,Python,choice,Which keyword defines a function?,B. def,B. def,correct,");
    expect(csv).toContain("2,Python,choice,Which type maps keys to values?,A. list,B. dict,wrong,");
    expect(csv).toContain("4,Python,written,Explain indexing.,Indexes speed lookups.,Proctor review,written,8");
  });
});
