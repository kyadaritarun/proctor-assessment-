import { useEffect, useRef, useState } from "react";
import { postRoomFrame } from "./api";
import { openCamera, snapVideo } from "./sessionMedia";
import { UI } from "./ui";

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
        const pushFrame = () => {
          const shot = snapVideo(videoRef.current);
          if (shot && sessionId && token) void postRoomFrame(sessionId, token, shot).catch(() => undefined);
        };
        window.setTimeout(pushFrame, 400);
        timer = window.setInterval(pushFrame, 3500);
      })
      .catch(() => setError("Allow the camera on this phone, then keep this page open."));
    return () => {
      stopped = true;
      window.clearInterval(timer);
      stream?.getTracks().forEach((track) => track.stop());
    };
  }, [sessionId, token]);

  return (
    <div className="min-h-screen grid place-items-center bg-slate-100 p-4">
      <section className="w-full max-w-xl overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <header className="bg-[#0e2744] px-6 py-5 text-white">
          <p className="text-[11px] font-bold uppercase tracking-widest text-slate-300/80">
            Proctor Assessment
          </p>
          <h1 className="mt-1 text-xl font-bold">Room camera</h1>
          <p className="mt-1 text-xs text-slate-200">
            Keep this phone pointed at the desk and the candidate. The laptop camera stays on the face.
          </p>
        </header>
        <div className="grid gap-3 p-6">
          <video
            ref={videoRef}
            autoPlay
            playsInline
            muted
            className="w-full max-w-md rounded-lg bg-[#0e2744]"
            aria-label="Room camera"
          />
          {error ? <p className={UI.errorBox}>{error}</p> : null}
          <p className="text-sm text-slate-500">{live ? "Room camera is live." : "Opening the room camera…"}</p>
        </div>
      </section>
    </div>
  );
}
