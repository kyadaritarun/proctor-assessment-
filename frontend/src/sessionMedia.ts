import { desktopBridge } from "./desktop";

export function snapVideo(video: HTMLVideoElement | null, width = 320, height = 240): string | undefined {
  if (!video || video.readyState < 2 || video.videoWidth === 0) return undefined;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) return undefined;
  ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", 0.62);
}

export async function listVideoDevices(): Promise<MediaDeviceInfo[]> {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const devices = await navigator.mediaDevices.enumerateDevices();
  return devices.filter((device) => device.kind === "videoinput");
}

export async function openCamera(deviceId?: string): Promise<MediaStream> {
  return navigator.mediaDevices.getUserMedia({
    video: deviceId ? { deviceId: { exact: deviceId } } : { facingMode: "environment" },
    audio: false,
  });
}

export const ENTIRE_SCREEN_MESSAGE = "Share the entire screen. A Chrome tab or a window is not enough.";

export function isEntireScreenShare(
  settings: { displaySurface?: string; width?: number; height?: number },
  screenSize: { width: number; height: number },
): boolean {
  if (settings.displaySurface === "monitor") return true;
  if (settings.displaySurface === "window" || settings.displaySurface === "browser") return false;
  const width = settings.width ?? 0;
  const height = settings.height ?? 0;
  return width >= screenSize.width * 0.9 && height >= screenSize.height * 0.9;
}

export async function openScreen(): Promise<MediaStream> {
  let stream: MediaStream;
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
    } as DisplayMediaStreamOptions);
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

export function recordStream(stream: MediaStream, timesliceMs: number, onChunk: (blob: Blob) => void): MediaRecorder {
  const mime = MediaRecorder.isTypeSupported("video/webm;codecs=vp8") ? "video/webm;codecs=vp8" : "video/webm";
  const recorder = new MediaRecorder(stream, { mimeType: mime, videoBitsPerSecond: 250_000 });
  recorder.ondataavailable = (event) => {
    if (event.data && event.data.size > 0) onChunk(event.data);
  };
  recorder.start(timesliceMs);
  return recorder;
}

export async function recordClip(stream: MediaStream, durationMs: number): Promise<Blob> {
  const chunks: Blob[] = [];
  const recorder = recordStream(stream, 1000, (blob) => chunks.push(blob));
  await new Promise((resolve) => window.setTimeout(resolve, durationMs));
  if (recorder.state !== "inactive") recorder.stop();
  await new Promise((resolve) => {
    recorder.onstop = () => resolve(undefined);
    window.setTimeout(resolve, 800);
  });
  return new Blob(chunks, { type: recorder.mimeType || "video/webm" });
}
