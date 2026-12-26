import { useEffect, useRef, useState } from "react";
import { createRoomSession, getRoomSession } from "./api";
import { listVideoDevices, openCamera, recordClip, snapVideo } from "./sessionMedia";

export interface RoomReady {
  roomSessionId: string;
  roomScan: Blob;
  roomShot?: string;
}

interface RoomStepProps {
  faceStream: MediaStream | null;
  onBack: () => void;
  onReady: (ready: RoomReady) => void;
}

export function RoomStep({ faceStream, onBack, onReady }: RoomStepProps) {
  const roomVideoRef = useRef<HTMLVideoElement | null>(null);
  const roomStreamRef = useRef<MediaStream | null>(null);
  const [sessionId, setSessionId] = useState("");
  const [token, setToken] = useState("");
  const [phoneLive, setPhoneLive] = useState(false);
  const [secondLive, setSecondLive] = useState(false);
  const [scanDone, setScanDone] = useState(false);
  const [scanBlob, setScanBlob] = useState<Blob | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    void createRoomSession()
      .then((session) => {
        setSessionId(session.id);
        setToken(session.token);
      })
      .catch(() => setError("The session server could not open the room camera link."));
  }, []);

  useEffect(() => {
    if (!sessionId) return;
    const id = window.setInterval(() => {
      void getRoomSession(sessionId)
        .then((session) => setPhoneLive(session.live))
        .catch(() => setPhoneLive(false));
    }, 2000);
    return () => window.clearInterval(id);
  }, [sessionId]);

  useEffect(() => {
    return () => {
      roomStreamRef.current?.getTracks().forEach((track) => track.stop());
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
          <input type="text" readOnly value={phoneLink} aria-label="Phone room camera link" />
        </label>
      ) : null}
      <video ref={roomVideoRef} autoPlay playsInline muted className="room-phone-video" aria-label="Second room camera" />
      <p className="quiet-note">
        Room scan: {scanDone ? "saved" : "not yet"}. Room camera: {roomReady ? "live" : "waiting"}.
      </p>
      {error ? <p className="error">{error}</p> : null}
      <div className="actions">
        <button
          type="button"
          className="primary"
          disabled={!scanDone || !roomReady || !scanBlob || !sessionId}
          onClick={() => {
            if (!scanBlob || !sessionId) return;
            onReady({
              roomSessionId: sessionId,
              roomScan: scanBlob,
              roomShot: snapVideo(roomVideoRef.current),
            });
          }}
        >
          Continue to exam
        </button>
        <button type="button" className="quiet" onClick={onBack}>Back</button>
      </div>
    </div>
  );
}
