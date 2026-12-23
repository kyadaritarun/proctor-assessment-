import { useCallback, useEffect, useId, useRef, useState, type DragEvent } from "react";
import type { FaceMatchResult } from "./faceMatch";
import {
  captureLiveFace,
  compareFaceEmbeddings,
  extractReferenceFace,
  extractReferenceFromUrl,
  loadFaceModels,
  type ExtractedFace,
} from "./faceVerify";

export interface VerifiedIdentity {
  result: FaceMatchResult;
  liveShot: string;
  refShot: string;
}

interface VerifyStepProps {
  attach: (node: HTMLVideoElement | null) => void;
  cameraReady: boolean;
  headCentered: boolean;
  faceCount: number;
  blinkCount: number;
  lightingIssue: string | null;
  presetRefUrl?: string | null;
  lockedReference?: boolean;
  startError: string;
  canStart: boolean;
  refFace: ExtractedFace | null;
  liveFace: ExtractedFace | null;
  onRefFace: (face: ExtractedFace | null) => void;
  onLiveFace: (face: ExtractedFace | null) => void;
  onBack: () => void;
  onStart: (verified: VerifiedIdentity) => void;
}

export function VerifyStep({
  attach,
  cameraReady,
  headCentered,
  faceCount,
  blinkCount,
  lightingIssue,
  presetRefUrl = null,
  lockedReference = false,
  startError,
  canStart,
  refFace,
  liveFace,
  onRefFace,
  onLiveFace,
  onBack,
  onStart,
}: VerifyStepProps) {
  const inputId = useId();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const initialBlinkRef = useRef(blinkCount);
  const [modelsReady, setModelsReady] = useState(false);
  const [modelError, setModelError] = useState("");
  const [refBusy, setRefBusy] = useState(false);
  const [liveBusy, setLiveBusy] = useState(false);
  const [refError, setRefError] = useState("");
  const [liveError, setLiveError] = useState("");
  const [dragging, setDragging] = useState(false);

  const livenessConfirmed = blinkCount > initialBlinkRef.current || Boolean(liveFace);

  const setVideoRef = useCallback(
    (node: HTMLVideoElement | null) => {
      videoRef.current = node;
      attach(node);
    },
    [attach],
  );

  useEffect(() => {
    let active = true;
    loadFaceModels()
      .then(() => {
        if (active) setModelsReady(true);
      })
      .catch(() => {
        if (active) setModelError("Face verification models failed to load. Check your connection and reload.");
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!modelsReady || !presetRefUrl || refFace) return;
    let active = true;
    setRefBusy(true);
    setRefError("");
    extractReferenceFromUrl(presetRefUrl)
      .then((extracted) => {
        if (active) onRefFace(extracted);
      })
      .catch((error) => {
        if (active) setRefError(error instanceof Error ? error.message : "Could not process administrator photo.");
      })
      .finally(() => {
        if (active) setRefBusy(false);
      });
    return () => {
      active = false;
    };
  }, [modelsReady, presetRefUrl, refFace, onRefFace]);

  const matchResult: FaceMatchResult | null =
    refFace && liveFace ? compareFaceEmbeddings(refFace, liveFace) : null;

  async function handleFile(file: File | undefined) {
    if (!file) return;
    setRefError("");
    setRefBusy(true);
    try {
      const extracted = await extractReferenceFace(file);
      onRefFace(extracted);
    } catch (error) {
      onRefFace(null);
      setRefError(error instanceof Error ? error.message : "Could not process the uploaded photo.");
    } finally {
      setRefBusy(false);
    }
  }

  async function handleCapture() {
    if (!videoRef.current) return;
    setLiveError("");
    setLiveBusy(true);
    try {
      const extracted = await captureLiveFace(videoRef.current);
      onLiveFace(extracted);
    } catch (error) {
      setLiveError(error instanceof Error ? error.message : "Could not capture the live camera photo.");
    } finally {
      setLiveBusy(false);
    }
  }

  function onDrop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    setDragging(false);
    void handleFile(event.dataTransfer.files[0]);
  }

  const liveStatus = !cameraReady
    ? "Camera waiting"
    : liveFace
      ? "Captured"
      : faceCount === 0
        ? "No face"
        : faceCount > 1
          ? "One face only"
          : headCentered
            ? "Ready"
            : "Look at screen";

  const liveBadgeClass = liveFace
    ? "v-badge ok"
    : !cameraReady || !headCentered
      ? "v-badge warn"
      : "v-badge ready";

  return (
    <div className="verify-wrap">
      <div className="verify-top">
        <div>
          <h2>Identity verification</h2>
          <p className="quiet-note">
            Upload a clear front-facing photo (ID or portrait) and capture a live photo to verify your identity before the exam opens.
          </p>
        </div>
        <span className={modelError ? "v-badge fail" : modelsReady ? "v-badge ok" : "v-badge"}>
          {modelError ? "Model error" : modelsReady ? "Biometric engine ready" : "Loading models..."}
        </span>
      </div>

      {modelError ? <p className="error">{modelError}</p> : null}
      {startError ? <p className="error">{startError}</p> : null}

      <div className="verify-grid">
        <section className="verify-card" aria-label="Reference photo upload">
          <header className="verify-head">
            <strong>1. Reference photo</strong>
            <span className={refError ? "v-badge fail" : refFace ? "v-badge ok" : "v-badge"}>
              {refBusy ? "Scanning..." : refError ? "Needs retry" : refFace ? "Face locked" : "Required"}
            </span>
          </header>

          <input
            ref={fileInputRef}
            id={inputId}
            className="visually-hidden"
            type="file"
            accept="image/jpeg,image/png,image/webp"
            onChange={(event) => {
              void handleFile(event.target.files?.[0]);
              event.target.value = "";
            }}
          />

          {refFace ? (
            <div className="verify-stage">
              <img className="verify-img" src={refFace.previewUrl} alt="Uploaded reference photo" />
              <span className="verify-chip ok">Single face · {Math.round(refFace.score * 100)}% clarity</span>
            </div>
          ) : (
            <label
              htmlFor={inputId}
              className={dragging ? "upload-drop dragging" : "upload-drop"}
              onDragOver={(event) => {
                event.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={onDrop}
            >
              <strong>{refBusy ? "Analyzing uploaded photo..." : "Upload ID or portrait photo"}</strong>
              <span>Drag and drop or click to browse (JPG, PNG, WebP)</span>
            </label>
          )}

          {refError ? <p className="verify-msg fail">{refError}</p> : null}

          <div className="verify-actions">
            {lockedReference ? (
              <span className="quiet-note">Pre-registered ID photo locked by administrator.</span>
            ) : (
              <button
                type="button"
                className="quiet"
                disabled={refBusy || !modelsReady}
                onClick={() => fileInputRef.current?.click()}
              >
                {refFace ? "Replace photo" : "Choose photo"}
              </button>
            )}
          </div>
        </section>

        <section className="verify-card" aria-label="Live camera capture">
          <header className="verify-head">
            <strong>2. Live camera photo</strong>
            <span className={liveBadgeClass}>{liveBusy ? "Capturing..." : liveStatus}</span>
          </header>

          <div className="verify-stage verify-cam">
            <video
              ref={setVideoRef}
              autoPlay
              playsInline
              muted
              aria-label="Live camera preview for identity check"
            />
            {liveFace ? (
              <img className="verify-img verify-shot" src={liveFace.previewUrl} alt="Captured live photo" />
            ) : (
              <div className={headCentered ? "verify-oval ok" : "verify-oval warn"} aria-hidden="true" />
            )}
            {liveFace ? (
              <span className="verify-chip ok">Live capture · {Math.round(liveFace.score * 100)}% clarity</span>
            ) : !headCentered && cameraReady ? (
              <span className="verify-chip warn">Center your face inside the oval</span>
            ) : !livenessConfirmed && cameraReady ? (
              <span className="verify-chip warn">Blink once naturally to confirm live presence</span>
            ) : null}
          </div>

          <p className={livenessConfirmed ? "verify-msg pass" : "verify-msg"}>
            {livenessConfirmed ? "Active liveness confirmed." : "Liveness check: blink once before capturing."}
          </p>
          {lightingIssue && !liveFace ? <p className="verify-msg fail">{lightingIssue}</p> : null}
          {liveError ? <p className="verify-msg fail">{liveError}</p> : null}

          <div className="verify-actions">
            {liveFace ? (
              <button
                type="button"
                className="quiet"
                disabled={liveBusy}
                onClick={() => {
                  setLiveError("");
                  initialBlinkRef.current = blinkCount;
                  onLiveFace(null);
                }}
              >
                Retake live photo
              </button>
            ) : (
              <button
                type="button"
                className="primary"
                disabled={!modelsReady || !cameraReady || !headCentered || !livenessConfirmed || liveBusy}
                onClick={() => void handleCapture()}
              >
                {liveBusy ? "Verifying..." : refFace ? "Capture & Verify" : "Capture live photo"}
              </button>
            )}
          </div>
        </section>
      </div>

      {matchResult ? (
        <div
          className={matchResult.matched ? "verify-result pass" : "verify-result fail"}
          role="status"
          aria-live="polite"
        >
          <div className="verify-result-head">
            <span className={matchResult.matched ? "v-badge ok" : "v-badge fail"}>
              {matchResult.matched ? "Verified match" : "Face mismatch"}
            </span>
            <strong>{matchResult.confidence}% biometric similarity</strong>
          </div>
          <div className="score-track" aria-hidden="true">
            <div
              className={matchResult.matched ? "score-fill pass" : "score-fill fail"}
              style={{ width: `${matchResult.confidence}%` }}
            />
            <span className="score-cutoff" style={{ left: `${matchResult.thresholdConfidence}%` }} />
          </div>
          <p>{matchResult.summary}</p>
        </div>
      ) : (
        <div className="verify-result pending">
          <p className="quiet-note">
            {!refFace && !liveFace
              ? "Upload a reference photo and capture your live photo to run identity matching."
              : !refFace
                ? "Live photo captured. Upload your reference photo on the left to complete matching."
                : "Reference photo locked. Center your face on the right and click Capture & Verify."}
          </p>
        </div>
      )}

      <div className="actions">
        <button
          type="button"
          className="primary"
          disabled={!matchResult?.matched || !canStart || refBusy || liveBusy || !liveFace}
          onClick={() => {
            if (matchResult?.matched && liveFace && refFace) {
              onStart({ result: matchResult, liveShot: liveFace.shotUrl, refShot: refFace.shotUrl });
            }
          }}
        >
          Start exam
        </button>
        <button type="button" className="quiet" onClick={onBack}>Back</button>
      </div>
    </div>
  );
}
