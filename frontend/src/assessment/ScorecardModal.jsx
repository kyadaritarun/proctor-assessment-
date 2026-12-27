import { useState } from "react";
import { createPortal } from "react-dom";
import { downloadAttemptScorecardPdf } from "../app/api";
import { pillClass, UI } from "../app/ui";
import { AnswerSheetView } from "./AnswerSheetView";
import { formatPercentileRank, verdictBadgeMeta, writtenMaxPoints } from "./hiringVerdict";

export function ScorecardModal({ attempt, onClose, onOpenGrading }) {
  const [pdfBusy, setPdfBusy] = useState(false);
  const [pdfErr, setPdfErr] = useState("");

  if (!attempt) return null;

  const verdict = verdictBadgeMeta(attempt);
  const writtenMax = writtenMaxPoints(attempt);
  const passCutoff = attempt.passScorePercent ?? 60;
  const minTrust = attempt.minTrustScore ?? 70;
  const wrongCount =
    attempt.wrongCount ?? (attempt.answerSheet ?? []).filter((row) => row.result === "wrong").length;
  const refPhoto = attempt.events?.find((ev) => ev.signal === "identity_reference" && ev.shot)?.shot ?? null;
  const livePhoto = attempt.events?.find((ev) => ev.signal === "identity_verified" && ev.shot)?.shot ?? null;
  const flagEvents = (attempt.events ?? []).filter(
    (ev) => (ev.level === "flag" || ev.level === "live") && ev.review !== "dismissed",
  );

  async function handleDownloadPdf() {
    setPdfBusy(true);
    setPdfErr("");
    try {
      await downloadAttemptScorecardPdf(attempt.id);
    } catch (err) {
      setPdfErr(err instanceof Error ? err.message : "Could not export scorecard PDF.");
    } finally {
      setPdfBusy(false);
    }
  }

  const modal = (
    <div
      className="scorecard-modal-backdrop fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-slate-950/60 p-4 backdrop-blur-xs sm:p-6 print:static print:block print:bg-white print:p-0"
      role="dialog"
      aria-modal="true"
      aria-label={`Candidate scorecard for ${attempt.candidateName}`}
    >
      <div className="scorecard-print-sheet w-full max-w-4xl overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl print:max-w-none print:rounded-none print:border-0 print:shadow-none">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-5 py-3 print:hidden">
          <div className="flex items-center gap-2">
            <span className="text-xs font-bold uppercase tracking-wider text-slate-500">Executive Scorecard</span>
            <span className={UI.mono}>{attempt.id}</span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className={UI.btnPrimary}
              disabled={pdfBusy}
              onClick={() => void handleDownloadPdf()}
            >
              {pdfBusy ? "Building PDF..." : "Download PDF"}
            </button>
            <button
              type="button"
              className={UI.btnSecondary}
              onClick={() => window.print()}
            >
              Print / A4
            </button>
            <button type="button" className={UI.btnSecondary} onClick={onClose}>
              Close
            </button>
          </div>
        </div>

        {pdfErr ? <div className="px-5 pt-3 print:hidden"><p className={UI.errorBox}>{pdfErr}</p></div> : null}

        <header className="flex flex-wrap items-center justify-between gap-4 bg-[#0e2744] px-6 py-5 text-white">
          <div className="grid gap-1">
            <span className="text-[11px] font-bold uppercase tracking-[0.14em] text-blue-200">
              Proctor Assessment · Candidate Hiring Scorecard
            </span>
            <h2 className="text-2xl font-bold tracking-tight">{attempt.candidateName}</h2>
            <p className="text-xs text-slate-300">
              {attempt.examTitle}
              {attempt.skill ? ` · Skill: ${attempt.skill}` : ""}
              {` · Profile: ${attempt.profileId}`}
            </p>
          </div>
          <div className="flex flex-col items-end gap-1.5 text-right">
            <span className={pillClass(verdict.tone)}>{verdict.label}</span>
            <span className="font-mono text-xs text-slate-300">Sitting {attempt.id}</span>
            <span className="text-[11px] text-slate-300">
              {attempt.submittedAt
                ? `Submitted ${new Date(attempt.submittedAt).toLocaleString()}`
                : `Started ${new Date(attempt.startedAt).toLocaleString()}`}
            </span>
          </div>
        </header>

        <div className="grid gap-5 p-6">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 px-3.5 py-3">
              <span className="block text-[11px] font-bold uppercase tracking-wider text-slate-500">Overall Score</span>
              <strong className="mt-1 block text-xl font-bold text-[#0e2744]">
                {attempt.overallPercent !== null && attempt.overallPercent !== undefined ? `${attempt.overallPercent}%` : "—"}
              </strong>
              <span className="text-[11px] text-slate-500">Cutoff &ge; {passCutoff}%</span>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 px-3.5 py-3">
              <span className="block text-[11px] font-bold uppercase tracking-wider text-slate-500">MCQ Score</span>
              <strong className="mt-1 block text-xl font-bold text-[#0e2744]">
                {attempt.correct !== null && attempt.choiceCount !== null ? `${attempt.correct}/${attempt.choiceCount}` : "—"}
              </strong>
              <span className="text-[11px] text-slate-500">{wrongCount} wrong</span>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 px-3.5 py-3">
              <span className="block text-[11px] font-bold uppercase tracking-wider text-slate-500">Written</span>
              <strong className="mt-1 block text-xl font-bold text-[#0e2744]">
                {writtenMax > 0
                  ? attempt.writtenScore !== null && attempt.writtenScore !== undefined
                    ? `${attempt.writtenScore}/${writtenMax}`
                    : "Pending"
                  : "N/A"}
              </strong>
              <span className="text-[11px] text-slate-500">{writtenMax > 0 ? `${writtenMax / 10} prompt(s)` : "No essays"}</span>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 px-3.5 py-3">
              <span className="block text-[11px] font-bold uppercase tracking-wider text-slate-500">Trust Score</span>
              <strong className="mt-1 block text-xl font-bold text-[#0e2744]">{attempt.trustScore}%</strong>
              <span className="text-[11px] text-slate-500">Min &ge; {minTrust}% · {attempt.riskLevel}</span>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 px-3.5 py-3">
              <span className="block text-[11px] font-bold uppercase tracking-wider text-slate-500">Cohort Rank</span>
              <strong className="mt-1 block text-xl font-bold text-[#0e2744]">
                {formatPercentileRank(attempt.cohortPercentile)}
              </strong>
              <span className="text-[11px] text-slate-500">{attempt.skill || "All skills"}</span>
            </div>
          </div>

          <section className="grid gap-3 rounded-xl border border-slate-200 bg-white p-4 sm:grid-cols-[1fr_auto]">
            <div className="grid gap-1.5 text-xs text-slate-600">
              <h3 className="text-sm font-bold text-[#0e2744]">Identity &amp; Integrity Summary</h3>
              <p>
                ID verification code: <strong className="font-mono text-slate-800">{attempt.idCheckId || "Not recorded"}</strong>
                {" · "}Room scan: <strong className="text-slate-800">{attempt.roomScanReady ? "Verified 360° clip" : "None"}</strong>
                {" · "}Screen chunks: <strong className="text-slate-800">{attempt.screenChunkCount ?? 0}</strong>
              </p>
              <p>
                Open flags: <strong className="text-slate-800">{attempt.openFlagCount}</strong> (Total {attempt.flagCount})
                {" · "}Tab / fullscreen exits: <strong className="text-slate-800">{attempt.leftCount}</strong>
              </p>
              {flagEvents.length > 0 ? (
                <ul className="mt-1 grid gap-1 border-t border-slate-100 pt-2">
                  {flagEvents.slice(0, 6).map((ev) => (
                    <li key={ev.id} className="text-xs text-red-700">
                      &bull; <strong>{ev.signal.replaceAll("_", " ")}</strong>: {ev.detail} ({new Date(ev.wall).toLocaleTimeString()})
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="font-semibold text-emerald-700">No unreviewed proctoring flags recorded during this sitting.</p>
              )}
            </div>
            {(refPhoto || livePhoto) ? (
              <div className="flex items-start gap-2.5">
                {refPhoto ? (
                  <figure className="grid gap-1 text-center">
                    <img
                      src={refPhoto}
                      alt="ID reference photo"
                      className="h-20 w-24 rounded-lg border border-slate-200 bg-slate-950 object-contain"
                    />
                    <figcaption className="text-[10px] font-bold uppercase text-slate-500">ID Ref</figcaption>
                  </figure>
                ) : null}
                {livePhoto ? (
                  <figure className="grid gap-1 text-center">
                    <img
                      src={livePhoto}
                      alt="Verified live capture"
                      className="h-20 w-24 rounded-lg border border-slate-200 bg-slate-950 object-contain"
                    />
                    <figcaption className="text-[10px] font-bold uppercase text-slate-500">Live Selfie</figcaption>
                  </figure>
                ) : null}
              </div>
            ) : null}
          </section>

          <AnswerSheetView
            attempt={attempt}
            studentHeader="What student answered"
            onOpenGrading={onOpenGrading ? () => { onClose(); onOpenGrading(); } : undefined}
          />
        </div>
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(modal, document.body) : modal;
}
