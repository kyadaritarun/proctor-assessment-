import { envString } from "./config";
import { desktopBridge } from "../media-and-lockdown/desktop";

const API_BASE = envString("VITE_API_BASE", "").replace(/\/+$/, "");

export function resolveApiUrl(
  path,
  configuredBase = API_BASE,
  isDesktop = Boolean(desktopBridge()),
  origin = typeof window !== "undefined" ? window.location.origin : "",
) {
  // Packaged Electron serves dist/ over 127.0.0.1:<port> and proxies /api with HMAC desktop headers.
  if (isDesktop && /^https?:\/\/127\.0\.0\.1:\d+$/i.test(origin)) {
    return path;
  }
  return configuredBase ? `${configuredBase}${path}` : path;
}

function apiUrl(path) {
  return resolveApiUrl(path);
}

const ADMIN_TOKEN_KEY = "pa-admin-token";
const PROCTOR_TOKEN_KEY = "pa-proctor-token";
const CANDIDATE_TOKEN_KEY = "pa-candidate-token";

function tokenKeyFor(portal) {
  const active =
    portal ?? (typeof window !== "undefined" && window.location.hash.startsWith("#/proctor") ? "proctor" : "admin");
  return active === "proctor" ? PROCTOR_TOKEN_KEY : ADMIN_TOKEN_KEY;
}

export function staffTokenValue(portal) {
  return sessionStorage.getItem(tokenKeyFor(portal)) ?? "";
}

export function setStaffToken(token, portal) {
  const key = tokenKeyFor(portal);
  if (token) sessionStorage.setItem(key, token);
  else sessionStorage.removeItem(key);
  window.dispatchEvent(new Event("pa-auth"));
}

export function candidateTokenValue() {
  return sessionStorage.getItem(CANDIDATE_TOKEN_KEY) ?? "";
}

export function setCandidateToken(token) {
  if (token) sessionStorage.setItem(CANDIDATE_TOKEN_KEY, token);
  else sessionStorage.removeItem(CANDIDATE_TOKEN_KEY);
}

export class StaffAuthError extends Error {
  constructor() {
    super("Staff sign-in required");
  }
}

async function readErrorMessage(response) {
  try {
    const payload = (await response.json());
    if (payload.detail) return payload.detail;
  } catch {
    // Ignore non-JSON error body.
  }
  return `Server returned ${response.status}`;
}

async function request(
  path,
  init,
) {
  const portal = init?.portal;
  const staffToken = staffTokenValue(portal);
  const candToken = candidateTokenValue();
  const isCandidate = Boolean(init?.candidate);
  const response = await fetch(apiUrl(path), {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(desktopBridge() ? { "X-Proctor-Client": "desktop/app" } : {}),
      ...(!isCandidate && staffToken ? { Authorization: `Bearer ${staffToken}` } : {}),
      ...(isCandidate && candToken ? { "X-Candidate-Token": candToken } : {}),
      ...(init?.headers ?? {}),
    },
  });
  if ((response.status === 401 || response.status === 403) && !isCandidate) {
    if (response.status === 401) setStaffToken("", portal);
    throw new StaffAuthError();
  }
  if (!response.ok) {
    throw new Error(await readErrorMessage(response));
  }
  return response.json();
}

export function checkServer() {
  return request("/api/health");
}

export function login(password, portal) {
  return request("/api/auth/login", { method: "POST", body: JSON.stringify({ password, portal }) });
}

export function verifyInvite(code) {
  return request("/api/invites/verify", { method: "POST", body: JSON.stringify({ code }) });
}

export function listInvites() {
  return request("/api/admin/invites");
}

export function createInvite(body) {
  return request("/api/admin/invites", { method: "POST", body: JSON.stringify(body) });
}

export function createInvitesBulk(body) {
  return request("/api/admin/invites/bulk", { method: "POST", body: JSON.stringify(body) });
}

export function revokeInvite(code) {
  return request(`/api/admin/invites/${encodeURIComponent(code)}/revoke`, { method: "POST" });
}

export function getAdminSettings() {
  return request("/api/admin/settings");
}

export function updateAdminSettings(settingsOrCount) {
  const payload =
    typeof settingsOrCount === "number"
      ? { questionsPerSitting: settingsOrCount }
      : {
          ...(settingsOrCount?.questionsPerSitting !== undefined
            ? { questionsPerSitting: settingsOrCount.questionsPerSitting }
            : {}),
          ...(settingsOrCount?.passScorePercent !== undefined
            ? { passScorePercent: settingsOrCount.passScorePercent }
            : {}),
          ...(settingsOrCount?.minTrustScore !== undefined
            ? { minTrustScore: settingsOrCount.minTrustScore }
            : {}),
        };
  return request("/api/admin/settings", { method: "PUT", body: JSON.stringify(payload) });
}

export function getEmailSettings() {
  return request("/api/admin/email-settings", {}, undefined, "admin");
}

export function updateEmailSettings(body) {
  return request("/api/admin/email-settings", { method: "PUT", body: JSON.stringify(body) }, undefined, "admin");
}

export function sendInviteEmails(body) {
  return request("/api/admin/invites/send", { method: "POST", body: JSON.stringify(body) }, undefined, "admin");
}

export function releaseAssignedQuestions(body) {
  return request("/api/admin/questions/release", { method: "POST", body: JSON.stringify(body) });
}

export function prepareSkill(skill, needed = 1, inviteCode) {
  return request("/api/skills/prepare", {
    method: "POST",
    body: JSON.stringify({ skill, needed, ...(inviteCode ? { inviteCode } : {}) }),
  });
}

export function getSkillJob(jobId) {
  return request(`/api/skills/jobs/${encodeURIComponent(jobId)}`);
}

export function subscribeSkillJob(
  jobId,
  onUpdate,
) {
  let closed = false;
  let timer;
  let source;

  const stop = () => {
    closed = true;
    if (source) {
      source.close();
      source = undefined;
    }
    if (timer !== undefined) {
      window.clearInterval(timer);
      timer = undefined;
    }
  };

  const startFallbackPoll = () => {
    if (closed || timer !== undefined) return;
    const poll = () => {
      void getSkillJob(jobId)
        .then((next) => {
          if (closed) return;
          onUpdate(next);
          if (next.status !== "processing") {
            stop();
          }
        })
        .catch(() => undefined);
    };
    poll();
    timer = window.setInterval(poll, 2500);
  };

  if (typeof EventSource !== "undefined") {
    try {
      source = new EventSource(apiUrl(`/api/skills/jobs/${encodeURIComponent(jobId)}/stream`));
      source.onmessage = (event) => {
        if (closed) return;
        try {
          const next = JSON.parse(event.data);
          onUpdate(next);
          if (next.status !== "processing") {
            stop();
          }
        } catch {
          // Ignore malformed event frames.
        }
      };
      source.onerror = () => {
        if (source) {
          source.close();
          source = undefined;
        }
        startFallbackPoll();
      };
      return stop;
    } catch {
      // Fall back to HTTP polling when EventSource cannot open.
    }
  }

  startFallbackPoll();
  return stop;
}

export function getAiSettings() {
  return request("/api/admin/ai-settings");
}

export function updateAiSettings(body) {
  return request("/api/admin/ai-settings", { method: "PUT", body: JSON.stringify(body) });
}

export function adminGenerateQuestions(body) {
  return request("/api/admin/questions/ai-generate", { method: "POST", body: JSON.stringify(body) });
}

export function listAuditLogs() {
  return request("/api/admin/audit");
}

export function listStaffQuestions(skill) {
  const qs = skill && skill !== "All" ? `?skill=${encodeURIComponent(skill)}` : "";
  return request(`/api/admin/questions${qs}`);
}

export function saveQuestion(question, creating) {
  const path = creating ? "/api/admin/questions" : `/api/admin/questions/${question.id}`;
  return request(path, { method: creating ? "POST" : "PUT", body: JSON.stringify(question) });
}

export function deleteQuestion(questionId) {
  return request(`/api/admin/questions/${questionId}`, { method: "DELETE" });
}

export function bulkUploadQuestions(body) {
  return request("/api/admin/questions/bulk", { method: "POST", body: JSON.stringify(body) });
}

export function attestOnboarding(body) {
  return request("/api/onboarding/attest", { method: "POST", body: JSON.stringify(body) });
}

export function createAttempt(body) {
  return request("/api/attempts", { method: "POST", body: JSON.stringify(body) });
}

export function attemptQuestions(attemptId) {
  return request(`/api/attempts/${attemptId}/questions`, { candidate: true });
}

export function getAttempt(attemptId, proctor = false) {
  return request(`/api/attempts/${attemptId}`, { candidate: !proctor, portal: proctor ? "proctor" : undefined });
}

export function heartbeatAttempt(attemptId) {
  return request(`/api/attempts/${attemptId}/heartbeat`, { method: "POST", candidate: true });
}

export function createIdCheck(body) {
  return request("/api/id-checks", { method: "POST", body: JSON.stringify(body) });
}

export function getIdCheck(
  checkId,
  checkToken,
) {
  return request(`/api/id-checks/${checkId}`, checkToken ? { headers: { "X-Check-Token": checkToken } } : {});
}

export function listIdChecks() {
  return request("/api/staff/id-checks");
}

export function reviewIdCheck(checkId, status) {
  return request(`/api/staff/id-checks/${checkId}/review`, { method: "POST", body: JSON.stringify({ status }) });
}

export function createRoomSession() {
  return request("/api/room-sessions", { method: "POST" });
}

export function getRoomSession(
  sessionId,
  roomToken,
  brief = false,
) {
  const suffix = brief ? "?brief=1" : "";
  return request(
    `/api/room-sessions/${sessionId}${suffix}`,
    roomToken ? { headers: { "X-Room-Token": roomToken } } : {},
  );
}

export function postRoomFrame(sessionId, token, shot) {
  return request(`/api/room-sessions/${sessionId}/frame`, {
    method: "POST",
    body: JSON.stringify({ shot }),
    headers: { "X-Room-Token": token },
  });
}

export function postLiveView(
  attemptId,
  body,
) {
  return request(`/api/attempts/${attemptId}/live`, { method: "POST", body: JSON.stringify(body), candidate: true });
}

async function postBinary(path, blob) {
  const candToken = candidateTokenValue();
  const response = await fetch(apiUrl(path), {
    method: "POST",
    headers: {
      "Content-Type": "application/octet-stream",
      ...(desktopBridge() ? { "X-Proctor-Client": "desktop/app" } : {}),
      ...(candToken ? { "X-Candidate-Token": candToken } : {}),
    },
    body: blob,
  });
  if (!response.ok) throw new Error(await readErrorMessage(response));
}

export function postScreenChunk(attemptId, blob) {
  return postBinary(`/api/attempts/${attemptId}/screen`, blob);
}

export function postRoomScan(attemptId, blob) {
  return postBinary(`/api/attempts/${attemptId}/room-scan`, blob);
}

export function saveAnswers(attemptId, answers) {
  return request(`/api/attempts/${attemptId}/answers`, { method: "PUT", body: JSON.stringify({ answers }), candidate: true });
}

export function postEvent(
  attemptId,
  event,
) {
  return request(`/api/attempts/${attemptId}/events`, { method: "POST", body: JSON.stringify(event), candidate: true });
}

export function reviewEvent(attemptId, eventId, status) {
  return request(`/api/attempts/${attemptId}/events/${eventId}/review`, {
    method: "POST",
    body: JSON.stringify({ status }),
    portal: "proctor",
  });
}

export function proctorCommand(
  attemptId,
  body,
) {
  return request(`/api/attempts/${attemptId}/command`, {
    method: "POST",
    body: JSON.stringify(body),
    portal: "proctor",
  });
}

export function gradeAttempt(attemptId, writtenScores) {
  return request(`/api/attempts/${attemptId}/grade`, {
    method: "POST",
    body: JSON.stringify({ writtenScores }),
    portal: "proctor",
  });
}

export function submitAttempt(attemptId, answers) {
  return request(`/api/attempts/${attemptId}/submit`, { method: "POST", body: JSON.stringify({ answers }), candidate: true });
}

export function listAttempts() {
  return request("/api/attempts", { portal: "proctor" });
}

export function adminSummary() {
  return request("/api/admin/summary");
}

export async function downloadAuthFile(path, filename, portal) {
  const token = staffTokenValue(portal);
  const response = await fetch(apiUrl(path), { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (response.status === 401) {
    setStaffToken("", portal);
    throw new StaffAuthError();
  }
  if (!response.ok) {
    let detail = `Server returned ${response.status}`;
    try {
      const payload = await response.json();
      if (payload?.detail) detail = String(payload.detail);
    } catch {
      // Ignore non-JSON error bodies.
    }
    throw new Error(detail);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export function downloadCsv(path, filename, portal) {
  return downloadAuthFile(path, filename, portal);
}

export function downloadPdf(path, filename, portal) {
  return downloadAuthFile(path, filename, portal);
}

export function downloadInviteCalendar(code) {
  const clean = encodeURIComponent(String(code || "").trim().toUpperCase());
  return downloadAuthFile(`/api/admin/invites/${clean}/calendar.ics`, `${code}-invite.ics`, "admin");
}

export function downloadAttemptScorecardPdf(attemptId) {
  return downloadPdf(
    `/api/attempts/${encodeURIComponent(attemptId)}/scorecard.pdf`,
    `${attemptId}-scorecard.pdf`,
    "proctor",
  );
}

export async function fetchProctorMediaUrl(path) {
  const token = staffTokenValue("proctor");
  const response = await fetch(apiUrl(path), { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (response.status === 401) {
    setStaffToken("", "proctor");
    throw new StaffAuthError();
  }
  if (!response.ok) throw new Error(`Recording not available (${response.status})`);
  const blob = await response.blob();
  return URL.createObjectURL(blob);
}
