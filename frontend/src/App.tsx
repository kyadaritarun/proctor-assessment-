import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { playAlertChime } from "./alertTone";
import {
  attemptQuestions,
  attestOnboarding,
  checkServer,
  createAttempt,
  getAttempt,
  heartbeatAttempt,
  getRoomSession,
  postEvent,
  postLiveView,
  postRoomScan,
  postScreenChunk,
  prepareSkill,
  saveAnswers,
  setCandidateToken,
  submitAttempt,
  subscribeSkillJob,
  verifyInvite,
  type AiJobStatus,
  type AttemptRecord,
  type HealthSkill,
  type InviteVerifyOut,
} from "./api";
import { envNumber, envProfile, envString } from "./config";
import {
  bindExamPageGuards,
  blockedShortcutLabel,
  devtoolsLikely,
  enterBrowserExamLock,
  leaveBrowserExamLock,
  requestDisplayCount,
} from "./browserLock";
import { desktopBridge, type DesktopEnvironment } from "./desktop";
import { isLookingAway } from "./engine";
import { AdminPanel } from "./AdminPanel";
import { captureLiveFace, compareFaceEmbeddings, loadFaceModels, type ExtractedFace } from "./faceVerify";
import { evaluateIntegrity, type IntegrityEvent } from "./integrity";
import { ProctorConsole } from "./ProctorConsole";
import { profileById, type ProfileId } from "./profiles";
import { EXAM_TITLE, type ExamQuestion } from "./questions";
import { analyzeSkillInput } from "./skillMatch";
import { StaffGate } from "./StaffGate";
import { EventSyncQueue, type QueuedEvent } from "./syncQueue";
import { useMonitor } from "./useMonitor";
import { VerifyStep, type VerifiedIdentity } from "./VerifyStep";
import { IdCheckStep } from "./IdCheckStep";
import { RoomCamera } from "./RoomCamera";
import { RoomStep, type RoomReady } from "./RoomStep";
import { ENTIRE_SCREEN_MESSAGE, openScreen, recordStream, snapVideo } from "./sessionMedia";
import { pillClass, UI } from "./ui";

type Phase = "start" | "idcheck" | "check" | "rules" | "verify" | "room" | "exam" | "done";
type IdentityState = "verified" | "mismatch" | "unverified";

const ATTEMPT_KEY = "pa-attempt-id";
const DEFAULT_PROFILE = envProfile("VITE_EXAM_PROFILE", "hiring");
const CHECK_MS = envNumber("VITE_DEVICE_CHECK_MS", 3 * 60 * 1000);
const ID_RECHECK_MS = envNumber("VITE_ID_RECHECK_MS", 25 * 1000);
const BG_SCAN_MS = envNumber("VITE_BG_SCAN_MS", 6 * 1000);

function snapVideoFrame(video: HTMLVideoElement | null): string | undefined {
  if (!video || video.readyState < 2 || video.videoWidth === 0) return undefined;
  const canvas = document.createElement("canvas");
  canvas.width = 320;
  canvas.height = 240;
  const ctx = canvas.getContext("2d");
  if (!ctx) return undefined;
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", 0.68);
}

function screenIssue(): string | null {
  const extScreen = window.screen as Screen & { isExtended?: boolean };
  if (extScreen.isExtended === true) return "Multiple displays detected. Disconnect secondary displays during the exam.";
  if (!document.fullscreenElement) {
    const narrow = window.innerWidth < window.screen.availWidth * 0.78;
    const short = window.innerHeight < window.screen.availHeight * 0.75;
    if (narrow || short) return "Split-screen or reduced window detected. Keep the exam window maximized.";
  }
  return null;
}

function formatMs(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function normalizeInviteInput(raw: string): string {
  const clean = raw.trim();
  if (!clean) return "";
  return clean.startsWith("INV1.") ? clean : clean.toUpperCase();
}

function readInviteFromUrl(): string {
  try {
    const searchParams = new URLSearchParams(window.location.search);
    const fromSearch = searchParams.get("invite");
    if (fromSearch) return fromSearch.trim();
    const hash = window.location.hash;
    const qIdx = hash.indexOf("?");
    if (qIdx >= 0) {
      const hashParams = new URLSearchParams(hash.slice(qIdx));
      const fromHash = hashParams.get("invite");
      if (fromHash) return fromHash.trim();
    }
  } catch {
    // Ignore malformed query params.
  }
  return "";
}

function useHash(): string {
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const onChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return hash;
}

export function App() {
  const hash = useHash();
  if (hash === "#/proctor" || hash.startsWith("#/proctor?") || hash.startsWith("#/proctor/")) {
    return (
      <StaffGate title="Proctor console" portal="proctor">
        <ProctorConsole />
      </StaffGate>
    );
  }
  if (hash === "#/admin" || hash.startsWith("#/admin?") || hash.startsWith("#/admin/")) {
    return (
      <StaffGate title="Admin panel" portal="admin">
        <AdminPanel />
      </StaffGate>
    );
  }
  if (hash.startsWith("#/room")) {
    return <RoomCamera />;
  }
  return <CandidateRoom />;
}

function CandidateRoom() {
  const [phase, setPhase] = useState<Phase>("start");
  const [name, setName] = useState("");
  const [inviteCode, setInviteCode] = useState("");
  const [inviteLockedFromUrl, setInviteLockedFromUrl] = useState(false);
  const [inviteInfo, setInviteInfo] = useState<InviteVerifyOut | null>(null);
  const [inviteError, setInviteError] = useState("");
  const [requireInvite, setRequireInvite] = useState(false);
  const [requireDesktop, setRequireDesktop] = useState(false);
  const [publicAppUrl, setPublicAppUrl] = useState(() => envString("VITE_APP_URL", ""));
  const [browserDisplays, setBrowserDisplays] = useState(1);
  const [screenShareNonce, setScreenShareNonce] = useState(0);
  const [requireIdCheck, setRequireIdCheck] = useState(true);
  const [idCheckId, setIdCheckId] = useState("");
  const [idCheckToken, setIdCheckToken] = useState("");
  const [roomReady, setRoomReady] = useState<RoomReady | null>(null);
  const [screenLost, setScreenLost] = useState(false);
  const [screenShareError, setScreenShareError] = useState("");
  const [roomLost, setRoomLost] = useState(false);
  const [roomShot, setRoomShot] = useState("");
  const [questionCount, setQuestionCount] = useState(0);
  const [totalQuestionCount, setTotalQuestionCount] = useState(0);
  const [aiConfigured, setAiConfigured] = useState(false);
  const [availableSkills, setAvailableSkills] = useState<HealthSkill[]>([]);
  const [selectedSkill, setSelectedSkill] = useState("");
  const [customSkillMode, setCustomSkillMode] = useState(false);
  const skillAnalysis = useMemo(
    () => analyzeSkillInput(selectedSkill, availableSkills),
    [selectedSkill, availableSkills],
  );
  const [aiJob, setAiJob] = useState<AiJobStatus | null>(null);
  const [aiTargetStep, setAiTargetStep] = useState<"check" | "exam" | null>(null);
  const [aiReadyNote, setAiReadyNote] = useState("");
  const [profileId, setProfileId] = useState<ProfileId>(DEFAULT_PROFILE);
  const [consent, setConsent] = useState(false);
  const [index, setIndex] = useState(0);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [onBreak, setOnBreak] = useState(false);
  const [fullscreenArmed, setFullscreenArmed] = useState(false);
  const [remaining, setRemaining] = useState(profileById(DEFAULT_PROFILE).durationMs);
  const [attemptId, setAttemptId] = useState("");
  const [receipt, setReceipt] = useState<AttemptRecord | null>(null);
  const [serverOk, setServerOk] = useState<boolean | null>(null);
  const [snapshotDays, setSnapshotDays] = useState(30);
  const [startError, setStartError] = useState("");
  const [confirmEnd, setConfirmEnd] = useState(false);
  const [questions, setQuestions] = useState<ExamQuestion[]>([]);
  const [notice, setNotice] = useState("");
  const [restoring, setRestoring] = useState(true);
  const [restored, setRestored] = useState(false);
  const [refFace, setRefFace] = useState<ExtractedFace | null>(null);
  const [liveFace, setLiveFace] = useState<ExtractedFace | null>(null);
  const [deskEvents, setDeskEvents] = useState<IntegrityEvent[]>([]);
  const [idStatus, setIdStatus] = useState<IdentityState>("unverified");
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [screenWarning, setScreenWarning] = useState<string | null>(null);
  const [closedNote, setClosedNote] = useState("");
  const [proctorPaused, setProctorPaused] = useState(false);
  const [connectionLost, setConnectionLost] = useState(false);
  const [desktopEnv, setDesktopEnv] = useState<DesktopEnvironment | null>(null);
  const [closingApps, setClosingApps] = useState(false);

  const anchorRef = useRef({ perf: 0, remaining: profileById(DEFAULT_PROFILE).durationMs });
  const submitted = useRef(false);
  const posted = useRef(new Set<string>());
  const attemptRef = useRef("");
  const indexRef = useRef(0);
  const examVideoRef = useRef<HTMLVideoElement | null>(null);
  const mismatchStreakRef = useRef(0);
  const recheckBusyRef = useRef(false);
  const wasMissingRef = useRef(false);
  const screenFlaggedRef = useRef<string | null>(null);
  const lastBannerRef = useRef<string | null>(null);
  const lastAppFlagRef = useRef(0);
  const lastDevtoolsFlagRef = useRef(0);
  const lastProctorMsgAtRef = useRef<string | null>(null);
  const pendingVerifyRef = useRef<VerifiedIdentity | undefined>(undefined);
  const offlineStreakRef = useRef(0);
  const syncQueueRef = useRef<EventSyncQueue | null>(null);
  const screenStreamRef = useRef<MediaStream | null>(null);
  const screenRecorderRef = useRef<MediaRecorder | null>(null);
  const screenVideoRef = useRef<HTMLVideoElement | null>(null);
  const roomSessionRef = useRef("");
  const roomTokenRef = useRef("");
  const roomStreamRef = useRef<MediaStream | null>(null);
  const roomVideoRef = useRef<HTMLVideoElement | null>(null);
  const continueAfterIdRef = useRef(false);

  const desktop = useMemo(() => desktopBridge(), []);
  const profile = profileById(profileId);
  const active = phase === "check" || phase === "rules" || phase === "verify" || phase === "room" || phase === "exam";
  const { metrics, frame, events, attach, reset, stream } = useMonitor(
    active,
    profile.id,
    phase === "exam" ? "exam" : "check",
    onBreak,
    fullscreenArmed,
  );
  const metricsRef = useRef(metrics);
  metricsRef.current = metrics;
  attemptRef.current = attemptId;
  indexRef.current = index;

  const attachExamVideo = useCallback(
    (node: HTMLVideoElement | null) => {
      examVideoRef.current = node;
      attach(node);
    },
    [attach],
  );

  const sendQueuedEvent = useCallback((id: string, payload: QueuedEvent) => {
    if (!syncQueueRef.current || syncQueueRef.current["attemptId"] !== id) {
      syncQueueRef.current = new EventSyncQueue(id);
    }
    syncQueueRef.current.enqueue(payload);
    void syncQueueRef.current.flush((item) => postEvent(id, item));
  }, []);

  const postDesk = useCallback((signal: string, level: string, message: string, detail: string, shot?: string) => {
    const id = attemptRef.current;
    if (!id) return;
    setDeskEvents((prev) => [...prev, { signal, level }]);
    const wall = Date.now();
    const capturedShot = shot ?? ((level === "flag" || level === "live") ? snapVideoFrame(examVideoRef.current) : undefined);
    sendQueuedEvent(id, {
      id: `${signal}-${wall}-${Math.random().toString(16).slice(2, 6)}`,
      signal,
      level,
      message,
      detail,
      at: performance.now(),
      wall,
      shot: capturedShot,
    });
    if (level !== "log") setNotice(message);
  }, [sendQueuedEvent]);

  const refreshHealth = useCallback(() => {
    return checkServer()
      .then((health) => {
        setServerOk(true);
        setSnapshotDays(health.snapshotDays);
        setRequireInvite(Boolean(health.requireInvite));
        setRequireDesktop(health.requireDesktop === true);
        if (health.appUrl) setPublicAppUrl(health.appUrl);
        setRequireIdCheck(health.requireIdCheck !== false);
        setQuestionCount(health.questionCount ?? 0);
        setTotalQuestionCount(health.totalQuestionCount ?? health.questionCount ?? 0);
        setAiConfigured(Boolean(health.aiConfigured));
        setAvailableSkills(health.skills ?? []);
      })
      .catch(() => setServerOk(false));
  }, []);

  useEffect(() => {
    void refreshHealth();
  }, [refreshHealth]);

  useEffect(() => {
    const saved = sessionStorage.getItem(ATTEMPT_KEY);
    if (!saved) {
      setRestoring(false);
      return;
    }
    Promise.all([getAttempt(saved), attemptQuestions(saved).catch(() => [])])
      .then(([record, qs]) => {
        const pid = (record.profileId as ProfileId) || DEFAULT_PROFILE;
        setProfileId(pid);
        setName(record.candidateName);
        setAttemptId(record.id);
        setAnswers(record.answers ?? {});
        setQuestions(qs);
        syncQueueRef.current = new EventSyncQueue(record.id);
        if (record.status === "in_progress" && record.remainingMs > 0) {
          anchorRef.current = { perf: performance.now(), remaining: record.remainingMs };
          setRemaining(record.remainingMs);
          setDeskEvents(record.events ?? []);
          setProctorPaused(Boolean(record.pausedByProctor) || Boolean(record.pausedByHeartbeat));
          setIdStatus("unverified");
          setPhase("exam");
          setRestored(true);
          return;
        }
        submitted.current = true;
        if (record.terminatedReason) setClosedNote(`Terminated by proctor: ${record.terminatedReason}`);
        setReceipt(record);
        setPhase("done");
      })
      .catch(() => {
        sessionStorage.removeItem(ATTEMPT_KEY);
        setCandidateToken("");
      })
      .finally(() => setRestoring(false));
  }, []);

  useEffect(() => {
    if (phase === "start") setRemaining(profile.durationMs);
  }, [phase, profile.durationMs]);

  useEffect(() => {
    if (phase !== "exam" || !attemptId) return;
    const pull = async () => {
      try {
        if (syncQueueRef.current) {
          await syncQueueRef.current.flush((item) => postEvent(attemptId, item));
        }
        const record = await heartbeatAttempt(attemptId);
        offlineStreakRef.current = 0;
        setConnectionLost(false);
        if (record.status !== "in_progress") {
          submitted.current = true;
          if (record.terminatedReason) {
            setClosedNote(`Sitting terminated by proctor: ${record.terminatedReason}`);
          }
          setReceipt(record);
          setPhase("done");
          return;
        }
        setProctorPaused(Boolean(record.pausedByProctor) || Boolean(record.pausedByHeartbeat));
        if (record.proctorMessage && record.proctorMessageAt !== lastProctorMsgAtRef.current) {
          lastProctorMsgAtRef.current = record.proctorMessageAt ?? null;
          setNotice(`Proctor message: ${record.proctorMessage}`);
          playAlertChime(true);
        }
        anchorRef.current = { perf: performance.now(), remaining: record.remainingMs };
        setRemaining(record.remainingMs);
      } catch {
        offlineStreakRef.current += 1;
        if (offlineStreakRef.current >= 4) {
          setConnectionLost(true);
        }
      }
    };
    const id = window.setInterval(() => void pull(), 4_000);
    return () => window.clearInterval(id);
  }, [phase, attemptId]);

  useEffect(() => {
    if (phase !== "exam" || !attemptId || profile.id === "practice") return;
    let stopped = false;
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    screenVideoRef.current = video;
    const startShare = async () => {
      const opened = screenStreamRef.current ?? (await openScreen());
      if (stopped) {
        if (screenStreamRef.current !== opened) {
          opened.getTracks().forEach((track) => track.stop());
        }
        return;
      }
      screenStreamRef.current = opened;
      video.srcObject = opened;
      void video.play().catch(() => undefined);
      setScreenLost(false);
      opened.getVideoTracks()[0]?.addEventListener("ended", () => {
        setScreenLost(true);
        postDesk("screen_share_off", "flag", "Share the exam screen to continue.", "Screen sharing stopped.");
      });
      screenRecorderRef.current = recordStream(opened, 10_000, (blob) => {
        void postScreenChunk(attemptId, blob).catch(() => undefined);
      });
    };
    const pushLive = () => {
      if (stopped) return;
      const faceShot = snapVideo(examVideoRef.current);
      const screenShot = snapVideo(screenVideoRef.current, 480, 270);
      const sessionId = roomSessionRef.current;
      const rToken = roomTokenRef.current;
      const localRoomShot = snapVideo(roomVideoRef.current);
      if (faceShot || localRoomShot || screenShot) {
        void postLiveView(attemptId, {
          faceShot,
          roomShot: localRoomShot,
          screenShot,
        }).catch(() => undefined);
      }
      if (localRoomShot) {
        setRoomLost(false);
        setRoomShot(localRoomShot);
      } else if (sessionId) {
        void getRoomSession(sessionId, rToken || undefined)
          .then((session) => {
            setRoomLost(!session.live);
            if (session.shot) setRoomShot(session.shot);
          })
          .catch(() => setRoomLost(true));
      }
    };
    void startShare()
      .then(() => {
        window.setTimeout(pushLive, 500);
      })
      .catch((error) => {
        setScreenLost(true);
        setScreenShareError(error instanceof Error && error.message ? error.message : ENTIRE_SCREEN_MESSAGE);
        postDesk("screen_share_off", "flag", "Share the entire screen to continue.", "Screen sharing was not started.");
      });
    const liveId = window.setInterval(pushLive, 3_500);
    return () => {
      stopped = true;
      window.clearInterval(liveId);
      if (screenRecorderRef.current && screenRecorderRef.current.state !== "inactive") {
        screenRecorderRef.current.stop();
      }
    };
  }, [phase, attemptId, profile.id, postDesk, screenShareNonce]);

  useEffect(() => {
    if (phase === "exam") return;
    screenStreamRef.current?.getTracks().forEach((track) => track.stop());
    screenStreamRef.current = null;
    roomStreamRef.current?.getTracks().forEach((track) => track.stop());
    roomStreamRef.current = null;
    roomVideoRef.current = null;
  }, [phase]);

  const faceHold = Boolean(frame?.banner?.startsWith("Face not in frame") || frame?.banner?.startsWith("Exam paused"));
  const fullscreenLock =
    phase === "exam" &&
    !desktop &&
    !isFullscreen &&
    !onBreak &&
    (profile.id !== "practice" || fullscreenArmed);
  const clockPaused = phase === "exam" && (Boolean(frame?.pause) || faceHold || proctorPaused || connectionLost || screenLost || roomLost) && !onBreak;
  const uiLocked = clockPaused || fullscreenLock;

  useEffect(() => {
    if (phase !== "exam") return;
    const id = window.setInterval(() => {
      if (clockPaused) return;
      const left = anchorRef.current.remaining - (performance.now() - anchorRef.current.perf);
      setRemaining(Math.max(0, left));
    }, 250);
    return () => window.clearInterval(id);
  }, [phase, clockPaused]);

  useEffect(() => {
    if (!attemptId || phase !== "exam") return;
    const handle = window.setTimeout(() => {
      void saveAnswers(attemptId, answers).catch(() => undefined);
    }, 400);
    return () => window.clearTimeout(handle);
  }, [answers, attemptId, phase]);

  useEffect(() => {
    if (!attemptId) return;
    for (const event of events) {
      if (posted.current.has(event.id)) continue;
      posted.current.add(event.id);
      sendQueuedEvent(attemptId, {
        id: event.id,
        signal: event.signal,
        level: event.level,
        message: event.message,
        detail: event.detail,
        at: event.at,
        wall: event.wall,
        shot: event.shot,
      });
    }
  }, [events, attemptId, sendQueuedEvent]);

  useEffect(() => {
    if (phase !== "exam") return;
    const blockedUntil: Record<string, number> = {};
    const stop = (signal: string, message: string) => (event: Event) => {
      event.preventDefault();
      const now = Date.now();
      if ((blockedUntil[signal] ?? 0) > now) return;
      blockedUntil[signal] = now + 2000;
      postDesk(signal, "flag", message, `Question ${indexRef.current + 1}. The exam blocked the action.`);
    };
    const onCopy = stop("copy_blocked", "Copy is not allowed during the exam.");
    const onCut = stop("cut_blocked", "Cut is not allowed during the exam.");
    const onPaste = stop("paste_blocked", "Paste is not allowed during the exam.");
    const onMenu = stop("right_click", "Right-click is not allowed during the exam.");
    const onKeyDown = (event: KeyboardEvent) => {
      const label = blockedShortcutLabel(event);
      if (!label) return;
      event.preventDefault();
      const now = Date.now();
      if ((blockedUntil[label] ?? 0) > now) return;
      blockedUntil[label] = now + 2000;
      postDesk("shortcut_blocked", "flag", "Restricted keyboard shortcut blocked.", `Question ${indexRef.current + 1}. Blocked ${label}.`);
    };
    document.addEventListener("copy", onCopy);
    document.addEventListener("cut", onCut);
    document.addEventListener("paste", onPaste);
    document.addEventListener("contextmenu", onMenu);
    window.addEventListener("keydown", onKeyDown, true);
    const unbindGuards = bindExamPageGuards((signal, message, detail) => {
      postDesk(signal, "flag", message, `Question ${indexRef.current + 1}. ${detail}`);
    });
    return () => {
      document.removeEventListener("copy", onCopy);
      document.removeEventListener("cut", onCut);
      document.removeEventListener("paste", onPaste);
      document.removeEventListener("contextmenu", onMenu);
      window.removeEventListener("keydown", onKeyDown, true);
      unbindGuards();
    };
  }, [phase, postDesk]);

  useEffect(() => {
    if (phase !== "exam" || desktop) return;
    void enterBrowserExamLock().then((armed) => {
      setFullscreenArmed(armed || profile.id !== "practice");
      setIsFullscreen(document.fullscreenElement !== null);
    });
    const onHide = () => {
      if (document.visibilityState === "hidden") {
        postDesk("left_exam", "flag", "Return to the exam to continue.", "The exam tab was hidden.");
      }
    };
    document.addEventListener("visibilitychange", onHide);
    const id = window.setInterval(() => {
      if (!devtoolsLikely()) return;
      if (Date.now() - lastDevtoolsFlagRef.current < 15_000) return;
      lastDevtoolsFlagRef.current = Date.now();
      postDesk("devtools_open", "flag", "Close developer tools to continue.", "The browser window size suggests developer tools are open.");
    }, 8_000);
    return () => {
      document.removeEventListener("visibilitychange", onHide);
      window.clearInterval(id);
    };
  }, [phase, desktop, profile.id, postDesk]);

  useEffect(() => {
    if (phase !== "exam") {
      setIsFullscreen(false);
      setScreenWarning(null);
      screenFlaggedRef.current = null;
      return;
    }
    const syncScreen = () => {
      setIsFullscreen(document.fullscreenElement !== null);
      const issue = screenIssue();
      setScreenWarning(issue);
      if (issue && screenFlaggedRef.current !== issue) {
        screenFlaggedRef.current = issue;
        postDesk("screen_violation", "flag", issue, issue);
      } else if (!issue) {
        screenFlaggedRef.current = null;
      }
    };
    syncScreen();
    document.addEventListener("fullscreenchange", syncScreen);
    window.addEventListener("resize", syncScreen);
    const id = window.setInterval(syncScreen, 5_000);
    return () => {
      document.removeEventListener("fullscreenchange", syncScreen);
      window.removeEventListener("resize", syncScreen);
      window.clearInterval(id);
    };
  }, [phase, postDesk]);

  const refreshDesktopEnv = useCallback(async () => {
    if (!desktop) return;
    const env = await desktop.scanEnvironment().catch(() => null);
    if (env) setDesktopEnv(env);
  }, [desktop]);

  useEffect(() => {
    if (desktop || phase !== "check" || profile.id === "practice") return;
    void requestDisplayCount().then(setBrowserDisplays);
  }, [desktop, phase, profile.id]);

  useEffect(() => {
    if (!desktop || (phase !== "check" && phase !== "exam")) return;
    void refreshDesktopEnv();
    if (phase === "check") {
      const checkTimer = window.setInterval(() => {
        void refreshDesktopEnv();
      }, 3_000);
      return () => window.clearInterval(checkTimer);
    }

    void desktop.setExamLock(true).catch(() => undefined);
    const unlistenBlur = desktop.onFocusLost(() => {
      postDesk("left_exam", "flag", "Return to the exam to continue.", "Desktop focus moved outside the locked exam window.");
    });

    const id = window.setInterval(() => {
      void desktop.scanEnvironment().then((env) => {
        setDesktopEnv(env);
        if (env.prohibitedApps.length > 0) {
          const names = env.prohibitedApps.map((appItem) => appItem.label).join(", ");
          if (env.isPackaged) {
            void desktop.closeAllBackgroundApps().then((res) => {
              setDesktopEnv((prev) => (prev ? { ...prev, prohibitedApps: res.remaining } : prev));
            }).catch(() => undefined);
          }
          if (Date.now() - lastAppFlagRef.current > 15_000) {
            lastAppFlagRef.current = Date.now();
            postDesk(
              "background_app",
              "flag",
              env.isPackaged ? `Closed background app: ${names}` : `Close background app: ${names}`,
              `Unauthorized background application detected: ${names}.`,
            );
          }
        }
        if (env.displayCount > 1) {
          const msg = `Multiple displays detected (${env.displayCount}). Disconnect secondary monitors.`;
          setScreenWarning(msg);
          if (screenFlaggedRef.current !== msg) {
            screenFlaggedRef.current = msg;
            postDesk("screen_violation", "flag", msg, msg);
          }
        }
      }).catch(() => undefined);
    }, BG_SCAN_MS);

    return () => {
      unlistenBlur();
      window.clearInterval(id);
      void desktop.setExamLock(false).catch(() => undefined);
    };
  }, [desktop, phase, refreshDesktopEnv, postDesk]);

  useEffect(() => {
    if ((phase !== "check" && phase !== "rules") || !metrics.ready) return;
    const id = window.setTimeout(() => {
      void loadFaceModels().catch(() => undefined);
    }, 300);
    return () => window.clearTimeout(id);
  }, [phase, metrics.ready]);

  useEffect(() => {
    if (phase !== "exam") return;
    const check = (reason: string) => {
      const live = metricsRef.current;
      if (!live.ready && !live.error) return;
      const ok = live.camera && live.microphone;
      postDesk(
        "device_check",
        ok ? "log" : "flag",
        ok ? "Camera and microphone checked." : "Camera or microphone failed the check.",
        `${reason}. Camera ${live.camera ? "on" : "off"}. Microphone ${live.microphone ? "on" : "off"}.`,
      );
    };
    check(`Question ${index + 1}`);
    const id = window.setInterval(() => check("Scheduled check"), CHECK_MS);
    return () => window.clearInterval(id);
  }, [phase, index, postDesk, metrics.ready]);

  useEffect(() => {
    if (!notice) return;
    const id = window.setTimeout(() => setNotice(""), 4500);
    return () => window.clearTimeout(id);
  }, [notice]);

  const finish = useCallback(async (note = "") => {
    if (submitted.current) return;
    submitted.current = true;
    setClosedNote(note);
    setOnBreak(false);
    setConfirmEnd(false);
    if (attemptId) {
      try {
        if (syncQueueRef.current) {
          await syncQueueRef.current.flush((item) => postEvent(attemptId, item));
        }
        await saveAnswers(attemptId, answers).catch(() => undefined);
        setReceipt(await submitAttempt(attemptId, answers));
        syncQueueRef.current?.clear();
      } catch {
        setReceipt(null);
      }
    }
    setPhase("done");
    if (desktop) void desktop.setExamLock(false).catch(() => undefined);
    else void leaveBrowserExamLock();
  }, [attemptId, answers, desktop]);

  useEffect(() => {
    if (phase === "exam" && remaining <= 0 && !clockPaused) void finish();
  }, [phase, remaining, finish, clockPaused]);

  const runIdentityRecheck = useCallback(async () => {
    if (phase !== "exam" || !refFace || !examVideoRef.current || recheckBusyRef.current || submitted.current) return;
    const live = metricsRef.current;
    if (!live.ready || !live.camera || live.faceCount !== 1 || isLookingAway(live.yawDeg, live.pitchDeg)) return;
    recheckBusyRef.current = true;
    try {
      const captured = await captureLiveFace(examVideoRef.current);
      if (submitted.current) return;
      const result = compareFaceEmbeddings(refFace, captured);
      if (result.matched) {
        mismatchStreakRef.current = 0;
        setIdStatus("verified");
        return;
      }
      mismatchStreakRef.current += 1;
      if (mismatchStreakRef.current >= 2 || result.distance >= 0.65) {
        setIdStatus("mismatch");
        postDesk(
          "identity_mismatch",
          "flag",
          "Live camera face does not match your verified ID photo.",
          `Continuous identity check mismatch (${result.confidence}% match, distance ${result.distance.toFixed(3)}).`,
          captured.shotUrl,
        );
      } else {
        window.setTimeout(() => {
          void runIdentityRecheck();
        }, 1_500);
      }
    } catch {
      // Transient blur or frame change: next interval retries cleanly.
    } finally {
      recheckBusyRef.current = false;
    }
  }, [phase, refFace, postDesk]);

  useEffect(() => {
    if (phase !== "exam" || !refFace) return;
    const id = window.setInterval(() => {
      if (!onBreak && !proctorPaused) void runIdentityRecheck();
    }, ID_RECHECK_MS);
    return () => window.clearInterval(id);
  }, [phase, refFace, onBreak, proctorPaused, runIdentityRecheck]);

  useEffect(() => {
    if (phase !== "exam" || !refFace) return;
    if (metrics.faceCount === 0) {
      wasMissingRef.current = true;
      return;
    }
    if (wasMissingRef.current && metrics.faceCount === 1 && !isLookingAway(metrics.yawDeg, metrics.pitchDeg)) {
      wasMissingRef.current = false;
      const id = window.setTimeout(() => {
        void runIdentityRecheck();
      }, 900);
      return () => window.clearTimeout(id);
    }
  }, [phase, refFace, metrics.faceCount, metrics.yawDeg, metrics.pitchDeg, runIdentityRecheck]);

  const integrity = evaluateIntegrity([...events, ...deskEvents]);

  useEffect(() => {
    if (phase !== "exam" || submitted.current) return;
    if (!Number.isFinite(profile.maxStrikes) || integrity.strikes < profile.maxStrikes) return;
    setNotice("Flag limit reached. A reviewer will decide. The exam stays open.");
  }, [phase, integrity.strikes, profile.maxStrikes]);

  const applyInviteCode = useCallback(async (rawCode?: string) => {
    const code = normalizeInviteInput(rawCode ?? inviteCode);
    setInviteError("");
    if (!code) {
      setInviteInfo(null);
      setProfileId(DEFAULT_PROFILE);
      return true;
    }
    try {
      const info = await verifyInvite(code);
      setInviteInfo(info);
      setInviteCode(info.code);
      setProfileId(info.profileId);
      if (info.skill) setSelectedSkill(info.skill);
      if (info.candidateName) setName(info.candidateName);
      setRefFace(null);
      return true;
    } catch (error) {
      setInviteInfo(null);
      setInviteError(error instanceof Error ? error.message : "Invalid invite code.");
      return false;
    }
  }, [inviteCode]);

  useEffect(() => {
    const urlInvite = readInviteFromUrl();
    if (!urlInvite) return;
    setInviteLockedFromUrl(true);
    setInviteCode(urlInvite);
    const cleanUrl = `${window.location.pathname}${window.location.hash}`;
    window.history.replaceState(null, "", cleanUrl || "/");
    void applyInviteCode(urlInvite);
  }, [applyInviteCode]);

  async function handleCheckInContinue() {
    setInviteError("");
    setAiReadyNote("");
    const normalizedInput = normalizeInviteInput(inviteCode);
    const alreadyVerified =
      inviteInfo &&
      (normalizedInput === inviteInfo.code || normalizedInput === inviteInfo.inviteToken);
    if (normalizedInput && !alreadyVerified) {
      const ok = await applyInviteCode();
      if (!ok) return;
    }
    if ((requireInvite || inviteLockedFromUrl) && !inviteInfo) {
      setInviteError("A valid invite code is required before continuing.");
      return;
    }
    const realSitting = profile.id !== "practice";
    if (realSitting && requireDesktop && !desktop) {
      setInviteError("This centre currently requires the Windows app for a real sitting.");
      return;
    }
    if (realSitting && requireIdCheck && !idCheckId) {
      setPhase("idcheck");
      return;
    }
    const targetSkill = (inviteInfo?.skill ?? selectedSkill).trim();
    if (!targetSkill) {
      if (questionCount > 0) {
        setPhase("check");
      } else {
        setInviteError("Select or type a skill (for example: SQL, Python, Java) to prepare questions.");
      }
      return;
    }

    const match = availableSkills.find((s) => s.skill.toLowerCase() === targetSkill.toLowerCase());
    if (match && match.count > 0) {
      setPhase("check");
      return;
    }

    try {
      const prep = await prepareSkill(targetSkill, 1, inviteInfo?.inviteToken ?? inviteInfo?.code);
      if (!inviteInfo?.skill && prep.skill) {
        setSelectedSkill(prep.skill);
      }
      if (prep.status === "ready") {
        await refreshHealth();
        setPhase("check");
        return;
      }
      setAiTargetStep("check");
      setAiJob(prep);
    } catch (error) {
      setInviteError(error instanceof Error ? error.message : `Could not prepare questions for ${targetSkill}.`);
    }
  }

  useEffect(() => {
    if (phase !== "start" || !continueAfterIdRef.current || !idCheckId) return;
    continueAfterIdRef.current = false;
    void handleCheckInContinue();
  }, [phase, idCheckId]);

  async function beginExam(verified?: VerifiedIdentity, room?: RoomReady | null) {
    setStartError("");
    pendingVerifyRef.current = verified;
    const sittingRoom = room ?? roomReady;
    const effectiveSkill = (inviteInfo?.skill ?? selectedSkill).trim();
    if (profile.id !== "practice" && !screenStreamRef.current) {
      try {
        screenStreamRef.current = await openScreen();
      } catch (error) {
        setStartError(error instanceof Error && error.message ? error.message : ENTIRE_SCREEN_MESSAGE);
        return;
      }
    }
    const fsRequest = !desktop ? enterBrowserExamLock() : Promise.resolve(true);
    try {
      const inviteCredential = inviteInfo?.inviteToken ?? inviteInfo?.code;
      let onboardingToken: string | undefined;
      if (profile.id !== "practice") {
        const attested = await attestOnboarding({
          candidateName: name.trim(),
          profileId: profile.id,
          inviteCode: inviteCredential,
          skill: effectiveSkill || undefined,
          idCheckId: idCheckId || undefined,
          checkToken: idCheckToken || undefined,
          roomSessionId: sittingRoom?.roomSessionId,
          roomToken: sittingRoom?.roomToken,
          faceMatched: Boolean(verified?.result.matched),
        });
        onboardingToken = attested.onboardingToken;
      }
      const created = await createAttempt({
        candidateName: name.trim(),
        profileId: profile.id,
        skill: effectiveSkill || undefined,
        examTitle: EXAM_TITLE,
        durationMs: profile.durationMs,
        inviteCode: inviteCredential,
        idCheckId: idCheckId || undefined,
        roomSessionId: sittingRoom?.roomSessionId,
        onboardingToken,
      });
      if (created.candidateToken) {
        setCandidateToken(created.candidateToken);
      }
      const loadedQuestions = await attemptQuestions(created.id);
      if (sittingRoom?.roomScan) {
        await postRoomScan(created.id, sittingRoom.roomScan).catch(() => undefined);
      }
      syncQueueRef.current = new EventSyncQueue(created.id);
      if (verified?.result.matched) {
        const now = Date.now();
        sendQueuedEvent(created.id, {
          id: `identity_reference-${now}`,
          signal: "identity_reference",
          level: "log",
          message: "Reference ID photo uploaded.",
          detail: inviteInfo?.hasRefShot
            ? "Administrator pre-registered reference photo used for verification."
            : "Uploaded reference photo used for identity verification.",
          at: 0,
          wall: now,
          shot: verified.refShot,
        });
        sendQueuedEvent(created.id, {
          id: `identity_verified-${now + 1}`,
          signal: "identity_verified",
          level: "log",
          message: "Identity photo verified.",
          detail: `Reference and live photo matched (${verified.result.confidence}% match, distance ${verified.result.distance.toFixed(3)}).`,
          at: 0,
          wall: now + 1,
          shot: verified.liveShot,
        });
      }
      submitted.current = false;
      posted.current = new Set();
      mismatchStreakRef.current = 0;
      wasMissingRef.current = false;
      screenFlaggedRef.current = null;
      offlineStreakRef.current = 0;
      lastProctorMsgAtRef.current = null;
      anchorRef.current = { perf: performance.now(), remaining: created.remainingMs };
      setRemaining(created.remainingMs);
      setAttemptId(created.id);
      sessionStorage.setItem(ATTEMPT_KEY, created.id);
      setQuestions(loadedQuestions);
      setIndex(0);
      setAnswers({});
      setDeskEvents([]);
      setClosedNote("");
      setProctorPaused(false);
      setConnectionLost(false);
      setIdStatus(verified?.result.matched ? "verified" : "unverified");
      setOnBreak(false);
      setReceipt(null);
      setNotice("");
      setRestored(false);
      roomSessionRef.current = sittingRoom?.roomSessionId ?? "";
      roomTokenRef.current = sittingRoom?.roomToken ?? "";
      if (sittingRoom?.roomStream) {
        roomStreamRef.current = sittingRoom.roomStream;
        const roomVideo = document.createElement("video");
        roomVideo.muted = true;
        roomVideo.playsInline = true;
        roomVideo.srcObject = sittingRoom.roomStream;
        void roomVideo.play().catch(() => undefined);
        roomVideoRef.current = roomVideo;
      }
      setRoomShot(sittingRoom?.roomShot ?? "");
      setScreenLost(false);
      setRoomLost(profile.id !== "practice" && !sittingRoom);
      setPhase("exam");
      await Promise.race([
        fsRequest,
        new Promise<void>((resolve) => window.setTimeout(resolve, 600)),
      ]);
      const armed = !desktop && (document.fullscreenElement !== null || profile.id !== "practice");
      setFullscreenArmed(armed);
      setIsFullscreen(Boolean(desktop) || document.fullscreenElement !== null);
      if (desktop) {
        if (desktopEnv?.isPackaged) {
          await desktop.closeAllBackgroundApps().catch(() => undefined);
        }
        void desktop.setExamLock(true).catch(() => undefined);
      }
    } catch (error) {
      screenStreamRef.current?.getTracks().forEach((track) => track.stop());
      screenStreamRef.current = null;
      if (!desktop) void leaveBrowserExamLock();
      const msg =
        error instanceof Error && error.message
          ? error.message
          : "The session server did not open this exam. Start the Python server, then try again.";
      if (effectiveSkill && /assigned|no questions found/i.test(msg)) {
        try {
          const prep = await prepareSkill(effectiveSkill, 1, inviteInfo?.inviteToken ?? inviteInfo?.code);
          if (prep.status === "processing") {
            setAiTargetStep("exam");
            setAiJob(prep);
            return;
          }
          if (prep.status === "ready") {
            void beginExam(verified);
            return;
          }
        } catch (prepErr) {
          setStartError(prepErr instanceof Error ? prepErr.message : msg);
          return;
        }
      }
      setStartError(msg);
    }
  }

  useEffect(() => {
    const jobId = aiJob?.jobId;
    if (!jobId || aiJob?.status !== "processing") return;
    let stopped = false;
    const unsubscribe = subscribeSkillJob(jobId, (next) => {
      if (stopped) return;
      if (next.status === "processing") {
        setAiJob(next);
        return;
      }
      unsubscribe();
      if (next.status === "completed") {
        void refreshHealth().then(() => {
          if (stopped) return;
          const target = aiTargetStep;
          setAiJob(null);
          setAiTargetStep(null);
          setAiReadyNote(`Prepared ${next.generatedCount ?? next.availableCount} fresh ${next.skill} question(s) in database.`);
          if (target === "check") setPhase("check");
          else if (target === "exam") void beginExam(pendingVerifyRef.current);
        });
        return;
      }
      setAiJob(null);
      setAiTargetStep(null);
      const errText = next.error || next.message || "AI question generation failed.";
      if (aiTargetStep === "exam") setStartError(errText);
      else setInviteError(errText);
    });
    return () => {
      stopped = true;
      unsubscribe();
    };
  }, [aiJob?.jobId, aiJob?.status, aiTargetStep, refreshHealth]);

  function restart() {
    submitted.current = false;
    mismatchStreakRef.current = 0;
    wasMissingRef.current = false;
    screenFlaggedRef.current = null;
    offlineStreakRef.current = 0;
    lastProctorMsgAtRef.current = null;
    syncQueueRef.current?.clear();
    sessionStorage.removeItem(ATTEMPT_KEY);
    setCandidateToken("");
    setIdCheckId("");
    setIdCheckToken("");
    setAnswers({});
    setQuestions([]);
    setDeskEvents([]);
    setClosedNote("");
    setProctorPaused(false);
    setConnectionLost(false);
    setIdStatus("unverified");
    setInviteCode("");
    setInviteLockedFromUrl(false);
    setInviteInfo(null);
    setInviteError("");
    setSelectedSkill("");
    setCustomSkillMode(false);
    setAiJob(null);
    setAiTargetStep(null);
    setAiReadyNote("");
    pendingVerifyRef.current = undefined;
    setProfileId(DEFAULT_PROFILE);
    setIndex(0);
    setOnBreak(false);
    setConsent(false);
    setFullscreenArmed(false);
    setIsFullscreen(false);
    setScreenWarning(null);
    setAttemptId("");
    setReceipt(null);
    setConfirmEnd(false);
    setNotice("");
    setRestored(false);
    setRefFace(null);
    setLiveFace(null);
    setPhase("start");
    void refreshHealth();
    if (desktop) void desktop.setExamLock(false).catch(() => undefined);
    else void leaveBrowserExamLock();
    screenStreamRef.current?.getTracks().forEach((track) => track.stop());
    screenStreamRef.current = null;
    roomStreamRef.current?.getTracks().forEach((track) => track.stop());
    roomStreamRef.current = null;
    roomVideoRef.current = null;
    roomSessionRef.current = "";
    roomTokenRef.current = "";
    setRoomShot("");
    setScreenShareNonce(0);
    setBrowserDisplays(1);
    reset();
  }

  const question = questions[index];
  const headCentered = metrics.faceCount === 1 && !isLookingAway(metrics.yawDeg, metrics.pitchDeg);
  const checkWarning =
    metrics.ready && metrics.camera
      ? metrics.virtualCamera
        ? "Virtual camera"
        : metrics.lightingIssue
          ? "Check lighting"
          : metrics.faceCount >= 2
            ? "Extra face"
            : metrics.faceCount === 1 && !headCentered
              ? "Look at screen"
              : null
      : null;
  const dockWarning =
    metrics.ready && metrics.camera && !onBreak
      ? metrics.virtualCamera
        ? "Virtual cam"
        : metrics.prohibitedObject
          ? metrics.prohibitedObject
          : metrics.faceCount === 0
            ? "No face"
            : metrics.faceCount >= 2
              ? "Extra face"
              : !headCentered
                ? "Look at screen"
                : metrics.gazeAway
                  ? "Eyes away"
                  : null
      : null;
  const engineBanner = onBreak
    ? "Break started. The server clock keeps running. Continue when you are back in frame."
    : proctorPaused
      ? "Exam paused by the live proctor. Please wait for the proctor to resume."
      : connectionLost
        ? "Connection lost — reconnecting to the session server..."
        : screenLost
          ? "Share the exam screen to continue."
          : roomLost
            ? "Room camera is off. Keep the phone or second camera on."
            : frame?.banner ?? null;
  const banner = phase === "exam" ? (clockPaused ? engineBanner : notice || engineBanner || screenWarning) : null;
  const paused = Boolean(frame?.pause) || onBreak || proctorPaused || connectionLost || screenLost || roomLost;

  useEffect(() => {
    if (phase !== "exam" || onBreak) {
      lastBannerRef.current = null;
      return;
    }
    if (banner && banner !== lastBannerRef.current) {
      playAlertChime(Boolean(frame?.status === "flagged" || frame?.status === "paused" || notice || proctorPaused));
    }
    lastBannerRef.current = banner;
  }, [phase, onBreak, banner, frame?.status, notice, proctorPaused]);

  if (restoring) {
    return (
      <div className="kiosk">
        <section className="sheet">
          <p className="sheet-body">Restoring your exam.</p>
        </section>
      </div>
    );
  }

  if (phase === "exam" && questions.length === 0) {
    return (
      <div className="kiosk">
        <section className="sheet">
          <p className="sheet-body">Loading the exam questions.</p>
        </section>
      </div>
    );
  }

  if (phase === "exam" && question) {
    return (
      <div className="exam-shell">
        <header className="exam-bar">
          <div>
            <p className="mark">Proctor Assessment</p>
            <strong>{EXAM_TITLE}</strong>
            <p className="exam-id">{name.trim()} · {attemptId} · {profile.label}</p>
          </div>
          <div className={`hud-pill risk-${integrity.riskLevel}`} aria-label={`Integrity score ${integrity.trustScore} percent`}>
            <span>Trust {integrity.trustScore}%</span>
            <strong>
              Flags {integrity.strikes}
              {Number.isFinite(profile.maxStrikes) ? ` · reviewer decides` : ""}
            </strong>
          </div>
          <div className="timer-box" role="timer" aria-live="polite" aria-atomic="true" aria-label={`${clockPaused ? "Paused" : "Time left"} ${formatMs(remaining)}`}>
            <small>{clockPaused ? "Paused" : "Time left"}</small>
            {formatMs(remaining)}
          </div>
        </header>
        {restored ? <p className="alert" role="status">Your sitting was restored. The time left comes from the server.</p> : null}
        {banner ? (
          <p className={paused && !onBreak && !notice ? "alert paused" : "alert"} role="status" aria-live="assertive">
            {banner}
          </p>
        ) : null}
        <div className={uiLocked ? "exam-body locked" : "exam-body"} aria-disabled={uiLocked || undefined}>
          {fullscreenLock ? (
            <div className="fs-lock" role="dialog" aria-modal="true" aria-label="Fullscreen required">
              <div className="fs-card">
                <h2>Fullscreen required</h2>
                <p>Stay in fullscreen to continue answering questions.</p>
                <button
                  type="button"
                  className="primary"
                  onClick={() => {
                    void enterBrowserExamLock().then((armed) => {
                      setFullscreenArmed(armed || profile.id !== "practice");
                      setIsFullscreen(document.fullscreenElement !== null);
                    });
                  }}
                >
                  Re-enter fullscreen
                </button>
              </div>
            </div>
          ) : null}
          {screenLost && profile.id !== "practice" ? (
            <div className="fs-lock" role="dialog" aria-modal="true" aria-label="Screen share required">
              <div className="fs-card">
                <h2>Share the entire screen</h2>
                <p>Choose Entire screen. A Chrome tab or a window cannot be used for a real sitting.</p>
                {screenShareError ? <p className="error">{screenShareError}</p> : null}
                <button
                  type="button"
                  className="primary"
                  onClick={() => {
                    void openScreen()
                      .then((opened) => {
                        screenStreamRef.current?.getTracks().forEach((track) => track.stop());
                        screenStreamRef.current = opened;
                        setScreenLost(false);
                        setScreenShareError("");
                        setScreenShareNonce((value) => value + 1);
                      })
                      .catch((error) => {
                        setScreenLost(true);
                        setScreenShareError(error instanceof Error && error.message ? error.message : ENTIRE_SCREEN_MESSAGE);
                      });
                  }}
                >
                  Share entire screen
                </button>
              </div>
            </div>
          ) : null}
          <aside className="palette">
            <h2>Questions</h2>
            <div
              className="palette-grid"
              role="group"
              aria-label="Questions"
              onKeyDown={(event) => {
                if (uiLocked) return;
                const next = event.key === "ArrowRight" || event.key === "ArrowDown"
                  ? Math.min(questions.length - 1, index + 1)
                  : event.key === "ArrowLeft" || event.key === "ArrowUp"
                    ? Math.max(0, index - 1)
                    : null;
                if (next === null || next === index) return;
                event.preventDefault();
                setIndex(next);
                const buttons = event.currentTarget.querySelectorAll("button");
                buttons[next]?.focus();
              }}
            >
              {questions.map((item, itemIndex) => {
                const answered = (answers[item.id] ?? "").trim().length > 0;
                const current = itemIndex === index;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`qkey${answered ? " answered" : ""}${current ? " current" : ""}`}
                    aria-current={current ? "true" : undefined}
                    aria-label={`Question ${itemIndex + 1}${answered ? ", answered" : ", not answered"}`}
                    disabled={uiLocked}
                    onClick={() => setIndex(itemIndex)}
                  >
                    {itemIndex + 1}
                  </button>
                );
              })}
            </div>
          </aside>
          <section className="paper">
            <p className="q-label">Question {index + 1} of {questions.length}</p>
            <h2 className="stem">{question.prompt}</h2>
            {question.kind === "choice" ? (
              <div role="group" aria-label="Answer">
                {question.options.map((option, optIdx) => {
                  const selected = answers[question.id] === option.id;
                  const displayLetter = String.fromCharCode(65 + optIdx);
                  return (
                    <button
                      key={option.id}
                      type="button"
                      className={selected ? "option selected" : "option"}
                      aria-pressed={selected}
                      disabled={uiLocked}
                      onClick={() => setAnswers((prev) => ({ ...prev, [question.id]: option.id }))}
                    >
                      <span className="letter">{displayLetter}</span>
                      <span>{option.label}</span>
                    </button>
                  );
                })}
              </div>
            ) : (
              <textarea
                aria-label="Written response"
                value={answers[question.id] ?? ""}
                disabled={uiLocked}
                onChange={(event) => setAnswers((prev) => ({ ...prev, [question.id]: event.target.value }))}
              />
            )}
          </section>
          <aside className="live-col">
            <div className="dock-stack">
              <p className="dock-label">Laptop camera</p>
              <Camera attach={attachExamVideo} dock camera={metrics.camera} microphone={metrics.microphone} warning={dockWarning} />
              {profile.id !== "practice" ? (
                <figure className="room-dock">
                  <figcaption>Phone room camera</figcaption>
                  {roomShot ? (
                    <img src={roomShot} alt="Phone room camera view" />
                  ) : (
                    <div className="room-dock-empty">Waiting for the phone camera</div>
                  )}
                </figure>
              ) : null}
              <ul className="hud-list" aria-label="Proctoring status">
                <li>
                  <span>Camera</span>
                  <strong className={metrics.camera && !metrics.virtualCamera ? "pass" : "wait"}>
                    {metrics.virtualCamera ? "Virtual" : metrics.camera ? "Live" : "Off"}
                  </strong>
                </li>
                <li>
                  <span>Microphone</span>
                  <strong className={metrics.microphone ? "pass" : "wait"}>{metrics.microphone ? "Live" : "Off"}</strong>
                </li>
                <li>
                  <span>Gaze & Pose</span>
                  <strong className={headCentered && !metrics.gazeAway ? "pass" : "wait"}>
                    {metrics.faceCount === 0 ? "Missing" : !headCentered ? "Turned" : metrics.gazeAway ? "Off-screen" : "On screen"}
                  </strong>
                </li>
                <li>
                  <span>Identity</span>
                  <strong className={idStatus === "verified" ? "pass" : idStatus === "mismatch" ? "fail-text" : "wait"}>
                    {idStatus === "verified" ? "Verified" : idStatus === "mismatch" ? "Mismatch" : "Pending"}
                  </strong>
                </li>
                <li>
                  <span>Screen</span>
                  <strong className={!screenWarning ? "pass" : "wait"}>
                    {screenWarning ? "Check" : desktop ? "Kiosk Lock" : isFullscreen ? "Fullscreen" : "Required"}
                  </strong>
                </li>
              </ul>
            </div>
          </aside>
        </div>
        <footer className="exam-foot">
          <span>Question {index + 1} of {questions.length}</span>
          {confirmEnd ? (
            <div className="confirm">
              <span>Submit this exam?</span>
              <button type="button" className="quiet" disabled={uiLocked} onClick={() => setConfirmEnd(false)}>Return</button>
              <button type="button" className="danger" disabled={uiLocked} onClick={() => void finish()}>Submit</button>
            </div>
          ) : (
            <div className="actions">
              <button type="button" className="quiet" disabled={uiLocked || index === 0} onClick={() => setIndex((value) => value - 1)}>Previous</button>
              <button type="button" className="quiet" disabled={uiLocked || index === questions.length - 1} onClick={() => setIndex((value) => value + 1)}>Next</button>
              {profile.allowBreak ? (
                <button type="button" className="quiet" disabled={uiLocked} onClick={() => setOnBreak((value) => !value)}>
                  {onBreak ? "Continue" : "Break"}
                </button>
              ) : null}
              <button type="button" className="primary" disabled={uiLocked} onClick={() => setConfirmEnd(true)}>End exam</button>
            </div>
          )}
        </footer>
      </div>
    );
  }

  return (
    <div className="kiosk">
      <section className="sheet">
        <header className="sheet-head">
          <div>
            <p className="mark">Proctor Assessment</p>
            <h1>{EXAM_TITLE}</h1>
          </div>
          <p>
            {(selectedSkill
              ? availableSkills.find((s) => s.skill.toLowerCase() === selectedSkill.toLowerCase())?.count ?? questionCount
              : questionCount) || "…"}{" "}
            items · {formatMs(profile.durationMs)} · {profile.label}
            {selectedSkill ? ` · ${selectedSkill}` : ""}
          </p>
        </header>
        <div className="steps">
          <span className={phase === "start" || phase === "idcheck" ? "on" : undefined}>1 Check-in</span>
          <span className={phase === "check" ? "on" : undefined}>2 Equipment</span>
          <span className={phase === "rules" ? "on" : undefined}>3 Rules</span>
          <span className={phase === "verify" ? "on" : undefined}>4 Identity</span>
          <span className={phase === "room" ? "on" : undefined}>5 Room</span>
          <span>6 Exam</span>
        </div>
        <div className="sheet-body">
          {phase === "start" ? (
            <>
              <label className="field">
                <span>Candidate name</span>
                <input
                  type="text"
                  value={name}
                  maxLength={80}
                  disabled={Boolean(inviteInfo?.candidateName)}
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
              <div className="invite-row">
                <label className="field">
                  <span>{requireInvite || inviteLockedFromUrl ? "Invite link / code (locked)" : "Invite code (optional)"}</span>
                  <input
                    type="text"
                    placeholder="e.g. PA-1A2B-3C4D"
                    value={inviteCode}
                    maxLength={512}
                    disabled={inviteLockedFromUrl}
                    onChange={(event) => {
                      const next = event.target.value;
                      setInviteCode(next.startsWith("INV1.") ? next : next.toUpperCase());
                      setInviteError("");
                      if (!next.trim()) {
                        setInviteInfo(null);
                        setProfileId(DEFAULT_PROFILE);
                      }
                    }}
                  />
                </label>
                <button
                  type="button"
                  className="quiet"
                  disabled={!inviteCode.trim() || serverOk !== true || (inviteLockedFromUrl && Boolean(inviteInfo))}
                  onClick={() => void applyInviteCode()}
                >
                  Apply code
                </button>
              </div>
              <div className="skill-checkin-box">
                <label className="field">
                  <span>Assessment skill (pick existing or enter any skill like SQL)</span>
                  <select
                    value={inviteInfo?.skill ? "__invite__" : customSkillMode ? "__custom__" : selectedSkill}
                    disabled={Boolean(inviteInfo?.skill) || Boolean(aiJob)}
                    onChange={(event) => {
                      const val = event.target.value;
                      setInviteError("");
                      setAiReadyNote("");
                      if (val === "__custom__") {
                        setCustomSkillMode(true);
                        if (availableSkills.some((s) => s.skill === selectedSkill)) {
                          setSelectedSkill("");
                        }
                        void refreshHealth();
                      } else {
                        setCustomSkillMode(false);
                        setSelectedSkill(val);
                      }
                    }}
                  >
                    {inviteInfo?.skill ? (
                      <option value="__invite__">{inviteInfo.skill} (locked by invite)</option>
                    ) : null}
                    <option value="">All unused skills ({questionCount} available)</option>
                    {availableSkills.map((item) => (
                      <option key={item.skill} value={item.skill}>
                        {item.skill} ({item.count} unused{item.total ? ` of ${item.total}` : ""})
                      </option>
                    ))}
                    <option value="__custom__">+ Enter missing / new skill (AI creates Q&amp;As)...</option>
                  </select>
                </label>

                {!inviteInfo?.skill && (customSkillMode || availableSkills.length === 0) ? (
                  <div className="custom-skill-input-row">
                    <label className="field">
                      <span>Type missing skill name (if not in DB, AI generates Q&amp;As automatically)</span>
                      <input
                        type="text"
                        placeholder="e.g. SQL, Python, React, Data Analysis"
                        value={selectedSkill}
                        maxLength={60}
                        disabled={Boolean(aiJob)}
                        onChange={(event) => {
                          setSelectedSkill(event.target.value);
                          setInviteError("");
                          setAiReadyNote("");
                        }}
                      />
                    </label>
                    {skillAnalysis.query ? (
                      <div className="skill-check-card" role="status" aria-live="polite">
                        {skillAnalysis.exactMatch ? (
                          <p
                            className={
                              skillAnalysis.hasReadyQuestions
                                ? "skill-check-status exists"
                                : "skill-check-status exhausted"
                            }
                          >
                            {skillAnalysis.hasReadyQuestions
                              ? `Already exists: "${skillAnalysis.exactMatch.skill}" has ${skillAnalysis.exactMatch.count} unused question(s) ready — instant start.`
                              : `"${skillAnalysis.exactMatch.skill}" exists in database (0 unused of ${skillAnalysis.exactMatch.total ?? 0}) — Continue will generate fresh Q&As.`}
                          </p>
                        ) : (
                          <p className="skill-check-status missing">
                            "{skillAnalysis.query}" is not in database yet —{" "}
                            {skillAnalysis.suggestions.length > 0
                              ? "pick a matching existing skill below or click Continue to generate new Q&As."
                              : "click Continue to generate Q&As automatically."}
                          </p>
                        )}
                        {skillAnalysis.suggestions.length > 0 ? (
                          <div className="skill-suggest-row">
                            <span className="skill-suggest-label">
                              {skillAnalysis.exactMatch
                                ? "Similar existing skills:"
                                : "Are you searching for this skill?"}
                            </span>
                            <div className="quick-skill-pills">
                              {skillAnalysis.suggestions.map((item) => (
                                <button
                                  key={item.skill}
                                  type="button"
                                  className="suggest-chip"
                                  disabled={Boolean(aiJob)}
                                  onClick={() => {
                                    setSelectedSkill(item.skill);
                                    setCustomSkillMode(item.count === 0);
                                    setInviteError("");
                                    setAiReadyNote("");
                                  }}
                                >
                                  {item.skill} ({item.count} ready
                                  {item.total ? ` / ${item.total}` : ""})
                                </button>
                              ))}
                            </div>
                          </div>
                        ) : null}
                      </div>
                    ) : null}
                    <div className="quick-skill-pills">
                      {["SQL", "Python", "Java", "React"].map((quick) => (
                        <button
                          key={quick}
                          type="button"
                          className={selectedSkill.toLowerCase() === quick.toLowerCase() ? "filter-chip active" : "filter-chip"}
                          disabled={Boolean(aiJob)}
                          onClick={() => {
                            setCustomSkillMode(true);
                            setSelectedSkill(quick);
                            setInviteError("");
                          }}
                        >
                          {quick}
                        </button>
                      ))}
                    </div>
                  </div>
                ) : null}
              </div>

              {inviteInfo ? (
                <p className="save-toast">
                  Invite verified ({profileById(inviteInfo.profileId).label}
                  {inviteInfo.skill ? ` · ${inviteInfo.skill}` : ""}
                  {inviteInfo.hasRefShot ? " · pre-registered ID photo included" : ""}).
                </p>
              ) : null}
              {aiReadyNote ? <p className="save-toast">{aiReadyNote}</p> : null}
              {aiJob ? (
                <div className="ai-processing-card" role="status" aria-live="polite">
                  <div className="ai-spinner" aria-hidden="true" />
                  <div>
                    <strong>We are processing your “{aiJob.skill}” assessment…</strong>
                    <p>
                      {aiJob.message || `Our AI agent is generating fresh Q&As for ${aiJob.skill} in the backend and saving them to the database.`}
                    </p>
                  </div>
                </div>
              ) : null}
              {profile.id === "practice" ? (
                <p className="quiet-note">Practice sitting. The camera and microphone stay on.</p>
              ) : requireDesktop && !desktop ? (
                <p className="quiet-note">This centre currently requires the Windows app for a real sitting.</p>
              ) : (
                <p className="quiet-note">A real sitting runs in this browser. Use one screen, stay in fullscreen, and share the entire screen.</p>
              )}
              {inviteError ? <p className="error">{inviteError}</p> : null}
              {serverOk && questionCount === 0 && !selectedSkill.trim() && !aiJob ? (
                <p className="quiet-note">
                  {aiConfigured
                    ? totalQuestionCount > 0
                      ? "Previous questions are already assigned. Select or type any skill (e.g. SQL) above to auto-generate fresh Q&As with the AI agent."
                      : "Question bank is empty. Select or type any skill (e.g. SQL) above and click Continue — the AI agent will build and save Q&As automatically."
                    : "Question bank has no unused questions. Upload Q&As by skill or add an AI Agent key in #/admin."}
                </p>
              ) : null}
              <div className="actions">
                <button
                  type="button"
                  className="primary"
                  disabled={
                    Boolean(aiJob) ||
                    name.trim().length === 0 ||
                    serverOk !== true ||
                    (!selectedSkill.trim() && !inviteInfo?.skill && questionCount === 0) ||
                    (requireInvite && !inviteCode.trim())
                  }
                  onClick={() => void handleCheckInContinue()}
                >
                  {aiJob ? `Processing ${aiJob.skill}...` : "Continue"}
                </button>
                {!desktop && !requireInvite && !inviteInfo && !inviteLockedFromUrl ? (
                  <button
                    type="button"
                    className="quiet"
                    disabled={name.trim().length === 0 || serverOk !== true}
                    onClick={() => {
                      setProfileId("practice");
                      setInviteError("");
                    }}
                  >
                    Start practice
                  </button>
                ) : null}
              </div>
            </>
          ) : null}

          {phase === "idcheck" ? (
            <>
              <IdCheckStep
                candidateName={name.trim()}
                inviteCode={inviteInfo?.inviteToken ?? inviteInfo?.code}
                onApproved={(checkId, checkToken) => {
                  setIdCheckId(checkId);
                  setIdCheckToken(checkToken ?? "");
                  continueAfterIdRef.current = true;
                  setPhase("start");
                }}
              />
              <div className="actions">
                <button type="button" className="quiet" onClick={() => setPhase("start")}>Back</button>
              </div>
            </>
          ) : null}

          {phase === "check" ? (
            <div className="grid gap-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="grid gap-1">
                  <span className="text-[11px] font-bold uppercase tracking-wider text-blue-700">
                    Pre-exam readiness · Step 2
                  </span>
                  <h2 className="m-0 text-xl font-bold tracking-tight text-[#0e2744]">Equipment &amp; environment check</h2>
                  <p className="m-0 text-sm text-slate-600">
                    Confirm your camera, microphone, lighting, and face alignment before accepting the exam rules.
                  </p>
                </div>
                <span
                  className={pillClass(
                    metrics.ready && metrics.camera && metrics.microphone && metrics.faceCount === 1 && headCentered && !metrics.lightingIssue
                      ? "live"
                      : "warn",
                  )}
                >
                  {metrics.ready && metrics.camera && metrics.microphone && metrics.faceCount === 1 && headCentered && !metrics.lightingIssue
                    ? "Ready to continue"
                    : checkWarning || (metrics.faceCount === 0 ? "Position face in oval" : "Checking devices")}
                </span>
              </div>

              <div className="grid grid-cols-1 items-start gap-5 md:grid-cols-[1.05fr_0.95fr]">
                <div className="grid gap-3">
                  <Camera attach={attach} warning={checkWarning} />
                  {metrics.lightingIssue ? (
                    <p className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs font-semibold text-amber-900">
                      {metrics.lightingIssue}
                    </p>
                  ) : null}
                </div>

                <div className="grid gap-4">
                  <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xs">
                    <div className="flex items-center justify-between border-b border-slate-200/80 bg-slate-50 px-4 py-2.5">
                      <span className={UI.label}>Device &amp; proctoring checks</span>
                      <span className="text-xs font-medium text-slate-500">Live telemetry</span>
                    </div>

                    <div className="p-4">
                      {metrics.error ? <p className={`mb-3 ${UI.errorBox}`}>{metrics.error}</p> : null}
                      <ul className="m-0 list-none divide-y divide-slate-100 p-0">
                        <Check label="Camera" value={metrics.camera ? "Pass" : "Waiting"} ok={metrics.camera} />
                        <Check label="Microphone" value={metrics.microphone ? "Pass" : "Waiting"} ok={metrics.microphone} />
                        <Check label="Face check" value={metrics.ready ? "Pass" : metrics.error ? "Fail" : "Loading"} ok={metrics.ready} />
                        <li className="flex items-center justify-between gap-3 py-2.5">
                          <span className="text-xs font-semibold uppercase tracking-wider text-slate-600">Voice</span>
                          <div className="flex items-center gap-2">
                            <span
                              className="h-2 w-24 overflow-hidden rounded-full bg-slate-200"
                              aria-hidden="true"
                            >
                              <span
                                className="block h-full rounded-full bg-[#0e2744] transition-all"
                                style={{ width: `${Math.round(metrics.voiceLevel * 100)}%` }}
                              />
                            </span>
                            <span className="w-8 text-right text-xs font-semibold text-slate-500 tabular-nums">
                              {Math.round(metrics.voiceLevel * 100)}%
                            </span>
                          </div>
                          <span className="visually-hidden">Voice level {Math.round(metrics.voiceLevel * 100)} percent</span>
                        </li>
                        <Check label="Face in frame" value={metrics.faceCount > 0 ? "Seen" : "Not yet"} ok={metrics.faceCount > 0} />
                        <Check label="Lighting" value={metrics.lightingIssue ? "Adjust" : "Good"} ok={!metrics.lightingIssue} />
                        <Check label="Camera source" value={metrics.virtualCamera ? "Virtual" : "Physical"} ok={!metrics.virtualCamera} />
                        {!desktop && profile.id !== "practice" ? (
                          <Check
                            label="Displays"
                            value={browserDisplays <= 1 ? "Single" : `${browserDisplays} active`}
                            ok={browserDisplays <= 1}
                          />
                        ) : null}
                        {desktopEnv ? (
                          <>
                            <Check
                              label="Background apps"
                              value={desktopEnv.prohibitedApps.length === 0 ? "Clear" : `${desktopEnv.prohibitedApps.length} open`}
                              ok={desktopEnv.prohibitedApps.length === 0}
                            />
                            <Check
                              label="Displays"
                              value={desktopEnv.displayCount <= 1 ? "Single" : `${desktopEnv.displayCount} active`}
                              ok={desktopEnv.displayCount <= 1}
                            />
                            <Check
                              label="Environment"
                              value={desktopEnv.isVirtualMachine ? "VM / RDP" : "Physical PC"}
                              ok={!desktopEnv.isVirtualMachine}
                            />
                          </>
                        ) : null}
                        <Check
                          label="Head position"
                          value={metrics.faceCount === 0 ? "Waiting" : metrics.faceCount > 1 ? "One face" : headCentered ? "Centered" : "Turned"}
                          ok={headCentered}
                        />
                      </ul>
                    </div>
                  </div>

                  {desktopEnv?.isVirtualMachine ? (
                    <p className={UI.errorBox}>{desktopEnv.vmReason ?? "Virtual machine or remote desktop environment detected."}</p>
                  ) : null}
                  {desktopEnv && desktopEnv.prohibitedApps.length > 0 ? (
                    <div className="grid gap-2.5 rounded-xl border border-red-200 bg-red-50/70 p-3.5 text-sm text-red-900">
                      <p className="m-0">
                        Other running apps detected:{" "}
                        <strong>{desktopEnv.prohibitedApps.map((appItem) => appItem.label).join(", ")}</strong>
                      </p>
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          className={UI.btnDanger}
                          disabled={closingApps}
                          onClick={() => {
                            setClosingApps(true);
                            void desktop
                              ?.closeAllBackgroundApps()
                              .then((res) => setDesktopEnv({ ...desktopEnv, prohibitedApps: res.remaining }))
                              .finally(() => setClosingApps(false));
                          }}
                        >
                          {closingApps ? "Closing all apps..." : "Close all background apps"}
                        </button>
                        <button type="button" className={UI.btnSecondary} onClick={() => void refreshDesktopEnv()}>
                          Re-scan
                        </button>
                      </div>
                    </div>
                  ) : null}

                  <div className="flex flex-wrap items-center gap-2.5 pt-1">
                    <button
                      type="button"
                      className={UI.btnPrimary}
                      disabled={
                        !metrics.ready ||
                        !metrics.camera ||
                        !metrics.microphone ||
                        metrics.faceCount < 1 ||
                        Boolean(
                          desktopEnv?.isPackaged &&
                            (desktopEnv.prohibitedApps.length > 0 || desktopEnv.displayCount > 1 || desktopEnv.isVirtualMachine),
                        ) ||
                        (!desktop && profile.id !== "practice" && browserDisplays > 1)
                      }
                      onClick={() => setPhase("rules")}
                    >
                      Continue
                    </button>
                    <button
                      type="button"
                      className={UI.btnSecondary}
                      onClick={() => {
                        reset();
                        void refreshDesktopEnv();
                      }}
                    >
                      Retry check
                    </button>
                  </div>
                </div>
              </div>
            </div>
          ) : null}

          {phase === "rules" ? (
            <div className="grid gap-4">
              <div className="grid gap-1">
                <span className="text-[11px] font-bold uppercase tracking-wider text-blue-700">
                  Exam agreement · Step 3
                </span>
                <h2 className="m-0 text-xl font-bold tracking-tight text-[#0e2744]">Monitoring rules &amp; consent</h2>
                <p className="m-0 text-sm text-slate-600">
                  Read the integrity guidelines below before verifying your identity photo.
                </p>
              </div>
              <ol className="m-0 max-h-64 list-decimal space-y-2 overflow-y-auto rounded-xl border border-slate-200 bg-slate-50/70 py-4 pl-9 pr-5 text-sm leading-relaxed text-slate-700">
                <li>The camera stays on, and the microphone listens for sound. It does not write down the words.</li>
                <li>A still image is saved when identity verifies or a flag is raised, encrypted at rest, and deleted after {snapshotDays} days.</li>
                <li>Leaving this window, closing the camera, phones/books in frame, copy, paste, shortcuts, and extra screens are written into your log.</li>
                <li>Stay in fullscreen on one screen. Share the entire screen for the whole sitting. A Chrome tab or a window is not enough.</li>
                <li>The clock belongs to the server. Changing the time on this computer does not add time.</li>
                <li>After you submit, you can read the log of what was recorded. The log does not change the marked score by itself.</li>
                <li>A real sitting records the entire screen, keeps the laptop camera on the face, and needs a room scan plus a phone room camera. The exam page shows both camera views.</li>
                <li>Flags are evidence. A person reviews them. Flags do not log you out and do not close the exam by themselves. A proctor can pause or end the sitting.</li>
              </ol>
              <label className="flex cursor-pointer items-start gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm font-medium text-slate-800 shadow-2xs transition hover:border-slate-300">
                <input
                  type="checkbox"
                  className="mt-0.5 h-4 w-4 rounded border-slate-300 text-[#0e2744]"
                  checked={consent}
                  onChange={(event) => setConsent(event.target.checked)}
                />
                <span>I understand what is captured, and I agree to be monitored for this exam.</span>
              </label>
              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                <button
                  type="button"
                  className={UI.btnPrimary}
                  disabled={!consent || serverOk !== true || (questionCount === 0 && !selectedSkill.trim() && !inviteInfo?.skill)}
                  onClick={() => setPhase("verify")}
                >
                  Continue to photo check
                </button>
                <button type="button" className={UI.btnSecondary} onClick={() => setPhase("check")}>
                  Back
                </button>
              </div>
            </div>
          ) : null}

          {phase === "room" ? (
            <>
              {startError ? <p className="error">{startError}</p> : null}
              <RoomStep
                faceStream={stream}
                appUrl={publicAppUrl}
                onBack={() => setPhase("verify")}
                onReady={(ready) => {
                  setRoomReady(ready);
                  void beginExam(pendingVerifyRef.current, ready);
                }}
              />
            </>
          ) : null}

          {phase === "verify" ? (
            <>
              {aiJob ? (
                <div className="ai-processing-card" role="status" aria-live="polite">
                  <div className="ai-spinner" aria-hidden="true" />
                  <div>
                    <strong>We are processing fresh “{aiJob.skill}” questions…</strong>
                    <p>{aiJob.message}</p>
                  </div>
                </div>
              ) : null}
              <VerifyStep
                attach={attach}
                cameraReady={metrics.ready && metrics.camera}
                headCentered={headCentered}
                faceCount={metrics.faceCount}
                blinkCount={metrics.blinkCount}
                lightingIssue={metrics.lightingIssue}
                presetRefUrl={inviteInfo?.refShot ?? null}
                lockedReference={Boolean(inviteInfo?.hasRefShot)}
                startError={startError}
                canStart={consent && serverOk === true && !aiJob}
                refFace={refFace}
                liveFace={liveFace}
                onRefFace={setRefFace}
                onLiveFace={setLiveFace}
                onBack={() => setPhase("rules")}
                onStart={(verified) => {
                  if (profile.id === "practice") void beginExam(verified);
                  else setPhase("room");
                  pendingVerifyRef.current = verified;
                }}
              />
            </>
          ) : null}

          {phase === "done" ? (
            <div className="receipt">
              <h2>
                {receipt?.status === "expired"
                  ? "Time is up"
                  : receipt?.status === "terminated"
                    ? "Exam terminated"
                    : "Exam submitted"}
              </h2>
              <dl>
                <dt>Candidate</dt>
                <dd>{name.trim()}</dd>
                <dt>Attempt</dt>
                <dd>{attemptId}</dd>
                <dt>Result review</dt>
                <dd>Submitted to Proctor (only Proctor views final results)</dd>
                <dt>Integrity events</dt>
                <dd>{receipt ? receipt.eventCount : events.length}</dd>
                <dt>Trust score</dt>
                <dd>{receipt ? `${receipt.trustScore}% (${receipt.riskLevel} risk)` : `${integrity.trustScore}%`}</dd>
              </dl>
              {closedNote ? <p className="error">{closedNote}</p> : null}
              {receipt?.status === "expired" ? <p>The server closed the exam at the deadline. Answers sent after that were not kept.</p> : null}
              <h3>What was logged</h3>
              {receipt && receipt.events.length > 0 ? (
                <ul className="log-list">
                  {receipt.events.map((event) => (
                    <li key={event.id}>
                      <time dateTime={new Date(event.wall).toISOString()}>{new Date(event.wall).toLocaleTimeString()}</time>
                      {" "}{event.message}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="quiet-note">Nothing was logged for this sitting.</p>
              )}
              <p className="quiet-note">Still images saved with a flag are encrypted and deleted after {snapshotDays} days.</p>
              <div className="actions">
                <button type="button" className="primary" onClick={restart}>New check-in</button>
              </div>
            </div>
          ) : null}
        </div>
        <footer className="sheet-foot">
          <span className="server-line">{serverOk === false ? "Session server offline" : serverOk ? "Session server connected" : "Checking the session server"}</span>
          {phase !== "done" ? (
            <span className="console-links">
              <a href="#/admin">Admin panel</a>
              <a href="#/proctor">Proctor console</a>
            </span>
          ) : null}
        </footer>
      </section>
    </div>
  );
}

function Check({ label, value, ok }: { label: string; value: string; ok: boolean }) {
  return (
    <li className="flex items-center justify-between gap-3 py-2.5">
      <span className="text-xs font-semibold uppercase tracking-wider text-slate-600">{label}</span>
      <span className={pillClass(ok ? "live" : "warn")}>{value}</span>
    </li>
  );
}

function Camera({
  attach,
  dock = false,
  camera = true,
  microphone = true,
  warning = null,
}: {
  attach: (node: HTMLVideoElement | null) => void;
  dock?: boolean;
  camera?: boolean;
  microphone?: boolean;
  warning?: string | null;
}) {
  const cameraOff = dock && !camera;
  const microphoneOff = dock && !microphone;
  const guide = "Place your face inside the oval so the exam can see you.";
  const statusText = cameraOff ? "Off" : warning ?? "Live";
  const statusClass = cameraOff ? "rec off" : warning ? "rec warn" : "rec";

  if (!dock) {
    return (
      <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xs">
        <div className="relative aspect-[4/3] w-full overflow-hidden bg-slate-950">
          <video
            ref={attach}
            autoPlay
            playsInline
            muted
            disablePictureInPicture
            aria-label={guide}
            className="h-full w-full scale-x-[-1] object-cover"
          />
          <div
            aria-hidden="true"
            className={`pointer-events-none absolute top-1/2 left-1/2 h-[72%] w-[38%] -translate-x-1/2 -translate-y-1/2 rounded-full border-2 transition ${
              warning ? "border-amber-400 shadow-[0_0_0_2px_rgba(251,191,36,0.28)]" : "border-white/85"
            }`}
          />
          <div className="pointer-events-none absolute inset-x-3 top-3 flex items-center justify-between gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-bold shadow-xs backdrop-blur-xs ${
                warning
                  ? "bg-amber-950/80 text-amber-200 ring-1 ring-amber-400/40"
                  : "bg-slate-950/70 text-emerald-200 ring-1 ring-white/15"
              }`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${warning ? "bg-amber-400" : "bg-emerald-400"}`} />
              {warning ?? "Camera live"}
            </span>
            <span className="rounded-full bg-slate-950/65 px-2.5 py-1 text-[11px] font-semibold text-slate-200 ring-1 ring-white/10">
              Monitoring
            </span>
          </div>
        </div>
        <div className="flex items-center justify-between gap-2 border-t border-slate-200/80 bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
          <span>{guide}</span>
        </div>
      </div>
    );
  }

  return (
    <div className="cam cam-dock">
      <video ref={attach} autoPlay playsInline muted disablePictureInPicture aria-label={guide} />
      <div className={warning ? "cam-guide warn" : "cam-guide"} aria-hidden="true" />
      {cameraOff || microphoneOff ? (
        <div className="cam-off">{cameraOff ? "Camera off" : "Microphone off"}</div>
      ) : null}
      <p>
        <span className={statusClass}>{statusText}</span>
        {warning && !cameraOff ? null : <span>Monitoring</span>}
      </p>
      <p className="visually-hidden">{guide}</p>
    </div>
  );
}
