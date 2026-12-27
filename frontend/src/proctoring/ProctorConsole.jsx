import { useEffect, useState } from "react";
import { AnswerSheetView } from "../assessment/AnswerSheetView";
import { formatPercentileRank, verdictBadgeMeta, writtenMaxPoints } from "../assessment/hiringVerdict";
import { ScorecardModal } from "../assessment/ScorecardModal";
import { DashboardLayout } from "../app/DashboardLayout";
import { IdCheckQueue } from "../identity/IdCheckQueue";
import {
  downloadAttemptScorecardPdf,
  downloadCsv,
  fetchProctorMediaUrl,
  getAttempt,
  gradeAttempt,
  listAttempts,
  listStaffQuestions,
  proctorCommand,
  reviewEvent,
  setStaffToken,
} from "../app/api";
import { pillClass, UI } from "../app/ui";

const LEVEL = {
  log: "Log",
  nudge: "Warning",
  flag: "Flag",
  live: "Live Flag",
};

const RISK_BOX = {
  low: "border-emerald-200 bg-emerald-50/50",
  medium: "border-amber-200 bg-amber-50/60",
  high: "border-red-200 bg-red-50/60",
};

const RISK_BAR = {
  low: "bg-emerald-600",
  medium: "bg-amber-500",
  high: "bg-red-600",
};

function riskTone(level) {
  if (level === "low") return "live";
  if (level === "medium") return "warn";
  return "danger";
}

function clock(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatRemaining(ms) {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function initials(name) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function statusMeta(status) {
  if (status === "submitted") return { label: "Submitted", tone: "done" };
  if (status === "expired") return { label: "Expired", tone: "warn" };
  if (status === "terminated") return { label: "Terminated", tone: "danger" };
  return { label: "Live now", tone: "live" };
}

const PROCTOR_TAB_KEY = "pa-proctor-tab";
const PROCTOR_ATTEMPT_KEY = "pa-proctor-attempt";
const VALID_PROCTOR_TABS = ["sessions", "answers", "grading", "idchecks"];

function readInitialProctorState() {
  let tab = "sessions";
  let attemptId = null;
  try {
    const hash = window.location.hash;
    const qIdx = hash.indexOf("?");
    if (qIdx >= 0) {
      const params = new URLSearchParams(hash.slice(qIdx));
      const hashTab = params.get("tab");
      if (hashTab && VALID_PROCTOR_TABS.includes(hashTab)) tab = hashTab;
      const hashAttempt = params.get("attempt");
      if (hashAttempt) attemptId = hashAttempt;
    }
    if (tab === "sessions") {
      const savedTab = sessionStorage.getItem(PROCTOR_TAB_KEY);
      if (savedTab && VALID_PROCTOR_TABS.includes(savedTab)) tab = savedTab;
    }
    if (!attemptId) {
      attemptId = sessionStorage.getItem(PROCTOR_ATTEMPT_KEY) || null;
    }
  } catch {
    // Ignore invalid storage/hash state.
  }
  return { tab, attemptId };
}

export function ProctorConsole() {
  const [attempts, setAttempts] = useState([]);
  const [questions, setQuestions] = useState([]);
  const [selectedId, setSelectedId] = useState(() => readInitialProctorState().attemptId);
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [panelTab, setPanelTab] = useState(() => readInitialProctorState().tab);
  const [mediaVideoUrl, setMediaVideoUrl] = useState(null);
  const [mediaVideoLabel, setMediaVideoLabel] = useState("");
  const [mediaBusy, setMediaBusy] = useState(false);
  const [mediaError, setMediaError] = useState("");
  const [chunkSeq, setChunkSeq] = useState(1);
  const [sessionFilter, setSessionFilter] = useState("all");
  const [eventFilter, setEventFilter] = useState("all");
  const [selectedShotId, setSelectedShotId] = useState(null);
  const [cmdMsg, setCmdMsg] = useState("");
  const [cmdBusy, setCmdBusy] = useState(false);
  const [cmdFeedback, setCmdFeedback] = useState("");
  const [confirmTerminate, setConfirmTerminate] = useState(false);
  const [writtenDraft, setWrittenDraft] = useState({});
  const [gradeBusy, setGradeBusy] = useState(false);
  const [gradeFeedback, setGradeFeedback] = useState("");
  const [scorecardOpen, setScorecardOpen] = useState(false);
  const [pdfBusy, setPdfBusy] = useState(false);

  useEffect(() => {
    try {
      sessionStorage.setItem(PROCTOR_TAB_KEY, panelTab);
      if (selectedId) sessionStorage.setItem(PROCTOR_ATTEMPT_KEY, selectedId);
      const params = new URLSearchParams();
      params.set("tab", panelTab);
      if (selectedId) params.set("attempt", selectedId);
      const nextHash = `#/proctor?${params.toString()}`;
      if (window.location.hash.startsWith("#/proctor") && window.location.hash !== nextHash) {
        window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${nextHash}`);
      }
    } catch {
      // Ignore storage/history failures.
    }
  }, [panelTab, selectedId]);

  useEffect(() => {
    return () => {
      if (mediaVideoUrl) URL.revokeObjectURL(mediaVideoUrl);
    };
  }, [mediaVideoUrl]);

  const selected =
    detail && detail.id === selectedId
      ? detail
      : attempts.find((attempt) => attempt.id === selectedId) ?? null;
  const selectedStatus = selected?.status ?? null;

  useEffect(() => {
    if (panelTab === "idchecks") return;
    let stopped = false;
    const pull = () => {
      if (stopped || document.hidden) return;
      listAttempts()
        .then((rows) => {
          if (stopped) return;
          setAttempts(rows);
          setError("");
          setSelectedId((current) =>
            current && rows.some((row) => row.id === current) ? current : rows[0]?.id ?? null,
          );
        })
        .catch(() => {
          if (!stopped) setError("The session server is not running, or the staff sign-in expired.");
        });
    };
    const onVis = () => {
      if (!document.hidden) pull();
    };
    pull();
    const id = window.setInterval(pull, 3500);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      stopped = true;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [panelTab]);

  useEffect(() => {
    if (questions.length > 0) return;
    if (panelTab !== "answers" && panelTab !== "grading") return;
    if (selectedStatus !== "in_progress") return;
    listStaffQuestions().then(setQuestions).catch(() => undefined);
  }, [panelTab, selectedStatus, questions.length]);

  useEffect(() => {
    setSelectedShotId(null);
    setConfirmTerminate(false);
    setCmdFeedback("");
    setGradeFeedback("");
    setMediaVideoUrl(null);
    setMediaVideoLabel("");
    setMediaError("");
    setChunkSeq(1);
    if (!selectedId) {
      setDetail(null);
      setWrittenDraft({});
      return;
    }
    let stopped = false;
    getAttempt(selectedId, true)
      .then((row) => {
        if (stopped) return;
        setDetail(row);
        setWrittenDraft((prev) => {
          if (Object.keys(prev).length > 0) return prev;
          const next = {};
          for (const [k, v] of Object.entries(row.writtenScores ?? {})) {
            next[k] = String(v);
          }
          return next;
        });
      })
      .catch(() => undefined);
    return () => {
      stopped = true;
    };
  }, [selectedId]);

  useEffect(() => {
    if (!selectedId || panelTab !== "sessions" || selectedStatus !== "in_progress") return;
    let stopped = false;
    const pull = () => {
      if (stopped || document.hidden) return;
      getAttempt(selectedId, true)
        .then((row) => {
          if (!stopped) setDetail(row);
        })
        .catch(() => undefined);
    };
    const onVis = () => {
      if (!document.hidden) pull();
    };
    const id = window.setInterval(pull, 3000);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      stopped = true;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [selectedId, panelTab, selectedStatus]);

  const openFlags = attempts.reduce((sum, attempt) => sum + attempt.openFlagCount, 0);
  const inProgress = attempts.filter((attempt) => attempt.status === "in_progress").length;
  const elevatedRisk = attempts.filter((attempt) => attempt.riskLevel !== "low").length;

  const needle = query.trim().toLowerCase();
  const filteredAttempts = attempts.filter((attempt) => {
    if (needle) {
      const hit =
        attempt.candidateName.toLowerCase().includes(needle) ||
        attempt.id.toLowerCase().includes(needle) ||
        (attempt.idCheckId ?? "").toLowerCase().includes(needle);
      if (!hit) return false;
    }
    if (sessionFilter === "live") return attempt.status === "in_progress";
    if (sessionFilter === "passed") return attempt.verdict === "passed";
    if (sessionFilter === "failed") return attempt.verdict === "failed";
    if (sessionFilter === "flagged") return attempt.verdict === "flagged" || attempt.openFlagCount > 0;
    if (sessionFilter === "high") return attempt.riskLevel === "high";
    return true;
  });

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

  const writtenItems = (() => {
    if (!selected) return [];
    const fromSheet = (selected.answerSheet ?? []).filter((row) => row.kind === "written");
    if (fromSheet.length > 0) {
      return fromSheet.map((row) => ({
        questionId: row.questionId,
        number: row.number,
        skill: row.skill,
        prompt: row.prompt,
        answerText: row.selectedText,
        savedScore: row.writtenScore ?? selected.writtenScores?.[row.questionId] ?? null,
      }));
    }
    const items = [];
    let num = 1;
    for (const [qid, rawAnswer] of Object.entries(selected.answers ?? {})) {
      const q = questionMap.get(qid);
      if (q?.kind !== "written") continue;
      items.push({
        questionId: qid,
        number: num++,
        skill: q.skill || "General",
        prompt: q.prompt,
        answerText: rawAnswer.trim() || "Not answered",
        savedScore: selected.writtenScores?.[qid] ?? null,
      });
    }
    return items;
  })();

  function syncAttemptRecord(updated) {
    setDetail(updated);
    setAttempts((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
  }

  async function runProctorAction(
    attempt,
    action,
    options,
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

  async function handleSaveGrades(attempt) {
    const scores = {};
    for (const item of writtenItems) {
      const raw = (writtenDraft[item.questionId] ?? "").trim();
      if (!raw) continue;
      const num = Number(raw);
      if (!Number.isFinite(num) || num < 0 || num > 10) {
        setGradeFeedback(`Enter a score between 0 and 10 for ${item.questionId}.`);
        return;
      }
      scores[item.questionId] = Math.round(num * 10) / 10;
    }
    setGradeBusy(true);
    setGradeFeedback("");
    try {
      const updated = await gradeAttempt(attempt.id, scores);
      syncAttemptRecord(updated);
      const maxPts = writtenMaxPoints(updated) || writtenItems.length * 10 || 10;
      setGradeFeedback(`Written grade saved (${updated.writtenScore ?? 0}/${maxPts}).`);
    } catch (err) {
      setGradeFeedback(err instanceof Error ? err.message : "Could not save grades.");
    } finally {
      setGradeBusy(false);
    }
  }

  const pendingWrittenCount = attempts.filter(
    (attempt) =>
      attempt.status !== "in_progress" &&
      attempt.writtenScore == null &&
      ((attempt.writtenCount ?? 0) > 0 || (attempt.answerSheet ?? []).some((row) => row.kind === "written")),
  ).length;

  const navItems = [
    {
      id: "sessions",
      label: "Candidate sessions",
      description: "Live cameras, trust & flags",
      badge: filteredAttempts.length,
      icon: "activity",
    },
    {
      id: "answers",
      label: "Checked answer sheet",
      description: "What student answered vs key",
      badge:
        selected?.correct !== null && selected?.choiceCount !== null && selected?.correct !== undefined
          ? `${selected.correct}/${selected.choiceCount}`
          : undefined,
      badgeTone: "accent",
      icon: "book",
    },
    {
      id: "grading",
      label: "Written grading",
      description: "Score descriptive answers",
      badge: pendingWrittenCount > 0 ? `${pendingWrittenCount} to grade` : writtenItems.length || undefined,
      badgeTone: pendingWrittenCount > 0 ? "warn" : "neutral",
      icon: "check",
    },
    {
      id: "idchecks",
      label: "ID Lookup",
      description: "Search ID-... & candidate",
      badge: "Search",
      icon: "id",
    },
  ];

  const kpis = [
    {
      label: "Live sittings",
      value: inProgress,
      sub: inProgress > 0 ? "Active right now" : "No active exam",
      icon: "activity",
    },
    {
      label: "Open flags",
      value: openFlags,
      sub: openFlags > 0 ? "Awaiting proctor review" : "All flags cleared",
      tone: openFlags > 0 ? "warn" : "default",
      icon: "shield",
    },
    {
      label: "Elevated risk",
      value: elevatedRisk,
      sub: "Medium or high risk sessions",
      tone: elevatedRisk > 0 ? "danger" : "default",
      icon: "users",
    },
    {
      label: "Total sessions",
      value: attempts.length,
      sub: "Recorded attempts",
      icon: "check",
    },
  ];

  const pageMeta = {
    sessions: {
      title: "Candidate Sessions",
      subtitle: "Monitor live cameras, integrity trust score, event timeline, and proctor actions.",
    },
    answers: {
      title: "Checked Answer Sheet",
      subtitle: selected
        ? `Question-by-question auto-check for ${selected.candidateName} (${selected.id}) — compare what the student answered vs the correct answer.`
        : "Select a candidate sitting to inspect every question, student selection, and correct answer.",
    },
    grading: {
      title: "Written Response Grading",
      subtitle: selected
        ? `Score descriptive written answers (0–10) for ${selected.candidateName} (${selected.id}).`
        : "Select a candidate sitting to score written responses.",
    },
    idchecks: {
      title: "ID Lookup & Verification",
      subtitle: "Search by ID check code (e.g. ID-90716627), candidate name, or sitting ID to identify who uploaded it.",
    },
  };

  function renderCandidateSelector(label) {
    if (attempts.length === 0) return null;
    return (
      <div className="flex flex-wrap items-center gap-2.5">
        <span className="text-xs font-bold uppercase tracking-wider text-slate-500">{label}</span>
        <select
          aria-label={label}
          className="h-9 min-w-64 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15"
          value={selectedId ?? ""}
          onChange={(event) => {
            setWrittenDraft({});
            setSelectedId(event.target.value || null);
          }}
        >
          {attempts.map((attempt) => (
            <option key={attempt.id} value={attempt.id}>
              {attempt.candidateName} ({attempt.id} · {statusMeta(attempt.status).label})
            </option>
          ))}
        </select>
      </div>
    );
  }

  return (
    <DashboardLayout
      portal="proctor"
      workspaceLabel="Proctor ops"
      liveText="Live"
      liveTitle="Auto-refreshing live sessions"
      pageTitle={pageMeta[panelTab].title}
      pageSubtitle={pageMeta[panelTab].subtitle}
      navItems={navItems}
      activeNav={panelTab}
      onSelectNav={(id) => setPanelTab(id)}
      kpis={panelTab === "sessions" ? kpis : undefined}
      error={error}
      onSignOut={() => setStaffToken("", "proctor")}
      topActions={
        <button
          type="button"
          className={UI.btnSecondary}
          onClick={() => void downloadCsv("/api/admin/results.csv", "results.csv", "proctor")}
        >
          Export Results CSV
        </button>
      }
    >
      {panelTab === "sessions" ? (
        <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(0,1.55fr)_minmax(350px,0.95fr)]">
          <section className={UI.card}>
            <header className={UI.cardHead}>
              <div>
                <h2 className={UI.cardTitle}>Candidate sessions ({filteredAttempts.length})</h2>
                <p className={UI.cardSub}>
                  Select a candidate to monitor cameras &amp; timeline, or click their score badge to open their Checked Answer Sheet.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2.5">
                <input
                  type="search"
                  placeholder="Search name, PA-..., or ID-..."
                  aria-label="Search candidate sessions"
                  className="h-9 w-56 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
                <div className="inline-flex gap-0.5 rounded-lg bg-slate-100 p-1" role="group" aria-label="Filter sessions">
                  {(
                    [
                      ["all", "All"],
                      ["live", "Live"],
                      ["passed", "Shortlisted"],
                      ["failed", "Failed"],
                      ["flagged", "Flagged"],
                      ["high", "High risk"],
                    ]
                  ).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => setSessionFilter(key)}
                      className={`rounded-md px-2.5 py-1 text-xs font-semibold transition ${
                        sessionFilter === key
                          ? "bg-white text-[#0e2744] shadow-2xs"
                          : "text-slate-600 hover:text-slate-900"
                      }`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </header>

            <div className="overflow-x-auto">
              <table className="w-full border-collapse">
                <thead>
                  <tr>
                    <th className={UI.th}>Candidate</th>
                    <th className={UI.th}>Status</th>
                    <th className={UI.th}>MCQ Score</th>
                    <th className={UI.th}>Written</th>
                    <th className={UI.th}>Trust</th>
                    <th className={UI.th}>Open flags</th>
                    <th className={UI.th}>Tab exits</th>
                    <th className={UI.th}>Started</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredAttempts.map((attempt) => {
                    const st = statusMeta(attempt.status);
                    const verdict = verdictBadgeMeta(attempt);
                    const sheet = attempt.answerSheet ?? [];
                    const wrongCount = attempt.wrongCount ?? sheet.filter((row) => row.result === "wrong").length;
                    const writtenCount = attempt.writtenCount ?? sheet.filter((row) => row.kind === "written").length;
                    const ansCount = attempt.answeredCount ?? Object.keys(attempt.answers ?? {}).length;
                    const isSelected = attempt.id === selectedId;
                    return (
                      <tr
                        key={attempt.id}
                        onClick={() => setSelectedId(attempt.id)}
                        className={`cursor-pointer transition ${
                          isSelected
                            ? "bg-blue-50/70 shadow-[inset_3px_0_0_#0e2744]"
                            : "hover:bg-slate-50"
                        }`}
                      >
                        <td className="border-b border-slate-100 px-3 py-3 align-middle">
                          <div className="flex items-center gap-2.5">
                            <span
                              aria-hidden="true"
                              className="grid h-8 w-8 flex-none place-items-center rounded-full bg-[#0e2744] text-xs font-bold text-slate-50"
                            >
                              {initials(attempt.candidateName)}
                            </span>
                            <div className="min-w-0">
                              <strong className="block truncate text-sm font-semibold text-[#0e2744]">
                                {attempt.candidateName}
                              </strong>
                              <span className={UI.mono}>
                                {attempt.id}
                                {attempt.skill ? ` · ${attempt.skill}` : ""}
                              </span>
                            </div>
                          </div>
                        </td>
                        <td className="border-b border-slate-100 px-3 py-3 align-middle">
                          <div className="flex flex-col items-start gap-1">
                            <span className={pillClass(attempt.status === "in_progress" ? st.tone : verdict.tone)}>
                              {attempt.status === "in_progress" ? st.label : verdict.label}
                            </span>
                            {attempt.overallPercent !== null && attempt.overallPercent !== undefined ? (
                              <span className="text-[11px] font-semibold text-slate-600">
                                {attempt.overallPercent}%
                                {attempt.cohortPercentile !== null && attempt.cohortPercentile !== undefined
                                  ? ` · ${formatPercentileRank(attempt.cohortPercentile)}`
                                  : ""}
                              </span>
                            ) : null}
                          </div>
                        </td>
                        <td className="border-b border-slate-100 px-3 py-3 align-middle">
                          {attempt.correct !== null && attempt.choiceCount !== null ? (
                            <button
                              type="button"
                              title="Open Checked answer sheet"
                              className="inline-flex items-center gap-1"
                              onClick={(event) => {
                                event.stopPropagation();
                                setSelectedId(attempt.id);
                                setPanelTab("answers");
                              }}
                            >
                              <span className={pillClass("live")}>
                                {attempt.correct}/{attempt.choiceCount}
                              </span>
                              {wrongCount > 0 ? (
                                <span className="text-xs text-slate-500">({wrongCount} wrong)</span>
                              ) : null}
                            </button>
                          ) : (
                            <button
                              type="button"
                              className="text-xs text-blue-700 underline"
                              onClick={(event) => {
                                event.stopPropagation();
                                setSelectedId(attempt.id);
                                setPanelTab("answers");
                              }}
                            >
                              {ansCount > 0 ? `${ansCount} answered` : "In progress"}
                            </button>
                          )}
                        </td>
                        <td className="border-b border-slate-100 px-3 py-3 align-middle">
                          {attempt.writtenScore !== null && attempt.writtenScore !== undefined ? (
                            <button
                              type="button"
                              title="Open Written grading"
                              onClick={(event) => {
                                event.stopPropagation();
                                setSelectedId(attempt.id);
                                setPanelTab("grading");
                              }}
                            >
                              <span className={pillClass("live")}>
                                {attempt.writtenScore}/{writtenMaxPoints(attempt) || Math.max(1, writtenCount) * 10}
                              </span>
                            </button>
                          ) : writtenCount > 0 && attempt.status !== "in_progress" ? (
                            <button
                              type="button"
                              title="Grade written responses"
                              onClick={(event) => {
                                event.stopPropagation();
                                setSelectedId(attempt.id);
                                setPanelTab("grading");
                              }}
                            >
                              <span className={pillClass("warn")}>Grade ({writtenCount})</span>
                            </button>
                          ) : (
                            <span className="text-xs text-slate-400">—</span>
                          )}
                        </td>
                        <td className="border-b border-slate-100 px-3 py-3 align-middle">
                          <span className={pillClass(riskTone(attempt.riskLevel))}>{attempt.trustScore}%</span>
                        </td>
                        <td className="border-b border-slate-100 px-3 py-3 align-middle">
                          <strong className={attempt.openFlagCount > 0 ? "text-red-700" : "font-semibold text-slate-500"}>
                            {attempt.openFlagCount}
                          </strong>
                        </td>
                        <td className="border-b border-slate-100 px-3 py-3 text-sm text-slate-700 align-middle">
                          {attempt.leftCount}
                        </td>
                        <td className="whitespace-nowrap border-b border-slate-100 px-3 py-3 text-xs text-slate-500 align-middle">
                          {clock(attempt.startedAt)}
                        </td>
                      </tr>
                    );
                  })}
                  {filteredAttempts.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="px-4 py-10 text-center text-sm text-slate-500">
                        {attempts.length === 0 ? "No exam sessions recorded yet." : "No sessions match the active filter."}
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </section>

          <aside className={`${UI.card} grid gap-4 p-5 xl:sticky xl:top-24`}>
            {selected ? (
              <>
                <header className="flex items-start justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-3">
                    <span
                      aria-hidden="true"
                      className="grid h-11 w-11 flex-none place-items-center rounded-full bg-[#0e2744] text-sm font-bold text-slate-50"
                    >
                      {initials(selected.candidateName)}
                    </span>
                    <div className="min-w-0">
                      <p className={UI.mono}>
                        {selected.id} · {selected.profileId}
                        {selected.idCheckId ? ` · ${selected.idCheckId}` : ""}
                      </p>
                      <h2 className="truncate text-lg font-bold text-[#0e2744]">{selected.candidateName}</h2>
                      <p className="text-xs text-slate-500">
                        {selected.examTitle}
                        {selected.status === "in_progress"
                          ? ` · ${formatRemaining(selected.remainingMs)} left`
                          : selected.correct !== null
                            ? ` · Score ${selected.correct}/${selected.choiceCount}`
                            : ""}
                      </p>
                    </div>
                  </div>
                  <span className={pillClass(statusMeta(selected.status).tone)}>{statusMeta(selected.status).label}</span>
                </header>

                <div className={`grid gap-2 rounded-lg border px-3.5 py-3 ${RISK_BOX[selected.riskLevel] ?? "border-slate-200 bg-slate-50"}`}>
                  <div className="flex items-center justify-between text-xs font-medium text-slate-800">
                    <span>Integrity &amp; Trust Score</span>
                    <strong>{selected.trustScore}% · {selected.riskLevel} risk</strong>
                  </div>
                  <div className="h-2 overflow-hidden rounded-full bg-slate-200" aria-hidden="true">
                    <div
                      className={`h-full rounded-full transition-all ${RISK_BAR[selected.riskLevel] ?? "bg-slate-600"}`}
                      style={{ width: `${selected.trustScore}%` }}
                    />
                  </div>
                  <div className="flex justify-between text-xs text-slate-600">
                    <span>Open flags: <strong>{selected.openFlagCount}</strong></span>
                    <span>Tab exits: <strong>{selected.leftCount}</strong></span>
                    <span>Events: <strong>{selected.eventCount}</strong></span>
                  </div>
                </div>

                {selected.status !== "in_progress" ? (
                  <div className="grid gap-1.5 rounded-lg border border-slate-200 bg-slate-50/80 px-3.5 py-2.5 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-700">Hiring Verdict</span>
                      <span className={pillClass(verdictBadgeMeta(selected).tone)}>
                        {verdictBadgeMeta(selected).label}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-slate-600">
                      <span>
                        Overall:{" "}
                        <strong className="text-[#0e2744]">
                          {selected.overallPercent !== null && selected.overallPercent !== undefined
                            ? `${selected.overallPercent}%`
                            : "—"}
                        </strong>{" "}
                        (cutoff &ge; {selected.passScorePercent ?? 60}%, min trust {selected.minTrustScore ?? 70}%)
                      </span>
                      <span>
                        Cohort:{" "}
                        <strong className="text-[#0e2744]">{formatPercentileRank(selected.cohortPercentile)}</strong>
                      </span>
                    </div>
                  </div>
                ) : null}

                {selected.terminatedReason ? (
                  <p className={UI.errorBox}>Terminated: {selected.terminatedReason}</p>
                ) : null}

                {selected.status === "in_progress" ? (
                  <div className="grid gap-2.5 rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="text-sm font-bold text-[#0e2744]">Live proctor controls</h3>
                      <span className={pillClass(selected.pausedByProctor ? "warn" : "live")}>
                        {selected.pausedByProctor ? "Paused by proctor" : "Active timer"}
                      </span>
                    </div>
                    <div className="grid grid-cols-[1fr_auto] items-center gap-2">
                      <input
                        type="text"
                        placeholder="Warning or notice to candidate..."
                        className="h-9 rounded-lg border border-slate-300 bg-white px-2.5 text-xs text-slate-900"
                        value={cmdMsg}
                        maxLength={200}
                        onChange={(event) => setCmdMsg(event.target.value)}
                      />
                      <button
                        type="button"
                        className={UI.miniPrimary}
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
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className={UI.miniSubtle}
                        disabled={cmdBusy}
                        onClick={() => void runProctorAction(selected, selected.pausedByProctor ? "resume" : "pause")}
                      >
                        {selected.pausedByProctor ? "Resume exam" : "Pause exam"}
                      </button>
                      <button
                        type="button"
                        className={UI.miniSubtle}
                        disabled={cmdBusy}
                        onClick={() => void runProctorAction(selected, "extend", { minutes: 5 })}
                      >
                        +5 min
                      </button>
                      {confirmTerminate ? (
                        <>
                          <button
                            type="button"
                            className={UI.miniDanger}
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
                            className={UI.miniSubtle}
                            disabled={cmdBusy}
                            onClick={() => setConfirmTerminate(false)}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className={UI.miniDanger}
                          disabled={cmdBusy}
                          onClick={() => setConfirmTerminate(true)}
                        >
                          Terminate
                        </button>
                      )}
                    </div>
                    {cmdFeedback ? <p className="text-xs text-slate-600">{cmdFeedback}</p> : null}
                  </div>
                ) : null}

                <div className="grid gap-2.5">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-bold text-[#0e2744]">
                      {selected.status === "in_progress" ? "Live view" : "Captured camera & screen"}
                    </h3>
                    <span className="text-xs text-slate-500">
                      {selected.status === "in_progress"
                        ? selected.liveAt
                          ? "Updating live"
                          : "Waiting for camera"
                        : "Exam ended"}
                    </span>
                  </div>
                  {selected.encryptedShotsLocked ? (
                    <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                      Snapshots for this earlier session were encrypted with another server storage key (`PROCTOR_STORAGE_ENCRYPTION_KEY`) and cannot be decrypted here. New sittings share the configured key.
                    </p>
                  ) : null}
                  <div className="grid grid-cols-3 gap-2">
                    <figure className="grid gap-1">
                      <figcaption className="text-[10.5px] font-bold uppercase tracking-wider text-slate-500">
                        Face
                      </figcaption>
                      <div className="grid aspect-4/3 w-full place-items-center overflow-hidden rounded-lg border border-slate-200 bg-[#07121f]">
                        {selected.liveFaceShot ? (
                          <img
                            className="h-full w-full object-contain"
                            src={selected.liveFaceShot}
                            alt={`Live face of ${selected.candidateName}`}
                          />
                        ) : (
                          <div className="p-2 text-center text-[11px] text-slate-400">
                            {selected.encryptedShotsLocked ? "Key locked" : "No face shot"}
                          </div>
                        )}
                      </div>
                    </figure>
                    <figure className="grid gap-1">
                      <figcaption className="text-[10.5px] font-bold uppercase tracking-wider text-slate-500">
                        Room
                      </figcaption>
                      <div className="grid aspect-4/3 w-full place-items-center overflow-hidden rounded-lg border border-slate-200 bg-[#07121f]">
                        {selected.liveRoomShot ? (
                          <img
                            className="h-full w-full object-contain"
                            src={selected.liveRoomShot}
                            alt={`Live room of ${selected.candidateName}`}
                          />
                        ) : (
                          <div className="p-2 text-center text-[11px] text-slate-400">
                            {selected.encryptedShotsLocked ? "Key locked" : "No room shot"}
                          </div>
                        )}
                      </div>
                    </figure>
                    <figure className="grid gap-1">
                      <figcaption className="text-[10.5px] font-bold uppercase tracking-wider text-slate-500">
                        Screen
                      </figcaption>
                      <div className="grid aspect-4/3 w-full place-items-center overflow-hidden rounded-lg border border-slate-200 bg-[#07121f]">
                        {selected.liveScreenShot ? (
                          <img
                            className="h-full w-full object-contain"
                            src={selected.liveScreenShot}
                            alt={`Live screen of ${selected.candidateName}`}
                          />
                        ) : (
                          <div className="p-2 text-center text-[11px] text-slate-400">
                            {selected.encryptedShotsLocked ? "Key locked" : "No screen shot"}
                          </div>
                        )}
                      </div>
                    </figure>
                  </div>
                  <div className="grid gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 text-xs text-slate-600">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>
                        Room scan: <strong>{selected.roomScanReady ? "Saved" : "Not saved"}</strong> · Screen chunks:{" "}
                        <strong>{selected.screenChunkCount ?? 0}</strong>
                      </span>
                      {selected.pausedByHeartbeat ? (
                        <span className="font-semibold text-amber-700">Heartbeat interrupted</span>
                      ) : null}
                    </div>
                    {selected.roomScanReady || (selected.screenChunkCount ?? 0) > 0 ? (
                      <div className="flex flex-wrap items-center gap-2">
                        {selected.roomScanReady ? (
                          <button
                            type="button"
                            className={UI.miniPrimary}
                            disabled={mediaBusy}
                            onClick={() => {
                              setMediaBusy(true);
                              setMediaError("");
                              void fetchProctorMediaUrl(`/api/attempts/${selected.id}/room-scan`)
                                .then((url) => {
                                  setMediaVideoUrl(url);
                                  setMediaVideoLabel("360° Room Scan Recording");
                                })
                                .catch((err) => setMediaError(err instanceof Error ? err.message : "Could not load recording."))
                                .finally(() => setMediaBusy(false));
                            }}
                          >
                            Play room scan
                          </button>
                        ) : null}
                        {(selected.screenChunkCount ?? 0) > 0 ? (
                          <div className="flex items-center gap-1.5">
                            <select
                              aria-label="Screen recording chunk"
                              className="h-7 rounded-md border border-slate-300 bg-white px-2 text-xs text-slate-900"
                              value={chunkSeq}
                              onChange={(event) => setChunkSeq(Number(event.target.value) || 1)}
                            >
                              {Array.from({ length: selected.screenChunkCount ?? 0 }, (_, idx) => idx + 1).map((seq) => (
                                <option key={seq} value={seq}>
                                  Screen chunk #{seq}
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              className={UI.miniSubtle}
                              disabled={mediaBusy}
                              onClick={() => {
                                setMediaBusy(true);
                                setMediaError("");
                                void fetchProctorMediaUrl(`/api/attempts/${selected.id}/screen/${chunkSeq}`)
                                  .then((url) => {
                                    setMediaVideoUrl(url);
                                    setMediaVideoLabel(`Screen Recording · Chunk #${chunkSeq}`);
                                  })
                                  .catch((err) => setMediaError(err instanceof Error ? err.message : "Could not load recording."))
                                  .finally(() => setMediaBusy(false));
                              }}
                            >
                              Play clip
                            </button>
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                    {mediaError ? <p className="text-red-700">{mediaError}</p> : null}
                    {mediaVideoUrl ? (
                      <div className="grid gap-1.5 pt-1">
                        <div className="flex items-center justify-between">
                          <strong className="text-[#0e2744]">{mediaVideoLabel}</strong>
                          <button type="button" className={UI.miniSubtle} onClick={() => setMediaVideoUrl(null)}>
                            Close video
                          </button>
                        </div>
                        <video controls autoPlay src={mediaVideoUrl} className="max-h-56 w-full rounded-lg bg-black" />
                      </div>
                    ) : null}
                  </div>
                </div>

                <div className="grid gap-2.5">
                  <div className="flex items-center justify-between">
                    <h3 className="text-sm font-bold text-[#0e2744]">Identity photos (Uploaded vs Live)</h3>
                    <span className="text-xs text-slate-500">{photoEvents.length} total captured</span>
                  </div>
                  <div className="grid grid-cols-2 gap-2.5">
                    <figure className="grid gap-1">
                      <figcaption className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
                        Uploaded photo
                      </figcaption>
                      <div className="grid aspect-4/3 max-h-40 w-full place-items-center overflow-hidden rounded-lg border border-slate-200 bg-[#07121f]">
                        {refPhoto?.shot ? (
                          <img
                            className="h-full w-full object-contain"
                            src={refPhoto.shot}
                            alt={`Uploaded reference photo of ${selected.candidateName}`}
                          />
                        ) : (
                          <div className="p-3 text-center text-xs text-slate-400">No uploaded photo</div>
                        )}
                      </div>
                    </figure>
                    <figure className="grid gap-1">
                      <figcaption className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
                        Live photo
                      </figcaption>
                      <div className="grid aspect-4/3 max-h-40 w-full place-items-center overflow-hidden rounded-lg border border-slate-200 bg-[#07121f]">
                        {livePhoto?.shot ? (
                          <img
                            className="h-full w-full object-contain"
                            src={livePhoto.shot}
                            alt={`Live verification photo of ${selected.candidateName}`}
                          />
                        ) : fallbackShot ? (
                          <img
                            className="h-full w-full object-contain"
                            src={fallbackShot}
                            alt={`Latest snapshot of ${selected.candidateName}`}
                          />
                        ) : (
                          <div className="p-3 text-center text-xs text-slate-400">No live photo</div>
                        )}
                      </div>
                    </figure>
                  </div>
                  {livePhoto ? <p className="text-xs text-slate-500">{livePhoto.detail}</p> : null}

                  {flagPhotos.length > 0 ? (
                    <>
                      <div className="flex items-center justify-between pt-1">
                        <h3 className="text-sm font-bold text-[#0e2744]">Exam snapshots</h3>
                        <span className="text-xs text-slate-500">{flagPhotos.length} captured</span>
                      </div>
                      <div className="grid aspect-4/3 max-h-60 w-full place-items-center overflow-hidden rounded-lg border border-slate-200 bg-[#07121f]">
                        {activeFlagPhoto?.shot ? (
                          <img
                            className="h-full w-full object-contain"
                            alt={`${activeFlagPhoto.signal} snapshot of ${selected.candidateName}`}
                            src={activeFlagPhoto.shot}
                          />
                        ) : null}
                      </div>
                      {activeFlagPhoto ? (
                        <p className="flex justify-between text-xs capitalize text-slate-500">
                          <strong>{activeFlagPhoto.signal.replaceAll("_", " ")}</strong>
                          <span>{new Date(activeFlagPhoto.wall).toLocaleTimeString()}</span>
                        </p>
                      ) : null}
                      {flagPhotos.length > 1 ? (
                        <div className="flex gap-2 overflow-x-auto pb-1" role="list" aria-label="Exam snapshots">
                          {flagPhotos.map((item) => (
                            <button
                              key={item.id}
                              type="button"
                              onClick={() => setSelectedShotId(item.id)}
                              title={`${item.signal.replaceAll("_", " ")} · ${new Date(item.wall).toLocaleTimeString()}`}
                              className={`grid w-24 flex-none gap-1 rounded-md border p-1 text-left transition ${
                                activeFlagPhoto?.id === item.id
                                  ? "border-[#0e2744] bg-blue-50"
                                  : "border-slate-200 bg-slate-50"
                              }`}
                            >
                              <img
                                src={item.shot ?? ""}
                                alt={item.signal.replaceAll("_", " ")}
                                className="h-14 w-full rounded bg-[#07121f] object-contain"
                              />
                              <span className="truncate text-[10px] capitalize text-slate-700">
                                {item.signal.replaceAll("_", " ")}
                              </span>
                            </button>
                          ))}
                        </div>
                      ) : null}
                    </>
                  ) : null}
                </div>

                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-[#0e2744]">Event timeline</h3>
                  <div className="inline-flex gap-0.5 rounded-lg bg-slate-100 p-1" role="group" aria-label="Filter timeline">
                    {(
                      [
                        ["all", "All"],
                        ["flags", "Flags"],
                        ["open", "Unreviewed"],
                      ]
                    ).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        onClick={() => setEventFilter(key)}
                        className={`rounded-md px-2.5 py-1 text-xs font-semibold transition ${
                          eventFilter === key
                            ? "bg-white text-[#0e2744] shadow-2xs"
                            : "text-slate-600 hover:text-slate-900"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                <ol className="grid max-h-96 gap-2 overflow-y-auto pr-1">
                  {visibleEvents.map((event) => {
                    const serious = event.level === "flag" || event.level === "live";
                    const tone =
                      event.review === "dismissed"
                        ? "dismissed"
                        : serious
                          ? "flag"
                          : event.level === "nudge"
                            ? "warn"
                            : "log";
                    const cardCls =
                      tone === "flag"
                        ? "border-l-red-700 bg-red-50/40"
                        : tone === "warn"
                          ? "border-l-amber-500 bg-amber-50/40"
                          : tone === "dismissed"
                            ? "border-l-slate-300 bg-white opacity-65"
                            : "border-l-slate-400 bg-white";
                    return (
                      <li
                        key={event.id}
                        className={`grid gap-1 rounded-lg border border-slate-200 border-l-[3px] px-3 py-2.5 ${cardCls}`}
                      >
                        <header className="flex items-center justify-between gap-2 text-xs capitalize">
                          <strong className="text-slate-900">{event.signal.replaceAll("_", " ")}</strong>
                          <span className={pillClass(tone === "flag" ? "danger" : tone === "warn" ? "warn" : "neutral")}>
                            {event.review ? event.review : LEVEL[event.level] ?? event.level}
                          </span>
                        </header>
                        <p className="text-xs text-slate-600">{event.detail}</p>
                        {event.shot ? (
                          <button
                            type="button"
                            onClick={() => setSelectedShotId(event.id)}
                            title="Show full photo above"
                            className="mt-1 h-20 w-28 overflow-hidden rounded border border-slate-200 bg-[#07121f]"
                          >
                            <img src={event.shot} alt={`Snapshot for ${event.signal}`} className="h-full w-full object-contain" />
                          </button>
                        ) : null}
                        <footer className="mt-1 flex items-center justify-between gap-2 text-xs text-slate-500">
                          <time>{new Date(event.wall).toLocaleTimeString()}</time>
                          {event.review ? null : (
                            <div className="flex gap-1.5">
                              <button
                                type="button"
                                className={UI.miniPrimary}
                                onClick={() => {
                                  void reviewEvent(selected.id, event.id, "reviewed").then(setDetail).catch(() => undefined);
                                }}
                              >
                                Mark reviewed
                              </button>
                              <button
                                type="button"
                                className={UI.miniSubtle}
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
                  <p className="text-xs text-slate-500">No events match the current timeline filter.</p>
                ) : null}

                <div className="flex flex-wrap items-center gap-2 border-t border-slate-200 pt-3">
                  <button
                    type="button"
                    className={UI.btnSecondary}
                    onClick={() => setScorecardOpen(true)}
                  >
                    Executive Scorecard
                  </button>
                  <button
                    type="button"
                    className={UI.btnSecondary}
                    disabled={pdfBusy}
                    onClick={() => {
                      setPdfBusy(true);
                      void downloadAttemptScorecardPdf(selected.id)
                        .catch((err) => setError(err instanceof Error ? err.message : "Could not export PDF scorecard."))
                        .finally(() => setPdfBusy(false));
                    }}
                  >
                    {pdfBusy ? "Building PDF..." : "Download PDF"}
                  </button>
                  <button
                    type="button"
                    className={UI.btnSecondary}
                    onClick={() => setPanelTab("answers")}
                  >
                    Checked answer sheet →
                  </button>
                  {writtenItems.length > 0 ? (
                    <button
                      type="button"
                      className={UI.btnPrimary}
                      onClick={() => setPanelTab("grading")}
                    >
                      Grade written ({writtenItems.length}) →
                    </button>
                  ) : null}
                </div>
              </>
            ) : (
              <div className="grid gap-1.5 py-8 text-center">
                <strong className="text-sm text-[#0e2744]">No session selected</strong>
                <p className="text-xs text-slate-500">
                  When a candidate starts an assessment, their live trust score, snapshots, and audit log appear here.
                </p>
              </div>
            )}
          </aside>
        </div>
      ) : panelTab === "answers" ? (
        <div className="grid gap-4">
          <div className={`${UI.card} flex flex-wrap items-center justify-between gap-3 px-5 py-3.5 print:hidden`}>
            {renderCandidateSelector("Candidate")}
            {selected && writtenItems.length > 0 ? (
              <button type="button" className={UI.btnSecondary} onClick={() => setPanelTab("grading")}>
                Go to Written Grading ({writtenItems.length}) →
              </button>
            ) : null}
          </div>

          {selected ? (
            (selected.answerSheet?.length ?? 0) > 0 ? (
              <AnswerSheetView
                attempt={selected}
                studentHeader="What student answered"
                onOpenGrading={() => setPanelTab("grading")}
              />
            ) : (
              <section className={UI.card}>
                <header className={UI.cardHead}>
                  <div>
                    <h2 className={UI.cardTitle}>Live in-progress responses · {selected.candidateName}</h2>
                    <p className={UI.cardSub}>
                      {selected.status === "in_progress"
                        ? "Sitting is still live — final Right/Wrong auto-checking locks when the candidate submits."
                        : "No recorded answers found for this sitting."}
                    </p>
                  </div>
                </header>
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse">
                    <thead>
                      <tr>
                        <th className={UI.th}>Question ID</th>
                        <th className={UI.th}>Question</th>
                        <th className={UI.th}>Current answer</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(selected.answers ?? {}).map(([qid, value]) => {
                        const q = questionMap.get(qid);
                        const label =
                          q?.kind === "choice"
                            ? q.options.find((o) => o.id === value)?.label ?? value
                            : value;
                        return (
                          <tr key={qid}>
                            <td className={`${UI.td} ${UI.mono}`}>{qid}</td>
                            <td className={UI.td}>{q?.prompt ?? "Question prompt"}</td>
                            <td className={UI.td}>
                              {q?.kind === "choice" ? `${value.toUpperCase()}. ${label}` : label || "—"}
                            </td>
                          </tr>
                        );
                      })}
                      {Object.keys(selected.answers ?? {}).length === 0 ? (
                        <tr>
                          <td colSpan={3} className="px-4 py-8 text-center text-sm text-slate-500">
                            Candidate has not saved any answers yet.
                          </td>
                        </tr>
                      ) : null}
                    </tbody>
                  </table>
                </div>
              </section>
            )
          ) : (
            <section className={`${UI.card} p-8 text-center text-sm text-slate-500`}>
              No candidate session selected yet.
            </section>
          )}
        </div>
      ) : panelTab === "grading" ? (
        <section className={UI.card}>
          <header className={UI.cardHead}>
            <div>
              <h2 className={UI.cardTitle}>Written responses &amp; manual scoring</h2>
              <p className={UI.cardSub}>
                Score descriptive written questions (0–10 per response) without mixing MCQ answer sheets here.
              </p>
            </div>
            {renderCandidateSelector("Candidate")}
          </header>

          <div className="grid gap-4 p-5">
            {selected ? (
              writtenItems.length > 0 ? (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50 px-4 py-3">
                    <div className="flex items-center gap-3">
                      <span
                        aria-hidden="true"
                        className="grid h-9 w-9 flex-none place-items-center rounded-full bg-[#0e2744] text-xs font-bold text-slate-50"
                      >
                        {initials(selected.candidateName)}
                      </span>
                      <div>
                        <strong className="block text-sm font-bold text-[#0e2744]">{selected.candidateName}</strong>
                        <span className={UI.mono}>
                          {selected.id}
                          {selected.skill ? ` · Skill: ${selected.skill}` : ""}
                        </span>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className={pillClass("done")}>
                        Written questions: <strong>{writtenItems.length}</strong>
                      </span>
                      <span className={pillClass(selected.writtenScore !== null && selected.writtenScore !== undefined ? "live" : "warn")}>
                        Total score:{" "}
                        <strong>
                          {selected.writtenScore !== null && selected.writtenScore !== undefined
                            ? `${selected.writtenScore}/${writtenMaxPoints(selected) || writtenItems.length * 10 || 10}`
                            : "Pending"}
                        </strong>
                      </span>
                    </div>
                  </div>

                  <div className="grid gap-3">
                    {writtenItems.map((item) => (
                      <article key={item.questionId} className="grid gap-2.5 rounded-xl border border-slate-200 bg-white p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className={UI.mono}>Q{item.number} · {item.questionId}</span>
                            <span className={UI.kindPill}>{item.skill}</span>
                          </div>
                          {item.savedScore !== null ? (
                            <span className={pillClass("live")}>Saved: {item.savedScore}/10</span>
                          ) : (
                            <span className={pillClass("warn")}>Pending</span>
                          )}
                        </div>
                        <p className="text-sm font-semibold text-[#0e2744]">{item.prompt}</p>
                        <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                          <span className="block text-[11px] font-bold uppercase tracking-wider text-slate-500">
                            Student&apos;s written response
                          </span>
                          <p className="mt-1 whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
                            {item.answerText}
                          </p>
                        </div>
                        <div className="flex items-center justify-end gap-3 pt-1">
                          <label className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-600">
                            <span>Score (0–10)</span>
                            <input
                              type="number"
                              min={0}
                              max={10}
                              step={0.5}
                              className="h-9 w-24 rounded-lg border border-slate-300 bg-white px-2.5 text-sm font-semibold text-slate-900"
                              value={writtenDraft[item.questionId] ?? ""}
                              onChange={(event) =>
                                setWrittenDraft((prev) => ({ ...prev, [item.questionId]: event.target.value }))
                              }
                            />
                          </label>
                        </div>
                      </article>
                    ))}
                  </div>

                  <div className="flex flex-wrap items-center gap-3 pt-1">
                    <button
                      type="button"
                      className={UI.btnPrimary}
                      disabled={gradeBusy}
                      onClick={() => void handleSaveGrades(selected)}
                    >
                      {gradeBusy ? "Saving..." : "Save written grades"}
                    </button>
                    <button type="button" className={UI.btnSecondary} onClick={() => setPanelTab("answers")}>
                      View Checked Answer Sheet →
                    </button>
                    {gradeFeedback ? <span className={UI.successBox}>{gradeFeedback}</span> : null}
                  </div>
                </>
              ) : (
                <div className="grid justify-items-center gap-3 py-10 text-center">
                  <strong className="text-base text-[#0e2744]">No written questions in this sitting</strong>
                  <p className="max-w-md text-sm text-slate-500">
                    {selected.candidateName}&apos;s sitting ({selected.id}) contained only auto-checked multiple-choice questions.
                  </p>
                  <button type="button" className={UI.btnPrimary} onClick={() => setPanelTab("answers")}>
                    Open Checked Answer Sheet →
                  </button>
                </div>
              )
            ) : (
              <p className="py-6 text-center text-sm text-slate-500">No candidate session selected yet.</p>
            )}
          </div>
        </section>
      ) : (
        <IdCheckQueue
          onOpenSession={(attemptId) => {
            setSelectedId(attemptId);
            setPanelTab("sessions");
          }}
        />
      )}
      <ScorecardModal
        attempt={scorecardOpen ? selected : null}
        onClose={() => setScorecardOpen(false)}
        onOpenGrading={() => setPanelTab("grading")}
      />
    </DashboardLayout>
  );
}
