import { envString } from "./config";

export interface ExamQuestion {
  id: string;
  kind: "choice" | "written";
  skill?: string;
  prompt: string;
  options: { id: string; label: string }[];
}

export const EXAM_TITLE = envString("VITE_EXAM_TITLE", "Operations judgment");
