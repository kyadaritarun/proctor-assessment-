import { useEffect, useRef, useState } from "react";
import { postRoomFrame } from "./api";
import { openCamera, snapVideo } from "./sessionMedia";

export function RoomCamera() {
  const params = new URLSearchParams(window.location.hash.split("?")[1] ?? "");
  const sessionId = params.get("session") ?? "";
  const token = params.get("token") ?? "";
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [error, setError] = useState("");
  const [live, setLive] = useState(false);

  useEffect(() => {
    let stream: MediaStream | null = null;
    let timer = 0;
    let stopped = false;
    void openCamera()
      .then((opened) => {
        if (stopped) {
          opened.getTracks().forEach((track) => track.stop());
          return;
        }
        stream = opened;
        if (videoRef.current) {
          videoRef.current.srcObject = opened;
          void videoRef.current.play().catch(() => undefined);
        }
        setLive(true);
        timer = window.setInterval(() => {
          const shot = snapVideo(videoRef.current);
          if (shot && sessionId && token) void postRoomFrame(sessionId, token, shot).catch(() => undefined);
        }, 2000);
      })
      .catch(() => setError("Allow the camera on this phone, then keep this page open."));
    return () => {
      stopped = true;
      window.clearInterval(timer);
      stream?.getTracks().forEach((track) => track.stop());
    };
  }, [sessionId, token]);

  return (
    <div className="kiosk">
      <section className="sheet">
        <header className="sheet-head">
          <div>
            <p className="mark">Proctor Assessment</p>
            <h1>Room camera</h1>
            <p>Keep this phone pointed at the desk and the candidate. The laptop camera stays on the face.</p>
          </div>
        </header>
        <div className="sheet-body">
          <video ref={videoRef} autoPlay playsInline muted className="room-phone-video" aria-label="Room camera" />
          {error ? <p className="error">{error}</p> : null}
          <p className="quiet-note">{live ? "Room camera is live." : "Opening the room camera…"}</p>
        </div>
      </section>
    </div>
  );
}
