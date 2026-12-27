import { useMemo, useState } from "react";
import { downloadAttemptScorecardPdf } from "../app/api";
import { formatAnswerSheetCsv, summarizeAnswerSheet } from "./answerSheet";
import { formatPercentileRank, verdictBadgeMeta, writtenMaxPoints } from "./hiringVerdict";
import { pillClass, UI } from "../app/ui";

function resultBadge(item) {
  if (item.result === "correct") return { label: "Correct ✓", tone: "live" };
  if (item.result === "wrong") return { label: "Wrong ✗", tone: "danger" };
  if (item.result === "unanswered") return { label: "Not answered", tone: "warn" };
  if (item.writtenScore !== null && item.writtenScore !== undefined) {
    return { label: `Graded ${item.writtenScore}/10`, tone: "done" };
  }
  return { label: "Written · Pending", tone: "done" };
}

function rowAccent(result) {
  if (result === "correct") return "border-l-[3px] border-l-emerald-600";
  if (result === "wrong") return "border-l-[3px] border-l-red-600 bg-red-50/40";
  if (result === "unanswered") return "border-l-[3px] border-l-amber-500 bg-amber-50/40";
  return "";
}

function downloadAnswerSheetCsv(attempt) {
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
  studentHeader = "What student answered",
  onOpenGrading,
}) {
  const [filter, setFilter] = useState("all");
  const [pdfBusy, setPdfBusy] = useState(false);
  const [pdfError, setPdfError] = useState("");
  const sheet = attempt.answerSheet ?? [];
  const summary = useMemo(() => summarizeAnswerSheet(sheet), [sheet]);
  const verdict = verdictBadgeMeta(attempt);
  const writtenMax = writtenMaxPoints(attempt);

  async function handleDownloadPdf() {
    setPdfBusy(true);
    setPdfError("");
    try {
      await downloadAttemptScorecardPdf(attempt.id);
    } catch (err) {
      setPdfError(err instanceof Error ? err.message : "Could not export scorecard PDF.");
    } finally {
      setPdfBusy(false);
    }
  }

  const visibleRows = useMemo(() => {
    if (filter === "all") return sheet;
    if (filter === "written") return sheet.filter((row) => row.kind === "written");
    return sheet.filter((row) => row.result === filter);
  }, [sheet, filter]);

  if (sheet.length === 0) return null;

  return (
    <section
      aria-label="Checked answer sheet"
      className="overflow-hidden rounded-xl border border-slate-200 bg-white print:border-0"
    >
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-blue-50/70 px-5 py-4">
        <div>
          <h3 className="text-base font-bold text-[#0e2744]">Checked Answer Sheet</h3>
          <p className="mt-0.5 text-xs text-slate-600">
            {attempt.candidateName} · <span className={UI.mono}>{attempt.id}</span>
            {attempt.skill ? ` · Skill: ${attempt.skill}` : ""}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 print:hidden">
          <button
            type="button"
            className={UI.btnSecondary}
            disabled={pdfBusy}
            onClick={() => void handleDownloadPdf()}
          >
            {pdfBusy ? "Building PDF..." : "Download PDF Scorecard"}
          </button>
          <button type="button" className={UI.btnSecondary} onClick={() => downloadAnswerSheetCsv(attempt)}>
            Download Answer Sheet (.csv)
          </button>
          <button type="button" className={UI.btnPrimary} onClick={() => window.print()}>
            Print / Save Sheet
          </button>
        </div>
      </header>
      {pdfError ? <div className="px-5 pt-3 print:hidden"><p className={UI.errorBox}>{pdfError}</p></div> : null}

      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-slate-50/60 px-5 py-3">
        <div className="flex flex-wrap gap-2">
          <span className={pillClass(verdict.tone)}>
            {verdict.label}
            {attempt.overallPercent !== null && attempt.overallPercent !== undefined ? ` · ${attempt.overallPercent}%` : ""}
          </span>
          {attempt.cohortPercentile !== null && attempt.cohortPercentile !== undefined ? (
            <span className={pillClass("neutral")}>
              Cohort: <strong>{formatPercentileRank(attempt.cohortPercentile)}</strong>
            </span>
          ) : null}
          <span className={pillClass("live")}>
            Correct: <strong>{summary.correctCount}</strong>
          </span>
          <span className={pillClass("danger")}>
            Wrong: <strong>{summary.wrongCount}</strong>
          </span>
          {summary.unansweredCount > 0 ? (
            <span className={pillClass("warn")}>
              Skipped: <strong>{summary.unansweredCount}</strong>
            </span>
          ) : null}
          {summary.choiceCount > 0 ? (
            <span className={pillClass("done")}>
              MCQ Score:{" "}
              <strong>
                {summary.correctCount}/{summary.choiceCount} ({summary.accuracyPercent}%)
              </strong>
            </span>
          ) : null}
          {summary.writtenCount > 0 ? (
            <span className={pillClass("done")}>
              Written:{" "}
              <strong>
                {attempt.writtenScore !== null && attempt.writtenScore !== undefined
                  ? `${attempt.writtenScore}/${writtenMax || 10}`
                  : `${summary.writtenCount} item(s)`}
              </strong>
            </span>
          ) : null}
        </div>

        <div className="inline-flex gap-0.5 rounded-lg bg-slate-200/70 p-1 print:hidden" role="group" aria-label="Filter answer sheet">
          {(
            [
              ["all", `All (${sheet.length})`],
              ["wrong", `Wrong (${summary.wrongCount})`],
              ["correct", `Correct (${summary.correctCount})`],
              ...(summary.unansweredCount > 0 ? ([["unanswered", `Skipped (${summary.unansweredCount})`]]) : []),
              ...(summary.writtenCount > 0 ? ([["written", `Written (${summary.writtenCount})`]]) : []),
            ]
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setFilter(key)}
              className={`rounded-md px-2.5 py-1 text-xs font-semibold transition ${
                filter === key
                  ? "bg-white text-[#0e2744] shadow-2xs"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="overflow-x-auto bg-white">
        <table className="w-full border-collapse">
          <thead>
            <tr>
              <th className={UI.th}>#</th>
              <th className={UI.th}>Question</th>
              <th className={UI.th}>{studentHeader}</th>
              <th className={UI.th}>Correct answer</th>
              <th className={UI.th}>Check</th>
            </tr>
          </thead>
          <tbody>
            {visibleRows.map((item) => {
              const badge = resultBadge(item);
              return (
                <tr key={item.questionId} className={rowAccent(item.result)}>
                  <td className={`${UI.td} ${UI.mono} align-top`}>{item.number}</td>
                  <td className={`${UI.td} align-top`}>
                    <div className="grid gap-1">
                      <span className={UI.kindPill}>{item.skill}</span>
                      <strong className="font-semibold text-[#0e2744]">{item.prompt}</strong>
                    </div>
                  </td>
                  <td className={`${UI.td} align-top`}>
                    <span
                      className={
                        item.result === "wrong"
                          ? "font-semibold text-red-700"
                          : item.result === "correct"
                            ? "font-semibold text-emerald-700"
                            : item.result === "unanswered"
                              ? "text-amber-700"
                              : "whitespace-pre-wrap text-slate-800"
                      }
                    >
                      {item.selectedText}
                    </span>
                  </td>
                  <td className={`${UI.td} align-top`}>
                    {item.kind === "written" && onOpenGrading ? (
                      <button
                        type="button"
                        onClick={onOpenGrading}
                        className="text-xs font-semibold text-blue-700 underline hover:text-blue-900 print:hidden"
                      >
                        Grade in Written Grading →
                      </button>
                    ) : (
                      item.correctText
                    )}
                  </td>
                  <td className={`${UI.td} align-top`}>
                    <span className={pillClass(badge.tone)}>{badge.label}</span>
                  </td>
                </tr>
              );
            })}
            {visibleRows.length === 0 ? (
              <tr>
                <td colSpan={5} className="px-4 py-8 text-center text-sm text-slate-500">
                  No questions match this filter.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </section>
  );
}
