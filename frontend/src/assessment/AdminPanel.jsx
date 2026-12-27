import { useEffect, useMemo, useState } from "react";
import {
  adminGenerateQuestions,
  adminSummary,
  bulkUploadQuestions,
  createInvite,
  createInvitesBulk,
  deleteQuestion,
  downloadCsv,
  getAdminSettings,
  getAiSettings,
  listAuditLogs,
  downloadInviteCalendar,
  getEmailSettings,
  listInvites,
  listStaffQuestions,
  releaseAssignedQuestions,
  revokeInvite,
  saveQuestion,
  sendInviteEmails,
  setStaffToken,
  subscribeSkillJob,
  updateAdminSettings,
  updateAiSettings,
  updateEmailSettings,
} from "../app/api";
import { BULK_CSV_TEMPLATE, COMMON_SKILLS, parseBulkQuestions } from "./bulkQuestions";
import {
  BULK_INVITE_CSV_TEMPLATE,
  buildMailtoInviteUrl,
  downloadInviteIcsFile,
  invitesToCsv,
  parseBulkInviteInput,
} from "../room-and-invites/bulkInvites";
import { DashboardLayout } from "../app/DashboardLayout";
import { IdCheckQueue } from "../identity/IdCheckQueue";
import { PROFILES } from "../app/profiles";
import { analyzeSkillInput } from "./skillMatch";
import { pillClass, UI } from "../app/ui";

const ADMIN_SECTION_META = {
  candidates: {
    title: "Candidates & Attendance",
    subtitle: "Monitor assessment sittings and attendance. Checked answers & grades stay exclusively in Proctor Console.",
  },
  questions: {
    title: "Question Studio & Skills",
    subtitle: "Manage skill-based question banks, bulk CSV/JSON imports, and single-item authoring.",
  },
  invites: {
    title: "Invites & Signed Links",
    subtitle: "Issue HMAC-signed one-time candidate URLs, pre-register ID photos, or revoke links anytime.",
  },
  idchecks: {
    title: "ID Verification Queue",
    subtitle: "Review automated PAN and Aadhaar document checks uploaded during candidate check-in.",
  },
  "ai-generate": {
    title: "AI Generate & Jobs",
    subtitle: "Generate Q&As for any skill on demand and track complete background generation logs.",
  },
  "ai-keys": {
    title: "AI Keys & Providers",
    subtitle: "Configure Antigravity, Ollama, Groq, OpenAI, Gemini, or custom endpoints and default batch counts.",
  },
  audit: {
    title: "Audit Log",
    subtitle: "Immutable trail of staff sign-ins, question edits, signed invite generation, and proctor actions.",
  },
};

function when(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function initials(name) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function candidateBadgeTone(status) {
  if (status === "Submitted") return "done";
  if (status === "Time expired") return "warn";
  if (status === "Terminated") return "danger";
  return "live";
}

function secureInviteLink(inv) {
  if (inv.inviteUrl) return inv.inviteUrl;
  const tok = inv.inviteToken || inv.code;
  return `${window.location.origin}${window.location.pathname}?invite=${encodeURIComponent(tok)}`;
}

function saveCsvFile(filename, csvText) {
  const blob = new Blob([csvText], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function resizePhotoFile(file) {
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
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

const EMPTY = {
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

function makeEmptyQuestion(skill) {
  return {
    ...EMPTY,
    skill: skill && skill !== "All" ? skill : "General",
    options: EMPTY.options.map((opt) => ({ ...opt })),
  };
}

function downloadTemplateCsv() {
  const blob = new Blob([BULK_CSV_TEMPLATE], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "proctor-qa-template.csv";
  link.click();
  URL.revokeObjectURL(url);
}

const ADMIN_TAB_KEY = "pa-admin-tab";
const VALID_ADMIN_TABS = [
  "candidates",
  "questions",
  "invites",
  "idchecks",
  "ai-generate",
  "ai-keys",
  "audit",
];

function readInitialAdminTab() {
  try {
    const hash = window.location.hash;
    const qIdx = hash.indexOf("?");
    if (qIdx >= 0) {
      const raw = new URLSearchParams(hash.slice(qIdx)).get("tab");
      if (raw && VALID_ADMIN_TABS.includes(raw)) return raw;
    }
    const stored = sessionStorage.getItem(ADMIN_TAB_KEY);
    if (stored && VALID_ADMIN_TABS.includes(stored)) return stored;
  } catch {
    // Ignore invalid storage/hash state.
  }
  return "candidates";
}

export function AdminPanel() {
  const [tab, setTab] = useState(readInitialAdminTab);

  useEffect(() => {
    try {
      sessionStorage.setItem(ADMIN_TAB_KEY, tab);
      const nextHash = `#/admin?tab=${encodeURIComponent(tab)}`;
      if (window.location.hash.startsWith("#/admin") && window.location.hash !== nextHash) {
        window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${nextHash}`);
      }
    } catch {
      // Ignore storage/history failures.
    }
  }, [tab]);
  const [summary, setSummary] = useState(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [questions, setQuestions] = useState([]);
  const [selectedSkill, setSelectedSkill] = useState("All");
  const [customSkillInput, setCustomSkillInput] = useState("");
  const [customSkills, setCustomSkills] = useState([]);
  const [studioMode, setStudioMode] = useState("bulk");
  const [draft, setDraft] = useState(EMPTY);
  const [creating, setCreating] = useState(true);
  const [questionError, setQuestionError] = useState("");
  const [questionSaved, setQuestionSaved] = useState("");
  const [bulkSkill, setBulkSkill] = useState("Python");
  const [bulkRaw, setBulkRaw] = useState("");
  const [bulkReplace, setBulkReplace] = useState(false);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState("");
  const [bulkSuccess, setBulkSuccess] = useState("");
  const [invites, setInvites] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);
  const [inviteCandidate, setInviteCandidate] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteProfile, setInviteProfile] = useState("hiring");
  const [inviteSkill, setInviteSkill] = useState("");
  const [inviteQuestionCount, setInviteQuestionCount] = useState("");
  const [invitePassScore, setInvitePassScore] = useState("");
  const [inviteMinTrust, setInviteMinTrust] = useState("");
  const [inviteStartsAt, setInviteStartsAt] = useState("");
  const [inviteMaxUses, setInviteMaxUses] = useState(1);
  const [inviteHours, setInviteHours] = useState(48);
  const [inviteRefShot, setInviteRefShot] = useState("");
  const [createdInvite, setCreatedInvite] = useState(null);
  const [inviteMode, setInviteMode] = useState("single");
  const [bulkInviteSource, setBulkInviteSource] = useState("count");
  const [bulkInviteCount, setBulkInviteCount] = useState(100);
  const [bulkInvitePrefix, setBulkInvitePrefix] = useState("");
  const [bulkInviteRaw, setBulkInviteRaw] = useState("");
  const [bulkInviteCreated, setBulkInviteCreated] = useState([]);
  const [bulkInviteCopied, setBulkInviteCopied] = useState(false);
  const [inviteError, setInviteError] = useState("");
  const [inviteNotice, setInviteNotice] = useState("");
  const [inviteBusy, setInviteBusy] = useState(false);
  const [questionsPerSitting, setQuestionsPerSitting] = useState(30);
  const [passScorePercent, setPassScorePercent] = useState(60);
  const [minTrustScore, setMinTrustScore] = useState(70);
  const [settingSaved, setSettingSaved] = useState("");
  const [emailSettings, setEmailSettings] = useState(null);
  const [smtpOpen, setSmtpOpen] = useState(false);
  const [smtpHost, setSmtpHost] = useState("");
  const [smtpPort, setSmtpPort] = useState("587");
  const [smtpUser, setSmtpUser] = useState("");
  const [smtpPassword, setSmtpPassword] = useState("");
  const [smtpFrom, setSmtpFrom] = useState("");
  const [smtpUseTls, setSmtpUseTls] = useState(true);
  const [smtpBusy, setSmtpBusy] = useState(false);
  const [smtpMsg, setSmtpMsg] = useState("");
  const [smtpErr, setSmtpErr] = useState("");
  const [emailSubjectDraft, setEmailSubjectDraft] = useState("");
  const [emailNoteDraft, setEmailNoteDraft] = useState("");
  const [sendEmailBusy, setSendEmailBusy] = useState(false);
  const [aiSettings, setAiSettings] = useState(null);
  const [aiProvider, setAiProvider] = useState("auto");
  const [aiDefaultCount, setAiDefaultCount] = useState(30);
  const [aiKeyDraft, setAiKeyDraft] = useState({});
  const [aiModelDraft, setAiModelDraft] = useState({});
  const [aiUrlDraft, setAiUrlDraft] = useState({});
  const [aiSettingsMsg, setAiSettingsMsg] = useState("");
  const [aiSettingsErr, setAiSettingsErr] = useState("");
  const [aiSettingsBusy, setAiSettingsBusy] = useState(false);
  const [aiGenSkill, setAiGenSkill] = useState("SQL");
  const [aiGenCount, setAiGenCount] = useState(30);
  const [aiGenJob, setAiGenJob] = useState(null);
  const [aiGenErr, setAiGenErr] = useState("");
  const [aiGenDone, setAiGenDone] = useState("");

  useEffect(() => {
    let stopped = false;
    const pull = (force = false) => {
      if (stopped || (!force && (document.hidden || tab !== "candidates"))) return;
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
    const onVis = () => {
      if (!document.hidden && tab === "candidates") pull(true);
    };
    pull(true);
    const id = window.setInterval(() => pull(), 5000);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      stopped = true;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [tab]);

  useEffect(() => {
    let cancelled = false;
    const hydrate = () => {
      if (cancelled) return;
      listStaffQuestions().then((rows) => { if (!cancelled) setQuestions(rows); }).catch(() => undefined);
      listInvites().then((rows) => { if (!cancelled) setInvites(rows); }).catch(() => undefined);
      listAuditLogs().then((rows) => { if (!cancelled) setAuditLogs(rows); }).catch(() => undefined);
      getAdminSettings()
        .then((cfg) => {
          if (cancelled) return;
          setQuestionsPerSitting(cfg.questionsPerSitting);
          if (cfg.passScorePercent !== undefined) setPassScorePercent(cfg.passScorePercent);
          if (cfg.minTrustScore !== undefined) setMinTrustScore(cfg.minTrustScore);
        })
        .catch(() => undefined);
      getEmailSettings()
        .then((cfg) => {
          if (cancelled) return;
          setEmailSettings(cfg);
          setSmtpHost(cfg.host || "");
          setSmtpPort(String(cfg.port || 587));
          setSmtpUser(cfg.user || "");
          setSmtpFrom(cfg.sender || "");
          setSmtpUseTls(cfg.useTls !== false);
        })
        .catch(() => undefined);
      getAiSettings()
        .then((cfg) => {
          if (cancelled) return;
          setAiSettings(cfg);
          setAiProvider(cfg.preferredProvider);
          setAiDefaultCount(cfg.defaultCount);
          setAiGenCount(cfg.defaultCount);
        })
        .catch(() => undefined);
    };
    const timer = window.setTimeout(hydrate, 350);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    if (tab === "questions") {
      listStaffQuestions().then(setQuestions).catch(() => undefined);
      getAdminSettings()
        .then((cfg) => {
          setQuestionsPerSitting(cfg.questionsPerSitting);
          if (cfg.passScorePercent !== undefined) setPassScorePercent(cfg.passScorePercent);
          if (cfg.minTrustScore !== undefined) setMinTrustScore(cfg.minTrustScore);
        })
        .catch(() => undefined);
    }
    if (tab === "invites") {
      listInvites().then(setInvites).catch(() => undefined);
      getEmailSettings()
        .then((cfg) => {
          setEmailSettings(cfg);
          setSmtpHost(cfg.host || "");
          setSmtpPort(String(cfg.port || 587));
          setSmtpUser(cfg.user || "");
          setSmtpFrom(cfg.sender || "");
          setSmtpUseTls(cfg.useTls !== false);
        })
        .catch(() => undefined);
    }
    if (tab === "audit") listAuditLogs().then(setAuditLogs).catch(() => undefined);
    if (tab === "ai-generate" || tab === "ai-keys") {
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
    const map = new Map();
    for (const q of questions) {
      const s = (q.skill || "General").trim() || "General";
      map.set(s, (map.get(s) ?? 0) + 1);
    }
    return map;
  }, [questions]);

  const adminSkillCatalog = useMemo(() => {
    const byLower = new Map();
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
    const seen = new Set();
    const ordered = [];
    const add = (name) => {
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

  function selectSkillWorkspace(skill) {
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

  function loadQuestion(question) {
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

  function startNewQuestion(targetSkill) {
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

  const configuredAiCount = aiSettings?.providers.filter((p) => p.configured).length ?? 0;

  const navItems = [
    {
      id: "candidates",
      label: "Candidates",
      description: "Attendance & sittings",
      badge: candidates.length,
      icon: "users",
    },
    {
      id: "questions",
      label: "Question Studio",
      description: "Skill banks & bulk upload",
      badge: questions.length,
      icon: "book",
    },
    {
      id: "invites",
      label: "Invites & Links",
      description: "Signed one-time URLs",
      badge: invites.length,
      icon: "link",
    },
    {
      id: "idchecks",
      label: "ID checks",
      description: "PAN & Aadhaar review",
      badge: "Auto",
      icon: "id",
    },
    {
      id: "ai-generate",
      label: "AI Generate & Jobs",
      description: "Generate Q&As & job history",
      badge: aiSettings?.recentJobs?.length ?? 0,
      badgeTone: aiSettings?.anyConfigured ? "accent" : "neutral",
      icon: "spark",
    },
    {
      id: "ai-keys",
      label: "AI Keys & Providers",
      description: "API keys, Ollama & models",
      badge: configuredAiCount,
      badgeTone: configuredAiCount > 0 ? "accent" : "neutral",
      icon: "activity",
    },
    {
      id: "audit",
      label: "Audit Log",
      description: "Immutable activity feed",
      badge: auditLogs.length,
      icon: "shield",
    },
  ];

  const kpis = [
    {
      label: "Total candidates",
      value: users,
      sub: "Unique test takers",
      icon: "users",
    },
    {
      label: "Completed",
      value: submitted,
      sub: users > 0 ? `${Math.round((submitted / users) * 100)}% completion rate` : "No completions yet",
      tone: "ok",
      icon: "check",
    },
    {
      label: "In progress",
      value: inProgress,
      sub: "Active exam sittings",
      tone: inProgress > 0 ? "warn" : "default",
      icon: "activity",
    },
    {
      label: "Total sittings",
      value: sittings,
      sub: summary ? `${summary.submittedSittings} closed sittings` : "Loading summary",
      icon: "shield",
    },
  ];

  const sectionMeta = ADMIN_SECTION_META[tab];

  return (
    <DashboardLayout
      portal="admin"
      workspaceLabel="Admin console"
      liveText="Synced"
      liveTitle="Auto-refreshing every 2 seconds"
      pageTitle={sectionMeta.title}
      pageSubtitle={sectionMeta.subtitle}
      navItems={navItems}
      activeNav={tab}
      onSelectNav={(id) => setTab(id)}
      kpis={tab === "candidates" ? kpis : undefined}
      error={error}
      onSignOut={() => setStaffToken("", "admin")}
      topActions={
        <button
          type="button"
          className={UI.btnSecondary}
          onClick={() => void downloadCsv("/api/admin/events.csv", "events.csv", "admin")}
        >
          Export Events CSV
        </button>
      }
    >
      {tab === "candidates" ? (
        <section className={UI.card}>
          <header className={UI.cardHead}>
            <div>
              <h2 className={UI.cardTitle}>Candidate attendance</h2>
              <p className={UI.cardSub}>
                Sitting status only — checked scores and answer sheets are visible exclusively in Proctor Console.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2.5">
              <input
                type="search"
                placeholder="Search candidate name..."
                aria-label="Search by candidate"
                className="h-9 w-56 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              <div className="inline-flex gap-0.5 rounded-lg bg-slate-100 p-1" role="group" aria-label="Filter candidates">
                {(
                  [
                    ["all", "All"],
                    ["submitted", "Completed"],
                    ["active", "In progress"],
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
          </header>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <thead>
                <tr>
                  <th className={UI.th}>Candidate</th>
                  <th className={UI.th}>Sittings</th>
                  <th className={UI.th}>Completed</th>
                  <th className={UI.th}>Latest status</th>
                  <th className={UI.th}>Last activity</th>
                </tr>
              </thead>
              <tbody>
                {candidates.map((candidate) => (
                  <tr key={candidate.name} className="hover:bg-slate-50 transition">
                    <td className={UI.td}>
                      <div className="flex items-center gap-2.5">
                        <span
                          aria-hidden="true"
                          className="grid h-8 w-8 flex-none place-items-center rounded-full bg-[#0e2744] text-xs font-bold text-slate-50"
                        >
                          {initials(candidate.name)}
                        </span>
                        <div>
                          <strong className="block font-semibold text-[#0e2744]">{candidate.name}</strong>
                          <span className="text-xs text-slate-500">{candidate.lastExam}</span>
                        </div>
                      </div>
                    </td>
                    <td className={UI.td}>{candidate.sittings}</td>
                    <td className={UI.td}>{candidate.submitted}</td>
                    <td className={UI.td}>
                      <span className={pillClass(candidateBadgeTone(candidate.lastStatus))}>
                        {candidate.lastStatus}
                      </span>
                    </td>
                    <td className={`${UI.td} text-xs text-slate-500 whitespace-nowrap`}>
                      {when(candidate.lastStartedAt)}
                    </td>
                  </tr>
                ))}
                {candidates.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="px-4 py-10 text-center text-sm text-slate-500">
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
        <div className="grid gap-5">
          <section className="rounded-xl border border-slate-200 bg-white shadow-xs">
            <header className={UI.cardHead}>
              <div>
                <h2 className={UI.cardTitle}>1. Choose skill</h2>
                <p className={UI.cardSub}>
                  Pick a skill to filter the Question Bank, bulk upload Q&amp;As, or create a new question.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  placeholder="New skill name (e.g. React)..."
                  className="h-9 w-56 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15"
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
                <button
                  type="button"
                  className={UI.btnSecondary}
                  onClick={addCustomSkill}
                  disabled={!customSkillInput.trim()}
                >
                  + Add skill
                </button>
                <div className="inline-flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700">
                  <label className="inline-flex items-center gap-1.5">
                    <span>Questions / student</span>
                    <input
                      type="number"
                      min={0}
                      max={200}
                      title="0 assigns all unused questions; set e.g. 5 or 10 so students receive separate subsets."
                      className="h-7 w-16 rounded-md border border-slate-300 bg-white px-2 text-xs font-semibold text-slate-900"
                      value={questionsPerSitting}
                      onChange={(event) => {
                        setQuestionsPerSitting(Math.max(0, Number(event.target.value) || 0));
                        setSettingSaved("");
                      }}
                    />
                  </label>
                  <label className="inline-flex items-center gap-1.5 border-l border-slate-200 pl-2">
                    <span>Pass %</span>
                    <input
                      type="number"
                      min={0}
                      max={100}
                      step={1}
                      title="Minimum overall percentage required to mark a candidate Shortlisted."
                      className="h-7 w-16 rounded-md border border-slate-300 bg-white px-2 text-xs font-semibold text-slate-900"
                      value={passScorePercent}
                      onChange={(event) => {
                        setPassScorePercent(Math.min(100, Math.max(0, Number(event.target.value) || 0)));
                        setSettingSaved("");
                      }}
                    />
                  </label>
                  <label className="inline-flex items-center gap-1.5 border-l border-slate-200 pl-2">
                    <span>Min trust %</span>
                    <input
                      type="number"
                      min={0}
                      max={100}
                      step={1}
                      title="Minimum integrity trust score before auto-flagging a candidate for review."
                      className="h-7 w-16 rounded-md border border-slate-300 bg-white px-2 text-xs font-semibold text-slate-900"
                      value={minTrustScore}
                      onChange={(event) => {
                        setMinTrustScore(Math.min(100, Math.max(0, Number(event.target.value) || 0)));
                        setSettingSaved("");
                      }}
                    />
                  </label>
                  <button
                    type="button"
                    className={UI.miniPrimary}
                    onClick={() => {
                      void updateAdminSettings({
                        questionsPerSitting,
                        passScorePercent,
                        minTrustScore,
                      })
                        .then((res) => {
                          setQuestionsPerSitting(res.questionsPerSitting);
                          if (res.passScorePercent !== undefined) setPassScorePercent(res.passScorePercent);
                          if (res.minTrustScore !== undefined) setMinTrustScore(res.minTrustScore);
                          setSettingSaved(
                            `${res.questionsPerSitting === 0 ? "All Qs" : `${res.questionsPerSitting}/student`} · Pass >= ${res.passScorePercent ?? passScorePercent}% · Trust >= ${res.minTrustScore ?? minTrustScore}%`,
                          );
                        })
                        .catch(() => undefined);
                    }}
                  >
                    Save
                  </button>
                </div>
                {settingSaved ? <span className="text-xs font-medium text-emerald-700">{settingSaved}</span> : null}
                {visibleQuestions.some((q) => Boolean(q.assignedTo)) ? (
                  <button
                    type="button"
                    className={UI.btnSecondary}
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

                {customSkillCheck.query ? (
                  <div className="basis-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 grid gap-1.5" role="status">
                    <p
                      className={`text-xs font-semibold ${
                        customSkillCheck.exists
                          ? customSkillCheck.hasReadyQuestions
                            ? "text-emerald-700"
                            : "text-amber-700"
                          : "text-[#0e2744]"
                      }`}
                    >
                      {customSkillCheck.exactMatch
                        ? `"${customSkillCheck.exactMatch.skill}" already exists (${customSkillCheck.exactMatch.count} unused / ${customSkillCheck.exactMatch.total ?? 0} total).`
                        : `"${customSkillCheck.query}" is not in database yet.`}
                    </p>
                    {customSkillCheck.suggestions.length > 0 ? (
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs font-semibold text-slate-500">Are you searching for:</span>
                        <div className="flex flex-wrap gap-1.5">
                          {customSkillCheck.suggestions.map((item) => (
                            <button
                              key={item.skill}
                              type="button"
                              className="rounded-full border border-blue-200 bg-blue-50 px-2.5 py-1 text-xs font-semibold text-[#0e2744] hover:bg-[#0e2744] hover:text-white transition"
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
              </div>
            </header>
            <div className="flex flex-wrap gap-2 px-5 py-3.5" role="group" aria-label="Filter question bank by skill">
              <button
                type="button"
                onClick={() => selectSkillWorkspace("All")}
                className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-semibold transition ${
                  selectedSkill === "All"
                    ? "border-[#0e2744] bg-[#0e2744] text-white"
                    : "border-slate-300 bg-slate-50 text-slate-700 hover:border-[#0e2744] hover:text-[#0e2744]"
                }`}
              >
                <span>All skills</span>
                <span
                  className={`rounded-full px-1.5 py-0.5 text-[11px] font-bold ${
                    selectedSkill === "All" ? "bg-white/20 text-white" : "bg-slate-200/80 text-[#0e2744]"
                  }`}
                >
                  {questions.length}
                </span>
              </button>
              {allSkills.map((skill) => {
                const count = skillCounts.get(skill) ?? 0;
                const active = selectedSkill.toLowerCase() === skill.toLowerCase();
                return (
                  <button
                    key={skill}
                    type="button"
                    onClick={() => selectSkillWorkspace(skill)}
                    className={`inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-semibold transition ${
                      active
                        ? "border-[#0e2744] bg-[#0e2744] text-white"
                        : "border-slate-300 bg-slate-50 text-slate-700 hover:border-[#0e2744] hover:text-[#0e2744]"
                    }`}
                  >
                    <span>{skill}</span>
                    <span
                      className={`rounded-full px-1.5 py-0.5 text-[11px] font-bold ${
                        active ? "bg-white/20 text-white" : "bg-slate-200/80 text-[#0e2744]"
                      }`}
                    >
                      {count}
                    </span>
                  </button>
                );
              })}
            </div>
          </section>

          <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(300px,0.9fr)_minmax(0,1.4fr)]">
            <aside className={UI.card}>
              <header className={UI.cardHead}>
                <div>
                  <h2 className={UI.cardTitle}>Question bank</h2>
                  <p className={UI.cardSub}>
                    {visibleQuestions.length} item{visibleQuestions.length === 1 ? "" : "s"}
                    {selectedSkill === "All" ? " across all skills" : ` in ${selectedSkill}`}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className={studioMode === "bulk" ? UI.btnPrimary : UI.btnSecondary}
                    onClick={() => {
                      if (selectedSkill !== "All") setBulkSkill(selectedSkill);
                      setStudioMode("bulk");
                    }}
                  >
                    Bulk upload
                  </button>
                  <button
                    type="button"
                    className={studioMode === "single" && creating ? UI.btnPrimary : UI.btnSecondary}
                    onClick={() => startNewQuestion()}
                  >
                    + New Q
                  </button>
                </div>
              </header>
              <ul className="grid max-h-[560px] gap-2 overflow-y-auto p-3">
                {visibleQuestions.map((question) => {
                  const active = studioMode === "single" && !creating && draft.id === question.id;
                  return (
                    <li key={question.id} className="min-w-0">
                      <button
                        type="button"
                        onClick={() => loadQuestion(question)}
                        className={`grid w-full min-w-0 gap-2 rounded-xl border px-3.5 py-3 text-left transition ${
                          active
                            ? "border-blue-500 bg-blue-50/75 shadow-[inset_3px_0_0_#2563eb]"
                            : "border-slate-200 bg-white hover:border-slate-400 hover:bg-slate-50"
                        }`}
                      >
                        <div className="flex min-w-0 items-center justify-between gap-2">
                          <span className={`${UI.mono} truncate`}>
                            #{question.position} · {question.id}
                          </span>
                          <div className="flex flex-none items-center gap-1.5">
                            <span className={UI.kindPill}>{question.skill || "General"}</span>
                            <span className={UI.kindPill}>{question.kind}</span>
                            {question.assignedTo ? (
                              <span
                                className={pillClass("warn")}
                                title={`Assigned to ${question.assignedTo}`}
                              >
                                Used: {question.assignedTo}
                              </span>
                            ) : (
                              <span className={pillClass("live")}>Unused</span>
                            )}
                          </div>
                        </div>
                        <p className="text-sm leading-snug text-slate-800">{question.prompt}</p>
                      </button>
                    </li>
                  );
                })}
                {visibleQuestions.length === 0 ? (
                  <li className="px-4 py-8 text-center text-sm text-slate-500">
                    No questions in <strong>{selectedSkill}</strong> yet. Bulk upload Q&amp;As or click{" "}
                    <strong>+ New Q</strong> on the right.
                  </li>
                ) : null}
              </ul>
            </aside>

            {studioMode === "bulk" ? (
              <section className={UI.card}>
                <header className={UI.cardHead}>
                  <div>
                    <h2 className={UI.cardTitle}>2. Bulk upload Q&amp;A to skill</h2>
                    <p className={UI.cardSub}>
                      Select target skill, drop a CSV / JSON / TXT file or paste Q&amp;A blocks, review the preview, and upload.
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" className={UI.btnSecondary} onClick={downloadTemplateCsv}>
                      Download CSV template
                    </button>
                    <button type="button" className={UI.btnSecondary} onClick={() => startNewQuestion(bulkSkill)}>
                      Create single Q
                    </button>
                  </div>
                </header>

                <form
                  className="grid min-w-0 gap-4 p-5"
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
                  <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
                    <label className={UI.field}>
                      <span className={UI.label}>Target skill</span>
                      <select
                        className={UI.select}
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
                    <label className={UI.field}>
                      <span className={UI.label}>Upload CSV / JSON / TXT file</span>
                      <input
                        type="file"
                        accept=".csv,.tsv,.json,.txt"
                        className={UI.file}
                        onChange={(event) => {
                          const file = event.target.files?.[0];
                          if (!file) return;
                          setBulkError("");
                          setBulkSuccess("");
                          void file
                            .text()
                            .then((text) => setBulkRaw(text))
                            .catch(() => {
                              setBulkError("Could not read selected file.");
                            });
                        }}
                      />
                    </label>
                  </div>

                  <label className="flex items-center gap-2.5 text-sm text-slate-700">
                    <input
                      type="checkbox"
                      className="h-4 w-4 rounded border-slate-300 text-[#0e2744]"
                      checked={bulkReplace}
                      onChange={(event) => setBulkReplace(event.target.checked)}
                    />
                    <span>
                      Replace existing questions in <strong>{bulkSkill}</strong> (unchecked adds to / updates skill bank)
                    </span>
                  </label>

                  <label className={UI.field}>
                    <span className={UI.label}>
                      Paste Q&amp;A (CSV with headers, JSON array, or plain Q: / A) B) C) D) / Answer: text)
                    </span>
                    <textarea
                      className={`${UI.textarea} min-h-44 font-mono text-xs leading-relaxed`}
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
                    <div className={UI.errorBox}>
                      <strong>Fix {bulkParsed.errors.length} formatting issue(s):</strong>
                      <ul className="mt-1.5 list-disc pl-5 text-xs">
                        {bulkParsed.errors.slice(0, 6).map((msg) => (
                          <li key={msg}>{msg}</li>
                        ))}
                      </ul>
                    </div>
                  ) : null}

                  {bulkParsed.items.length > 0 ? (
                    <div className="grid gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3.5">
                      <div className="flex items-center justify-between gap-2">
                        <strong className="text-sm text-[#0e2744]">
                          Preview: {bulkParsed.items.length} valid question(s) ({bulkParsed.format.toUpperCase()})
                        </strong>
                        <span className={UI.kindPill}>Skill: {bulkSkill}</span>
                      </div>
                      <div className="overflow-x-auto rounded-lg border border-slate-200 bg-white">
                        <table className="w-full border-collapse">
                          <thead>
                            <tr>
                              <th className={UI.th}>#</th>
                              <th className={UI.th}>Type</th>
                              <th className={UI.th}>Question</th>
                              <th className={UI.th}>Answer</th>
                            </tr>
                          </thead>
                          <tbody>
                            {bulkParsed.items.slice(0, 8).map((item, idx) => (
                              <tr key={`${idx}-${item.prompt.slice(0, 16)}`}>
                                <td className={`${UI.td} py-2 text-xs`}>{idx + 1}</td>
                                <td className={`${UI.td} py-2`}>
                                  <span className={UI.kindPill}>{item.kind}</span>
                                </td>
                                <td className={`${UI.td} py-2 text-xs`}>{item.prompt}</td>
                                <td className={`${UI.td} ${UI.mono} py-2`}>
                                  {item.answer ? item.answer.toUpperCase() : "Written review"}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                      {bulkParsed.items.length > 8 ? (
                        <p className="text-xs text-slate-500">Showing first 8 of {bulkParsed.items.length} ready questions.</p>
                      ) : null}
                    </div>
                  ) : null}

                  {bulkError ? <p className={UI.errorBox}>{bulkError}</p> : null}

                  {bulkSuccess ? (
                    <div className="grid gap-2.5">
                      <p className={UI.successBox}>{bulkSuccess}</p>
                      <div className="flex flex-wrap gap-2">
                        <button type="button" className={UI.btnPrimary} onClick={moveToNextSkillUpload}>
                          Next skill &amp; upload →
                        </button>
                        <button type="button" className={UI.btnSecondary} onClick={() => startNewQuestion(bulkSkill)}>
                          Create new question
                        </button>
                      </div>
                    </div>
                  ) : null}

                  <div className="flex flex-wrap items-center gap-2.5 pt-1">
                    <button
                      type="submit"
                      className={UI.btnPrimary}
                      disabled={bulkBusy || bulkParsed.items.length === 0}
                    >
                      {bulkBusy
                        ? "Uploading..."
                        : `Upload ${bulkParsed.items.length || ""} Q&A${bulkParsed.items.length === 1 ? "" : "s"} to ${bulkSkill}`}
                    </button>
                    {bulkRaw ? (
                      <button
                        type="button"
                        className={UI.btnSecondary}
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
              <section className={UI.card}>
                <header className={UI.cardHead}>
                  <div>
                    <h2 className={UI.cardTitle}>{creating ? "Create new question" : `Edit question: ${draft.id}`}</h2>
                    <p className={UI.cardSub}>
                      {creating
                        ? "Add a multiple-choice or written prompt directly to a skill."
                        : "Update skill, prompt text, options, or marked answer key."}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" className={UI.btnSecondary} onClick={() => setStudioMode("bulk")}>
                      Switch to bulk upload
                    </button>
                    <span className={pillClass(creating ? "live" : "done")}>{creating ? "New draft" : "Editing"}</span>
                  </div>
                </header>

                <form
                  className="grid min-w-0 gap-4 p-5"
                  onSubmit={(event) => {
                    event.preventDefault();
                    setQuestionError("");
                    setQuestionSaved("");
                    const skillVal = draft.skill.trim() || "General";
                    const body = {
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
                  <div className="grid grid-cols-1 items-end gap-3.5 md:grid-cols-3">
                    <label className={UI.field}>
                      <span className={UI.label}>Skill</span>
                      <select
                        className={UI.select}
                        value={allSkills.some((s) => s.toLowerCase() === draft.skill.toLowerCase()) ? draft.skill : ""}
                        onChange={(event) => setDraft({ ...draft, skill: event.target.value })}
                      >
                        {allSkills.map((skill) => (
                          <option key={skill} value={skill}>{skill}</option>
                        ))}
                      </select>
                    </label>
                    <label className={UI.field}>
                      <span className={UI.label}>Question ID (optional if new)</span>
                      <input
                        type="text"
                        className={UI.input}
                        placeholder="Auto-generated if blank"
                        value={draft.id}
                        disabled={!creating}
                        onChange={(event) => setDraft({ ...draft, id: event.target.value })}
                      />
                    </label>
                    <label className={UI.field}>
                      <span className={UI.label}>Question kind</span>
                      <select
                        className={UI.select}
                        value={draft.kind}
                        onChange={(event) => setDraft({ ...draft, kind: event.target.value })}
                      >
                        <option value="choice">Multiple choice</option>
                        <option value="written">Written response</option>
                      </select>
                    </label>
                  </div>

                  <label className={UI.field}>
                    <span className={UI.label}>Prompt</span>
                    <textarea
                      className={UI.textarea}
                      placeholder="Write the assessment scenario or question..."
                      value={draft.prompt}
                      onChange={(event) => setDraft({ ...draft, prompt: event.target.value })}
                    />
                  </label>

                  {draft.kind === "choice" ? (
                    <div className="grid min-w-0 gap-3.5">
                      <div className="grid min-w-0 grid-cols-1 gap-3.5 sm:grid-cols-2">
                        {draft.options.map((option, optionIndex) => (
                          <label className={UI.field} key={option.id}>
                            <span className={UI.label}>Option {option.id.toUpperCase()}</span>
                            <input
                              type="text"
                              className={UI.input}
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
                      <label className={`${UI.field} max-w-56`}>
                        <span className={UI.label}>Correct answer</span>
                        <select
                          className={UI.select}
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

                  {questionError ? <p className={UI.errorBox}>{questionError}</p> : null}
                  {questionSaved ? <p className={UI.successBox}>{questionSaved}</p> : null}

                  <div className="flex flex-wrap items-center gap-2.5 pt-1">
                    <button type="submit" className={UI.btnPrimary}>
                      {creating ? "Publish question" : "Save changes"}
                    </button>
                    <button type="button" className={UI.btnSecondary} onClick={() => startNewQuestion()}>
                      Reset form
                    </button>
                    {!creating && draft.id ? (
                      <button
                        type="button"
                        className={`${UI.btnDangerOutline} ml-auto`}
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
        (() => {
          const parsedBulkInvites = parseBulkInviteInput(bulkInviteRaw);
          const inviteBaseUrl = `${window.location.origin}${window.location.pathname}`;
          const targetBatchCount =
            bulkInviteSource === "csv"
              ? parsedBulkInvites.items.length
              : Math.min(500, Math.max(1, Number(bulkInviteCount) || 1));

          const exportInvitesCsv = (list, filenamePrefix) => {
            const stamp = new Date().toISOString().slice(0, 10);
            saveCsvFile(`${filenamePrefix}-${stamp}.csv`, invitesToCsv(list, inviteBaseUrl));
          };

          const sendEmailsForCodes = async (codes, recipientsOverride) => {
            if (!codes.length) return;
            setInviteError("");
            setInviteNotice("");
            setSendEmailBusy(true);
            try {
              const res = await sendInviteEmails({
                codes,
                recipients: recipientsOverride ?? {},
                subject: emailSubjectDraft.trim() || undefined,
                note: emailNoteDraft.trim() || undefined,
              });
              const refreshed = await listInvites();
              setInvites(refreshed);
              if (res.sentCount > 0 && res.failedCount === 0) {
                setInviteNotice(`Sent ${res.sentCount} calendar email invite${res.sentCount === 1 ? "" : "s"} (.ics attached).`);
              } else if (res.sentCount > 0) {
                setInviteNotice(
                  `Sent ${res.sentCount}, failed ${res.failedCount} (${res.failed[0]?.error || "missing email"}).`,
                );
              } else {
                setInviteError(res.failed[0]?.error || "Could not send invite email.");
              }
            } catch (err) {
              setInviteError(err instanceof Error ? err.message : "Could not send invite email.");
            } finally {
              setSendEmailBusy(false);
            }
          };

          const triggerCalendarDownload = (inv) => {
            if (!inv?.code) return;
            void downloadInviteCalendar(inv.code).catch(() => downloadInviteIcsFile(inv, inviteBaseUrl));
          };

          const unemailedWithAddress = invites.filter(
            (inv) => !inv.revoked && inv.usedCount < inv.maxUses && inv.candidateEmail && !inv.emailedAt,
          );

          return (
            <div className="grid gap-5">
              <section className={UI.card}>
                <header className={UI.cardHead}>
                  <div>
                    <h2 className={UI.cardTitle}>Email &amp; Calendar Delivery</h2>
                    <p className={UI.cardSub}>
                      Default hiring cutoffs: Score &ge; <strong>{passScorePercent}%</strong> &middot; Trust &ge;{" "}
                      <strong>{minTrustScore}%</strong> (edit in Question Studio).{" "}
                      {emailSettings?.configured
                        ? `SMTP ready (${emailSettings.sender})`
                        : "Configure SMTP for 1-click backend sends, or use instant .ics calendar & mail app buttons below."}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={pillClass(emailSettings?.configured ? "live" : "warn")}>
                      {emailSettings?.configured ? "SMTP Connected" : "SMTP Not Set"}
                    </span>
                    <button
                      type="button"
                      className={UI.btnSecondary}
                      onClick={() => setSmtpOpen((open) => !open)}
                    >
                      {smtpOpen ? "Hide SMTP Setup" : "Configure SMTP & Copy"}
                    </button>
                  </div>
                </header>
                {smtpOpen ? (
                  <form
                    className="grid gap-3.5 border-t border-slate-100 px-5 py-4"
                    onSubmit={(event) => {
                      event.preventDefault();
                      setSmtpBusy(true);
                      setSmtpErr("");
                      setSmtpMsg("");
                      void updateEmailSettings({
                        smtpHost: smtpHost.trim(),
                        smtpPort: Math.max(1, Math.min(65535, Number(smtpPort) || 587)),
                        smtpUser: smtpUser.trim(),
                        smtpPassword: smtpPassword.trim() || undefined,
                        smtpFrom: smtpFrom.trim(),
                        smtpUseTls,
                      })
                        .then((cfg) => {
                          setEmailSettings(cfg);
                          setSmtpPassword("");
                          setSmtpMsg(cfg.configured ? `SMTP saved (${cfg.host}:${cfg.port}).` : "SMTP cleared.");
                        })
                        .catch((err) => setSmtpErr(err instanceof Error ? err.message : "Could not save SMTP settings."))
                        .finally(() => setSmtpBusy(false));
                    }}
                  >
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
                      <label className={UI.field}>
                        <span className={UI.label}>SMTP Host</span>
                        <input
                          type="text"
                          className={UI.input}
                          placeholder="smtp.gmail.com"
                          value={smtpHost}
                          onChange={(e) => setSmtpHost(e.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Port</span>
                        <input
                          type="number"
                          min={1}
                          max={65535}
                          className={UI.input}
                          value={smtpPort}
                          onChange={(e) => setSmtpPort(e.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Username</span>
                        <input
                          type="text"
                          className={UI.input}
                          placeholder="hiring@company.com"
                          value={smtpUser}
                          onChange={(e) => setSmtpUser(e.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>
                          App Password {emailSettings?.hasPassword ? `(${emailSettings.maskedPassword})` : ""}
                        </span>
                        <input
                          type="password"
                          className={UI.input}
                          placeholder={emailSettings?.hasPassword ? "Leave blank to keep saved" : "Enter SMTP password"}
                          value={smtpPassword}
                          onChange={(e) => setSmtpPassword(e.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Sender From</span>
                        <input
                          type="text"
                          className={UI.input}
                          placeholder="Talent Team <hiring@company.com>"
                          value={smtpFrom}
                          onChange={(e) => setSmtpFrom(e.target.value)}
                        />
                      </label>
                    </div>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <label className={UI.field}>
                        <span className={UI.label}>Default Email Subject Override (Optional)</span>
                        <input
                          type="text"
                          className={UI.input}
                          placeholder="Your Proctor Assessment Invitation"
                          value={emailSubjectDraft}
                          onChange={(e) => setEmailSubjectDraft(e.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Custom Recruiter Instructions (Optional)</span>
                        <input
                          type="text"
                          className={UI.input}
                          placeholder="Keep government ID & phone camera ready before joining."
                          value={emailNoteDraft}
                          onChange={(e) => setEmailNoteDraft(e.target.value)}
                        />
                      </label>
                    </div>
                    <div className="flex flex-wrap items-center gap-3">
                      <label className="inline-flex items-center gap-2 text-xs font-semibold text-slate-700">
                        <input
                          type="checkbox"
                          checked={smtpUseTls}
                          onChange={(e) => setSmtpUseTls(e.target.checked)}
                        />
                        Use STARTTLS encryption
                      </label>
                      <button type="submit" className={UI.btnPrimary} disabled={smtpBusy}>
                        {smtpBusy ? "Saving..." : "Save SMTP Settings"}
                      </button>
                      {smtpErr ? <span className="text-xs font-medium text-red-700">{smtpErr}</span> : null}
                      {smtpMsg ? <span className="text-xs font-semibold text-emerald-700">{smtpMsg}</span> : null}
                    </div>
                  </form>
                ) : null}
              </section>

              <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[440px_minmax(0,1fr)]">
              <section className={UI.card}>
                <header className={UI.cardHead}>
                  <div>
                    <h2 className={UI.cardTitle}>
                      {inviteMode === "bulk" ? "Bulk signed invite generator" : "Create invite link"}
                    </h2>
                    <p className={UI.cardSub}>
                      {inviteMode === "bulk"
                        ? "Generate 1–500 unique HMAC-signed candidate links & CSV in one click."
                        : "Lock a sitting to a profile, skill, and optional ID photo."}
                    </p>
                  </div>
                  <div className="inline-flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs font-semibold">
                    <button
                      type="button"
                      className={`rounded-md px-2.5 py-1 transition ${
                        inviteMode === "single" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                      }`}
                      onClick={() => {
                        setInviteError("");
                        setInviteMode("single");
                      }}
                    >
                      Single
                    </button>
                    <button
                      type="button"
                      className={`rounded-md px-2.5 py-1 transition ${
                        inviteMode === "bulk" ? "bg-white text-slate-900 shadow-xs" : "text-slate-600 hover:text-slate-900"
                      }`}
                      onClick={() => {
                        setInviteError("");
                        setInviteMode("bulk");
                      }}
                    >
                      Bulk CSV (1–500)
                    </button>
                  </div>
                </header>

                {inviteMode === "single" ? (
                  <form
                    className="grid min-w-0 gap-4 p-5"
                    onSubmit={(event) => {
                      event.preventDefault();
                      setInviteError("");
                      setInviteNotice("");
                      setInviteBusy(true);
                      void createInvite({
                        candidateName: inviteCandidate.trim() || undefined,
                        candidateEmail: inviteEmail.trim() || undefined,
                        profileId: inviteProfile,
                        skill: inviteSkill || undefined,
                        questionCount: inviteQuestionCount.trim() ? Math.max(1, Number(inviteQuestionCount) || 1) : undefined,
                        passScorePercent: invitePassScore.trim() ? Math.min(100, Math.max(0, Number(invitePassScore))) : undefined,
                        minTrustScore: inviteMinTrust.trim() ? Math.min(100, Math.max(0, Number(inviteMinTrust))) : undefined,
                        startsAt: inviteStartsAt ? new Date(inviteStartsAt).toISOString() : undefined,
                        refShot: inviteRefShot || undefined,
                        maxUses: Math.min(100, Math.max(1, Number(inviteMaxUses) || 1)),
                        expiresHours: Math.min(720, Math.max(1, Number(inviteHours) || 48)),
                      })
                        .then((created) => {
                          setCreatedInvite(created);
                          setInviteCandidate("");
                          setInviteEmail("");
                          setInviteQuestionCount("");
                          setInvitePassScore("");
                          setInviteMinTrust("");
                          setInviteStartsAt("");
                          setInviteRefShot("");
                          return listInvites().then(setInvites);
                        })
                        .catch((err) => setInviteError(err instanceof Error ? err.message : "Could not create invite."))
                        .finally(() => setInviteBusy(false));
                    }}
                  >
                    <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
                      <label className={UI.field}>
                        <span className={UI.label}>Candidate name (optional)</span>
                        <input
                          type="text"
                          className={UI.input}
                          placeholder="Any candidate"
                          value={inviteCandidate}
                          onChange={(event) => setInviteCandidate(event.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Candidate email (for delivery &amp; .ics)</span>
                        <input
                          type="email"
                          className={UI.input}
                          placeholder="candidate@example.com"
                          value={inviteEmail}
                          onChange={(event) => setInviteEmail(event.target.value)}
                        />
                      </label>
                    </div>
                    <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
                      <label className={UI.field}>
                        <span className={UI.label}>Exam profile</span>
                        <select className={UI.select} value={inviteProfile} onChange={(event) => setInviteProfile(event.target.value)}>
                          {PROFILES.map((item) => (
                            <option key={item.id} value={item.id}>{item.label}</option>
                          ))}
                        </select>
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Scheduled opens at (optional)</span>
                        <input
                          type="datetime-local"
                          className={UI.input}
                          value={inviteStartsAt}
                          onChange={(event) => setInviteStartsAt(event.target.value)}
                        />
                      </label>
                    </div>
                    <div className="grid grid-cols-2 items-end gap-3.5">
                      <label className={UI.field}>
                        <span className={UI.label}>Pass score % (default {passScorePercent})</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          className={UI.input}
                          placeholder={`${passScorePercent}%`}
                          value={invitePassScore}
                          onChange={(event) => setInvitePassScore(event.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Min trust % (default {minTrustScore})</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          className={UI.input}
                          placeholder={`${minTrustScore}%`}
                          value={inviteMinTrust}
                          onChange={(event) => setInviteMinTrust(event.target.value)}
                        />
                      </label>
                    </div>

                    <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
                      <label className={UI.field}>
                        <span className={UI.label}>Skill focus (optional)</span>
                        <input
                          type="text"
                          list="invite-skill-options"
                          className={UI.input}
                          placeholder={`All skills (${questions.length}) or e.g. SQL`}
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
                      <label className={UI.field}>
                        <span className={UI.label}>Questions for student</span>
                        <input
                          type="number"
                          min={1}
                          max={200}
                          className={UI.input}
                          placeholder={questionsPerSitting > 0 ? `Default (${questionsPerSitting})` : "All unused"}
                          value={inviteQuestionCount}
                          onChange={(event) => setInviteQuestionCount(event.target.value)}
                        />
                      </label>
                    </div>

                    <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
                      <label className={UI.field}>
                        <span className={UI.label}>Max uses</span>
                        <input
                          type="number"
                          min={1}
                          max={100}
                          className={UI.input}
                          value={inviteMaxUses}
                          onChange={(event) => setInviteMaxUses(Number(event.target.value))}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Expires after (hours)</span>
                        <input
                          type="number"
                          min={1}
                          max={720}
                          className={UI.input}
                          value={inviteHours}
                          onChange={(event) => setInviteHours(Number(event.target.value))}
                        />
                      </label>
                    </div>

                    <label className={UI.field}>
                      <span className={UI.label}>Pre-registered ID photo (optional)</span>
                      <input
                        type="file"
                        accept="image/*"
                        className={UI.file}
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
                      <div className="flex items-center gap-3">
                        <img
                          src={inviteRefShot}
                          alt="Pre-registered ID preview"
                          className="h-18 w-18 rounded-lg border border-slate-300 bg-[#07121f] object-cover"
                        />
                        <button type="button" className={UI.btnSecondary} onClick={() => setInviteRefShot("")}>
                          Remove photo
                        </button>
                      </div>
                    ) : null}

                    {inviteError ? <p className={UI.errorBox}>{inviteError}</p> : null}

                    {createdInvite ? (
                      <div className="grid gap-2.5 rounded-lg border border-emerald-300 bg-emerald-50 p-3.5">
                        <div>
                          <span className="text-xs font-semibold text-emerald-800">
                            Signed assessment link ready ({createdInvite.code})
                          </span>
                          <div className="mt-1 break-all font-mono text-xs text-[#0e2744]">
                            {secureInviteLink(createdInvite)}
                          </div>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            className={UI.miniPrimary}
                            onClick={() => void navigator.clipboard?.writeText(secureInviteLink(createdInvite)).catch(() => undefined)}
                          >
                            Copy secure link
                          </button>
                          <button
                            type="button"
                            className={UI.miniSubtle}
                            onClick={() => void navigator.clipboard?.writeText(createdInvite.code).catch(() => undefined)}
                          >
                            Copy code
                          </button>
                          <button
                            type="button"
                            className={UI.miniSubtle}
                            onClick={() => triggerCalendarDownload(createdInvite)}
                          >
                            Download .ics
                          </button>
                          {createdInvite.candidateEmail ? (
                            <>
                              <button
                                type="button"
                                className={UI.miniSubtle}
                                disabled={sendEmailBusy || !emailSettings?.configured}
                                title={emailSettings?.configured ? "Send HTML invite + .ics via SMTP" : "Configure SMTP above to send from server"}
                                onClick={() => void sendEmailsForCodes([createdInvite.code])}
                              >
                                Send email
                              </button>
                              <a
                                className={UI.miniSubtle}
                                href={buildMailtoInviteUrl(createdInvite, inviteBaseUrl, emailSubjectDraft, emailNoteDraft)}
                              >
                                Mail app
                              </a>
                            </>
                          ) : null}
                        </div>
                      </div>
                    ) : null}

                    <div className="pt-1">
                      <button type="submit" className={UI.btnPrimary} disabled={inviteBusy}>
                        {inviteBusy ? "Generating..." : "Generate invite"}
                      </button>
                    </div>
                  </form>
                ) : (
                  <form
                    className="grid min-w-0 gap-4 p-5"
                    onSubmit={(event) => {
                      event.preventDefault();
                      setInviteError("");
                      setBulkInviteCopied(false);

                      if (bulkInviteSource === "csv") {
                        if (parsedBulkInvites.errors.length > 0) {
                          setInviteError(parsedBulkInvites.errors[0]);
                          return;
                        }
                        if (parsedBulkInvites.items.length === 0) {
                          setInviteError("Paste a CSV roster / candidate list or upload a .csv file.");
                          return;
                        }
                      } else if (!Number.isInteger(bulkInviteCount) || bulkInviteCount < 1 || bulkInviteCount > 500) {
                        setInviteError("Enter a link count between 1 and 500.");
                        return;
                      }

                      setInviteBusy(true);
                      void createInvitesBulk({
                        ...(bulkInviteSource === "csv"
                          ? { items: parsedBulkInvites.items }
                          : {
                              count: bulkInviteCount,
                              prefix: bulkInvitePrefix.trim() || undefined,
                            }),
                        profileId: inviteProfile,
                        skill: inviteSkill || undefined,
                        questionCount: inviteQuestionCount.trim() ? Math.max(1, Number(inviteQuestionCount) || 1) : undefined,
                        passScorePercent: invitePassScore.trim() ? Math.min(100, Math.max(0, Number(invitePassScore))) : undefined,
                        minTrustScore: inviteMinTrust.trim() ? Math.min(100, Math.max(0, Number(inviteMinTrust))) : undefined,
                        startsAt: inviteStartsAt ? new Date(inviteStartsAt).toISOString() : undefined,
                        maxUses: Math.min(100, Math.max(1, Number(inviteMaxUses) || 1)),
                        expiresHours: Math.min(720, Math.max(1, Number(inviteHours) || 48)),
                      })
                        .then((res) => {
                          setBulkInviteCreated(res.invites);
                          exportInvitesCsv(res.invites, `proctor-invites-${res.created}`);
                          if (bulkInviteSource === "csv") setBulkInviteRaw("");
                          return listInvites().then(setInvites);
                        })
                        .catch((err) => setInviteError(err instanceof Error ? err.message : "Bulk invite generation failed."))
                        .finally(() => setInviteBusy(false));
                    }}
                  >
                    <div className="grid grid-cols-2 gap-1.5 rounded-lg border border-slate-200 bg-slate-50 p-1 text-xs font-semibold">
                      <button
                        type="button"
                        className={`rounded-md py-1.5 transition ${
                          bulkInviteSource === "count" ? "bg-[#0e2744] text-white" : "text-slate-600 hover:text-slate-900"
                        }`}
                        onClick={() => {
                          setInviteError("");
                          setBulkInviteSource("count");
                        }}
                      >
                        Quick batch (N links)
                      </button>
                      <button
                        type="button"
                        className={`rounded-md py-1.5 transition ${
                          bulkInviteSource === "csv" ? "bg-[#0e2744] text-white" : "text-slate-600 hover:text-slate-900"
                        }`}
                        onClick={() => {
                          setInviteError("");
                          setBulkInviteSource("csv");
                        }}
                      >
                        CSV / Candidate list
                      </button>
                    </div>

                    {bulkInviteSource === "count" ? (
                      <div className="grid gap-3">
                        <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
                          <label className={UI.field}>
                            <span className={UI.label}>How many links (1–500)</span>
                            <input
                              type="number"
                              min={1}
                              max={500}
                              className={UI.input}
                              value={bulkInviteCount}
                              onChange={(event) => setBulkInviteCount(Number(event.target.value))}
                            />
                          </label>
                          <label className={UI.field}>
                            <span className={UI.label}>Label prefix (optional)</span>
                            <input
                              type="text"
                              maxLength={60}
                              className={UI.input}
                              placeholder="e.g. CampusDrive"
                              value={bulkInvitePrefix}
                              onChange={(event) => setBulkInvitePrefix(event.target.value)}
                            />
                          </label>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-[11px] font-medium text-slate-500">Presets:</span>
                          {[25, 50, 100, 250, 500].map((preset) => (
                            <button
                              key={preset}
                              type="button"
                              className={`rounded-md border px-2 py-0.5 text-xs font-semibold transition ${
                                bulkInviteCount === preset
                                  ? "border-[#0e2744] bg-[#0e2744] text-white"
                                  : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"
                              }`}
                              onClick={() => setBulkInviteCount(preset)}
                            >
                              {preset}
                            </button>
                          ))}
                        </div>
                      </div>
                    ) : (
                      <div className="grid gap-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50">
                            <span>Upload .csv / .txt</span>
                            <input
                              type="file"
                              accept=".csv,.txt,.tsv,text/csv,text/plain"
                              className="sr-only"
                              onChange={(event) => {
                                const file = event.target.files?.[0];
                                if (!file) return;
                                void file.text().then(setBulkInviteRaw).catch(() => setInviteError("Could not read CSV file."));
                                event.target.value = "";
                              }}
                            />
                          </label>
                          <button
                            type="button"
                            className={UI.miniSubtle}
                            onClick={() => saveCsvFile("proctor-invite-roster-template.csv", BULK_INVITE_CSV_TEMPLATE)}
                          >
                            Download CSV template
                          </button>
                        </div>
                        <label className={UI.field}>
                          <span className={UI.label}>
                            Paste CSV or candidate names (1 per line, max 500)
                          </span>
                          <textarea
                            rows={5}
                            className={UI.textarea}
                            placeholder={"candidate_name,email,skill,question_count,pass_score_percent,starts_at\nAsha Rao,asha@example.com,Python,30,70,2026-12-30T10:00:00Z\nVikram Sen,vikram@example.com,SQL,30,65,"}
                            value={bulkInviteRaw}
                            onChange={(event) => setBulkInviteRaw(event.target.value)}
                          />
                        </label>
                        {bulkInviteRaw.trim() ? (
                          <p className={`text-xs font-medium ${parsedBulkInvites.errors.length > 0 ? "text-rose-700" : "text-emerald-700"}`}>
                            {parsedBulkInvites.errors.length > 0
                              ? parsedBulkInvites.errors[0]
                              : `${parsedBulkInvites.items.length} invite row${parsedBulkInvites.items.length === 1 ? "" : "s"} parsed cleanly (${parsedBulkInvites.format}).`}
                          </p>
                        ) : null}
                      </div>
                    )}

                    <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
                      <label className={UI.field}>
                        <span className={UI.label}>Default profile</span>
                        <select className={UI.select} value={inviteProfile} onChange={(event) => setInviteProfile(event.target.value)}>
                          {PROFILES.map((item) => (
                            <option key={item.id} value={item.id}>{item.label}</option>
                          ))}
                        </select>
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Default skill (optional)</span>
                        <input
                          type="text"
                          list="invite-skill-options"
                          className={UI.input}
                          placeholder={`All skills (${questions.length}) or e.g. SQL`}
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
                    </div>

                    <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-3">
                      <label className={UI.field}>
                        <span className={UI.label}>Questions</span>
                        <input
                          type="number"
                          min={1}
                          max={200}
                          className={UI.input}
                          placeholder={questionsPerSitting > 0 ? `${questionsPerSitting}` : "All"}
                          value={inviteQuestionCount}
                          onChange={(event) => setInviteQuestionCount(event.target.value)}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Max uses</span>
                        <input
                          type="number"
                          min={1}
                          max={100}
                          className={UI.input}
                          value={inviteMaxUses}
                          onChange={(event) => setInviteMaxUses(Number(event.target.value))}
                        />
                      </label>
                      <label className={UI.field}>
                        <span className={UI.label}>Expires (hrs)</span>
                        <input
                          type="number"
                          min={1}
                          max={720}
                          className={UI.input}
                          value={inviteHours}
                          onChange={(event) => setInviteHours(Number(event.target.value))}
                        />
                      </label>
                    </div>

                    {inviteError ? <p className={UI.errorBox}>{inviteError}</p> : null}

                    {bulkInviteCreated.length > 0 ? (
                      <div className="grid gap-2.5 rounded-lg border border-emerald-300 bg-emerald-50 p-3.5">
                        <span className="text-xs font-semibold text-emerald-800">
                          Generated {bulkInviteCreated.length} signed links &amp; downloaded CSV
                        </span>
                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            className={UI.miniPrimary}
                            onClick={() => exportInvitesCsv(bulkInviteCreated, `proctor-invites-${bulkInviteCreated.length}`)}
                          >
                            Download CSV again
                          </button>
                          <button
                            type="button"
                            className={UI.miniSubtle}
                            onClick={() => {
                              const lines = bulkInviteCreated
                                .map((inv) => `${inv.candidateName ? `${inv.candidateName}: ` : ""}${secureInviteLink(inv)}`)
                                .join("\n");
                              void navigator.clipboard?.writeText(lines).then(() => {
                                setBulkInviteCopied(true);
                                window.setTimeout(() => setBulkInviteCopied(false), 2000);
                              }).catch(() => undefined);
                            }}
                          >
                            {bulkInviteCopied ? "Copied all links ✓" : "Copy all links"}
                          </button>
                          {bulkInviteCreated.some((inv) => inv.candidateEmail) ? (
                            <button
                              type="button"
                              className={UI.miniPrimary}
                              disabled={sendEmailBusy || !emailSettings?.configured}
                              title={emailSettings?.configured ? "Email all invited candidates + attach .ics" : "Configure SMTP above to bulk-email invites"}
                              onClick={() =>
                                void sendEmailsForCodes(
                                  bulkInviteCreated.filter((inv) => inv.candidateEmail).map((inv) => inv.code),
                                )
                              }
                            >
                              {sendEmailBusy
                                ? "Sending..."
                                : `Email ${bulkInviteCreated.filter((inv) => inv.candidateEmail).length} candidates`}
                            </button>
                          ) : null}
                        </div>
                      </div>
                    ) : null}

                    <div className="pt-1">
                      <button
                        type="submit"
                        className={UI.btnPrimary}
                        disabled={inviteBusy || (bulkInviteSource === "csv" && (parsedBulkInvites.items.length === 0 || parsedBulkInvites.errors.length > 0))}
                      >
                        {inviteBusy
                          ? "Generating batch..."
                          : `Generate ${targetBatchCount} signed link${targetBatchCount === 1 ? "" : "s"} & CSV`}
                      </button>
                    </div>
                  </form>
                )}
              </section>

              <section className={UI.card}>
                <header className={UI.cardHead}>
                  <div>
                    <h2 className={UI.cardTitle}>Issued invites</h2>
                    <p className={UI.cardSub}>{invites.length} active or historical invite codes</p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {unemailedWithAddress.length > 0 && emailSettings?.configured ? (
                      <button
                        type="button"
                        className={UI.btnPrimary}
                        disabled={sendEmailBusy}
                        onClick={() => void sendEmailsForCodes(unemailedWithAddress.map((i) => i.code))}
                      >
                        {sendEmailBusy ? "Sending..." : `Send ${unemailedWithAddress.length} Unemailed`}
                      </button>
                    ) : null}
                    {invites.length > 0 ? (
                      <button
                        type="button"
                        className={UI.btnSecondary}
                        onClick={() => exportInvitesCsv(invites, "proctor-all-invites")}
                      >
                        Export Links CSV
                      </button>
                    ) : null}
                  </div>
                </header>
                {inviteNotice ? <div className="px-5 pt-3"><p className={UI.successBox}>{inviteNotice}</p></div> : null}
            <div className="overflow-x-auto">
              <table className="w-full border-collapse">
                <thead>
                  <tr>
                    <th className={UI.th}>Code</th>
                    <th className={UI.th}>Candidate</th>
                    <th className={UI.th}>Profile &amp; Cutoffs</th>
                    <th className={UI.th}>Skill</th>
                    <th className={UI.th}>ID Photo</th>
                    <th className={UI.th}>Uses</th>
                    <th className={UI.th}>Schedule &amp; Delivery</th>
                    <th className={UI.th}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {invites.map((inv) => {
                    const exhausted = Boolean(inv.revoked) || inv.usedCount >= inv.maxUses;
                    return (
                      <tr key={inv.code} className="hover:bg-slate-50 transition">
                        <td className={`${UI.td} ${UI.mono}`}>
                          <strong className="text-[#0e2744]">{inv.code}</strong>
                        </td>
                        <td className={UI.td}>
                          <div className="font-medium text-slate-900">{inv.candidateName ?? "Open"}</div>
                          {inv.candidateEmail ? (
                            <div className="text-xs text-slate-500">{inv.candidateEmail}</div>
                          ) : null}
                        </td>
                        <td className={UI.td}>
                          <div>{inv.profileId}</div>
                          <div className="text-[11px] text-slate-500">
                            Pass {inv.passScorePercent ?? passScorePercent}% · Trust {inv.minTrustScore ?? minTrustScore}%
                          </div>
                        </td>
                        <td className={UI.td}>
                          <span className={UI.kindPill}>{inv.skill || "All skills"}</span>
                        </td>
                        <td className={UI.td}>
                          {inv.hasRefShot ? <span className={pillClass("done")}>Locked</span> : "Candidate uploads"}
                        </td>
                        <td className={UI.td}>
                          {inv.revoked ? (
                            <span className={pillClass("danger")}>Revoked</span>
                          ) : (
                            `${inv.usedCount} / ${inv.maxUses}`
                          )}
                        </td>
                        <td className={`${UI.td} text-xs text-slate-500 whitespace-nowrap`}>
                          {inv.startsAt ? (
                            <div>Opens: {when(inv.startsAt)}</div>
                          ) : null}
                          <div>Exp: {inv.expiresAt ? when(inv.expiresAt) : "Never"}</div>
                          {inv.emailedAt ? (
                            <span className="inline-block font-semibold text-emerald-700">Emailed {when(inv.emailedAt)}</span>
                          ) : null}
                        </td>
                        <td className={UI.td}>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <button
                              type="button"
                              className={UI.miniPrimary}
                              disabled={exhausted}
                              onClick={() => void navigator.clipboard?.writeText(secureInviteLink(inv)).catch(() => undefined)}
                            >
                              Copy link
                            </button>
                            <button
                              type="button"
                              className={UI.miniSubtle}
                              disabled={exhausted}
                              title="Download .ics calendar invite"
                              onClick={() => triggerCalendarDownload(inv)}
                            >
                              .ics
                            </button>
                            {inv.candidateEmail ? (
                              <>
                                <button
                                  type="button"
                                  className={UI.miniSubtle}
                                  disabled={exhausted || sendEmailBusy || !emailSettings?.configured}
                                  title={emailSettings?.configured ? `Email ${inv.candidateEmail}` : "Configure SMTP above for server send"}
                                  onClick={() => void sendEmailsForCodes([inv.code])}
                                >
                                  Email
                                </button>
                                <a
                                  className={UI.miniSubtle}
                                  href={buildMailtoInviteUrl(inv, inviteBaseUrl, emailSubjectDraft, emailNoteDraft)}
                                >
                                  Mail app
                                </a>
                              </>
                            ) : null}
                            <button
                              type="button"
                              className={UI.miniSubtle}
                              disabled={Boolean(inv.revoked)}
                              onClick={() => {
                                void revokeInvite(inv.code)
                                  .then(() => listInvites().then(setInvites))
                                  .catch((err) => setInviteError(err instanceof Error ? err.message : "Could not revoke invite."));
                              }}
                            >
                              {inv.revoked ? "Revoked" : "Revoke"}
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                  {invites.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="px-4 py-10 text-center text-sm text-slate-500">
                        No invites created yet.
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </section>
        </div>
        </div>
          );
        })()
      ) : null}

      {tab === "ai-generate" ? (
        <div className="grid gap-5">
          <section className={UI.card}>
            <header className={UI.cardHead}>
              <div>
                <h2 className={UI.cardTitle}>Generate Q&amp;As with AI Agent</h2>
                <p className={UI.cardSub}>
                  Pre-generate Q&amp;As for any skill (or let candidates trigger generation automatically when a skill is missing).
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2.5">
                <span className={pillClass(aiSettings?.anyConfigured ? "live" : "warn")}>
                  {aiSettings?.anyConfigured ? `AI Ready (${aiProvider})` : "No keys set"}
                </span>
                <button type="button" className={UI.btnSecondary} onClick={() => setTab("ai-keys")}>
                  Configure keys →
                </button>
              </div>
            </header>
            <form
              className="grid min-w-0 gap-4 p-5"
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
              <div className="grid grid-cols-1 items-end gap-3.5 md:grid-cols-[minmax(0,1fr)_220px_auto]">
                <label className={UI.field}>
                  <span className={UI.label}>Target skill</span>
                  <input
                    type="text"
                    className={UI.input}
                    placeholder="e.g. SQL, Python, Docker, System Design"
                    value={aiGenSkill}
                    onChange={(event) => setAiGenSkill(event.target.value)}
                  />
                </label>
                <label className={UI.field}>
                  <span className={UI.label}>Questions to generate</span>
                  <input
                    type="number"
                    min={1}
                    max={50}
                    className={UI.input}
                    value={aiGenCount}
                    onChange={(event) => setAiGenCount(Number(event.target.value))}
                  />
                </label>
                <button
                  type="submit"
                  className={`${UI.btnPrimary} h-10`}
                  disabled={!aiGenSkill.trim() || aiGenJob?.status === "processing"}
                >
                  {aiGenJob?.status === "processing" ? "Generating & saving..." : "Generate & Save Q&As"}
                </button>
              </div>

              {aiSkillCheck.query ? (
                <div className="grid gap-1.5 rounded-lg border border-slate-200 bg-slate-50 p-3" role="status">
                  <p
                    className={`text-xs font-semibold ${
                      aiSkillCheck.exists
                        ? aiSkillCheck.hasReadyQuestions
                          ? "text-emerald-700"
                          : "text-amber-700"
                        : "text-[#0e2744]"
                    }`}
                  >
                    {aiSkillCheck.exactMatch
                      ? `"${aiSkillCheck.exactMatch.skill}" exists in DB (${aiSkillCheck.exactMatch.count} unused of ${aiSkillCheck.exactMatch.total ?? 0} total).`
                      : `"${aiSkillCheck.query}" is missing from DB — clicking Generate will create and save Q&As.`}
                  </p>
                  {aiSkillCheck.suggestions.length > 0 ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-semibold text-slate-500">
                        {aiSkillCheck.exactMatch ? "Similar existing skills:" : "Are you searching for this skill?"}
                      </span>
                      <div className="flex flex-wrap gap-1.5">
                        {aiSkillCheck.suggestions.map((item) => (
                          <button
                            key={item.skill}
                            type="button"
                            className="rounded-full border border-blue-200 bg-blue-50 px-2.5 py-1 text-xs font-semibold text-[#0e2744] hover:bg-[#0e2744] hover:text-white transition"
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
              {aiGenErr ? <p className={UI.errorBox}>{aiGenErr}</p> : null}
              {aiGenDone ? <p className={UI.successBox}>{aiGenDone}</p> : null}
            </form>
          </section>

          <section className={UI.card}>
            <header className={UI.cardHead}>
              <div>
                <h2 className={UI.cardTitle}>Recent AI generation jobs</h2>
                <p className={UI.cardSub}>Full status, provider, saved count, and detailed notes or error diagnostics.</p>
              </div>
              <button
                type="button"
                className={UI.btnSecondary}
                onClick={() => void getAiSettings().then(setAiSettings).catch(() => undefined)}
              >
                Refresh jobs
              </button>
            </header>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse">
                <thead>
                  <tr>
                    <th className={UI.th}>Skill</th>
                    <th className={UI.th}>Provider</th>
                    <th className={UI.th}>Status</th>
                    <th className={UI.th}>Saved</th>
                    <th className={UI.th}>Note / Error Details</th>
                  </tr>
                </thead>
                <tbody>
                  {(aiSettings?.recentJobs ?? []).map((job) => (
                    <tr key={job.jobId ?? `${job.skill}-${job.message}`} className="hover:bg-slate-50 transition">
                      <td className={`${UI.td} whitespace-nowrap`}>
                        <strong className="font-semibold text-[#0e2744]">{job.skill}</strong>
                      </td>
                      <td className={`${UI.td} ${UI.mono} whitespace-nowrap`}>{job.provider || "—"}</td>
                      <td className={UI.td}>
                        <span
                          className={pillClass(
                            job.status === "completed" ? "live" : job.status === "failed" ? "danger" : "warn",
                          )}
                        >
                          {job.status}
                        </span>
                      </td>
                      <td className={`${UI.td} whitespace-nowrap font-semibold tabular-nums`}>
                        {job.generatedCount ?? 0}
                      </td>
                      <td className={`${UI.td} max-w-2xl break-words text-sm text-slate-600`}>
                        {job.error || job.message}
                      </td>
                    </tr>
                  ))}
                  {(aiSettings?.recentJobs ?? []).length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-4 py-10 text-center text-sm text-slate-500">
                        No AI generation jobs run yet.
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      ) : null}

      {tab === "ai-keys" ? (
        <section className={UI.card}>
          <header className={UI.cardHead}>
            <div>
              <h2 className={UI.cardTitle}>AI Agent keys &amp; providers</h2>
              <p className={UI.cardSub}>
                Configure Antigravity, Groq, OpenAI, Gemini, or custom endpoints. Keys are stored safely in backend DB/env.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className={pillClass(aiSettings?.anyConfigured ? "live" : "warn")}>
                {aiSettings?.anyConfigured ? "AI Ready" : "No keys set"}
              </span>
              <button type="button" className={UI.btnSecondary} onClick={() => setTab("ai-generate")}>
                Open generator &amp; jobs →
              </button>
            </div>
          </header>
          <form
            className="grid min-w-0 gap-4 p-5"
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
            <div className="grid grid-cols-1 items-end gap-3.5 sm:grid-cols-2">
              <label className={UI.field}>
                <span className={UI.label}>Active provider mode</span>
                <select className={UI.select} value={aiProvider} onChange={(event) => setAiProvider(event.target.value)}>
                  <option value="auto">Auto (use first working key)</option>
                  <option value="antigravity">Antigravity</option>
                  <option value="groq">Groq</option>
                  <option value="openai">OpenAI</option>
                  <option value="gemini">Google Gemini</option>
                  <option value="custom">Custom OpenAI-compatible</option>
                </select>
              </label>
              <label className={UI.field}>
                <span className={UI.label}>Default Q&amp;As generated per missing skill</span>
                <input
                  type="number"
                  min={1}
                  max={50}
                  className={UI.input}
                  value={aiDefaultCount}
                  onChange={(event) => setAiDefaultCount(Number(event.target.value))}
                />
              </label>
            </div>

            {(aiSettings?.providers ?? []).map((prov) => (
              <div key={prov.id} className="grid gap-3 rounded-lg border border-slate-200 bg-slate-50 p-4">
                <div className="flex items-center justify-between gap-2">
                  <strong className="text-sm font-bold text-[#0e2744]">{prov.label}</strong>
                  <span className={pillClass(prov.configured ? "live" : "done")}>
                    {prov.configured ? `Configured (${prov.maskedKey})` : "Not set"}
                  </span>
                </div>
                <div className="grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] items-end gap-3">
                  <label className={UI.field}>
                    <span className={UI.label}>API key (leave blank to keep current)</span>
                    <input
                      type="password"
                      autoComplete="new-password"
                      className={UI.input}
                      placeholder={prov.configured ? `Saved (${prov.maskedKey})` : `Paste ${prov.label} key...`}
                      value={aiKeyDraft[prov.id] ?? ""}
                      onChange={(event) =>
                        setAiKeyDraft((prev) => ({ ...prev, [prov.id]: event.target.value }))
                      }
                    />
                  </label>
                  <label className={UI.field}>
                    <span className={UI.label}>Model</span>
                    <input
                      type="text"
                      className={UI.input}
                      placeholder={prov.model || "Model ID"}
                      value={aiModelDraft[prov.id] ?? prov.model}
                      onChange={(event) =>
                        setAiModelDraft((prev) => ({ ...prev, [prov.id]: event.target.value }))
                      }
                    />
                  </label>
                  {prov.id === "antigravity" || prov.id === "custom" ? (
                    <label className={UI.field}>
                      <span className={UI.label}>Base URL {prov.id === "antigravity" ? "(optional)" : "(required)"}</span>
                      <input
                        type="url"
                        className={UI.input}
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

            {aiSettingsErr ? <p className={UI.errorBox}>{aiSettingsErr}</p> : null}
            {aiSettingsMsg ? <p className={UI.successBox}>{aiSettingsMsg}</p> : null}
            <div className="pt-1">
              <button type="submit" className={UI.btnPrimary} disabled={aiSettingsBusy}>
                {aiSettingsBusy ? "Saving..." : "Save AI agent settings"}
              </button>
            </div>
          </form>
        </section>
      ) : null}

      {tab === "idchecks" ? <IdCheckQueue /> : null}

      {tab === "audit" ? (
        <section className={UI.card}>
          <header className={UI.cardHead}>
            <div>
              <h2 className={UI.cardTitle}>Immutable staff audit log</h2>
              <p className={UI.cardSub}>
                Records every login, question edit, invite creation, proctor action, and CSV export.
              </p>
            </div>
            <button
              type="button"
              className={UI.btnSecondary}
              onClick={() => void listAuditLogs().then(setAuditLogs).catch(() => undefined)}
            >
              Refresh log
            </button>
          </header>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <thead>
                <tr>
                  <th className={UI.th}>Time</th>
                  <th className={UI.th}>Actor</th>
                  <th className={UI.th}>Action</th>
                  <th className={UI.th}>Target</th>
                  <th className={UI.th}>Details</th>
                </tr>
              </thead>
              <tbody>
                {auditLogs.map((entry) => (
                  <tr key={entry.id} className="hover:bg-slate-50 transition">
                    <td className={`${UI.td} text-xs text-slate-500 whitespace-nowrap`}>{when(entry.createdAt)}</td>
                    <td className={UI.td}>
                      <span className={UI.kindPill}>{entry.actor}</span>
                    </td>
                    <td className={UI.td}>
                      <strong className="font-semibold text-[#0e2744]">{entry.action}</strong>
                    </td>
                    <td className={`${UI.td} ${UI.mono}`}>{entry.targetId || "—"}</td>
                    <td className={`${UI.td} text-xs text-slate-600`}>{entry.detail}</td>
                  </tr>
                ))}
                {auditLogs.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="px-4 py-10 text-center text-sm text-slate-500">
                      No audit entries recorded yet.
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </DashboardLayout>
  );
}
