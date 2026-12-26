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

export async function openScreen(): Promise<MediaStream> {
  return navigator.mediaDevices.getDisplayMedia({
    video: { frameRate: 4 },
    audio: false,
  });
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
