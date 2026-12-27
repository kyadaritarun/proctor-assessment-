import { desktopBridge } from "./desktop";

export function snapVideo(video, width = 320, height = 240) {
  if (!video || video.readyState < 2 || video.videoWidth === 0) return undefined;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) return undefined;
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", 0.62);
}

export async function listVideoDevices() {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const devices = await navigator.mediaDevices.enumerateDevices();
  return devices.filter((device) => device.kind === "videoinput");
}

export async function openCamera(deviceId) {
  return navigator.mediaDevices.getUserMedia({
    video: deviceId ? { deviceId: { exact: deviceId } } : { facingMode: "environment" },
    audio: false,
  });
}

export const ENTIRE_SCREEN_MESSAGE = "Share the entire screen. A Chrome tab or a window is not enough.";

export function isEntireScreenShare(
  settings,
  screenSize,
) {
  if (settings.displaySurface === "monitor") return true;
  if (settings.displaySurface === "window" || settings.displaySurface === "browser") return false;
  const width = settings.width ?? 0;
  const height = settings.height ?? 0;
  return width >= screenSize.width * 0.9 && height >= screenSize.height * 0.9;
}

export async function openScreen() {
  let stream;
  try {
    stream = await navigator.mediaDevices.getDisplayMedia({
      video: {
        frameRate: 4,
        displaySurface: "monitor",
      },
      audio: false,
      preferCurrentTab: false,
      selfBrowserSurface: "exclude",
      surfaceSwitching: "exclude",
      monitorTypeSurfaces: "include",
    });
  } catch (error) {
    if (error instanceof DOMException && (error.name === "NotAllowedError" || error.name === "AbortError")) {
      throw error;
    }
    stream = await navigator.mediaDevices.getDisplayMedia({
      video: {
        frameRate: 4,
        displaySurface: "monitor",
      },
      audio: false,
    });
  }
  const track = stream.getVideoTracks()[0];
  const settings = track?.getSettings() ?? {};
  const logicalScreen = {
    width: window.screen.width,
    height: window.screen.height,
  };
  const screenSize = {
    width: logicalScreen.width * (window.devicePixelRatio || 1),
    height: logicalScreen.height * (window.devicePixelRatio || 1),
  };
  const desktopMonitorOk =
    Boolean(desktopBridge()) &&
    settings.displaySurface !== "window" &&
    settings.displaySurface !== "browser" &&
    isEntireScreenShare(settings, logicalScreen);
  if (!track || (!desktopMonitorOk && !isEntireScreenShare(settings, screenSize))) {
    stream.getTracks().forEach((item) => item.stop());
    throw new Error(ENTIRE_SCREEN_MESSAGE);
  }
  return stream;
}

export function recordStream(stream, timesliceMs, onChunk) {
  const mime = MediaRecorder.isTypeSupported("video/webm;codecs=vp8") ? "video/webm;codecs=vp8" : "video/webm";
  const recorder = new MediaRecorder(stream, { mimeType: mime, videoBitsPerSecond: 250_000 });
  recorder.ondataavailable = (event) => {
    if (event.data && event.data.size > 0) onChunk(event.data);
  };
  recorder.start(timesliceMs);
  return recorder;
}

export async function recordClip(stream, durationMs, signal) {
  if (signal?.aborted) {
    throw new Error("Secondary room camera disconnected");
  }
  const chunks = [];
  const recorder = recordStream(stream, 1000, (blob) => chunks.push(blob));
  await new Promise((resolve, reject) => {
    const done = () => {
      signal?.removeEventListener("abort", onAbort);
      window.clearTimeout(timer);
      resolve(undefined);
    };
    const onAbort = () => {
      window.clearTimeout(timer);
      if (recorder.state !== "inactive") recorder.stop();
      reject(new Error("Secondary room camera disconnected"));
    };
    const timer = window.setTimeout(done, durationMs);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
  if (recorder.state !== "inactive") recorder.stop();
  await new Promise((resolve) => {
    recorder.onstop = () => resolve(undefined);
    window.setTimeout(resolve, 800);
  });
  if (signal?.aborted) {
    throw new Error("Secondary room camera disconnected");
  }
  return new Blob(chunks, { type: recorder.mimeType || "video/webm" });
}
