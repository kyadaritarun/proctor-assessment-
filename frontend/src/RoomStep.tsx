import { useEffect, useMemo, useRef, useState } from "react";
import { createRoomSession, getRoomSession, postRoomFrame } from "./api";
import { encodeQr, qrSvgPath } from "./qr";
import { listVideoDevices, openCamera, recordClip, snapVideo } from "./sessionMedia";

export interface RoomReady {
  roomSessionId: string;
  roomToken: string;
  roomScan: Blob;
  roomShot?: string;
  roomStream?: MediaStream | null;
}

interface RoomStepProps {
  faceStream: MediaStream | null;
  onBack: () => void;
  onReady: (ready: RoomReady) => void;
}

interface RoomInit {
  id: string;
  token: string;
}

let inFlightRoomInit: Promise<RoomInit> | null = null;
let cachedRoomInit: RoomInit | null = null;

function clearCachedRoomInit(): void {
  inFlightRoomInit = null;
  cachedRoomInit = null;
}

function acquireRoomSession(): Promise<RoomInit> {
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

export function RoomStep({ faceStream, onBack, onReady }: RoomStepProps) {
  const roomVideoRef = useRef<HTMLVideoElement | null>(null);
  const roomStreamRef = useRef<MediaStream | null>(null);
  const [sessionId, setSessionId] = useState("");
  const [token, setToken] = useState("");
  const [phoneLive, setPhoneLive] = useState(false);
  const [phoneShot, setPhoneShot] = useState("");
  const [secondLive, setSecondLive] = useState(false);
  const handedOffRef = useRef(false);
  const [scanDone, setScanDone] = useState(false);
  const [scanBlob, setScanBlob] = useState<Blob | null>(null);
  const [copiedLink, setCopiedLink] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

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
    return () => {
      if (!handedOffRef.current) {
        roomStreamRef.current?.getTracks().forEach((track) => track.stop());
      }
    };
  }, []);

  const phoneLink = sessionId && token
    ? `${window.location.origin}${window.location.pathname}#/room?session=${encodeURIComponent(sessionId)}&token=${encodeURIComponent(token)}`
    : "";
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
  const linkInputRef = useRef<HTMLInputElement | null>(null);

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
        setError("No second camera was found on this computer. Open the phone link instead.");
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
    } catch {
      setError("The second camera could not be opened. Use the phone link.");
    }
  }

  async function runRoomScan() {
    if (!faceStream) {
      setError("The face camera must stay on for the room scan.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const blob = await recordClip(faceStream, 10_000);
      if (blob.size < 1000) throw new Error("empty");
      setScanBlob(blob);
      setScanDone(true);
    } catch {
      setError("The room scan did not record. Keep the camera on and try again.");
    } finally {
      setBusy(false);
    }
  }

  const roomReady = phoneLive || secondLive;

  return (
    <div className="room-step space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2>Room &amp; environment check</h2>
          <p>Pan the laptop camera around your desk, walls, and floor for 10 seconds, then pair a secondary room camera.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs font-semibold">
          <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 ${scanDone ? "border-emerald-200 bg-emerald-50 text-emerald-700" : "border-slate-200 bg-slate-50 text-slate-600"}`}>
            <span className={`h-1.5 w-1.5 rounded-full ${scanDone ? "bg-emerald-500" : "bg-slate-400"}`} />
            {scanDone ? "Room scan saved" : "10s scan pending"}
          </span>
          <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 ${roomReady ? "border-emerald-200 bg-emerald-50 text-emerald-700" : "border-amber-200 bg-amber-50 text-amber-800"}`}>
            <span className={`h-1.5 w-1.5 rounded-full ${roomReady ? "bg-emerald-500" : "bg-amber-500"}`} />
            {secondLive ? "USB room cam live" : phoneLive ? "Phone cam live" : "Waiting for room cam"}
          </span>
        </div>
      </div>

      <ol className="agreement">
        <li>Press <strong>Start room scan</strong> and slowly show your desk surface, monitor area, walls, and floor.</li>
        <li>Scan the QR code below with your phone (or switch to a wired second camera on this computer).</li>
        <li>Exam entry unlocks automatically once the 10s scan and secondary camera feed are both verified.</li>
      </ol>

      <div className="actions">
        <button type="button" className="primary" disabled={busy || scanDone} onClick={() => void runRoomScan()}>
          {scanDone ? "Room scan saved ✓" : busy ? "Recording 10s room scan…" : "Start room scan"}
        </button>
        <button type="button" className="quiet" onClick={() => void startSecondCamera()}>
          {secondLive ? "Second camera live" : "Use wired second camera"}
        </button>
      </div>

      {phoneLink ? (
        <section className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
            {qrData ? (
              <div className="flex shrink-0 flex-col items-center gap-2">
                <div className="rounded-xl border border-slate-200 bg-white p-2.5 shadow-sm">
                  <svg
                    viewBox={`-3 -3 ${qrData.size + 6} ${qrData.size + 6}`}
                    shapeRendering="crispEdges"
                    className="h-36 w-36 block"
                    role="img"
                    aria-label="QR code for phone room camera"
                  >
                    <rect x={-3} y={-3} width={qrData.size + 6} height={qrData.size + 6} fill="#ffffff" />
                    <path d={qrData.path} fill="#0f172a" />
                  </svg>
                </div>
                <span className={`text-[11px] font-semibold ${phoneLive ? "text-emerald-700" : "text-slate-500"}`}>
                  {phoneLive ? "Paired & streaming" : "Scan with phone camera"}
                </span>
              </div>
            ) : null}

            <div className="min-w-0 flex-1 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-semibold text-slate-900">Pair your phone as side-room camera</span>
                {sessionId ? (
                  <span className="rounded-md border border-slate-200 bg-white px-2 py-0.5 font-mono text-xs font-medium text-slate-600">
                    {sessionId}
                  </span>
                ) : null}
              </div>
              <p className="text-xs leading-relaxed text-slate-600">
                Open your phone camera and scan the QR code, or copy this signed link to your phone browser and place the phone sideways showing your desk and hands.
              </p>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <input
                  ref={linkInputRef}
                  type="text"
                  readOnly
                  value={phoneLink}
                  onFocus={(e) => e.currentTarget.select()}
                  aria-label="Phone room camera link"
                  className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs text-slate-700 shadow-xs"
                />
                <button
                  type="button"
                  onClick={copyPhoneLink}
                  className={`inline-flex shrink-0 items-center justify-center rounded-lg px-3.5 py-2 text-xs font-semibold transition ${
                    copiedLink
                      ? "border border-emerald-200 bg-emerald-50 text-emerald-700"
                      : "border border-slate-900 bg-slate-900 text-white hover:bg-slate-800"
                  }`}
                >
                  {copiedLink ? "Copied ✓" : "Copy mobile link"}
                </button>
              </div>
            </div>
          </div>
        </section>
      ) : null}

      <div className="room-preview-grid">
        <figure className="room-preview">
          <figcaption>Phone room camera</figcaption>
          {phoneShot ? (
            <img className="room-phone-video" src={phoneShot} alt="Phone room camera view" />
          ) : (
            <div className="room-phone-empty">Scan the QR code or open the mobile link. Live room frames appear here once paired.</div>
          )}
        </figure>
        <figure className="room-preview">
          <figcaption>Wired second camera</figcaption>
          <video ref={roomVideoRef} autoPlay playsInline muted className="room-phone-video" aria-label="Second room camera" />
        </figure>
      </div>

      {error ? <p className="error">{error}</p> : null}
      <div className="actions">
        <button
          type="button"
          className="primary"
          disabled={!scanDone || !roomReady || !scanBlob || !sessionId || !token}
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
        >
          Continue to exam
        </button>
        <button
          type="button"
          className="quiet"
          onClick={() => {
            clearCachedRoomInit();
            onBack();
          }}
        >
          Back
        </button>
      </div>
    </div>
  );
}
