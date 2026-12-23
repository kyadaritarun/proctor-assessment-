import type { ProfileId } from "./profiles";

const VALID_PROFILES = new Set<ProfileId>(["practice", "hiring", "senior", "licensure"]);

function readEnvVar(key: string): string | undefined {
  const env = (typeof import.meta !== "undefined" ? import.meta.env : undefined) as
    | Record<string, string | undefined>
    | undefined;
  if (!env) return undefined;
  switch (key) {
    case "VITE_APP_ENV":
      return import.meta.env.VITE_APP_ENV;
    case "VITE_APP_URL":
      return import.meta.env.VITE_APP_URL;
    case "VITE_EXAM_TITLE":
      return import.meta.env.VITE_EXAM_TITLE;
    case "VITE_EXAM_PROFILE":
      return import.meta.env.VITE_EXAM_PROFILE;
    case "VITE_API_TARGET":
      return import.meta.env.VITE_API_TARGET;
    case "VITE_API_BASE":
      return import.meta.env.VITE_API_BASE;
    case "VITE_DEV_PORT":
      return import.meta.env.VITE_DEV_PORT;
    case "VITE_LOOK_AWAY_DEG":
      return import.meta.env.VITE_LOOK_AWAY_DEG;
    case "VITE_FACE_MATCH_MAX_DISTANCE":
      return import.meta.env.VITE_FACE_MATCH_MAX_DISTANCE;
    case "VITE_ID_RECHECK_MS":
      return import.meta.env.VITE_ID_RECHECK_MS;
    case "VITE_DEVICE_CHECK_MS":
      return import.meta.env.VITE_DEVICE_CHECK_MS;
    case "VITE_BG_SCAN_MS":
      return import.meta.env.VITE_BG_SCAN_MS;
    case "VITE_MEDIAPIPE_WASM_URL":
      return import.meta.env.VITE_MEDIAPIPE_WASM_URL;
    case "VITE_MEDIAPIPE_MODEL_URL":
      return import.meta.env.VITE_MEDIAPIPE_MODEL_URL;
    case "VITE_FACE_MODEL_URI":
      return import.meta.env.VITE_FACE_MODEL_URI;
    default:
      return env[key];
  }
}

export function envString(key: string, fallback: string): string {
  const value = readEnvVar(key);
  return typeof value === "string" && value.trim().length > 0 ? value.trim() : fallback;
}

export function envNumber(key: string, fallback: number): number {
  const value = readEnvVar(key);
  if (typeof value !== "string" || value.trim().length === 0) return fallback;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

export function envProfile(key: string, fallback: ProfileId): ProfileId {
  const candidate = envString(key, fallback) as ProfileId;
  return VALID_PROFILES.has(candidate) ? candidate : fallback;
}
