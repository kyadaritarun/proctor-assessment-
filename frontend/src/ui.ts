export type PillTone = "live" | "done" | "warn" | "danger" | "neutral";

const PILL_TONES: Record<PillTone, string> = {
  live: "bg-emerald-50 text-emerald-800 ring-1 ring-emerald-600/20",
  done: "bg-slate-100 text-[#0e2744] ring-1 ring-slate-300/70",
  warn: "bg-amber-50 text-amber-800 ring-1 ring-amber-500/30",
  danger: "bg-red-50 text-red-700 ring-1 ring-red-600/25",
  neutral: "bg-slate-100 text-slate-600 ring-1 ring-slate-200",
};

export function pillClass(tone: PillTone = "neutral"): string {
  return `inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-xs font-bold ${PILL_TONES[tone]}`;
}

export const UI = {
  input:
    "w-full min-w-0 h-10 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400 transition focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15 disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-500",
  select:
    "w-full min-w-0 h-10 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 transition focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15 disabled:cursor-not-allowed disabled:bg-slate-50 disabled:text-slate-500",
  textarea:
    "w-full min-w-0 min-h-24 rounded-lg border border-slate-300 bg-white p-3 text-sm leading-relaxed text-slate-900 placeholder:text-slate-400 transition focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15",
  file:
    "w-full cursor-pointer rounded-lg border border-dashed border-slate-300 bg-slate-50 px-2.5 py-2 text-xs text-slate-600 file:mr-3 file:cursor-pointer file:rounded-md file:border file:border-slate-300 file:bg-white file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-slate-900 hover:file:bg-slate-100",
  label: "text-[11px] font-bold uppercase tracking-wider text-slate-600 leading-tight",
  field: "grid min-w-0 gap-1.5 content-start",
  card: "min-w-0 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs",
  cardHead:
    "flex flex-wrap items-center justify-between gap-3 border-b border-slate-200/80 bg-slate-50/70 px-5 py-4",
  cardTitle: "text-base font-bold text-[#0e2744]",
  cardSub: "mt-0.5 text-xs text-slate-500",
  btnPrimary:
    "inline-flex items-center justify-center gap-1.5 rounded-lg bg-[#0e2744] px-4 py-2 text-sm font-semibold text-white transition hover:bg-[#173b66] disabled:cursor-not-allowed disabled:bg-slate-300",
  btnSecondary:
    "inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-800 transition hover:bg-slate-50 hover:border-slate-400 disabled:cursor-not-allowed disabled:opacity-50",
  btnDanger:
    "inline-flex items-center justify-center gap-1.5 rounded-lg bg-red-700 px-3.5 py-2 text-sm font-semibold text-white transition hover:bg-red-800 disabled:cursor-not-allowed disabled:opacity-50",
  btnDangerOutline:
    "inline-flex items-center justify-center gap-1.5 rounded-lg border border-red-300 bg-white px-3.5 py-2 text-sm font-semibold text-red-700 transition hover:bg-red-50",
  miniPrimary:
    "inline-flex items-center justify-center rounded-md bg-[#0e2744] px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-[#173b66] disabled:cursor-not-allowed disabled:opacity-50",
  miniSubtle:
    "inline-flex items-center justify-center rounded-md border border-slate-300 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50",
  miniDanger:
    "inline-flex items-center justify-center rounded-md bg-red-700 px-2.5 py-1 text-xs font-semibold text-white transition hover:bg-red-800 disabled:cursor-not-allowed disabled:opacity-50",
  th: "whitespace-nowrap border-b border-slate-200 bg-slate-50 px-3.5 py-2.5 text-left text-[11px] font-bold uppercase tracking-wider text-slate-500",
  td: "border-b border-slate-100 px-3.5 py-3 text-sm text-slate-700 align-middle",
  mono: "font-mono text-xs text-slate-500",
  errorBox: "rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm font-medium text-red-800",
  successBox: "rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2.5 text-sm font-semibold text-emerald-800",
  kindPill:
    "inline-flex items-center rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-bold uppercase text-slate-600",
} as const;
