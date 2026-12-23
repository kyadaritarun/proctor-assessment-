import type { AnswerSheetItem, AttemptRecord } from "./api";

export interface SheetSummary {
  totalQuestions: number;
  choiceCount: number;
  correctCount: number;
  wrongCount: number;
  unansweredCount: number;
  writtenCount: number;
  accuracyPercent: number;
}

export function summarizeAnswerSheet(items: readonly AnswerSheetItem[]): SheetSummary {
  let choiceCount = 0;
  let correctCount = 0;
  let wrongCount = 0;
  let unansweredCount = 0;
  let writtenCount = 0;

  for (const item of items) {
    if (item.kind === "written") {
      writtenCount += 1;
      continue;
    }
    choiceCount += 1;
    if (item.result === "correct") correctCount += 1;
    else if (item.result === "wrong") wrongCount += 1;
    else unansweredCount += 1;
  }

  return {
    totalQuestions: items.length,
    choiceCount,
    correctCount,
    wrongCount,
    unansweredCount,
    writtenCount,
    accuracyPercent: choiceCount > 0 ? Math.round((correctCount / choiceCount) * 100) : 0,
  };
}

function csvCell(value: unknown): string {
  const text = String(value ?? "");
  if (/[",\r\n]/.test(text)) {
    return `"${text.replaceAll('"', '""')}"`;
  }
  return text;
}

export function formatAnswerSheetCsv(attempt: AttemptRecord): string {
  const sheet = attempt.answerSheet ?? [];
  const header = [
    "No",
    "Skill",
    "Type",
    "Question",
    "Student Answer",
    "Correct Answer",
    "Result",
    "Written Score",
  ];
  const rows = sheet.map((item) => [
    item.number,
    item.skill,
    item.kind,
    item.prompt,
    item.selectedText,
    item.correctText,
    item.result,
    item.writtenScore ?? "",
  ]);
  const summary = summarizeAnswerSheet(sheet);
  const meta = [
    ["Candidate", attempt.candidateName],
    ["Attempt ID", attempt.id],
    ["Skill Filter", attempt.skill || "All skills"],
    ["Correct", `${summary.correctCount}/${summary.choiceCount} (${summary.accuracyPercent}%)`],
    ["Wrong", summary.wrongCount],
    ["Unanswered", summary.unansweredCount],
    [],
  ];
  return [...meta, header, ...rows].map((row) => row.map(csvCell).join(",")).join("\r\n");
}
