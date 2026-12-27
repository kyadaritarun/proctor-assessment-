import type { BulkDraftQuestion } from "./bulkQuestions";
import { envString } from "./config";
import { desktopBridge } from "./desktop";
import type { ProfileId } from "./profiles";
import type { ExamQuestion } from "./questions";

const API_BASE = envString("VITE_API_BASE", "").replace(/\/+$/, "");

export function resolveApiUrl(
  path: string,
  configuredBase = API_BASE,
  isDesktop = Boolean(desktopBridge()),
  origin = typeof window !== "undefined" ? window.location.origin : "",
): string {
  // Packaged Electron serves dist/ over 127.0.0.1:<port> and proxies /api with HMAC desktop headers.
  if (isDesktop && /^https?:\/\/127\.0\.0\.1:\d+$/i.test(origin)) {
    return path;
  }
  return configuredBase ? `${configuredBase}${path}` : path;
}

function apiUrl(path: string): string {
  return resolveApiUrl(path);
}

export interface ServerEvent {
  id: string;
  signal: string;
  level: string;
  message: string;
  detail: string;
  at: number;
  wall: number;
  review: string | null;
  shot?: string | null;
}

export interface AttemptRecord {
  id: string;
  candidateName: string;
  profileId: string;
  skill?: string | null;
  idCheckId?: string | null;
  examTitle: string;
  durationMs: number;
  status: string;
  startedAt: string;
  submittedAt: string | null;
  correct: number | null;
  choiceCount: number | null;
  writtenScore?: number | null;
  writtenScores?: Record<string, number>;
  answeredCount?: number;
  wrongCount?: number;
  writtenCount?: number;
  flagCount: number;
  openFlagCount: number;
  leftCount: number;
  eventCount: number;
  trustScore: number;
  riskLevel: "low" | "medium" | "high";
  serverNow: string;
  deadlineAt: string;
  remainingMs: number;
  pausedByProctor?: boolean;
  pausedByHeartbeat?: boolean;
  extraMs?: number;
  liveFaceShot?: string | null;
  liveRoomShot?: string | null;
  liveScreenShot?: string | null;
  liveAt?: string | null;
  roomScanReady?: boolean;
  screenChunkCount?: number;
  encryptedShotsLocked?: boolean;
  proctorMessage?: string | null;
  proctorMessageAt?: string | null;
  terminatedReason?: string | null;
  candidateToken?: string | null;
  latestShot: string | null;
  answers: Record<string, string>;
  answerSheet?: AnswerSheetItem[];
  events: ServerEvent[];
}

export interface AnswerSheetItem {
  number: number;
  questionId: string;
  skill: string;
  kind: "choice" | "written";
  prompt: string;
  selectedId: string | null;
  selectedText: string;
  correctId: string | null;
  correctText: string;
  result: "correct" | "wrong" | "unanswered" | "written";
  writtenScore?: number | null;
}

export interface StaffQuestion extends ExamQuestion {
  skill: string;
  position: number;
  answer: string | null;
  assignedTo?: string | null;
  assignedAttemptId?: string | null;
  assignedAt?: string | null;
}

export interface HealthSkill {
  skill: string;
  count: number;
  total?: number;
}

export interface HealthStatus {
  ok: boolean;
  appUrl?: string;
  snapshotDays: number;
  requireInvite: boolean;
  requireDesktop?: boolean;
  requireIdCheck?: boolean;
  strictOnboarding?: boolean;
  questionCount: number;
  totalQuestionCount?: number;
  questionsPerSitting?: number;
  aiConfigured?: boolean;
  aiDefaultCount?: number;
  skills?: HealthSkill[];
}

export interface AiJobStatus {
  jobId: string | null;
  skill: string;
  status: "ready" | "processing" | "completed" | "failed";
  provider?: string | null;
  model?: string | null;
  requestedCount?: number;
  generatedCount?: number;
  availableCount: number;
  message: string;
  error?: string | null;
}

export interface AiProviderStatus {
  id: "antigravity" | "groq" | "openai" | "gemini" | "custom";
  label: string;
  configured: boolean;
  maskedKey: string;
  model: string;
  baseUrl: string;
}

export interface AiSettingsResponse {
  preferredProvider: string;
  defaultCount: number;
  anyConfigured: boolean;
  providers: AiProviderStatus[];
  recentJobs?: AiJobStatus[];
}

export interface InviteVerifyOut {
  valid: boolean;
  code: string;
  inviteToken?: string;
  inviteUrl?: string;
  candidateName: string | null;
  profileId: ProfileId;
  skill?: string | null;
  questionCount?: number | null;
  hasRefShot: boolean;
  refShot: string | null;
}

export interface BulkInviteItemInput {
  candidateName?: string;
  profileId?: string;
  skill?: string;
  questionCount?: number;
  maxUses?: number;
  expiresHours?: number;
}

export interface BulkInvitesResponse {
  created: number;
  invites: InviteRecord[];
}

export interface InviteRecord {
  code: string;
  inviteToken?: string;
  inviteUrl?: string;
  candidateName: string | null;
  profileId: string;
  skill?: string | null;
  questionCount?: number | null;
  hasRefShot: boolean;
  maxUses: number;
  usedCount: number;
  revoked?: boolean;
  createdAt?: string;
  expiresAt: string | null;
}

export interface AuditRecord {
  id: string;
  actor: string;
  action: string;
  targetId: string;
  detail: string;
  createdAt: string;
}

export type StaffPortal = "admin" | "proctor";

const ADMIN_TOKEN_KEY = "pa-admin-token";
const PROCTOR_TOKEN_KEY = "pa-proctor-token";
const CANDIDATE_TOKEN_KEY = "pa-candidate-token";

function tokenKeyFor(portal?: StaffPortal): string {
  const active: StaffPortal =
    portal ?? (typeof window !== "undefined" && window.location.hash.startsWith("#/proctor") ? "proctor" : "admin");
  return active === "proctor" ? PROCTOR_TOKEN_KEY : ADMIN_TOKEN_KEY;
}

export function staffTokenValue(portal?: StaffPortal): string {
  return sessionStorage.getItem(tokenKeyFor(portal)) ?? "";
}

export function setStaffToken(token: string, portal?: StaffPortal): void {
  const key = tokenKeyFor(portal);
  if (token) sessionStorage.setItem(key, token);
  else sessionStorage.removeItem(key);
  window.dispatchEvent(new Event("pa-auth"));
}

export function candidateTokenValue(): string {
  return sessionStorage.getItem(CANDIDATE_TOKEN_KEY) ?? "";
}

export function setCandidateToken(token: string): void {
  if (token) sessionStorage.setItem(CANDIDATE_TOKEN_KEY, token);
  else sessionStorage.removeItem(CANDIDATE_TOKEN_KEY);
}

export class StaffAuthError extends Error {
  constructor() {
    super("Staff sign-in required");
  }
}

async function readErrorMessage(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: string };
    if (payload.detail) return payload.detail;
  } catch {
    // Ignore non-JSON error body.
  }
  return `Server returned ${response.status}`;
}

async function request<T>(
  path: string,
  init?: RequestInit & { candidate?: boolean; portal?: StaffPortal },
): Promise<T> {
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
  return response.json() as Promise<T>;
}

export function checkServer(): Promise<HealthStatus> {
  return request("/api/health");
}

export function login(password: string, portal?: StaffPortal): Promise<{ token: string; role?: string }> {
  return request("/api/auth/login", { method: "POST", body: JSON.stringify({ password, portal }) });
}

export function verifyInvite(code: string): Promise<InviteVerifyOut> {
  return request("/api/invites/verify", { method: "POST", body: JSON.stringify({ code }) });
}

export function listInvites(): Promise<InviteRecord[]> {
  return request("/api/admin/invites");
}

export function createInvite(body: {
  candidateName?: string;
  profileId: string;
  skill?: string;
  questionCount?: number;
  refShot?: string;
  maxUses: number;
  expiresHours: number;
}): Promise<InviteRecord> {
  return request("/api/admin/invites", { method: "POST", body: JSON.stringify(body) });
}

export function createInvitesBulk(body: {
  count?: number;
  prefix?: string;
  profileId: string;
  skill?: string;
  questionCount?: number;
  maxUses: number;
  expiresHours: number;
  items?: BulkInviteItemInput[];
}): Promise<BulkInvitesResponse> {
  return request("/api/admin/invites/bulk", { method: "POST", body: JSON.stringify(body) });
}

export function revokeInvite(code: string): Promise<{ code: string; revoked: boolean }> {
  return request(`/api/admin/invites/${encodeURIComponent(code)}/revoke`, { method: "POST" });
}

export function getAdminSettings(): Promise<{ questionsPerSitting: number }> {
  return request("/api/admin/settings");
}

export function updateAdminSettings(questionsPerSitting: number): Promise<{ questionsPerSitting: number }> {
  return request("/api/admin/settings", { method: "PUT", body: JSON.stringify({ questionsPerSitting }) });
}

export function releaseAssignedQuestions(body: {
  skill?: string;
  questionId?: string;
}): Promise<{ released: number; questions: StaffQuestion[] }> {
  return request("/api/admin/questions/release", { method: "POST", body: JSON.stringify(body) });
}

export function prepareSkill(skill: string, needed = 1, inviteCode?: string): Promise<AiJobStatus> {
  return request("/api/skills/prepare", {
    method: "POST",
    body: JSON.stringify({ skill, needed, ...(inviteCode ? { inviteCode } : {}) }),
  });
}

export function getSkillJob(jobId: string): Promise<AiJobStatus> {
  return request(`/api/skills/jobs/${encodeURIComponent(jobId)}`);
}

export function subscribeSkillJob(
  jobId: string,
  onUpdate: (job: AiJobStatus) => void,
): () => void {
  let closed = false;
  let timer: number | undefined;
  let source: EventSource | undefined;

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
          const next = JSON.parse(event.data) as AiJobStatus;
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

export function getAiSettings(): Promise<AiSettingsResponse> {
  return request("/api/admin/ai-settings");
}

export function updateAiSettings(body: {
  preferredProvider: string;
  defaultCount: number;
  antigravityApiKey?: string;
  antigravityBaseUrl?: string;
  antigravityModel?: string;
  groqApiKey?: string;
  groqModel?: string;
  openaiApiKey?: string;
  openaiBaseUrl?: string;
  openaiModel?: string;
  geminiApiKey?: string;
  geminiModel?: string;
  customApiKey?: string;
  customBaseUrl?: string;
  customModel?: string;
}): Promise<AiSettingsResponse> {
  return request("/api/admin/ai-settings", { method: "PUT", body: JSON.stringify(body) });
}

export function adminGenerateQuestions(body: {
  skill: string;
  count: number;
  provider?: string;
}): Promise<AiJobStatus> {
  return request("/api/admin/questions/ai-generate", { method: "POST", body: JSON.stringify(body) });
}

export function listAuditLogs(): Promise<AuditRecord[]> {
  return request("/api/admin/audit");
}

export function listStaffQuestions(skill?: string): Promise<StaffQuestion[]> {
  const qs = skill && skill !== "All" ? `?skill=${encodeURIComponent(skill)}` : "";
  return request(`/api/admin/questions${qs}`);
}

export function saveQuestion(question: StaffQuestion, creating: boolean): Promise<StaffQuestion> {
  const path = creating ? "/api/admin/questions" : `/api/admin/questions/${question.id}`;
  return request(path, { method: creating ? "POST" : "PUT", body: JSON.stringify(question) });
}

export function deleteQuestion(questionId: string): Promise<{ deleted: string }> {
  return request(`/api/admin/questions/${questionId}`, { method: "DELETE" });
}

export interface BulkUploadResponse {
  skill: string;
  uploaded: number;
  created: number;
  updated: number;
  questions: StaffQuestion[];
}

export function bulkUploadQuestions(body: {
  skill: string;
  replaceSkill?: boolean;
  items: BulkDraftQuestion[];
}): Promise<BulkUploadResponse> {
  return request("/api/admin/questions/bulk", { method: "POST", body: JSON.stringify(body) });
}

export function attestOnboarding(body: {
  candidateName: string;
  profileId: string;
  inviteCode?: string;
  skill?: string;
  idCheckId?: string;
  checkToken?: string;
  roomSessionId?: string;
  roomToken?: string;
  faceMatched: boolean;
}): Promise<{ onboardingToken: string; expiresInSec: number }> {
  return request("/api/onboarding/attest", { method: "POST", body: JSON.stringify(body) });
}

export function createAttempt(body: {
  candidateName: string;
  profileId: string;
  skill?: string;
  examTitle: string;
  durationMs: number;
  inviteCode?: string;
  idCheckId?: string;
  roomSessionId?: string;
  onboardingToken?: string;
}): Promise<AttemptRecord> {
  return request("/api/attempts", { method: "POST", body: JSON.stringify(body) });
}

export function attemptQuestions(attemptId: string): Promise<ExamQuestion[]> {
  return request(`/api/attempts/${attemptId}/questions`, { candidate: true });
}

export function getAttempt(attemptId: string, proctor = false): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}`, { candidate: !proctor, portal: proctor ? "proctor" : undefined });
}

export function heartbeatAttempt(attemptId: string): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/heartbeat`, { method: "POST", candidate: true });
}

export function createIdCheck(body: { candidateName: string; inviteCode?: string; idShot: string }): Promise<{
  id: string;
  status: string;
  checkToken?: string;
  documentType?: string;
  message?: string;
}> {
  return request("/api/id-checks", { method: "POST", body: JSON.stringify(body) });
}

export function getIdCheck(
  checkId: string,
  checkToken?: string,
): Promise<{
  id: string;
  status: string;
  candidateName: string;
  documentType?: string | null;
  message?: string | null;
}> {
  return request(`/api/id-checks/${checkId}`, checkToken ? { headers: { "X-Check-Token": checkToken } } : {});
}

export interface IdCheckRecord {
  id: string;
  candidateName: string;
  inviteCode: string | null;
  status: string;
  createdAt: string;
  reviewedAt: string | null;
  documentType?: string | null;
  message?: string | null;
  idShot: string | null;
  attemptId?: string | null;
  attemptStatus?: string | null;
  attemptSkill?: string | null;
  attemptProfile?: string | null;
  attemptStartedAt?: string | null;
}

export function listIdChecks(): Promise<IdCheckRecord[]> {
  return request("/api/staff/id-checks");
}

export function reviewIdCheck(checkId: string, status: "approved" | "rejected"): Promise<{ id: string; status: string }> {
  return request(`/api/staff/id-checks/${checkId}/review`, { method: "POST", body: JSON.stringify({ status }) });
}

export function createRoomSession(): Promise<{ id: string; token: string }> {
  return request("/api/room-sessions", { method: "POST" });
}

export function getRoomSession(
  sessionId: string,
  roomToken?: string,
  brief = false,
): Promise<{ id: string; live: boolean; shot: string | null }> {
  const suffix = brief ? "?brief=1" : "";
  return request(
    `/api/room-sessions/${sessionId}${suffix}`,
    roomToken ? { headers: { "X-Room-Token": roomToken } } : {},
  );
}

export function postRoomFrame(sessionId: string, token: string, shot: string): Promise<{ ok: boolean }> {
  return request(`/api/room-sessions/${sessionId}/frame`, {
    method: "POST",
    body: JSON.stringify({ shot }),
    headers: { "X-Room-Token": token },
  });
}

export function postLiveView(
  attemptId: string,
  body: { faceShot?: string; roomShot?: string; screenShot?: string },
): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/live`, { method: "POST", body: JSON.stringify(body), candidate: true });
}

async function postBinary(path: string, blob: Blob): Promise<void> {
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

export function postScreenChunk(attemptId: string, blob: Blob): Promise<void> {
  return postBinary(`/api/attempts/${attemptId}/screen`, blob);
}

export function postRoomScan(attemptId: string, blob: Blob): Promise<void> {
  return postBinary(`/api/attempts/${attemptId}/room-scan`, blob);
}

export function saveAnswers(attemptId: string, answers: Record<string, string>): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/answers`, { method: "PUT", body: JSON.stringify({ answers }), candidate: true });
}

export function postEvent(
  attemptId: string,
  event: { id: string; signal: string; level: string; message: string; detail: string; at: number; wall: number; shot?: string },
): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/events`, { method: "POST", body: JSON.stringify(event), candidate: true });
}

export function reviewEvent(attemptId: string, eventId: string, status: "reviewed" | "dismissed"): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/events/${eventId}/review`, {
    method: "POST",
    body: JSON.stringify({ status }),
    portal: "proctor",
  });
}

export function proctorCommand(
  attemptId: string,
  body: { action: "warn" | "pause" | "resume" | "extend" | "terminate"; message?: string; minutes?: number },
): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/command`, {
    method: "POST",
    body: JSON.stringify(body),
    portal: "proctor",
  });
}

export function gradeAttempt(attemptId: string, writtenScores: Record<string, number>): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/grade`, {
    method: "POST",
    body: JSON.stringify({ writtenScores }),
    portal: "proctor",
  });
}

export function submitAttempt(attemptId: string, answers: Record<string, string>): Promise<AttemptRecord> {
  return request(`/api/attempts/${attemptId}/submit`, { method: "POST", body: JSON.stringify({ answers }), candidate: true });
}

export function listAttempts(): Promise<AttemptRecord[]> {
  return request("/api/attempts", { portal: "proctor" });
}

export interface AdminCandidate {
  name: string;
  sittings: number;
  submitted: number;
  inProgress: number;
  lastAttemptId: string;
  lastExam: string;
  lastStatus: string;
  lastResult: string | null;
  lastStartedAt: string;
}

export interface AdminSummary {
  users: number;
  usersSubmitted: number;
  sittings: number;
  submittedSittings: number;
  inProgressSittings: number;
  candidates: AdminCandidate[];
}

export function adminSummary(): Promise<AdminSummary> {
  return request("/api/admin/summary");
}

export async function downloadCsv(path: string, filename: string, portal?: StaffPortal): Promise<void> {
  const token = staffTokenValue(portal);
  const response = await fetch(apiUrl(path), { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (response.status === 401) {
    setStaffToken("", portal);
    throw new StaffAuthError();
  }
  if (!response.ok) throw new Error(`Server returned ${response.status}`);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export async function fetchProctorMediaUrl(path: string): Promise<string> {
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
