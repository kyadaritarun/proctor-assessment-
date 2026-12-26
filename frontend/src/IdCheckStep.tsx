import { useState } from "react";
import { createIdCheck } from "./api";

interface IdCheckStepProps {
  candidateName: string;
  inviteCode?: string;
  onApproved: (idCheckId: string, checkToken?: string) => void;
}

export function IdCheckStep({ candidateName, inviteCode, onApproved }: IdCheckStepProps) {
  const [preview, setPreview] = useState("");
  const [status, setStatus] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function onFile(file: File | undefined) {
    if (!file) return;
    setError("");
    setMessage("");
    setBusy(true);
    try {
      const shot = await resizeIdPhoto(file);
      setPreview(shot);
      const created = await createIdCheck({ candidateName, inviteCode, idShot: shot });
      setStatus(created.status);
      setMessage(created.message || "");
      if (created.status === "approved") {
        onApproved(created.id, created.checkToken);
        return;
      }
      setError(created.message || "This does not look like a PAN or Aadhaar card. Upload a clear photo of the card.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "The ID photo could not be checked.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="id-check-step">
      <h2>Centre ID check</h2>
      <p>Upload any clear photo of a PAN card, Aadhaar card, or e-Aadhaar letter. The photo is checked automatically. A normal picture cannot start a real sitting.</p>
      <label className="field">
        <span>PAN or Aadhaar photo (JPG, PNG, or phone photo)</span>
        <input
          type="file"
          accept="image/jpeg,image/png,image/webp,image/bmp,.jpg,.jpeg,.png,.webp"
          disabled={busy}
          onChange={(event) => void onFile(event.target.files?.[0])}
        />
      </label>
      {preview ? <img className="verify-img" src={preview} alt="Uploaded ID card" /> : null}
      {busy ? <p>Checking whether this is a PAN or Aadhaar card.</p> : null}
      {status === "approved" && message ? <p className="save-toast">{message}</p> : null}
      {error ? <p className="error">{error}</p> : null}
    </div>
  );
}

function unsupportedPhotoMessage(file: File): string | null {
  const name = file.name.toLowerCase();
  const type = (file.type || "").toLowerCase();
  if (name.endsWith(".heic") || name.endsWith(".heif") || type.includes("heic") || type.includes("heif")) {
    return "This phone photo is HEIC. Save or export it as JPG or PNG, then upload again.";
  }
  if (name.endsWith(".pdf") || type === "application/pdf") {
    return "Upload a photo of the card, not a PDF.";
  }
  if (type && !type.startsWith("image/")) {
    return "Upload a JPG or PNG photo of the PAN or Aadhaar card.";
  }
  return null;
}

async function bitmapFromFile(file: File): Promise<ImageBitmap | HTMLImageElement> {
  if (typeof createImageBitmap === "function") {
    try {
      return await createImageBitmap(file);
    } catch {
      // Fall through to the image element reader.
    }
  }
  const url = URL.createObjectURL(file);
  try {
    return await new Promise<HTMLImageElement>((resolve, reject) => {
      const node = new Image();
      node.onload = () => resolve(node);
      node.onerror = () => reject(new Error("unreadable"));
      node.src = url;
    });
  } finally {
    URL.revokeObjectURL(url);
  }
}

async function resizeIdPhoto(file: File): Promise<string> {
  const blocked = unsupportedPhotoMessage(file);
  if (blocked) throw new Error(blocked);
  let source: ImageBitmap | HTMLImageElement;
  try {
    source = await bitmapFromFile(file);
  } catch {
    throw new Error("This file could not be opened as a photo. Upload a JPG or PNG picture of the PAN or Aadhaar card.");
  }
  const width = "naturalWidth" in source ? source.naturalWidth || source.width : source.width;
  const height = "naturalHeight" in source ? source.naturalHeight || source.height : source.height;
  if (!width || !height) {
    throw new Error("This file could not be opened as a photo. Upload a JPG or PNG picture of the PAN or Aadhaar card.");
  }
  const canvas = document.createElement("canvas");
  const scale = Math.min(1, 1280 / Math.max(width, height));
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("This file could not be opened as a photo. Upload a JPG or PNG picture of the PAN or Aadhaar card.");
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  if ("close" in source) source.close();
  return canvas.toDataURL("image/jpeg", 0.84);
}
