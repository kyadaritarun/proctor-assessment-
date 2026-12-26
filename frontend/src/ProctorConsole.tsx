import { useEffect, useState } from "react";
import { AnswerSheetView } from "./AnswerSheetView";
import { formatAnswerSheetCsv } from "./answerSheet";
import {
  downloadCsv,
  getAttempt,
  gradeAttempt,
  listAttempts,
  listStaffQuestions,
  proctorCommand,
  reviewEvent,
  setStaffToken,
  type AttemptRecord,
  type StaffQuestion,
} from "./api";

const LEVEL: Record<string, string> = {
  log: "Log",
  nudge: "Warning",
  flag: "Flag",
  live: "Live Flag",
};

type SessionFilter = "all" | "live" | "flagged" | "high";
type EventFilter = "all" | "flags" | "open";
type PanelTab = "sessions" | "grading";

function clock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatRemaining(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function statusMeta(status: string): { label: string; cls: string } {
  if (status === "submitted") return { label: "Submitted", cls: "status-pill done" };
  if (status === "expired") return { label: "Expired", cls: "status-pill warn" };
  if (status === "terminated") return { label: "Terminated", cls: "status-pill danger" };
  return { label: "Live now", cls: "status-pill live" };
}

export function ProctorConsole() {
  const [attempts, setAttempts] = useState<AttemptRecord[]>([]);
  const [questions, setQuestions] = useState<StaffQuestion[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<AttemptRecord | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [panelTab, setPanelTab] = useState<PanelTab>("sessions");
  const [sessionFilter, setSessionFilter] = useState<SessionFilter>("all");
  const [eventFilter, setEventFilter] = useState<EventFilter>("all");
  const [selectedShotId, setSelectedShotId] = useState<string | null>(null);
  const [cmdMsg, setCmdMsg] = useState("");
  const [cmdBusy, setCmdBusy] = useState(false);
  const [cmdFeedback, setCmdFeedback] = useState("");
  const [confirmTerminate, setConfirmTerminate] = useState(false);
  const [writtenDraft, setWrittenDraft] = useState<Record<string, string>>({});
  const [gradeBusy, setGradeBusy] = useState(false);
  const [gradeFeedback, setGradeFeedback] = useState("");
  const [showFullSheet, setShowFullSheet] = useState(false);

  useEffect(() => {
    let stopped = false;
    const pull = () => {
      listAttempts()
        .then((rows) => {
          if (stopped) return;
          setAttempts(rows);
          setError("");
          setSelectedId((current) => current ?? rows[0]?.id ?? null);
        })
        .catch(() => {
          if (!stopped) setError("The session server is not running, or the staff sign-in expired.");
        });
    };
    pull();
    const id = window.setInterval(pull, 2000);
    return () => {
      stopped = true;
      window.clearInterval(id);
    };
  }, []);

  useEffect(() => {
    listStaffQuestions().then(setQuestions).catch(() => undefined);
  }, []);

  useEffect(() => {
    setSelectedShotId(null);
    setConfirmTerminate(false);
    setCmdFeedback("");
    setGradeFeedback("");
    setShowFullSheet(false);
    if (!selectedId) {
      setDetail(null);
      setWrittenDraft({});
      return;
    }
    let stopped = false;
    const pull = () => {
      getAttempt(selectedId, true)
        .then((row) => {
          if (stopped) return;
          setDetail(row);
          setWrittenDraft((prev) => {
            if (Object.keys(prev).length > 0) return prev;
            const next: Record<string, string> = {};
            for (const [k, v] of Object.entries(row.writtenScores ?? {})) {
              next[k] = String(v);
            }
            return next;
          });
        })
        .catch(() => undefined);
    };
    pull();
    const id = window.setInterval(pull, 2000);
    return () => {
      stopped = true;
      window.clearInterval(id);
    };
  }, [selectedId]);

  const openFlags = attempts.reduce((sum, attempt) => sum + attempt.openFlagCount, 0);
  const inProgress = attempts.filter((attempt) => attempt.status === "in_progress").length;
  const elevatedRisk = attempts.filter((attempt) => attempt.riskLevel !== "low").length;

  const needle = query.trim().toLowerCase();
  const filteredAttempts = attempts.filter((attempt) => {
    if (needle) {
      const hit =
        attempt.candidateName.toLowerCase().includes(needle) ||
        attempt.id.toLowerCase().includes(needle);
      if (!hit) return false;
    }
    if (sessionFilter === "live") return attempt.status === "in_progress";
    if (sessionFilter === "flagged") return attempt.openFlagCount > 0;
    if (sessionFilter === "high") return attempt.riskLevel === "high";
    return true;
  });

  const selected =
    detail && detail.id === selectedId
      ? detail
      : attempts.find((attempt) => attempt.id === selectedId) ?? null;

  const visibleEvents = (selected?.events ?? []).filter((event) => {
    const serious = event.level === "flag" || event.level === "live";
    if (eventFilter === "flags") return serious;
    if (eventFilter === "open") return serious && !event.review;
    return true;
  });

  const refPhoto = selected?.events.find((event) => event.signal === "identity_reference" && event.shot) ?? null;
  const livePhoto = selected?.events.find((event) => event.signal === "identity_verified" && event.shot) ?? null;
  const photoEvents = (selected?.events ?? []).filter((event) => Boolean(event.shot));
  const flagPhotos = photoEvents.filter(
    (event) => event.signal !== "identity_reference" && event.signal !== "identity_verified",
  );
  const activeFlagPhoto = flagPhotos.find((event) => event.id === selectedShotId) ?? flagPhotos[0] ?? null;
  const fallbackShot = !refPhoto && !livePhoto && !activeFlagPhoto ? selected?.latestShot ?? null : null;
  const questionMap = new Map(questions.map((q) => [q.id, q]));
  const answerEntries = Object.entries(selected?.answers ?? {});
  const sheetRows = selected?.answerSheet ?? [];
  const writtenIds = Array.from(
    new Set([
      ...sheetRows.filter((row) => row.kind === "written").map((row) => row.questionId),
      ...answerEntries.filter(([qid]) => questionMap.get(qid)?.kind === "written").map(([qid]) => qid),
      ...Object.keys(selected?.writtenScores ?? {}),
    ]),
  );
  const writtenQuestions = writtenIds.length > 0
    ? writtenIds.map((id) => questionMap.get(id)).filter((q): q is StaffQuestion => Boolean(q))
    : questions.filter((q) => q.kind === "written");

  function downloadAttemptCsv(attempt: AttemptRecord) {
    const csv = formatAnswerSheetCsv(attempt);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${attempt.id}-answer-sheet.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  function renderCheckedAnswerList(attempt: AttemptRecord, listClassName = "answer-list") {
    const rows = attempt.answerSheet ?? [];
    const entries = Object.entries(attempt.answers ?? {});
    const items = rows.length > 0
      ? rows.map((row) => ({
          qid: row.questionId,
          kind: row.kind,
          prompt: row.prompt,
          studentText: row.selectedText,
          correctText: row.correctText,
          result: row.result,
        }))
      : entries.map(([qid, value]) => {
          const q = questionMap.get(qid);
          const isWritten = q?.kind === "written";
          const optLabel = !isWritten ? q?.options.find((opt) => opt.id === value)?.label ?? value : value;
          return {
            qid,
            kind: q?.kind ?? "answer",
            prompt: q?.prompt ?? "",
            studentText: optLabel || "—",
            correctText: null as string | null,
            result: null as string | null,
          };
        });

    if (items.length === 0) return <p className="quiet-note">No responses recorded for this sitting yet.</p>;

    return (
      <ul className={listClassName}>
        {items.map((item) => {
          const isWritten = item.kind === "written";
          const resultCls =
            item.result === "correct"
              ? "sheet-badge pass"
              : item.result === "wrong"
                ? "sheet-badge fail"
                : item.result === "unanswered"
                  ? "sheet-badge warn"
                  : "kind-pill";
          return (
            <li key={item.qid} className="answer-item">
              <div className="answer-head">
                <span className="mono">{item.qid}</span>
                <span className={resultCls}>
                  {item.result === "correct"
                    ? "Correct ✓"
                    : item.result === "wrong"
                      ? "Wrong ✗"
                      : item.result === "unanswered"
                        ? "Skipped"
                        : item.kind}
                </span>
              </div>
              {item.prompt ? <p className="quiet-note">{item.prompt}</p> : null}
              <p className="answer-body">
                <strong>Student:</strong> {item.studentText}
              </p>
              {item.correctText && item.kind === "choice" ? (
                <p className="quiet-note">
                  <strong>Correct answer:</strong> {item.correctText}
                </p>
              ) : null}
              {isWritten ? (
                <div className="grade-row">
                  <label className="grade-label">
                    <span>Score (0–10)</span>
                    <input
                      type="number"
                      min={0}
                      max={10}
                      step={0.5}
                      value={writtenDraft[item.qid] ?? ""}
                      onChange={(event) =>
                        setWrittenDraft((prev) => ({ ...prev, [item.qid]: event.target.value }))
                      }
                    />
                  </label>
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
    );
  }

  function syncAttemptRecord(updated: AttemptRecord) {
    setDetail(updated);
    setAttempts((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
  }

  async function runProctorAction(
    attempt: AttemptRecord,
    action: "warn" | "pause" | "resume" | "extend" | "terminate",
    options?: { message?: string; minutes?: number },
  ) {
    setCmdBusy(true);
    setCmdFeedback("");
    try {
      const updated = await proctorCommand(attempt.id, { action, ...options });
      syncAttemptRecord(updated);
      setConfirmTerminate(false);
      if (action === "warn") setCmdMsg("");
      setCmdFeedback(
        action === "warn"
          ? "Warning sent to candidate screen."
          : action === "pause"
            ? "Session paused by proctor."
            : action === "resume"
              ? "Session resumed."
              : action === "extend"
                ? `Added ${options?.minutes ?? 5} minutes to deadline.`
                : "Session terminated.",
      );
    } catch (err) {
      setCmdFeedback(err instanceof Error ? err.message : "Action failed.");
    } finally {
      setCmdBusy(false);
    }
  }

  async function handleSaveGrades(attempt: AttemptRecord) {
    const targetIds = writtenIds.length > 0 ? writtenIds : writtenQuestions.map((q) => q.id);
    const scores: Record<string, number> = {};
    for (const qid of targetIds) {
      const raw = (writtenDraft[qid] ?? "").trim();
      if (!raw) continue;
      const num = Number(raw);
      if (!Number.isFinite(num) || num < 0 || num > 10) {
        setGradeFeedback(`Enter a score between 0 and 10 for ${qid}.`);
        return;
      }
      scores[qid] = Math.round(num * 10) / 10;
    }
    setGradeBusy(true);
    setGradeFeedback("");
    try {
      const updated = await gradeAttempt(attempt.id, scores);
      syncAttemptRecord(updated);
      setGradeFeedback(`Written grade saved (${updated.writtenScore ?? 0}/10).`);
    } catch (err) {
      setGradeFeedback(err instanceof Error ? err.message : "Could not save grades.");
    } finally {
      setGradeBusy(false);
    }
  }

  return (
    <div className="console">
      <header className="staff-bar">
        <div className="staff-brand">
          <p className="mark">Proctor Assessment</p>
          <div className="staff-title-row">
            <h1>Proctor console</h1>
            <span className="live-dot" title="Auto-refreshing every 2 seconds">Live</span>
          </div>
        </div>
        <nav className="staff-nav" aria-label="Staff navigation">
          <a className="nav-pill active" href="#/proctor">Proctor console</a>
          <a className="nav-pill" href="#/admin">Admin panel</a>
          <a className="nav-pill" href="#/">Candidate portal</a>
          <button type="button" className="nav-pill ghost" onClick={() => setStaffToken("", "proctor")}>
            Sign out
          </button>
        </nav>
      </header>

      <main className="staff-main">
        {error ? <p className="error">{error}</p> : null}

        <section className="kpi-grid" aria-label="Session overview">
          <div className="kpi-card">
            <span className="kpi-label">Live sittings</span>
            <strong className="kpi-value">{inProgress}</strong>
            <span className="kpi-sub">{inProgress > 0 ? "Active right now" : "No active exam"}</span>
          </div>
          <div className={`kpi-card${openFlags > 0 ? " accent-warn" : ""}`}>
            <span className="kpi-label">Open flags</span>
            <strong className="kpi-value">{openFlags}</strong>
            <span className="kpi-sub">{openFlags > 0 ? "Awaiting proctor review" : "All flags cleared"}</span>
          </div>
          <div className={`kpi-card${elevatedRisk > 0 ? " accent-danger" : ""}`}>
            <span className="kpi-label">Elevated risk</span>
            <strong className="kpi-value">{elevatedRisk}</strong>
            <span className="kpi-sub">Medium or high risk sessions</span>
          </div>
          <div className="kpi-card">
            <span className="kpi-label">Total sessions</span>
            <strong className="kpi-value">{attempts.length}</strong>
            <span className="kpi-sub">Recorded attempts</span>
          </div>
        </section>

        <div className="proctor-grid">
          <section className="panel-card">
            <header className="panel-head">
              <div>
                <div className="tab-strip" role="tablist" aria-label="Candidate session workspace">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={panelTab === "sessions"}
                    className={panelTab === "sessions" ? "tab-btn active" : "tab-btn"}
                    onClick={() => setPanelTab("sessions")}
                  >
                    Candidate sessions <span className="tab-count">{filteredAttempts.length}</span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={panelTab === "grading"}
                    className={panelTab === "grading" ? "tab-btn active" : "tab-btn"}
                    onClick={() => setPanelTab("grading")}
                  >
                    Checked answers &amp; written grading
                  </button>
                </div>
                <p className="quiet-note">
                  {panelTab === "sessions"
                    ? "Select a candidate to inspect checked answers, written grades, snapshots, and trust score."
                    : selected
                      ? `Checking responses and grading written work for ${selected.candidateName} (${selected.id}).`
                      : "Select a sitting to inspect checked answers and submit written grades."}
                </p>
              </div>
              <div className="toolbar-controls">
                {panelTab === "sessions" ? (
                  <>
                    <input
                      type="search"
                      className="search-input"
                      placeholder="Search name or ID..."
                      aria-label="Search candidate sessions"
                      value={query}
                      onChange={(event) => setQuery(event.target.value)}
                    />
                    <div className="filter-group" role="group" aria-label="Filter sessions">
                      {(
                        [
                          ["all", "All"],
                          ["live", "Live"],
                          ["flagged", "Flagged"],
                          ["high", "High risk"],
                        ] as const
                      ).map(([key, label]) => (
                        <button
                          key={key}
                          type="button"
                          className={sessionFilter === key ? "filter-chip active" : "filter-chip"}
                          onClick={() => setSessionFilter(key)}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                  </>
                ) : null}
                <button
                  type="button"
                  className="quiet"
                  onClick={() => void downloadCsv("/api/admin/results.csv", "results.csv", "proctor")}
                >
                  Export Results CSV
                </button>
              </div>
            </header>

            {panelTab === "sessions" ? (
              <div className="table-wrap">
                <table className="pro-table">
                  <thead>
                    <tr>
                      <th>Candidate</th>
                      <th>Status</th>
                      <th>Checked answers</th>
                      <th>Written grading</th>
                      <th>Trust</th>
                      <th>Open flags</th>
                      <th>Tab exits</th>
                      <th>Started</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredAttempts.map((attempt) => {
                      const st = statusMeta(attempt.status);
                      const sheet = attempt.answerSheet ?? [];
                      const wrongCount = sheet.filter((row) => row.result === "wrong").length;
                      const writtenRows = sheet.filter((row) => row.kind === "written");
                      const ansCount = Object.keys(attempt.answers ?? {}).length;
                      return (
                        <tr
                          key={attempt.id}
                          className={attempt.id === selectedId ? "selected" : undefined}
                          onClick={() => setSelectedId(attempt.id)}
                        >
                          <td>
                            <div className="cell-user">
                              <span className="avatar" aria-hidden="true">{initials(attempt.candidateName)}</span>
                              <div>
                                <strong>{attempt.candidateName}</strong>
                                <span className="mono">
                                  {attempt.id}
                                  {attempt.skill ? ` · ${attempt.skill}` : ""}
                                </span>
                              </div>
                            </div>
                          </td>
                          <td><span className={st.cls}>{st.label}</span></td>
                          <td>
                            {attempt.correct !== null && attempt.choiceCount !== null ? (
                              <button
                                type="button"
                                className="cell-link-btn"
                                title="Open Checked answers & written grading"
                                onClick={(event) => {
                                  event.stopPropagation();
                                  setSelectedId(attempt.id);
                                  setPanelTab("grading");
                                }}
                              >
                                <span className="score-pill">{attempt.correct}/{attempt.choiceCount}</span>
                                {wrongCount > 0 ? <span className="muted-cell"> ({wrongCount} wrong)</span> : null}
                              </button>
                            ) : (
                              <span className="muted-cell">{ansCount > 0 ? `${ansCount} answered` : "In progress"}</span>
                            )}
                          </td>
                          <td>
                            {attempt.writtenScore !== null && attempt.writtenScore !== undefined ? (
                              <button
                                type="button"
                                className="cell-link-btn"
                                title="Edit written grade"
                                onClick={(event) => {
                                  event.stopPropagation();
                                  setSelectedId(attempt.id);
                                  setPanelTab("grading");
                                }}
                              >
                                <span className="score-pill">{attempt.writtenScore}/10</span>
                              </button>
                            ) : writtenRows.length > 0 && attempt.status !== "in_progress" ? (
                              <button
                                type="button"
                                className="cell-link-btn"
                                title="Grade written response"
                                onClick={(event) => {
                                  event.stopPropagation();
                                  setSelectedId(attempt.id);
                                  setPanelTab("grading");
                                }}
                              >
                                <span className="status-pill warn">Grade ({writtenRows.length})</span>
                              </button>
                            ) : (
                              <span className="muted-cell">—</span>
                            )}
                          </td>
                          <td><span className={`risk-pill risk-${attempt.riskLevel}`}>{attempt.trustScore}%</span></td>
                          <td>
                            <strong className={attempt.openFlagCount > 0 ? "flag-count" : "muted-count"}>
                              {attempt.openFlagCount}
                            </strong>
                          </td>
                          <td>{attempt.leftCount}</td>
                          <td className="muted-cell">{clock(attempt.startedAt)}</td>
                        </tr>
                      );
                    })}
                    {filteredAttempts.length === 0 ? (
                      <tr>
                        <td colSpan={8} className="empty-row">
                          {attempts.length === 0 ? "No exam sessions recorded yet." : "No sessions match the active filter."}
                        </td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="grading-tab-body">
                {selected ? (
                  <>
                    <div className="grading-summary-head">
                      <div className="cell-user">
                        <span className="avatar" aria-hidden="true">{initials(selected.candidateName)}</span>
                        <div>
                          <strong>{selected.candidateName}</strong>
                          <span className="mono">
                            {selected.id}
                            {selected.skill ? ` · Skill: ${selected.skill}` : ""}
                          </span>
                        </div>
                      </div>
                      <div className="cmd-row">
                        <span className="quiet-note">
                          {selected.correct !== null ? `MCQ ${selected.correct}/${selected.choiceCount}` : "In progress"}
                          {selected.writtenScore !== null && selected.writtenScore !== undefined
                            ? ` · Written ${selected.writtenScore}/10`
                            : ""}
                        </span>
                        {(selected.answerSheet?.length ?? 0) > 0 ? (
                          <button
                            type="button"
                            className="mini-btn subtle"
                            onClick={() => downloadAttemptCsv(selected)}
                          >
                            Download sheet
                          </button>
                        ) : null}
                      </div>
                    </div>

                    {renderCheckedAnswerList(selected, "answer-list grading-list-tall")}

                    {writtenQuestions.length > 0 || writtenIds.length > 0 ? (
                      <div className="cmd-row">
                        <button
                          type="button"
                          className="primary"
                          disabled={gradeBusy}
                          onClick={() => void handleSaveGrades(selected)}
                        >
                          {gradeBusy ? "Saving..." : "Save written grade"}
                        </button>
                        {gradeFeedback ? <span className="save-toast">{gradeFeedback}</span> : null}
                      </div>
                    ) : null}

                    {(selected.answerSheet?.length ?? 0) > 0 ? (
                      <AnswerSheetView attempt={selected} studentHeader="Student answer" />
                    ) : null}
                  </>
                ) : (
                  <p className="quiet-note">Select a candidate session first to review checked answers and grade written responses.</p>
                )}
              </div>
            )}
          </section>

          <aside className="panel-card inspector-card">
            {selected ? (
              <>
                <header className="inspector-head">
                  <div className="cell-user">
                    <span className="avatar lg" aria-hidden="true">{initials(selected.candidateName)}</span>
                    <div>
                      <p className="mono muted-id">{selected.id} · {selected.profileId}</p>
                      <h2>{selected.candidateName}</h2>
                      <p className="quiet-note">
                        {selected.examTitle}
                        {selected.status === "in_progress"
                          ? ` · ${formatRemaining(selected.remainingMs)} left`
                          : selected.correct !== null
                            ? ` · Score ${selected.correct}/${selected.choiceCount}`
                            : ""}
                      </p>
                    </div>
                  </div>
                  <span className={statusMeta(selected.status).cls}>{statusMeta(selected.status).label}</span>
                </header>

                <div className={`trust-box risk-box-${selected.riskLevel}`}>
                  <div className="trust-top">
                    <span>Integrity & Trust Score</span>
                    <strong>{selected.trustScore}% · {selected.riskLevel} risk</strong>
                  </div>
                  <div className="trust-track" aria-hidden="true">
                    <div className={`trust-fill risk-${selected.riskLevel}`} style={{ width: `${selected.trustScore}%` }} />
                  </div>
                  <div className="trust-metrics">
                    <span>Open flags: <strong>{selected.openFlagCount}</strong></span>
                    <span>Tab exits: <strong>{selected.leftCount}</strong></span>
                    <span>Events: <strong>{selected.eventCount}</strong></span>
                  </div>
                </div>

                {selected.terminatedReason ? (
                  <p className="error">Terminated: {selected.terminatedReason}</p>
                ) : null}

                {selected.status === "in_progress" ? (
                  <div className="proctor-commands">
                    <div className="gallery-head">
                      <h3>Live proctor controls</h3>
                      <span className={selected.pausedByProctor ? "status-pill warn" : "status-pill live"}>
                        {selected.pausedByProctor ? "Paused by proctor" : "Active timer"}
                      </span>
                    </div>
                    <div className="cmd-input-row">
                      <input
                        type="text"
                        placeholder="Warning or notice to candidate..."
                        value={cmdMsg}
                        maxLength={200}
                        onChange={(event) => setCmdMsg(event.target.value)}
                      />
                      <button
                        type="button"
                        className="mini-btn"
                        disabled={cmdBusy}
                        onClick={() =>
                          void runProctorAction(selected, "warn", {
                            message: cmdMsg.trim() || "Look directly at the screen and follow exam rules.",
                          })
                        }
                      >
                        Send warning
                      </button>
                    </div>
                    <div className="cmd-row">
                      <button
                        type="button"
                        className="mini-btn subtle"
                        disabled={cmdBusy}
                        onClick={() => void runProctorAction(selected, selected.pausedByProctor ? "resume" : "pause")}
                      >
                        {selected.pausedByProctor ? "Resume exam" : "Pause exam"}
                      </button>
                      <button
                        type="button"
                        className="mini-btn subtle"
                        disabled={cmdBusy}
                        onClick={() => void runProctorAction(selected, "extend", { minutes: 5 })}
                      >
                        +5 min
                      </button>
                      {confirmTerminate ? (
                        <>
                          <button
                            type="button"
                            className="mini-btn danger"
                            disabled={cmdBusy}
                            onClick={() =>
                              void runProctorAction(selected, "terminate", {
                                message: cmdMsg.trim() || "Exam terminated by live proctor.",
                              })
                            }
                          >
                            Confirm terminate
                          </button>
                          <button
                            type="button"
                            className="mini-btn subtle"
                            disabled={cmdBusy}
                            onClick={() => setConfirmTerminate(false)}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="mini-btn danger"
                          disabled={cmdBusy}
                          onClick={() => setConfirmTerminate(true)}
                        >
                          Terminate
                        </button>
                      )}
                    </div>
                    {cmdFeedback ? <p className="quiet-note">{cmdFeedback}</p> : null}
                  </div>
                ) : null}

                <div className="gallery-box">
                  <div className="gallery-head">
                    <h3>Live view</h3>
                    <span className="quiet-note">{selected.liveAt ? "Updating" : "Waiting for camera"}</span>
                  </div>
                  <div className="id-pair">
                    <figure className="id-slot">
                      <figcaption>Face camera</figcaption>
                      <div className="shot-frame compact">
                        {selected.liveFaceShot ? (
                          <img className="inspector-shot" src={selected.liveFaceShot} alt={`Live face of ${selected.candidateName}`} />
                        ) : (
                          <div className="shot-empty">No live face yet</div>
                        )}
                      </div>
                    </figure>
                    <figure className="id-slot">
                      <figcaption>Room camera</figcaption>
                      <div className="shot-frame compact">
                        {selected.liveRoomShot ? (
                          <img className="inspector-shot" src={selected.liveRoomShot} alt={`Live room of ${selected.candidateName}`} />
                        ) : (
                          <div className="shot-empty">No room camera yet</div>
                        )}
                      </div>
                    </figure>
                    <figure className="id-slot">
                      <figcaption>Screen</figcaption>
                      <div className="shot-frame compact">
                        {selected.liveScreenShot ? (
                          <img className="inspector-shot" src={selected.liveScreenShot} alt={`Live screen of ${selected.candidateName}`} />
                        ) : (
                          <div className="shot-empty">No screen share yet</div>
                        )}
                      </div>
                    </figure>
                  </div>
                  <p className="quiet-note">
                    Room scan {selected.roomScanReady ? "saved" : "not saved"}. Screen recording chunks: {selected.screenChunkCount ?? 0}.
                    {selected.pausedByHeartbeat ? " Server paused this sitting because the heartbeat stopped." : ""}
                  </p>
                </div>

                <div className="gallery-box">
                  <div className="gallery-head">
                    <h3>Identity photos (Uploaded vs Live)</h3>
                    <span className="quiet-note">{photoEvents.length} total captured</span>
                  </div>
                  <div className="id-pair">
                    <figure className="id-slot">
                      <figcaption>Uploaded photo</figcaption>
                      <div className="shot-frame compact">
                        {refPhoto?.shot ? (
                          <img
                            className="inspector-shot"
                            src={refPhoto.shot}
                            alt={`Uploaded reference photo of ${selected.candidateName}`}
                          />
                        ) : (
                          <div className="shot-empty">No uploaded photo</div>
                        )}
                      </div>
                    </figure>
                    <figure className="id-slot">
                      <figcaption>Live photo</figcaption>
                      <div className="shot-frame compact">
                        {livePhoto?.shot ? (
                          <img
                            className="inspector-shot"
                            src={livePhoto.shot}
                            alt={`Live verification photo of ${selected.candidateName}`}
                          />
                        ) : fallbackShot ? (
                          <img
                            className="inspector-shot"
                            src={fallbackShot}
                            alt={`Latest snapshot of ${selected.candidateName}`}
                          />
                        ) : (
                          <div className="shot-empty">No live photo</div>
                        )}
                      </div>
                    </figure>
                  </div>
                  {livePhoto ? <p className="quiet-note">{livePhoto.detail}</p> : null}

                  {flagPhotos.length > 0 ? (
                    <>
                      <div className="gallery-head">
                        <h3>Exam snapshots</h3>
                        <span className="quiet-note">{flagPhotos.length} captured</span>
                      </div>
                      <div className="shot-frame">
                        {activeFlagPhoto?.shot ? (
                          <img
                            className="inspector-shot"
                            alt={`${activeFlagPhoto.signal} snapshot of ${selected.candidateName}`}
                            src={activeFlagPhoto.shot}
                          />
                        ) : null}
                      </div>
                      {activeFlagPhoto ? (
                        <p className="shot-caption">
                          <strong>{activeFlagPhoto.signal.replaceAll("_", " ")}</strong>
                          <span>{new Date(activeFlagPhoto.wall).toLocaleTimeString()}</span>
                        </p>
                      ) : null}
                      {flagPhotos.length > 1 ? (
                        <div className="shot-strip" role="list" aria-label="Exam snapshots">
                          {flagPhotos.map((item) => (
                            <button
                              key={item.id}
                              type="button"
                              className={activeFlagPhoto?.id === item.id ? "shot-thumb active" : "shot-thumb"}
                              onClick={() => setSelectedShotId(item.id)}
                              title={`${item.signal.replaceAll("_", " ")} · ${new Date(item.wall).toLocaleTimeString()}`}
                            >
                              <img src={item.shot ?? ""} alt={item.signal.replaceAll("_", " ")} />
                              <span>{item.signal.replaceAll("_", " ")}</span>
                            </button>
                          ))}
                        </div>
                      ) : null}
                    </>
                  ) : null}
                </div>

                <div className="timeline-head">
                  <h3>Event timeline</h3>
                  <div className="filter-group" role="group" aria-label="Filter timeline">
                    {(
                      [
                        ["all", "All"],
                        ["flags", "Flags"],
                        ["open", "Unreviewed"],
                      ] as const
                    ).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        className={eventFilter === key ? "filter-chip active" : "filter-chip"}
                        onClick={() => setEventFilter(key)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                <ol className="pro-events">
                  {visibleEvents.map((event) => {
                    const serious = event.level === "flag" || event.level === "live";
                    const tone = event.review === "dismissed"
                      ? "dismissed"
                      : serious
                        ? "flag"
                        : event.level === "nudge"
                          ? "warn"
                          : "log";
                    return (
                      <li key={event.id} className={`pro-event tone-${tone}`}>
                        <header>
                          <strong>{event.signal.replaceAll("_", " ")}</strong>
                          <span className={`event-tag tag-${tone}`}>
                            {event.review ? event.review : LEVEL[event.level] ?? event.level}
                          </span>
                        </header>
                        <p>{event.detail}</p>
                        {event.shot ? (
                          <button
                            type="button"
                            className="event-shot-btn"
                            onClick={() => setSelectedShotId(event.id)}
                            title="Show full photo above"
                          >
                            <img src={event.shot} alt={`Snapshot for ${event.signal}`} />
                          </button>
                        ) : null}
                        <footer>
                          <time>{new Date(event.wall).toLocaleTimeString()}</time>
                          {event.review ? null : (
                            <div className="review-actions">
                              <button
                                type="button"
                                className="mini-btn"
                                onClick={() => {
                                  void reviewEvent(selected.id, event.id, "reviewed").then(setDetail).catch(() => undefined);
                                }}
                              >
                                Mark reviewed
                              </button>
                              <button
                                type="button"
                                className="mini-btn subtle"
                                onClick={() => {
                                  void reviewEvent(selected.id, event.id, "dismissed").then(setDetail).catch(() => undefined);
                                }}
                              >
                                Dismiss
                              </button>
                            </div>
                          )}
                        </footer>
                      </li>
                    );
                  })}
                </ol>
                {visibleEvents.length === 0 ? (
                  <p className="quiet-note">No events match the current timeline filter.</p>
                ) : null}

                {answerEntries.length > 0 || writtenQuestions.length > 0 || (selected.answerSheet?.length ?? 0) > 0 ? (
                  <div className="answers-box">
                    <div className="gallery-head">
                      <h3>Checked answers & written grading</h3>
                      <div className="cmd-row">
                        <span className="quiet-note">
                          {selected.correct !== null ? `MCQ ${selected.correct}/${selected.choiceCount}` : "In progress"}
                          {selected.writtenScore !== null && selected.writtenScore !== undefined
                            ? ` · Written ${selected.writtenScore}/10`
                            : ""}
                        </span>
                        {(selected.answerSheet?.length ?? 0) > 0 ? (
                          <>
                            <button
                              type="button"
                              className="mini-btn"
                              onClick={() => setShowFullSheet((prev) => !prev)}
                            >
                              {showFullSheet ? "Hide full sheet" : "Full sheet & print"}
                            </button>
                            <button
                              type="button"
                              className="mini-btn subtle"
                              onClick={() => downloadAttemptCsv(selected)}
                            >
                              Download sheet
                            </button>
                          </>
                        ) : null}
                      </div>
                    </div>
                    {renderCheckedAnswerList(selected, "answer-list")}
                    {writtenQuestions.length > 0 || writtenIds.length > 0 ? (
                      <div className="cmd-row">
                        <button
                          type="button"
                          className="mini-btn"
                          disabled={gradeBusy}
                          onClick={() => void handleSaveGrades(selected)}
                        >
                          {gradeBusy ? "Saving..." : "Save written grade"}
                        </button>
                        {gradeFeedback ? <span className="quiet-note">{gradeFeedback}</span> : null}
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </>
            ) : (
              <div className="inspector-empty">
                <strong>No session selected</strong>
                <p className="quiet-note">When a candidate starts an assessment, their live trust score, snapshots, and audit log appear here.</p>
              </div>
            )}
          </aside>
        </div>

        {selected && showFullSheet && (selected.answerSheet?.length ?? 0) > 0 ? (
          <div className="panel-card proctor-full-sheet">
            <AnswerSheetView attempt={selected} studentHeader="Student answer" />
          </div>
        ) : null}
      </main>
    </div>
  );
}
