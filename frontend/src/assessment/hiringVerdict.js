export function writtenMaxPoints(attempt) {
  if (!attempt) return 0;
  const fromSheet = (attempt.answerSheet ?? []).filter((row) => row.kind === "written").length;
  const count = Number.isFinite(Number(attempt.writtenCount)) ? Number(attempt.writtenCount) : fromSheet;
  return Math.max(0, count) * 10;
}

export function verdictBadgeMeta(attempt) {
  if (!attempt) return { code: "unknown", label: "—", tone: "neutral" };
  const code = attempt.verdict || (attempt.status === "in_progress" ? "in_progress" : "pending_review");
  const label = attempt.verdictLabel || {
    passed: "Shortlisted",
    flagged: "Flagged · Integrity",
    failed: "Did not pass",
    pending_review: "Pending grading",
    in_progress: "Live now",
  }[code] || code;

  const tone =
    code === "passed"
      ? "live"
      : code === "flagged"
        ? "danger"
        : code === "failed" || code === "pending_review"
          ? "warn"
          : code === "in_progress"
            ? "done"
            : "neutral";

  return { code, label, tone };
}

export function ordinalSuffix(n) {
  const num = Math.round(Number(n));
  const mod100 = num % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${num}th`;
  switch (num % 10) {
    case 1:
      return `${num}st`;
    case 2:
      return `${num}nd`;
    case 3:
      return `${num}rd`;
    default:
      return `${num}th`;
  }
}

export function formatPercentileRank(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  return `${ordinalSuffix(value)} pct`;
}
