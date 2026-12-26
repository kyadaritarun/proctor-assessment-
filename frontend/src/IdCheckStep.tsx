import { useId, useState, type DragEvent } from "react";
import { createIdCheck } from "./api";
import { UI } from "./ui";

interface IdCheckStepProps {
  candidateName: string;
  inviteCode?: string;
  onApproved: (idCheckId: string, checkToken?: string) => void;
}

export function IdCheckStep({ candidateName, inviteCode, onApproved }: IdCheckStepProps) {
  const inputId = useId();
  const [preview, setPreview] = useState("");
  const [fileName, setFileName] = useState("");
  const [docType, setDocType] = useState("");
  const [dragging, setDragging] = useState(false);
  const [status, setStatus] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function onFile(file: File | undefined) {
    if (!file || busy) return;
    setFileName(file.name);
    setDocType("");
    setStatus("");
    setError("");
    setMessage("");
    setBusy(true);
    try {
      const shot = await resizeIdPhoto(file);
      setPreview(shot);
      const created = await createIdCheck({ candidateName, inviteCode, idShot: shot });
      setStatus(created.status);
      setDocType(created.documentType || "");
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

  function handleDrop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setDragging(false);
    if (busy) return;
    void onFile(event.dataTransfer.files?.[0]);
  }

  return (
    <div className="grid gap-5 border-b border-slate-200 pb-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1">
          <span className="text-[11px] font-bold uppercase tracking-wider text-blue-700">
            Identity verification · Step 1
          </span>
          <h2 className="text-xl font-bold tracking-tight text-[#0e2744]">Centre ID check</h2>
          <p className="max-w-xl text-sm text-slate-600">
            Upload a clear photo of your PAN card, Aadhaar card, or e-Aadhaar letter. Automated verification checks document readability before opening your assessment.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700 ring-1 ring-slate-200">
            PAN Card
          </span>
          <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700 ring-1 ring-slate-200">
            Aadhaar / e-Aadhaar
          </span>
        </div>
      </div>

      <input
        id={inputId}
        type="file"
        className="sr-only"
        accept="image/jpeg,image/png,image/webp,image/bmp,.jpg,.jpeg,.png,.webp"
        disabled={busy}
        onChange={(event) => {
          void onFile(event.target.files?.[0]);
          event.target.value = "";
        }}
      />

      <div className="grid grid-cols-1 gap-4 md:grid-cols-[1.15fr_0.85fr] items-stretch">
        <label
          htmlFor={inputId}
          onDragOver={(event) => {
            event.preventDefault();
            if (!busy) setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={handleDrop}
          className={`flex flex-col items-center justify-center gap-3 rounded-xl border-2 border-dashed px-5 py-7 text-center transition ${
            busy
              ? "cursor-wait border-blue-300 bg-blue-50/40"
              : dragging
                ? "cursor-pointer border-[#0e2744] bg-blue-50/70 shadow-xs"
                : "cursor-pointer border-slate-300 bg-slate-50/70 hover:border-[#0e2744] hover:bg-slate-50"
          }`}
        >
          <span
            aria-hidden="true"
            className="grid h-12 w-12 place-items-center rounded-xl bg-white text-[#0e2744] shadow-xs ring-1 ring-slate-200"
          >
            <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="1.8">
              <rect x="3" y="5" width="18" height="14" rx="2" />
              <circle cx="9" cy="11" r="2" />
              <path d="M6.5 16.5c.8-1.5 2.2-2.2 3.5-2.2s2.7.7 3.5 2.2" />
              <path d="M15 10h3M15 13h3" />
            </svg>
          </span>

          <div className="grid gap-1">
            <strong className="text-sm font-bold text-[#0e2744]">
              {busy
                ? "Verifying ID card photo..."
                : fileName
                  ? `Selected: ${fileName}`
                  : "Drop your PAN or Aadhaar image here"}
            </strong>
            <span className="text-xs text-slate-500">
              Supports JPG, PNG, WebP or a phone camera photo (HEIC/PDF not supported)
            </span>
          </div>

          <span className={`mt-1 ${busy ? UI.btnSecondary : UI.btnPrimary}`}>
            {busy ? "Checking document..." : preview ? "Upload another photo" : "Choose ID photo"}
          </span>

          <span className="text-[11px] font-medium text-slate-400">
            Encrypted at rest · Reviewed only by exam proctors
          </span>
        </label>

        <div className="flex flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xs">
          <div className="flex items-center justify-between gap-2 border-b border-slate-200/80 bg-slate-50 px-3.5 py-2.5">
            <span className={UI.label}>{preview ? "Uploaded document preview" : "Photo guidelines"}</span>
            {busy ? (
              <span className="rounded-full bg-blue-50 px-2.5 py-0.5 text-[11px] font-bold text-blue-700 ring-1 ring-blue-200">
                Scanning
              </span>
            ) : status === "approved" ? (
              <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-bold text-emerald-700 ring-1 ring-emerald-200">
                Approved{docType ? ` · ${docType.toUpperCase()}` : ""}
              </span>
            ) : error ? (
              <span className="rounded-full bg-red-50 px-2.5 py-0.5 text-[11px] font-bold text-red-700 ring-1 ring-red-200">
                Needs clearer photo
              </span>
            ) : null}
          </div>

          {preview ? (
            <div className="grid flex-1 place-items-center bg-slate-100/80 p-3">
              <img
                className="max-h-56 w-auto max-w-full rounded-lg border border-slate-200 bg-white object-contain shadow-xs"
                src={preview}
                alt="Uploaded ID card"
              />
            </div>
          ) : (
            <ul className="grid flex-1 content-center gap-2.5 p-4 text-xs text-slate-600">
              <li className="flex items-start gap-2">
                <span className="mt-0.5 grid h-4 w-4 flex-none place-items-center rounded-full bg-emerald-50 text-[10px] font-bold text-emerald-700 ring-1 ring-emerald-200">
                  1
                </span>
                <span>Place the card flat in bright, even light without flash glare.</span>
              </li>
              <li className="flex items-start gap-2">
                <span className="mt-0.5 grid h-4 w-4 flex-none place-items-center rounded-full bg-emerald-50 text-[10px] font-bold text-emerald-700 ring-1 ring-emerald-200">
                  2
                </span>
                <span>Make sure printed name, photo, and card borders are sharp and uncropped.</span>
              </li>
              <li className="flex items-start gap-2">
                <span className="mt-0.5 grid h-4 w-4 flex-none place-items-center rounded-full bg-emerald-50 text-[10px] font-bold text-emerald-700 ring-1 ring-emerald-200">
                  3
                </span>
                <span>Only valid PAN or Aadhaar / e-Aadhaar documents are accepted.</span>
              </li>
            </ul>
          )}
        </div>
      </div>

      {busy ? (
        <div className="flex items-center gap-2.5 rounded-lg border border-blue-200 bg-blue-50 px-3.5 py-2.5 text-sm font-medium text-blue-900" role="status">
          <span className="h-4 w-4 animate-spin rounded-full border-2 border-blue-300 border-t-blue-700" aria-hidden="true" />
          <span>Checking whether this photo is a readable PAN or Aadhaar card…</span>
        </div>
      ) : null}
      {status === "approved" && message ? <p className={UI.successBox}>{message}</p> : null}
      {error ? <p className={UI.errorBox}>{error}</p> : null}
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
  const scale = Math.min(1, 960 / Math.max(width, height));
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("This file could not be opened as a photo. Upload a JPG or PNG picture of the PAN or Aadhaar card.");
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  if ("close" in source) source.close();
  return canvas.toDataURL("image/jpeg", 0.84);
}
