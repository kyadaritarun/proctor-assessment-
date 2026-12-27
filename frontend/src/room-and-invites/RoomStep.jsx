import { useEffect, useMemo, useRef, useState } from "react";
import { createRoomSession, getRoomSession, postRoomFrame } from "../app/api";
import { desktopBridge } from "../media-and-lockdown/desktop";
import { encodeQr, qrSvgPath } from "./qr";
import { listVideoDevices, openCamera, recordClip, snapVideo } from "../media-and-lockdown/sessionMedia";

export function buildPhoneRoomLink(
  sessionId,
  token,
  currentOrigin,
  currentPath,
  appUrl,
  isDesktop = Boolean(desktopBridge()),
) {
  if (!sessionId || !token) return "";
  const cleanPublic = (appUrl ?? "").trim().replace(/\/+$/, "");
  const isLoopback = /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i.test(currentOrigin);
  const base = isDesktop && isLoopback && cleanPublic ? `${cleanPublic}/` : `${currentOrigin}${currentPath}`;
  return `${base}#/room?session=${encodeURIComponent(sessionId)}&token=${encodeURIComponent(token)}`;
}

let inFlightRoomInit = null;
let cachedRoomInit = null;

function clearCachedRoomInit() {
  inFlightRoomInit = null;
  cachedRoomInit = null;
}

function acquireRoomSession() {
  if (cachedRoomInit) return Promise.resolve(cachedRoomInit);
  if (!inFlightRoomInit) {
    inFlightRoomInit = createRoomSession()
      .then((session) => {
        cachedRoomInit = session;
        return session;
      })
      .finally(() => {
        inFlightRoomInit = null;
      });
  }
  return inFlightRoomInit;
}

export function canStartRoomScan({ hasFaceStream, roomReady, busy, scanDone }) {
  return Boolean(hasFaceStream && roomReady && !busy && !scanDone);
}

export function RoomStep({ faceStream, appUrl, onBack, onReady }) {
  const roomVideoRef = useRef(null);
  const roomStreamRef = useRef(null);
  const [sessionId, setSessionId] = useState("");
  const [token, setToken] = useState("");
  const [phoneLive, setPhoneLive] = useState(false);
  const [phoneShot, setPhoneShot] = useState("");
  const [secondLive, setSecondLive] = useState(false);
  const handedOffRef = useRef(false);
  const [scanDone, setScanDone] = useState(false);
  const [scanBlob, setScanBlob] = useState(null);
  const [scanSec, setScanSec] = useState(0);
  const [camMode, setCamMode] = useState("phone");
  const [copiedLink, setCopiedLink] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const roomReady = phoneLive || secondLive;
  const roomReadyRef = useRef(roomReady);
  roomReadyRef.current = roomReady;
  const scanAbortRef = useRef(null);

  useEffect(() => {
    let cancelled = false;
    void acquireRoomSession()
      .then((session) => {
        if (cancelled) return;
        setSessionId(session.id);
        setToken(session.token);
      })
      .catch(() => {
        clearCachedRoomInit();
        if (!cancelled) setError("The session server could not open the room camera link.");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!sessionId || !token || secondLive) return;
    let stopped = false;
    const pull = () => {
      if (stopped || document.hidden) return;
      void getRoomSession(sessionId, token)
        .then((session) => {
          if (stopped) return;
          setPhoneLive(session.live);
          setPhoneShot(session.shot ?? "");
        })
        .catch(() => {
          if (stopped) return;
          setPhoneLive(false);
          setPhoneShot("");
        });
    };
    const onVis = () => {
      if (!document.hidden) pull();
    };
    pull();
    const id = window.setInterval(pull, 3000);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      stopped = true;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [sessionId, token, secondLive]);

  useEffect(() => {
    if (!secondLive || !sessionId || !token) return;
    const push = () => {
      const shot = snapVideo(roomVideoRef.current);
      if (shot) void postRoomFrame(sessionId, token, shot).catch(() => undefined);
    };
    const first = window.setTimeout(push, 400);
    const id = window.setInterval(push, 3500);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(id);
    };
  }, [secondLive, sessionId, token]);

  useEffect(() => {
    if (!roomReady && scanAbortRef.current) {
      scanAbortRef.current.abort();
    }
  }, [roomReady]);

  useEffect(() => {
    return () => {
      scanAbortRef.current?.abort();
      if (!handedOffRef.current) {
        roomStreamRef.current?.getTracks().forEach((track) => track.stop());
      }
    };
  }, []);

  const phoneLink = buildPhoneRoomLink(
    sessionId,
    token,
    window.location.origin,
    window.location.pathname,
    appUrl,
  );
  const qrData = useMemo(() => {
    if (!phoneLink) return null;
    try {
      const matrix = encodeQr(phoneLink);
      return {
        size: matrix.size,
        path: qrSvgPath(matrix),
      };
    } catch {
      return null;
    }
  }, [phoneLink]);
  const linkInputRef = useRef(null);

  function copyPhoneLink() {
    if (!phoneLink) return;
    const markCopied = () => {
      setCopiedLink(true);
      window.setTimeout(() => setCopiedLink(false), 2000);
    };
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(phoneLink).then(markCopied).catch(() => {
        linkInputRef.current?.select();
        try {
          if (document.execCommand("copy")) markCopied();
        } catch {
          // Selection remains highlighted for manual copy.
        }
      });
      return;
    }
    linkInputRef.current?.select();
    try {
      if (document.execCommand("copy")) markCopied();
    } catch {
      // Selection remains highlighted for manual copy.
    }
  }

  async function startSecondCamera() {
    setError("");
    try {
      const devices = await listVideoDevices();
      const faceId = faceStream?.getVideoTracks()[0]?.getSettings().deviceId;
      const other = devices.find((device) => device.deviceId && device.deviceId !== faceId);
      if (!other) {
        setError("No second camera was found on this computer. Use the phone QR code instead.");
        return;
      }
      const stream = await openCamera(other.deviceId);
      roomStreamRef.current?.getTracks().forEach((track) => track.stop());
      roomStreamRef.current = stream;
      if (roomVideoRef.current) {
        roomVideoRef.current.srcObject = stream;
        await roomVideoRef.current.play().catch(() => undefined);
      }
      setSecondLive(true);
      setCamMode("wired");
    } catch {
      setError("The second camera could not be opened. Use the phone QR code instead.");
    }
  }

  async function runRoomScan() {
    if (!roomReadyRef.current) {
      setError("Connect your phone camera (or wired room camera) first before starting the 10-second scan.");
      return;
    }
    if (!faceStream) {
      setError("The face camera must stay on for the room scan.");
      return;
    }
    const controller = new AbortController();
    scanAbortRef.current = controller;
    setBusy(true);
    setScanSec(1);
    setError("");
    const timer = window.setInterval(() => {
      setScanSec((prev) => (prev < 10 ? prev + 1 : 10));
    }, 1000);
    try {
      const blob = await recordClip(faceStream, 10_000, controller.signal);
      if (controller.signal.aborted || !roomReadyRef.current) {
        setScanBlob(null);
        setScanDone(false);
        setError("Phone or room camera disconnected before the scan finished. Reconnect it and run the 10s scan again.");
        return;
      }
      if (blob.size < 1000) throw new Error("empty");
      setScanBlob(blob);
      setScanDone(true);
    } catch {
      setScanBlob(null);
      setScanDone(false);
      setError(
        controller.signal.aborted || !roomReadyRef.current
          ? "Phone or room camera disconnected during the scan. Reconnect it and run the 10s scan again."
          : "The room scan did not record. Keep the camera on and try again.",
      );
    } finally {
      if (scanAbortRef.current === controller) scanAbortRef.current = null;
      window.clearInterval(timer);
      setScanSec(0);
      setBusy(false);
    }
  }

  const canScan = canStartRoomScan({
    hasFaceStream: Boolean(faceStream),
    roomReady,
    busy,
    scanDone,
  });
  const readyToContinue = Boolean(scanDone && roomReady && scanBlob && sessionId && token);

  return (
    <div className="grid gap-5">
      {/* Header + status pills matching Step 1 / Step 2 SaaS layout */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1">
          <span className="text-[11px] font-bold uppercase tracking-wider text-blue-700">
            Room &amp; environment · Step 5
          </span>
          <h2 className="m-0 text-xl font-bold tracking-tight text-[#0e2744]">Room &amp; desk verification</h2>
          <p className="m-0 max-w-xl text-sm text-slate-600">
            Pair your secondary phone camera first, then record a 10-second 360° scan of your workspace to unlock your exam.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs font-semibold">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 ${
              roomReady
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : "border-amber-200 bg-amber-50 text-amber-800"
            }`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${roomReady ? "bg-emerald-500" : "bg-amber-500"}`} />
            {secondLive ? "USB room cam live" : phoneLive ? "Phone cam live" : "Waiting for room cam"}
          </span>
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 ${
              scanDone
                ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                : busy
                  ? "border-blue-200 bg-blue-50 text-blue-700"
                  : "border-slate-200 bg-slate-50 text-slate-600"
            }`}
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                scanDone ? "bg-emerald-500" : busy ? "bg-blue-600" : "bg-slate-400"
              }`}
            />
            {scanDone
              ? "360° scan saved"
              : busy
                ? `Recording ${scanSec}s / 10s`
                : !roomReady
                  ? "10s scan locked"
                  : "10s scan ready"}
          </span>
        </div>
      </div>

      {/* Step 1: Secondary Room Camera (Phone QR or Wired USB) */}
      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-slate-50/70 px-4 py-3">
          <div className="flex items-center gap-3">
            <span
              className={`grid h-7 w-7 shrink-0 place-items-center rounded-full text-xs font-bold ${
                roomReady ? "bg-emerald-600 text-white" : "bg-[#0e2744] text-white"
              }`}
            >
              {roomReady ? "✓" : "1"}
            </span>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="m-0 text-sm font-bold text-[#0e2744]">Secondary room camera</h3>
                {sessionId ? (
                  <span className="rounded border border-slate-200 bg-white px-1.5 py-0.5 font-mono text-[11px] font-semibold text-slate-600">
                    {sessionId}
                  </span>
                ) : null}
              </div>
              <p className="m-0 text-xs text-slate-500">
                Pair a phone camera via QR code first, or switch to a wired second camera.
              </p>
            </div>
          </div>

          <div className="inline-flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs font-semibold">
            <button
              type="button"
              onClick={() => setCamMode("phone")}
              className={`rounded-md px-3 py-1 transition ${
                camMode === "phone" ? "bg-white text-[#0e2744] shadow-xs" : "text-slate-600 hover:text-slate-900"
              }`}
            >
              Phone QR {phoneLive ? "· Live" : ""}
            </button>
            <button
              type="button"
              onClick={() => setCamMode("wired")}
              className={`rounded-md px-3 py-1 transition ${
                camMode === "wired" ? "bg-white text-[#0e2744] shadow-xs" : "text-slate-600 hover:text-slate-900"
              }`}
            >
              Wired USB cam {secondLive ? "· Live" : ""}
            </button>
          </div>
        </header>

        <div className="p-4">
          {camMode === "phone" ? (
            <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-[204px_minmax(0,1fr)]">
              {/* QR Frame */}
              <div className="flex flex-col items-center justify-center gap-2.5 rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 text-center">
                {qrData ? (
                  <div className="rounded-xl border border-slate-200 bg-white p-2 shadow-xs">
                    <svg
                      viewBox={`-3 -3 ${qrData.size + 6} ${qrData.size + 6}`}
                      shapeRendering="crispEdges"
                      className="block h-36 w-36"
                      role="img"
                      aria-label="QR code for phone room camera"
                    >
                      <rect x={-3} y={-3} width={qrData.size + 6} height={qrData.size + 6} fill="#ffffff" />
                      <path d={qrData.path} fill="#0f172a" />
                    </svg>
                  </div>
                ) : (
                  <div className="grid h-40 w-40 place-items-center rounded-xl border border-dashed border-slate-300 bg-white text-xs text-slate-500">
                    Generating QR…
                  </div>
                )}
                <span className={`text-xs font-semibold ${phoneLive ? "text-emerald-700" : "text-slate-600"}`}>
                  {phoneLive ? "Phone paired & live ✓" : "Scan with phone camera"}
                </span>
              </div>

              {/* Copy link bar + Live Phone Preview */}
              <div className="flex min-w-0 flex-col gap-3">
                {phoneLink ? (
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                    <input
                      ref={linkInputRef}
                      type="text"
                      readOnly
                      value={phoneLink}
                      onFocus={(e) => e.currentTarget.select()}
                      aria-label="Phone room camera link"
                      className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs text-slate-700"
                    />
                    <button
                      type="button"
                      onClick={copyPhoneLink}
                      className={`inline-flex shrink-0 items-center justify-center rounded-lg px-3.5 py-2 text-xs font-semibold transition ${
                        copiedLink
                          ? "border border-emerald-200 bg-emerald-50 text-emerald-700"
                          : "bg-[#0e2744] text-white hover:bg-[#16385f]"
                      }`}
                    >
                      {copiedLink ? "Copied ✓" : "Copy mobile link"}
                    </button>
                  </div>
                ) : null}

                <div className="relative flex aspect-video max-h-[220px] w-full flex-1 items-center justify-center overflow-hidden rounded-xl border border-slate-800 bg-[#07121f]">
                  {phoneShot ? (
                    <>
                      <img src={phoneShot} alt="Phone room camera view" className="h-full w-full object-cover" />
                      <span className="absolute top-2.5 left-2.5 inline-flex items-center gap-1.5 rounded-full bg-emerald-600/90 px-2.5 py-0.5 text-[11px] font-semibold text-white shadow-xs">
                        <span className="h-1.5 w-1.5 rounded-full bg-white" />
                        Live phone camera
                      </span>
                    </>
                  ) : (
                    <div className="grid max-w-xs justify-items-center gap-2 px-4 text-center">
                      <span className="grid h-10 w-10 place-items-center rounded-full bg-slate-800 text-slate-300">
                        <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8">
                          <rect x="7" y="2" width="10" height="20" rx="2" />
                          <circle cx="12" cy="18" r="1" />
                        </svg>
                      </span>
                      <span className="text-xs font-semibold text-slate-200">Waiting for phone camera feed</span>
                      <span className="text-[11px] leading-relaxed text-slate-400">
                        Scan the QR code or open the link on your phone, then place it sideways showing your desk and hands.
                      </span>
                    </div>
                  )}
                </div>
              </div>
            </div>
          ) : null}

          <div
            className={
              camMode === "wired"
                ? "relative flex aspect-video max-h-[260px] w-full items-center justify-center overflow-hidden rounded-xl border border-slate-800 bg-[#07121f]"
                : "hidden"
            }
          >
            <video
              ref={roomVideoRef}
              autoPlay
              playsInline
              muted
              aria-label="Second room camera"
              className={secondLive ? "h-full w-full object-cover" : "hidden"}
            />
            {secondLive ? (
              <span className="absolute top-2.5 left-2.5 inline-flex items-center gap-1.5 rounded-full bg-emerald-600/90 px-2.5 py-0.5 text-[11px] font-semibold text-white shadow-xs">
                <span className="h-1.5 w-1.5 rounded-full bg-white" />
                Wired camera live
              </span>
            ) : (
              <div className="grid max-w-sm justify-items-center gap-3 px-4 text-center">
                <span className="grid h-10 w-10 place-items-center rounded-full bg-slate-800 text-slate-300">
                  <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8">
                    <path d="M23 7l-7 5 7 5V7z" />
                    <rect x="1" y="5" width="15" height="14" rx="2" />
                  </svg>
                </span>
                <div className="grid gap-1">
                  <span className="text-xs font-semibold text-slate-200">No wired second camera enabled</span>
                  <span className="text-[11px] text-slate-400">
                    Connect a second USB webcam if you prefer using a desktop camera instead of a phone.
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => void startSecondCamera()}
                  className="rounded-lg bg-white px-3.5 py-1.5 text-xs font-semibold text-[#0e2744] hover:bg-slate-100"
                >
                  Enable wired second camera
                </button>
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Step 2: 10s 360 Workspace Scan (requires Step 1 room cam connected) */}
      <section
        className={`rounded-xl border p-4 transition ${
          scanDone
            ? "border-emerald-200 bg-emerald-50/40"
            : roomReady
              ? "border-slate-200 bg-white shadow-xs"
              : "border-slate-200 bg-slate-50/70"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-start gap-3">
            <span
              className={`mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-full text-xs font-bold ${
                scanDone
                  ? "bg-emerald-600 text-white"
                  : roomReady
                    ? "bg-[#0e2744] text-white"
                    : "bg-slate-300 text-slate-600"
              }`}
            >
              {scanDone ? "✓" : "2"}
            </span>
            <div className="grid gap-0.5">
              <h3 className="m-0 text-sm font-bold text-[#0e2744]">10-second 360° workspace scan</h3>
              <p className="m-0 text-xs text-slate-600">
                {roomReady
                  ? "Slowly rotate your laptop camera to show your desk surface, monitor edges, walls, and floor."
                  : "Connect your phone via QR code (or enable a wired USB camera) in Step 1 above before starting this scan."}
              </p>
            </div>
          </div>

          <button
            type="button"
            disabled={!canScan}
            onClick={() => void runRoomScan()}
            className={`shrink-0 rounded-lg px-4 py-2 text-xs font-semibold transition ${
              scanDone
                ? "border border-emerald-300 bg-emerald-100 text-emerald-800 !opacity-100 cursor-default"
                : busy
                  ? "border border-blue-200 bg-blue-50 text-blue-800 !opacity-100 cursor-wait"
                  : canScan
                    ? "bg-[#0e2744] text-white hover:bg-[#16385f] shadow-xs"
                    : "border border-slate-300 bg-slate-200 text-slate-600 !opacity-100 cursor-not-allowed"
            }`}
          >
            {scanDone
              ? "Room scan saved ✓"
              : busy
                ? `Recording (${scanSec}s / 10s)…`
                : !roomReady
                  ? "Connect phone first"
                  : "Start 10s room scan"}
          </button>
        </div>

        {busy ? (
          <div className="mt-3 grid gap-1.5 pl-10">
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
              <div
                className="h-full rounded-full bg-[#0e2744] transition-all duration-700"
                style={{ width: `${Math.min(100, Math.max(10, scanSec * 10))}%` }}
              />
            </div>
            <span className="text-[11px] font-medium text-slate-500">
              Keep panning slowly until the 10-second scan completes…
            </span>
          </div>
        ) : null}
      </section>

      {error ? (
        <p className="m-0 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs font-medium text-rose-800">
          {error}
        </p>
      ) : null}

      <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 pt-4">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => {
              clearCachedRoomInit();
              onBack();
            }}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
          >
            Back
          </button>
          {!readyToContinue ? (
            <span className="text-xs text-slate-500">
              {!roomReady
                ? "Pair a phone or wired room camera in Step 1 first."
                : !scanDone
                  ? "Complete the 10s room scan in Step 2 above to continue."
                  : "Pair a secondary room camera above to continue."}
            </span>
          ) : null}
        </div>

        <button
          type="button"
          disabled={!readyToContinue}
          onClick={() => {
            if (!scanBlob || !sessionId || !token) return;
            handedOffRef.current = Boolean(roomStreamRef.current);
            clearCachedRoomInit();
            onReady({
              roomSessionId: sessionId,
              roomToken: token,
              roomScan: scanBlob,
              roomShot: phoneShot || snapVideo(roomVideoRef.current),
              roomStream: roomStreamRef.current,
            });
          }}
          className={`rounded-lg px-5 py-2.5 text-sm font-semibold transition ${
            readyToContinue
              ? "bg-[#0e2744] text-white hover:bg-[#16385f] shadow-xs"
              : "border border-slate-300 bg-slate-200 text-slate-600 !opacity-100 cursor-not-allowed"
          }`}
        >
          Continue to exam →
        </button>
      </footer>
    </div>
  );
}
