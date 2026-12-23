import { formatAnswerSheetCsv, summarizeAnswerSheet } from "./answerSheet";
import type { AnswerSheetItem, AttemptRecord } from "./api";

function resultBadge(item: AnswerSheetItem): { label: string; cls: string } {
  if (item.result === "correct") return { label: "Correct ✓", cls: "sheet-badge pass" };
  if (item.result === "wrong") return { label: "Wrong ✗", cls: "sheet-badge fail" };
  if (item.result === "unanswered") return { label: "Not answered", cls: "sheet-badge warn" };
  if (item.writtenScore !== null && item.writtenScore !== undefined) {
    return { label: `Graded ${item.writtenScore}/10`, cls: "sheet-badge done" };
  }
  return { label: "Written · Pending", cls: "sheet-badge done" };
}

function downloadAnswerSheetCsv(attempt: AttemptRecord): void {
  const csv = formatAnswerSheetCsv(attempt);
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${attempt.id}-answer-sheet.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

export function AnswerSheetView({
  attempt,
  studentHeader = "Your answer",
}: {
  attempt: AttemptRecord;
  studentHeader?: string;
}) {
  const sheet = attempt.answerSheet ?? [];
  if (sheet.length === 0) return null;
  const summary = summarizeAnswerSheet(sheet);

  return (
    <section className="answer-sheet-card" aria-label="Checked answer sheet">
      <header className="answer-sheet-head">
        <div>
          <h3>Checked Answer Sheet</h3>
          <p className="quiet-note">
            {attempt.candidateName} · <span className="mono">{attempt.id}</span>
            {attempt.skill ? ` · Skill: ${attempt.skill}` : ""}
          </p>
        </div>
        <div className="cmd-row no-print">
          <button
            type="button"
            className="quiet"
            onClick={() => downloadAnswerSheetCsv(attempt)}
          >
            Download Answer Sheet (.csv)
          </button>
          <button
            type="button"
            className="primary"
            onClick={() => window.print()}
          >
            Print / Save Sheet
          </button>
        </div>
      </header>

      <div className="sheet-score-bar">
        <span className="sheet-stat pass">Correct: <strong>{summary.correctCount}</strong></span>
        <span className="sheet-stat fail">Wrong: <strong>{summary.wrongCount}</strong></span>
        {summary.unansweredCount > 0 ? (
          <span className="sheet-stat warn">Skipped: <strong>{summary.unansweredCount}</strong></span>
        ) : null}
        {summary.choiceCount > 0 ? (
          <span className="sheet-stat total">
            MCQ Score: <strong>{summary.correctCount}/{summary.choiceCount} ({summary.accuracyPercent}%)</strong>
          </span>
        ) : null}
        {summary.writtenCount > 0 ? (
          <span className="sheet-stat total">
            Written: <strong>{attempt.writtenScore !== null && attempt.writtenScore !== undefined ? `${attempt.writtenScore}/10` : `${summary.writtenCount} item(s)`}</strong>
          </span>
        ) : null}
      </div>

      <div className="table-wrap">
        <table className="pro-table sheet-table">
          <thead>
            <tr>
              <th>#</th>
              <th>Question</th>
              <th>{studentHeader}</th>
              <th>Correct answer</th>
              <th>Check</th>
            </tr>
          </thead>
          <tbody>
            {sheet.map((item) => {
              const badge = resultBadge(item);
              return (
                <tr key={item.questionId} className={`sheet-row result-${item.result}`}>
                  <td className="mono">{item.number}</td>
                  <td>
                    <div className="sheet-q-cell">
                      <span className="kind-pill">{item.skill}</span>
                      <strong>{item.prompt}</strong>
                    </div>
                  </td>
                  <td>
                    <span className={item.result === "wrong" ? "ans-wrong" : item.result === "correct" ? "ans-correct" : undefined}>
                      {item.selectedText}
                    </span>
                  </td>
                  <td>{item.correctText}</td>
                  <td><span className={badge.cls}>{badge.label}</span></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
