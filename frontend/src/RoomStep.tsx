import { useEffect, useRef, useState } from "react";
import { createRoomSession, getRoomSession, postRoomFrame } from "./api";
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
    <div className="room-step">
      <h2>Room check</h2>
      <p>Turn the laptop camera around the desk, walls, and floor for 10 seconds. Then keep a second camera on the room.</p>
      <ol className="agreement">
        <li>Press Start room scan and slowly show the desk, the floor, and the walls.</li>
        <li>Open the phone link, or start a second camera on this computer.</li>
        <li>The exam starts only after the room scan and the room camera are both ready.</li>
      </ol>
      <div className="actions">
        <button type="button" className="primary" disabled={busy || scanDone} onClick={() => void runRoomScan()}>
          {scanDone ? "Room scan saved" : busy ? "Recording room scan…" : "Start room scan"}
        </button>
        <button type="button" className="quiet" onClick={() => void startSecondCamera()}>
          {secondLive ? "Second camera live" : "Use a second camera"}
        </button>
      </div>
      {phoneLink ? (
        <label className="field">
          <span>Phone room-camera link</span>
          <div className="flex flex-wrap items-center gap-2">
            <input type="text" readOnly value={phoneLink} aria-label="Phone room camera link" className="min-w-0 flex-1" />
            <button
              type="button"
              className="quiet"
              onClick={() => {
                void navigator.clipboard?.writeText(phoneLink).then(() => {
                  setCopiedLink(true);
                  window.setTimeout(() => setCopiedLink(false), 2000);
                }).catch(() => undefined);
              }}
            >
              {copiedLink ? "Copied" : "Copy link"}
            </button>
          </div>
        </label>
      ) : null}
      <div className="room-preview-grid">
        <figure className="room-preview">
          <figcaption>Phone room camera</figcaption>
          {phoneShot ? (
            <img className="room-phone-video" src={phoneShot} alt="Phone room camera view" />
          ) : (
            <div className="room-phone-empty">Open the phone link. This view shows what the phone sees.</div>
          )}
        </figure>
        <figure className="room-preview">
          <figcaption>Second camera on this computer</figcaption>
          <video ref={roomVideoRef} autoPlay playsInline muted className="room-phone-video" aria-label="Second room camera" />
        </figure>
      </div>
      <p className="quiet-note">
        Room scan: {scanDone ? "saved" : "not yet"}. Room camera: {roomReady ? "live" : "waiting"}.
      </p>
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
