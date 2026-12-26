import { useEffect, useMemo, useState } from "react";
import {
  adminGenerateQuestions,
  adminSummary,
  bulkUploadQuestions,
  createInvite,
  deleteQuestion,
  downloadCsv,
  getAdminSettings,
  getAiSettings,
  listAuditLogs,
  listInvites,
  listStaffQuestions,
  releaseAssignedQuestions,
  saveQuestion,
  setStaffToken,
  subscribeSkillJob,
  updateAdminSettings,
  updateAiSettings,
  type AdminSummary,
  type AiJobStatus,
  type AiSettingsResponse,
  type AuditRecord,
  type InviteRecord,
  type StaffQuestion,
} from "./api";
import { BULK_CSV_TEMPLATE, COMMON_SKILLS, parseBulkQuestions } from "./bulkQuestions";
import { PROFILES } from "./profiles";
import { analyzeSkillInput, type SkillCatalogEntry } from "./skillMatch";
import { IdCheckQueue } from "./IdCheckQueue";

type AdminTab = "candidates" | "questions" | "invites" | "idchecks" | "ai" | "audit";
type CandidateFilter = "all" | "submitted" | "active";
type StudioMode = "single" | "bulk";

function when(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function candidateBadgeClass(status: string): string {
  if (status === "Submitted") return "status-pill done";
  if (status === "Time expired") return "status-pill warn";
  if (status === "Terminated") return "status-pill danger";
  return "status-pill live";
}

async function resizePhotoFile(file: File): Promise<string> {
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const node = new Image();
      node.onload = () => resolve(node);
      node.onerror = () => reject(new Error("Could not read image."));
      node.src = url;
    });
    const maxDim = 320;
    const scale = Math.min(1, maxDim / Math.max(img.width, img.height, 1));
    const width = Math.max(1, Math.round(img.width * scale));
    const height = Math.max(1, Math.round(img.height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("Canvas unavailable.");
    ctx.drawImage(img, 0, 0, width, height);
    return canvas.toDataURL("image/jpeg", 0.78);
  } finally {
    URL.revokeObjectURL(url);
  }
}

const EMPTY: StaffQuestion = {
  id: "",
  kind: "choice",
  skill: "General",
  prompt: "",
  options: [
    { id: "a", label: "" },
    { id: "b", label: "" },
    { id: "c", label: "" },
    { id: "d", label: "" },
  ],
  position: 0,
  answer: "a",
};

function makeEmptyQuestion(skill: string): StaffQuestion {
  return {
    ...EMPTY,
    skill: skill && skill !== "All" ? skill : "General",
    options: EMPTY.options.map((opt) => ({ ...opt })),
  };
}

function downloadTemplateCsv(): void {
  const blob = new Blob([BULK_CSV_TEMPLATE], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "proctor-qa-template.csv";
  link.click();
  URL.revokeObjectURL(url);
}

export function AdminPanel() {
  const [tab, setTab] = useState<AdminTab>("candidates");
  const [summary, setSummary] = useState<AdminSummary | null>(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<CandidateFilter>("all");
  const [questions, setQuestions] = useState<StaffQuestion[]>([]);
  const [selectedSkill, setSelectedSkill] = useState<string>("All");
  const [customSkillInput, setCustomSkillInput] = useState("");
  const [customSkills, setCustomSkills] = useState<string[]>([]);
  const [studioMode, setStudioMode] = useState<StudioMode>("bulk");
  const [draft, setDraft] = useState<StaffQuestion>(EMPTY);
  const [creating, setCreating] = useState(true);
  const [questionError, setQuestionError] = useState("");
  const [questionSaved, setQuestionSaved] = useState("");
  const [bulkSkill, setBulkSkill] = useState("Python");
  const [bulkRaw, setBulkRaw] = useState("");
  const [bulkReplace, setBulkReplace] = useState(false);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState("");
  const [bulkSuccess, setBulkSuccess] = useState("");
  const [invites, setInvites] = useState<InviteRecord[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditRecord[]>([]);
  const [inviteCandidate, setInviteCandidate] = useState("");
  const [inviteProfile, setInviteProfile] = useState("hiring");
  const [inviteSkill, setInviteSkill] = useState("");
  const [inviteQuestionCount, setInviteQuestionCount] = useState("");
  const [inviteMaxUses, setInviteMaxUses] = useState(1);
  const [inviteHours, setInviteHours] = useState(48);
  const [inviteRefShot, setInviteRefShot] = useState("");
  const [createdInvite, setCreatedInvite] = useState<InviteRecord | null>(null);
  const [inviteError, setInviteError] = useState("");
  const [inviteBusy, setInviteBusy] = useState(false);
  const [questionsPerSitting, setQuestionsPerSitting] = useState(30);
  const [settingSaved, setSettingSaved] = useState("");
  const [aiSettings, setAiSettings] = useState<AiSettingsResponse | null>(null);
  const [aiProvider, setAiProvider] = useState("auto");
  const [aiDefaultCount, setAiDefaultCount] = useState(30);
  const [aiKeyDraft, setAiKeyDraft] = useState<Record<string, string>>({});
  const [aiModelDraft, setAiModelDraft] = useState<Record<string, string>>({});
  const [aiUrlDraft, setAiUrlDraft] = useState<Record<string, string>>({});
  const [aiSettingsMsg, setAiSettingsMsg] = useState("");
  const [aiSettingsErr, setAiSettingsErr] = useState("");
  const [aiSettingsBusy, setAiSettingsBusy] = useState(false);
  const [aiGenSkill, setAiGenSkill] = useState("SQL");
  const [aiGenCount, setAiGenCount] = useState(30);
  const [aiGenJob, setAiGenJob] = useState<AiJobStatus | null>(null);
  const [aiGenErr, setAiGenErr] = useState("");
  const [aiGenDone, setAiGenDone] = useState("");

  useEffect(() => {
    let stopped = false;
    const pull = () => {
      adminSummary()
        .then((next) => {
          if (stopped) return;
          setSummary(next);
          setError("");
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
    listInvites().then(setInvites).catch(() => undefined);
    listAuditLogs().then(setAuditLogs).catch(() => undefined);
    getAdminSettings().then((cfg) => setQuestionsPerSitting(cfg.questionsPerSitting)).catch(() => undefined);
    getAiSettings()
      .then((cfg) => {
        setAiSettings(cfg);
        setAiProvider(cfg.preferredProvider);
        setAiDefaultCount(cfg.defaultCount);
        setAiGenCount(cfg.defaultCount);
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (tab === "invites") listInvites().then(setInvites).catch(() => undefined);
    if (tab === "audit") listAuditLogs().then(setAuditLogs).catch(() => undefined);
    if (tab === "ai") {
      getAiSettings()
        .then((cfg) => {
          setAiSettings(cfg);
          setAiProvider(cfg.preferredProvider);
          setAiDefaultCount(cfg.defaultCount);
        })
        .catch(() => undefined);
    }
  }, [tab]);

  useEffect(() => {
    const jobId = aiGenJob?.jobId;
    if (!jobId || aiGenJob?.status !== "processing") return;
    let stopped = false;
    const unsubscribe = subscribeSkillJob(jobId, (next) => {
      if (stopped) return;
      setAiGenJob(next);
      if (next.status !== "processing") {
        unsubscribe();
        if (next.status === "completed") {
          setAiGenDone(
            `Done! Generated ${next.generatedCount ?? 0} "${next.skill}" Q&As (${next.provider ?? "ai"}) and saved to database.`,
          );
          setSelectedSkill(next.skill);
          void listStaffQuestions().then(setQuestions).catch(() => undefined);
          void getAiSettings().then(setAiSettings).catch(() => undefined);
        } else {
          setAiGenErr(next.error || next.message || "AI generation failed.");
        }
      }
    });
    return () => {
      stopped = true;
      unsubscribe();
    };
  }, [aiGenJob?.jobId, aiGenJob?.status]);

  const users = summary?.users ?? 0;
  const submitted = summary?.usersSubmitted ?? 0;
  const inProgress = summary?.inProgressSittings ?? 0;
  const sittings = summary?.sittings ?? 0;
  const needle = query.trim().toLowerCase();

  const candidates = (summary?.candidates ?? []).filter((candidate) => {
    if (needle && !candidate.name.toLowerCase().includes(needle)) return false;
    if (filter === "submitted") return candidate.submitted > 0;
    if (filter === "active") return candidate.inProgress > 0;
    return true;
  });

  const skillCounts = useMemo(() => {
    const map = new Map<string, number>();
    for (const q of questions) {
      const s = (q.skill || "General").trim() || "General";
      map.set(s, (map.get(s) ?? 0) + 1);
    }
    return map;
  }, [questions]);

  const adminSkillCatalog = useMemo<SkillCatalogEntry[]>(() => {
    const byLower = new Map<string, SkillCatalogEntry>();
    for (const q of questions) {
      const skill = (q.skill || "General").trim() || "General";
      const key = skill.toLowerCase();
      const curr = byLower.get(key) ?? { skill, count: 0, total: 0 };
      curr.total = (curr.total ?? 0) + 1;
      if (!q.assignedTo) curr.count += 1;
      byLower.set(key, curr);
    }
    return Array.from(byLower.values()).sort((a, b) => a.skill.localeCompare(b.skill));
  }, [questions]);

  const customSkillCheck = useMemo(
    () => analyzeSkillInput(customSkillInput, adminSkillCatalog),
    [customSkillInput, adminSkillCatalog],
  );

  const aiSkillCheck = useMemo(
    () => analyzeSkillInput(aiGenSkill, adminSkillCatalog),
    [aiGenSkill, adminSkillCatalog],
  );

  const allSkills = useMemo(() => {
    const seen = new Set<string>();
    const ordered: string[] = [];
    const add = (name: string) => {
      const clean = name.trim();
      if (!clean) return;
      const key = clean.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        ordered.push(clean);
      }
    };
    for (const q of questions) add(q.skill || "General");
    for (const s of customSkills) add(s);
    for (const s of COMMON_SKILLS) add(s);
    return ordered;
  }, [questions, customSkills]);

  const visibleQuestions = useMemo(() => {
    if (selectedSkill === "All") return questions;
    return questions.filter((q) => (q.skill || "General").toLowerCase() === selectedSkill.toLowerCase());
  }, [questions, selectedSkill]);

  const bulkParsed = useMemo(() => parseBulkQuestions(bulkRaw, bulkSkill), [bulkRaw, bulkSkill]);

  function selectSkillWorkspace(skill: string) {
    setSelectedSkill(skill);
    if (skill !== "All") {
      setBulkSkill(skill);
      if (creating) setDraft((prev) => ({ ...prev, skill }));
    }
  }

  function addCustomSkill() {
    const clean = customSkillInput.trim();
    if (!clean) return;
    setCustomSkills((prev) => (prev.some((s) => s.toLowerCase() === clean.toLowerCase()) ? prev : [...prev, clean]));
    selectSkillWorkspace(clean);
    setBulkSuccess("");
    setBulkError("");
    setCustomSkillInput("");
  }

  function loadQuestion(question: StaffQuestion) {
    setStudioMode("single");
    setCreating(false);
    setDraft({
      ...question,
      skill: question.skill || "General",
      options: question.kind === "choice" && question.options.length > 0 ? question.options : EMPTY.options,
    });
    setQuestionError("");
    setQuestionSaved("");
  }

  function startNewQuestion(targetSkill?: string) {
    const nextSkill = targetSkill ?? (selectedSkill !== "All" ? selectedSkill : bulkSkill || "General");
    setStudioMode("single");
    setCreating(true);
    setDraft(makeEmptyQuestion(nextSkill));
    setQuestionError("");
    setQuestionSaved("");
  }

  function moveToNextSkillUpload() {
    const idx = allSkills.findIndex((s) => s.toLowerCase() === bulkSkill.toLowerCase());
    const nextSkill = idx >= 0 && idx + 1 < allSkills.length ? allSkills[idx + 1] : allSkills[0] ?? "SQL";
    setBulkRaw("");
    setBulkError("");
    setBulkSuccess("");
    setBulkReplace(false);
    selectSkillWorkspace(nextSkill);
    setStudioMode("bulk");
  }

  return (
    <div className="console">
      <header className="staff-bar">
        <div className="staff-brand">
          <p className="mark">Proctor Assessment</p>
          <div className="staff-title-row">
            <h1>Admin panel</h1>
            <span className="live-dot" title="Auto-refreshing every 2 seconds">Synced</span>
          </div>
        </div>
        <nav className="staff-nav" aria-label="Staff navigation">
          <a className="nav-pill" href="#/proctor">Proctor console</a>
          <a className="nav-pill active" href="#/admin">Admin panel</a>
          <a className="nav-pill" href="#/">Candidate portal</a>
          <button type="button" className="nav-pill ghost" onClick={() => setStaffToken("", "admin")}>
            Sign out
          </button>
        </nav>
      </header>

      <main className="staff-main">
        {error ? <p className="error">{error}</p> : null}

        <section className="kpi-grid" aria-label="Assessment metrics">
          <div className="kpi-card">
            <span className="kpi-label">Total candidates</span>
            <strong className="kpi-value">{users}</strong>
            <span className="kpi-sub">Unique test takers</span>
          </div>
          <div className="kpi-card accent-ok">
            <span className="kpi-label">Completed</span>
            <strong className="kpi-value">{submitted}</strong>
            <span className="kpi-sub">
              {users > 0 ? `${Math.round((submitted / users) * 100)}% completion rate` : "No completions yet"}
            </span>
          </div>
          <div className={`kpi-card${inProgress > 0 ? " accent-warn" : ""}`}>
            <span className="kpi-label">In progress</span>
            <strong className="kpi-value">{inProgress}</strong>
            <span className="kpi-sub">Active exam sittings</span>
          </div>
          <div className="kpi-card">
            <span className="kpi-label">Total sittings</span>
            <strong className="kpi-value">{sittings}</strong>
            <span className="kpi-sub">{summary ? `${summary.submittedSittings} closed sittings` : "Loading summary"}</span>
          </div>
        </section>

        <div className="admin-tabbar">
          <div className="tab-strip" role="tablist" aria-label="Admin sections">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "candidates"}
              className={tab === "candidates" ? "tab-btn active" : "tab-btn"}
              onClick={() => setTab("candidates")}
            >
              Candidates <span className="tab-count">{candidates.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "questions"}
              className={tab === "questions" ? "tab-btn active" : "tab-btn"}
              onClick={() => setTab("questions")}
            >
              Question Studio <span className="tab-count">{questions.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "invites"}
              className={tab === "invites" ? "tab-btn active" : "tab-btn"}
              onClick={() => setTab("invites")}
            >
              Invites <span className="tab-count">{invites.length}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "idchecks"}
              className={tab === "idchecks" ? "tab-btn active" : "tab-btn"}
              onClick={() => setTab("idchecks")}
            >
              ID checks
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "ai"}
              className={tab === "ai" ? "tab-btn active" : "tab-btn"}
              onClick={() => setTab("ai")}
            >
              AI Agent{" "}
              <span className="tab-count">
                {aiSettings?.providers.filter((p) => p.configured).length ?? 0}
              </span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "audit"}
              className={tab === "audit" ? "tab-btn active" : "tab-btn"}
              onClick={() => setTab("audit")}
            >
              Audit Log <span className="tab-count">{auditLogs.length}</span>
            </button>
          </div>
          <div className="export-actions">
            <button
              type="button"
              className="quiet"
              onClick={() => void downloadCsv("/api/admin/events.csv", "events.csv", "admin")}
            >
              Export Events CSV
            </button>
          </div>
        </div>

        {tab === "candidates" ? (
          <section className="panel-card">
            <header className="panel-head">
              <div>
                <h2>Candidate attendance</h2>
                <p className="quiet-note">Sitting status only — checked scores and answer sheets are visible exclusively in Proctor Console.</p>
              </div>
              <div className="toolbar-controls">
                <input
                  type="search"
                  className="search-input"
                  placeholder="Search candidate name..."
                  aria-label="Search by candidate"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
                <div className="filter-group" role="group" aria-label="Filter candidates">
                  {(
                    [
                      ["all", "All"],
                      ["submitted", "Completed"],
                      ["active", "In progress"],
                    ] as const
                  ).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      className={filter === key ? "filter-chip active" : "filter-chip"}
                      onClick={() => setFilter(key)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </header>

            <div className="table-wrap">
              <table className="pro-table">
                <thead>
                  <tr>
                    <th>Candidate</th>
                    <th>Sittings</th>
                    <th>Completed</th>
                    <th>Latest status</th>
                    <th>Last activity</th>
                  </tr>
                </thead>
                <tbody>
                  {candidates.map((candidate) => (
                    <tr key={candidate.name}>
                      <td>
                        <div className="cell-user">
                          <span className="avatar" aria-hidden="true">{initials(candidate.name)}</span>
                          <div>
                            <strong>{candidate.name}</strong>
                            <span className="muted-cell">{candidate.lastExam}</span>
                          </div>
                        </div>
                      </td>
                      <td>{candidate.sittings}</td>
                      <td>{candidate.submitted}</td>
                      <td>
                        <span className={candidateBadgeClass(candidate.lastStatus)}>{candidate.lastStatus}</span>
                      </td>
                      <td className="muted-cell">{when(candidate.lastStartedAt)}</td>
                    </tr>
                  ))}
                  {candidates.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="empty-row">
                        {users === 0 ? "No candidates have sat an assessment yet." : "No candidates match your search or filter."}
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}

        {tab === "questions" ? (
          <div className="studio-stack">
            <section className="panel-card skill-workspace-card">
              <header className="panel-head">
                <div>
                  <h2>1. Choose skill</h2>
                  <p className="quiet-note">Pick a skill to filter the Question Bank, bulk upload Q&As, or create a new question.</p>
                </div>
                <div className="skill-add-row">
                  <input
                    type="text"
                    className="search-input"
                    placeholder="New skill name (e.g. React)..."
                    value={customSkillInput}
                    maxLength={60}
                    onChange={(event) => setCustomSkillInput(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault();
                        addCustomSkill();
                      }
                    }}
                  />
                  <button type="button" className="quiet" onClick={addCustomSkill} disabled={!customSkillInput.trim()}>
                    + Add skill
                  </button>
                  {customSkillCheck.query ? (
                    <div className="skill-check-card compact-skill-check" role="status">
                      <p
                        className={
                          customSkillCheck.exists
                            ? customSkillCheck.hasReadyQuestions
                              ? "skill-check-status exists"
                              : "skill-check-status exhausted"
                            : "skill-check-status missing"
                        }
                      >
                        {customSkillCheck.exactMatch
                          ? `"${customSkillCheck.exactMatch.skill}" already exists (${customSkillCheck.exactMatch.count} unused / ${customSkillCheck.exactMatch.total ?? 0} total).`
                          : `"${customSkillCheck.query}" is not in database yet.`}
                      </p>
                      {customSkillCheck.suggestions.length > 0 ? (
                        <div className="skill-suggest-row">
                          <span className="skill-suggest-label">Are you searching for:</span>
                          <div className="quick-skill-pills">
                            {customSkillCheck.suggestions.map((item) => (
                              <button
                                key={item.skill}
                                type="button"
                                className="suggest-chip"
                                onClick={() => {
                                  selectSkillWorkspace(item.skill);
                                  setCustomSkillInput("");
                                }}
                              >
                                {item.skill} ({item.count} ready)
                              </button>
                            ))}
                          </div>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                  <label className="per-sitting-box">
                    <span>Questions / student</span>
                    <input
                      type="number"
                      min={0}
                      max={200}
                      title="0 assigns all unused questions; set e.g. 5 or 10 so students receive separate subsets."
                      value={questionsPerSitting}
                      onChange={(event) => {
                        setQuestionsPerSitting(Math.max(0, Number(event.target.value) || 0));
                        setSettingSaved("");
                      }}
                    />
                    <button
                      type="button"
                      className="mini-btn"
                      onClick={() => {
                        void updateAdminSettings(questionsPerSitting)
                          .then((res) => {
                            setQuestionsPerSitting(res.questionsPerSitting);
                            setSettingSaved(res.questionsPerSitting === 0 ? "All unused" : `${res.questionsPerSitting}/student saved`);
                          })
                          .catch(() => undefined);
                      }}
                    >
                      Save
                    </button>
                  </label>
                  {settingSaved ? <span className="quiet-note">{settingSaved}</span> : null}
                  {visibleQuestions.some((q) => Boolean(q.assignedTo)) ? (
                    <button
                      type="button"
                      className="quiet"
                      onClick={() => {
                        void releaseAssignedQuestions({ skill: selectedSkill === "All" ? undefined : selectedSkill })
                          .then((res) => {
                            setQuestions(res.questions);
                            setSettingSaved(`Released ${res.released} question(s)`);
                          })
                          .catch(() => undefined);
                      }}
                    >
                      Release used ({visibleQuestions.filter((q) => Boolean(q.assignedTo)).length})
                    </button>
                  ) : null}
                </div>
              </header>
              <div className="skill-chip-strip" role="group" aria-label="Filter question bank by skill">
                <button
                  type="button"
                  className={selectedSkill === "All" ? "skill-chip active" : "skill-chip"}
                  onClick={() => selectSkillWorkspace("All")}
                >
                  All skills <span className="tab-count">{questions.length}</span>
                </button>
                {allSkills.map((skill) => {
                  const count = skillCounts.get(skill) ?? 0;
                  const active = selectedSkill.toLowerCase() === skill.toLowerCase();
                  return (
                    <button
                      key={skill}
                      type="button"
                      className={active ? "skill-chip active" : "skill-chip"}
                      onClick={() => selectSkillWorkspace(skill)}
                    >
                      {skill} <span className="tab-count">{count}</span>
                    </button>
                  );
                })}
              </div>
            </section>

            <div className="studio-grid">
              <aside className="panel-card">
                <header className="panel-head">
                  <div>
                    <h2>Question bank</h2>
                    <p className="quiet-note">
                      {visibleQuestions.length} item{visibleQuestions.length === 1 ? "" : "s"}
                      {selectedSkill === "All" ? " across all skills" : ` in ${selectedSkill}`}
                    </p>
                  </div>
                  <div className="cmd-row">
                    <button
                      type="button"
                      className={studioMode === "bulk" ? "primary" : "quiet"}
                      onClick={() => {
                        if (selectedSkill !== "All") setBulkSkill(selectedSkill);
                        setStudioMode("bulk");
                      }}
                    >
                      Bulk upload
                    </button>
                    <button type="button" className={studioMode === "single" && creating ? "primary" : "quiet"} onClick={() => startNewQuestion()}>
                      + New Q
                    </button>
                  </div>
                </header>
                <ul className="studio-list">
                  {visibleQuestions.map((question) => {
                    const active = studioMode === "single" && !creating && draft.id === question.id;
                    return (
                      <li key={question.id}>
                        <button
                          type="button"
                          className={active ? "studio-item active" : "studio-item"}
                          onClick={() => loadQuestion(question)}
                        >
                          <div className="studio-item-top">
                            <span className="mono">#{question.position} · {question.id}</span>
                            <div className="cmd-row">
                              <span className="kind-pill">{question.skill || "General"}</span>
                              <span className="kind-pill">{question.kind}</span>
                              {question.assignedTo ? (
                                <span className="status-pill warn" title={`Assigned to ${question.assignedTo}`}>
                                  Used: {question.assignedTo}
                                </span>
                              ) : (
                                <span className="status-pill live">Unused</span>
                              )}
                            </div>
                          </div>
                          <p>{question.prompt}</p>
                        </button>
                      </li>
                    );
                  })}
                  {visibleQuestions.length === 0 ? (
                    <li className="empty-row">
                      No questions in <strong>{selectedSkill}</strong> yet. Bulk upload Q&As or click <strong>+ New Q</strong> on the right.
                    </li>
                  ) : null}
                </ul>
              </aside>

              {studioMode === "bulk" ? (
                <section className="panel-card studio-editor">
                  <header className="panel-head">
                    <div>
                      <h2>2. Bulk upload Q&amp;A to skill</h2>
                      <p className="quiet-note">
                        Select target skill, drop a CSV / JSON / TXT file or paste Q&amp;A blocks, review the preview, and upload.
                      </p>
                    </div>
                    <div className="cmd-row">
                      <button type="button" className="quiet" onClick={downloadTemplateCsv}>
                        Download CSV template
                      </button>
                      <button type="button" className="quiet" onClick={() => startNewQuestion(bulkSkill)}>
                        Create single Q
                      </button>
                    </div>
                  </header>

                  <form
                    className="studio-form"
                    onSubmit={(event) => {
                      event.preventDefault();
                      setBulkError("");
                      setBulkSuccess("");
                      if (bulkParsed.items.length === 0) {
                        setBulkError("Add at least one valid question above before uploading.");
                        return;
                      }
                      setBulkBusy(true);
                      void bulkUploadQuestions({
                        skill: bulkSkill.trim() || "General",
                        replaceSkill: bulkReplace,
                        items: bulkParsed.items,
                      })
                        .then((res) => {
                          setQuestions(res.questions);
                          setBulkRaw("");
                          setSelectedSkill(res.skill);
                          setBulkSuccess(
                            `Done! Uploaded ${res.uploaded} Q&A item${res.uploaded === 1 ? "" : "s"} to "${res.skill}" (${res.created} new, ${res.updated} updated).`,
                          );
                        })
                        .catch((err) => setBulkError(err instanceof Error ? err.message : "Bulk upload failed."))
                        .finally(() => setBulkBusy(false));
                    }}
                  >
                    <div className="editor-grid">
                      <label className="field">
                        <span>Target skill</span>
                        <select
                          value={bulkSkill}
                          onChange={(event) => {
                            setBulkSkill(event.target.value);
                            setSelectedSkill(event.target.value);
                            setBulkSuccess("");
                          }}
                        >
                          {allSkills.map((skill) => (
                            <option key={skill} value={skill}>
                              {skill} ({skillCounts.get(skill) ?? 0})
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="field">
                        <span>Upload CSV / JSON / TXT file</span>
                        <input
                          type="file"
                          accept=".csv,.tsv,.json,.txt"
                          onChange={(event) => {
                            const file = event.target.files?.[0];
                            if (!file) return;
                            setBulkError("");
                            setBulkSuccess("");
                            void file.text().then((text) => setBulkRaw(text)).catch(() => {
                              setBulkError("Could not read selected file.");
                            });
                          }}
                        />
                      </label>
                    </div>

                    <label className="checkbox-line">
                      <input
                        type="checkbox"
                        checked={bulkReplace}
                        onChange={(event) => setBulkReplace(event.target.checked)}
                      />
                      <span>Replace existing questions in <strong>{bulkSkill}</strong> (unchecked adds to / updates skill bank)</span>
                    </label>

                    <label className="field">
                      <span>Paste Q&amp;A (CSV with headers, JSON array, or plain Q: / A) B) C) D) / Answer: text)</span>
                      <textarea
                        className="bulk-textarea"
                        placeholder={
                          "Q: What HTTP code means Not Found?\nA) 200\nB) 401\nC) 404\nD) 500\nAnswer: C\n\nQ: Explain how indexes speed up SQL queries.\nType: written"
                        }
                        value={bulkRaw}
                        onChange={(event) => {
                          setBulkRaw(event.target.value);
                          setBulkSuccess("");
                        }}
                      />
                    </label>

                    {bulkParsed.errors.length > 0 ? (
                      <div className="bulk-errors">
                        <strong>Fix {bulkParsed.errors.length} formatting issue(s):</strong>
                        <ul>
                          {bulkParsed.errors.slice(0, 6).map((msg) => (
                            <li key={msg}>{msg}</li>
                          ))}
                        </ul>
                      </div>
                    ) : null}

                    {bulkParsed.items.length > 0 ? (
                      <div className="bulk-preview">
                        <div className="gallery-head">
                          <strong>Preview: {bulkParsed.items.length} valid question(s) ({bulkParsed.format.toUpperCase()})</strong>
                          <span className="kind-pill">Skill: {bulkSkill}</span>
                        </div>
                        <div className="table-wrap">
                          <table className="pro-table compact-table">
                            <thead>
                              <tr>
                                <th>#</th>
                                <th>Type</th>
                                <th>Question</th>
                                <th>Answer</th>
                              </tr>
                            </thead>
                            <tbody>
                              {bulkParsed.items.slice(0, 8).map((item, idx) => (
                                <tr key={`${idx}-${item.prompt.slice(0, 16)}`}>
                                  <td>{idx + 1}</td>
                                  <td><span className="kind-pill">{item.kind}</span></td>
                                  <td>{item.prompt}</td>
                                  <td className="mono">{item.answer ? item.answer.toUpperCase() : "Written review"}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                        {bulkParsed.items.length > 8 ? (
                          <p className="quiet-note">Showing first 8 of {bulkParsed.items.length} ready questions.</p>
                        ) : null}
                      </div>
                    ) : null}

                    {bulkError ? <p className="error">{bulkError}</p> : null}

                    {bulkSuccess ? (
                      <div className="bulk-success-bar">
                        <p className="save-toast">{bulkSuccess}</p>
                        <div className="cmd-row">
                          <button type="button" className="primary" onClick={moveToNextSkillUpload}>
                            Next skill &amp; upload →
                          </button>
                          <button type="button" className="quiet" onClick={() => startNewQuestion(bulkSkill)}>
                            Create new question
                          </button>
                        </div>
                      </div>
                    ) : null}

                    <div className="actions">
                      <button
                        type="submit"
                        className="primary"
                        disabled={bulkBusy || bulkParsed.items.length === 0}
                      >
                        {bulkBusy
                          ? "Uploading..."
                          : `Upload ${bulkParsed.items.length || ""} Q&A${bulkParsed.items.length === 1 ? "" : "s"} to ${bulkSkill}`}
                      </button>
                      {bulkRaw ? (
                        <button
                          type="button"
                          className="quiet"
                          onClick={() => {
                            setBulkRaw("");
                            setBulkError("");
                          }}
                        >
                          Clear
                        </button>
                      ) : null}
                    </div>
                  </form>
                </section>
              ) : (
                <section className="panel-card studio-editor">
                  <header className="panel-head">
                    <div>
                      <h2>{creating ? "Create new question" : `Edit question: ${draft.id}`}</h2>
                      <p className="quiet-note">
                        {creating
                          ? "Add a multiple-choice or written prompt directly to a skill."
                          : "Update skill, prompt text, options, or marked answer key."}
                      </p>
                    </div>
                    <div className="cmd-row">
                      <button type="button" className="quiet" onClick={() => setStudioMode("bulk")}>
                        Switch to bulk upload
                      </button>
                      <span className={creating ? "status-pill live" : "status-pill done"}>
                        {creating ? "New draft" : "Editing"}
                      </span>
                    </div>
                  </header>

                  <form
                    className="studio-form"
                    onSubmit={(event) => {
                      event.preventDefault();
                      setQuestionError("");
                      setQuestionSaved("");
                      const skillVal = draft.skill.trim() || "General";
                      const body: StaffQuestion = {
                        ...draft,
                        skill: skillVal,
                        id: draft.id.trim(),
                        options: draft.kind === "written" ? [] : draft.options.filter((option) => option.label.trim()),
                        answer: draft.kind === "written" ? null : draft.answer,
                      };
                      void saveQuestion(body, creating)
                        .then(() => listStaffQuestions())
                        .then((next) => {
                          setQuestions(next);
                          setCreating(true);
                          setDraft(makeEmptyQuestion(skillVal));
                          setQuestionSaved(`Question saved to "${skillVal}".`);
                        })
                        .catch((err) =>
                          setQuestionError(
                            err instanceof Error ? err.message : "The question was not saved. Check the prompt, options, and answer.",
                          ),
                        );
                    }}
                  >
                    <div className="three-col-grid">
                      <label className="field">
                        <span>Skill</span>
                        <select
                          value={allSkills.some((s) => s.toLowerCase() === draft.skill.toLowerCase()) ? draft.skill : ""}
                          onChange={(event) => setDraft({ ...draft, skill: event.target.value })}
                        >
                          {allSkills.map((skill) => (
                            <option key={skill} value={skill}>{skill}</option>
                          ))}
                        </select>
                      </label>
                      <label className="field">
                        <span>Question ID (optional if new)</span>
                        <input
                          placeholder="Auto-generated if blank"
                          value={draft.id}
                          disabled={!creating}
                          onChange={(event) => setDraft({ ...draft, id: event.target.value })}
                        />
                      </label>
                      <label className="field">
                        <span>Question kind</span>
                        <select
                          value={draft.kind}
                          onChange={(event) => setDraft({ ...draft, kind: event.target.value as StaffQuestion["kind"] })}
                        >
                          <option value="choice">Multiple choice</option>
                          <option value="written">Written response</option>
                        </select>
                      </label>
                    </div>

                    <label className="field">
                      <span>Prompt</span>
                      <textarea
                        placeholder="Write the assessment scenario or question..."
                        value={draft.prompt}
                        onChange={(event) => setDraft({ ...draft, prompt: event.target.value })}
                      />
                    </label>

                    {draft.kind === "choice" ? (
                      <div className="options-studio">
                        <div className="options-grid">
                          {draft.options.map((option, optionIndex) => (
                            <label className="field" key={option.id}>
                              <span>Option {option.id.toUpperCase()}</span>
                              <input
                                placeholder={`Choice ${option.id.toUpperCase()}`}
                                value={option.label}
                                onChange={(event) => {
                                  const options = draft.options.map((item, itemIndex) =>
                                    itemIndex === optionIndex ? { ...item, label: event.target.value } : item,
                                  );
                                  setDraft({ ...draft, options });
                                }}
                              />
                            </label>
                          ))}
                        </div>
                        <label className="field answer-select">
                          <span>Correct answer</span>
                          <select
                            value={draft.answer ?? "a"}
                            onChange={(event) => setDraft({ ...draft, answer: event.target.value })}
                          >
                            {draft.options.map((option) => (
                              <option key={option.id} value={option.id}>
                                Option {option.id.toUpperCase()}
                              </option>
                            ))}
                          </select>
                        </label>
                      </div>
                    ) : null}

                    {questionError ? <p className="error">{questionError}</p> : null}
                    {questionSaved ? <p className="save-toast">{questionSaved}</p> : null}

                    <div className="actions">
                      <button type="submit" className="primary">
                        {creating ? "Publish question" : "Save changes"}
                      </button>
                      <button type="button" className="quiet" onClick={() => startNewQuestion()}>
                        Reset form
                      </button>
                      {!creating && draft.id ? (
                        <button
                          type="button"
                          className="btn-danger-outline"
                          onClick={() => {
                            void deleteQuestion(draft.id)
                              .then(() => listStaffQuestions())
                              .then((next) => {
                                setQuestions(next);
                                startNewQuestion();
                                setQuestionSaved("Question removed from bank.");
                              })
                              .catch(() => setQuestionError("Could not delete question."));
                          }}
                        >
                          Delete question
                        </button>
                      ) : null}
                    </div>
                  </form>
                </section>
              )}
            </div>
          </div>
        ) : null}

        {tab === "invites" ? (
          <div className="studio-grid">
            <section className="panel-card">
              <header className="panel-head">
                <div>
                  <h2>Create invite code</h2>
                  <p className="quiet-note">Lock a sitting to an exam profile and optional pre-registered ID photo.</p>
                </div>
              </header>
              <form
                className="studio-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  setInviteError("");
                  setInviteBusy(true);
                  void createInvite({
                    candidateName: inviteCandidate.trim() || undefined,
                    profileId: inviteProfile,
                    skill: inviteSkill || undefined,
                    questionCount: inviteQuestionCount.trim() ? Math.max(1, Number(inviteQuestionCount) || 1) : undefined,
                    refShot: inviteRefShot || undefined,
                    maxUses: Math.max(1, Number(inviteMaxUses) || 1),
                    expiresHours: Math.max(1, Number(inviteHours) || 48),
                  })
                    .then((created) => {
                      setCreatedInvite(created);
                      setInviteCandidate("");
                      setInviteQuestionCount("");
                      setInviteRefShot("");
                      return listInvites().then(setInvites);
                    })
                    .catch((err) => setInviteError(err instanceof Error ? err.message : "Could not create invite."))
                    .finally(() => setInviteBusy(false));
                }}
              >
                <div className="editor-grid">
                  <label className="field">
                    <span>Candidate name (optional)</span>
                    <input
                      type="text"
                      placeholder="Leave blank for any candidate"
                      value={inviteCandidate}
                      onChange={(event) => setInviteCandidate(event.target.value)}
                    />
                  </label>
                  <label className="field">
                    <span>Questions for student (optional)</span>
                    <input
                      type="number"
                      min={1}
                      max={200}
                      placeholder={questionsPerSitting > 0 ? `Default (${questionsPerSitting})` : "All unused"}
                      value={inviteQuestionCount}
                      onChange={(event) => setInviteQuestionCount(event.target.value)}
                    />
                  </label>
                </div>
                <div className="three-col-grid">
                  <label className="field">
                    <span>Exam profile</span>
                    <select value={inviteProfile} onChange={(event) => setInviteProfile(event.target.value)}>
                      {PROFILES.map((item) => (
                        <option key={item.id} value={item.id}>{item.label}</option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    <span>Skill focus (optional — any skill, even if not in DB yet)</span>
                    <input
                      type="text"
                      list="invite-skill-options"
                      placeholder={`All skills (${questions.length}) or type e.g. SQL`}
                      value={inviteSkill}
                      onChange={(event) => setInviteSkill(event.target.value)}
                    />
                    <datalist id="invite-skill-options">
                      {allSkills.map((skill) => (
                        <option key={skill} value={skill}>
                          {skill} ({skillCounts.get(skill) ?? 0})
                        </option>
                      ))}
                    </datalist>
                  </label>
                  <label className="field">
                    <span>Max uses</span>
                    <input
                      type="number"
                      min={1}
                      max={500}
                      value={inviteMaxUses}
                      onChange={(event) => setInviteMaxUses(Number(event.target.value))}
                    />
                  </label>
                </div>
                <label className="field">
                  <span>Expires after (hours)</span>
                  <input
                    type="number"
                    min={1}
                    max={720}
                    value={inviteHours}
                    onChange={(event) => setInviteHours(Number(event.target.value))}
                  />
                </label>
                <label className="field">
                  <span>Pre-registered ID photo (optional)</span>
                  <input
                    type="file"
                    accept="image/*"
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      if (!file) return;
                      void resizePhotoFile(file)
                        .then(setInviteRefShot)
                        .catch((err) => setInviteError(err instanceof Error ? err.message : "Image load failed."));
                    }}
                  />
                </label>
                {inviteRefShot ? (
                  <div className="invite-preview-row">
                    <img src={inviteRefShot} alt="Pre-registered ID preview" className="invite-thumb" />
                    <button type="button" className="quiet" onClick={() => setInviteRefShot("")}>Remove photo</button>
                  </div>
                ) : null}
                {inviteError ? <p className="error">{inviteError}</p> : null}
                {createdInvite ? (
                  <div className="invite-code-banner">
                    <div>
                      <span className="quiet-note">Invite code ready</span>
                      <strong className="mono">{createdInvite.code}</strong>
                    </div>
                    <button
                      type="button"
                      className="mini-btn"
                      onClick={() => void navigator.clipboard?.writeText(createdInvite.code).catch(() => undefined)}
                    >
                      Copy
                    </button>
                  </div>
                ) : null}
                <div className="actions">
                  <button type="submit" className="primary" disabled={inviteBusy}>
                    {inviteBusy ? "Generating..." : "Generate invite"}
                  </button>
                </div>
              </form>
            </section>

            <section className="panel-card">
              <header className="panel-head">
                <div>
                  <h2>Issued invites</h2>
                  <p className="quiet-note">{invites.length} active or historical invite codes</p>
                </div>
              </header>
              <div className="table-wrap">
                <table className="pro-table">
                  <thead>
                    <tr>
                      <th>Code</th>
                      <th>Candidate</th>
                      <th>Profile</th>
                      <th>Skill</th>
                      <th>ID Photo</th>
                      <th>Uses</th>
                      <th>Expires</th>
                    </tr>
                  </thead>
                  <tbody>
                    {invites.map((inv) => (
                      <tr key={inv.code}>
                        <td className="mono"><strong>{inv.code}</strong></td>
                        <td>{inv.candidateName ?? "Open"}</td>
                        <td>{inv.profileId}</td>
                        <td><span className="kind-pill">{inv.skill || "All skills"}</span></td>
                        <td>{inv.hasRefShot ? <span className="status-pill done">Locked</span> : "Candidate uploads"}</td>
                        <td>{inv.usedCount} / {inv.maxUses}</td>
                        <td className="muted-cell">{inv.expiresAt ? when(inv.expiresAt) : "Never"}</td>
                      </tr>
                    ))}
                    {invites.length === 0 ? (
                      <tr><td colSpan={7} className="empty-row">No invites created yet.</td></tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        ) : null}

        {tab === "ai" ? (
          <div className="studio-grid">
            <section className="panel-card">
              <header className="panel-head">
                <div>
                  <h2>AI Agent keys &amp; providers</h2>
                  <p className="quiet-note">
                    Configure Antigravity, Groq, OpenAI, Gemini, or custom endpoints. Keys are stored safely in backend DB/env.
                  </p>
                </div>
                <span className={aiSettings?.anyConfigured ? "status-pill live" : "status-pill warn"}>
                  {aiSettings?.anyConfigured ? "AI Ready" : "No keys set"}
                </span>
              </header>
              <form
                className="studio-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  setAiSettingsMsg("");
                  setAiSettingsErr("");
                  setAiSettingsBusy(true);
                  void updateAiSettings({
                    preferredProvider: aiProvider,
                    defaultCount: Math.max(1, Math.min(50, Number(aiDefaultCount) || 30)),
                    antigravityApiKey: aiKeyDraft.antigravity,
                    antigravityBaseUrl: aiUrlDraft.antigravity,
                    antigravityModel: aiModelDraft.antigravity,
                    groqApiKey: aiKeyDraft.groq,
                    groqModel: aiModelDraft.groq,
                    openaiApiKey: aiKeyDraft.openai,
                    openaiBaseUrl: aiUrlDraft.openai,
                    openaiModel: aiModelDraft.openai,
                    geminiApiKey: aiKeyDraft.gemini,
                    geminiModel: aiModelDraft.gemini,
                    customApiKey: aiKeyDraft.custom,
                    customBaseUrl: aiUrlDraft.custom,
                    customModel: aiModelDraft.custom,
                  })
                    .then((updated) => {
                      setAiSettings(updated);
                      setAiKeyDraft({});
                      setAiSettingsMsg("AI provider keys & defaults saved.");
                      return getAiSettings().then(setAiSettings);
                    })
                    .catch((err) => setAiSettingsErr(err instanceof Error ? err.message : "Could not save AI settings."))
                    .finally(() => setAiSettingsBusy(false));
                }}
              >
                <div className="editor-grid">
                  <label className="field">
                    <span>Active provider mode</span>
                    <select value={aiProvider} onChange={(event) => setAiProvider(event.target.value)}>
                      <option value="auto">Auto (use first working key)</option>
                      <option value="antigravity">Antigravity</option>
                      <option value="groq">Groq</option>
                      <option value="openai">OpenAI</option>
                      <option value="gemini">Google Gemini</option>
                      <option value="custom">Custom OpenAI-compatible</option>
                    </select>
                  </label>
                  <label className="field">
                    <span>Default Q&amp;As generated per missing skill</span>
                    <input
                      type="number"
                      min={1}
                      max={50}
                      value={aiDefaultCount}
                      onChange={(event) => setAiDefaultCount(Number(event.target.value))}
                    />
                  </label>
                </div>

                {(aiSettings?.providers ?? []).map((prov) => (
                  <div key={prov.id} className="ai-provider-box">
                    <div className="gallery-head">
                      <strong>{prov.label}</strong>
                      <span className={prov.configured ? "status-pill live" : "status-pill done"}>
                        {prov.configured ? `Configured (${prov.maskedKey})` : "Not set"}
                      </span>
                    </div>
                    <div className={prov.id === "antigravity" || prov.id === "custom" ? "three-col-grid" : "editor-grid"}>
                      <label className="field">
                        <span>API key (leave blank to keep current)</span>
                        <input
                          type="password"
                          autoComplete="new-password"
                          placeholder={prov.configured ? `Saved (${prov.maskedKey})` : `Paste ${prov.label} key...`}
                          value={aiKeyDraft[prov.id] ?? ""}
                          onChange={(event) =>
                            setAiKeyDraft((prev) => ({ ...prev, [prov.id]: event.target.value }))
                          }
                        />
                      </label>
                      <label className="field">
                        <span>Model</span>
                        <input
                          type="text"
                          placeholder={prov.model || "Model ID"}
                          value={aiModelDraft[prov.id] ?? prov.model}
                          onChange={(event) =>
                            setAiModelDraft((prev) => ({ ...prev, [prov.id]: event.target.value }))
                          }
                        />
                      </label>
                      {prov.id === "antigravity" || prov.id === "custom" ? (
                        <label className="field">
                          <span>Base URL {prov.id === "antigravity" ? "(optional)" : "(required)"}</span>
                          <input
                            type="url"
                            placeholder="https://..."
                            value={aiUrlDraft[prov.id] ?? prov.baseUrl}
                            onChange={(event) =>
                              setAiUrlDraft((prev) => ({ ...prev, [prov.id]: event.target.value }))
                            }
                          />
                        </label>
                      ) : null}
                    </div>
                  </div>
                ))}

                {aiSettingsErr ? <p className="error">{aiSettingsErr}</p> : null}
                {aiSettingsMsg ? <p className="save-toast">{aiSettingsMsg}</p> : null}
                <div className="actions">
                  <button type="submit" className="primary" disabled={aiSettingsBusy}>
                    {aiSettingsBusy ? "Saving..." : "Save AI agent settings"}
                  </button>
                </div>
              </form>
            </section>

            <section className="panel-card">
              <header className="panel-head">
                <div>
                  <h2>Generate Q&amp;As with AI Agent</h2>
                  <p className="quiet-note">
                    Pre-generate Q&amp;As for any skill (or let candidates trigger generation automatically when a skill is missing).
                  </p>
                </div>
              </header>
              <form
                className="studio-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  setAiGenErr("");
                  setAiGenDone("");
                  const skill = aiGenSkill.trim();
                  if (!skill) return;
                  void adminGenerateQuestions({
                    skill,
                    count: Math.max(1, Math.min(50, Number(aiGenCount) || 30)),
                    provider: aiProvider === "auto" ? undefined : aiProvider,
                  })
                    .then(setAiGenJob)
                    .catch((err) => setAiGenErr(err instanceof Error ? err.message : "Could not start AI generation."));
                }}
              >
                <div className="editor-grid">
                  <label className="field">
                    <span>Target skill</span>
                    <input
                      type="text"
                      placeholder="e.g. SQL, Python, Docker, System Design"
                      value={aiGenSkill}
                      onChange={(event) => setAiGenSkill(event.target.value)}
                    />
                  </label>
                  <label className="field">
                    <span>Questions to generate</span>
                    <input
                      type="number"
                      min={1}
                      max={50}
                      value={aiGenCount}
                      onChange={(event) => setAiGenCount(Number(event.target.value))}
                    />
                  </label>
                </div>

                {aiSkillCheck.query ? (
                  <div className="skill-check-card" role="status">
                    <p
                      className={
                        aiSkillCheck.exists
                          ? aiSkillCheck.hasReadyQuestions
                            ? "skill-check-status exists"
                            : "skill-check-status exhausted"
                          : "skill-check-status missing"
                      }
                    >
                      {aiSkillCheck.exactMatch
                        ? `"${aiSkillCheck.exactMatch.skill}" exists in DB (${aiSkillCheck.exactMatch.count} unused of ${aiSkillCheck.exactMatch.total ?? 0} total).`
                        : `"${aiSkillCheck.query}" is missing from DB — clicking Generate will create and save Q&As.`}
                    </p>
                    {aiSkillCheck.suggestions.length > 0 ? (
                      <div className="skill-suggest-row">
                        <span className="skill-suggest-label">
                          {aiSkillCheck.exactMatch
                            ? "Similar existing skills:"
                            : "Are you searching for this skill?"}
                        </span>
                        <div className="quick-skill-pills">
                          {aiSkillCheck.suggestions.map((item) => (
                            <button
                              key={item.skill}
                              type="button"
                              className="suggest-chip"
                              onClick={() => setAiGenSkill(item.skill)}
                            >
                              {item.skill} ({item.count} ready / {item.total ?? 0})
                            </button>
                          ))}
                        </div>
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {aiGenJob?.status === "processing" ? (
                  <div className="ai-processing-card" role="status">
                    <div className="ai-spinner" aria-hidden="true" />
                    <div>
                      <strong>We are processing “{aiGenJob.skill}”…</strong>
                      <p>{aiGenJob.message}</p>
                    </div>
                  </div>
                ) : null}
                {aiGenErr ? <p className="error">{aiGenErr}</p> : null}
                {aiGenDone ? <p className="save-toast">{aiGenDone}</p> : null}

                <div className="actions">
                  <button
                    type="submit"
                    className="primary"
                    disabled={!aiGenSkill.trim() || aiGenJob?.status === "processing"}
                  >
                    {aiGenJob?.status === "processing" ? "Generating & saving..." : "Generate & Save Q&As"}
                  </button>
                </div>
              </form>

              <header className="panel-head">
                <div>
                  <h3>Recent AI generation jobs</h3>
                </div>
              </header>
              <div className="table-wrap">
                <table className="pro-table compact-table">
                  <thead>
                    <tr>
                      <th>Skill</th>
                      <th>Provider</th>
                      <th>Status</th>
                      <th>Saved</th>
                      <th>Note</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(aiSettings?.recentJobs ?? []).map((job) => (
                      <tr key={job.jobId ?? `${job.skill}-${job.message}`}>
                        <td><strong>{job.skill}</strong></td>
                        <td className="mono">{job.provider || "—"}</td>
                        <td>
                          <span
                            className={
                              job.status === "completed"
                                ? "status-pill live"
                                : job.status === "failed"
                                  ? "status-pill danger"
                                  : "status-pill warn"
                            }
                          >
                            {job.status}
                          </span>
                        </td>
                        <td>{job.generatedCount ?? 0}</td>
                        <td className="muted-cell">{job.error || job.message}</td>
                      </tr>
                    ))}
                    {(aiSettings?.recentJobs ?? []).length === 0 ? (
                      <tr><td colSpan={5} className="empty-row">No AI generation jobs run yet.</td></tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        ) : null}

        {tab === "idchecks" ? <IdCheckQueue /> : null}

        {tab === "audit" ? (
          <section className="panel-card">
            <header className="panel-head">
              <div>
                <h2>Immutable staff audit log</h2>
                <p className="quiet-note">Records every login, question edit, invite creation, proctor action, and CSV export.</p>
              </div>
              <button
                type="button"
                className="quiet"
                onClick={() => void listAuditLogs().then(setAuditLogs).catch(() => undefined)}
              >
                Refresh log
              </button>
            </header>
            <div className="table-wrap">
              <table className="pro-table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Actor</th>
                    <th>Action</th>
                    <th>Target</th>
                    <th>Details</th>
                  </tr>
                </thead>
                <tbody>
                  {auditLogs.map((entry) => (
                    <tr key={entry.id}>
                      <td className="muted-cell">{when(entry.createdAt)}</td>
                      <td><span className="kind-pill">{entry.actor}</span></td>
                      <td><strong>{entry.action}</strong></td>
                      <td className="mono">{entry.targetId || "—"}</td>
                      <td className="muted-cell">{entry.detail}</td>
                    </tr>
                  ))}
                  {auditLogs.length === 0 ? (
                    <tr><td colSpan={5} className="empty-row">No audit entries recorded yet.</td></tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}
      </main>
    </div>
  );
}
