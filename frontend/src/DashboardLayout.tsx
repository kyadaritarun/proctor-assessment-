import { useState, type ReactNode } from "react";
import type { StaffPortal } from "./api";
import { UI } from "./ui";

export interface DashboardNavItem {
  id: string;
  label: string;
  description?: string;
  badge?: string | number;
  badgeTone?: "neutral" | "accent" | "warn";
  icon: "users" | "book" | "link" | "id" | "spark" | "shield" | "activity" | "check";
}

export interface DashboardKpi {
  label: string;
  value: string | number;
  sub: string;
  tone?: "default" | "ok" | "warn" | "danger";
  icon?: DashboardNavItem["icon"];
}

interface DashboardLayoutProps {
  portal: StaffPortal;
  workspaceLabel: string;
  liveText: string;
  liveTitle: string;
  pageTitle: string;
  pageSubtitle: string;
  navItems: DashboardNavItem[];
  activeNav: string;
  onSelectNav: (id: string) => void;
  kpis?: DashboardKpi[];
  topActions?: ReactNode;
  sidebarExtra?: ReactNode;
  error?: string;
  onSignOut: () => void;
  children: ReactNode;
}

const KPI_BORDER: Record<NonNullable<DashboardKpi["tone"]>, string> = {
  default: "border-t-[#0e2744]",
  ok: "border-t-emerald-600",
  warn: "border-t-amber-500",
  danger: "border-t-red-600",
};

const KPI_ICON_TONE: Record<NonNullable<DashboardKpi["tone"]>, string> = {
  default: "bg-slate-100 text-[#0e2744]",
  ok: "bg-emerald-50 text-emerald-700",
  warn: "bg-amber-50 text-amber-700",
  danger: "bg-red-50 text-red-700",
};

const BADGE_TONE: Record<NonNullable<DashboardNavItem["badgeTone"]>, string> = {
  neutral: "bg-white/10 text-slate-200",
  accent: "bg-sky-400/20 text-sky-300",
  warn: "bg-amber-400/25 text-amber-200",
};

function NavIcon({ name }: { name: DashboardNavItem["icon"] }) {
  const common = {
    width: 18,
    height: 18,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.9,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true,
  };

  switch (name) {
    case "users":
      return (
        <svg {...common}>
          <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
          <circle cx="9" cy="7" r="4" />
          <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
          <path d="M16 3.13a4 4 0 0 1 0 7.75" />
        </svg>
      );
    case "book":
      return (
        <svg {...common}>
          <path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20" />
          <path d="M8 7h8" />
          <path d="M8 11h6" />
        </svg>
      );
    case "link":
      return (
        <svg {...common}>
          <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
          <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
        </svg>
      );
    case "id":
      return (
        <svg {...common}>
          <rect x="2" y="5" width="20" height="14" rx="2" />
          <circle cx="8" cy="12" r="2" />
          <path d="M14 10h4" />
          <path d="M14 14h4" />
        </svg>
      );
    case "spark":
      return (
        <svg {...common}>
          <path d="M12 3l1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2L12 3z" />
        </svg>
      );
    case "shield":
      return (
        <svg {...common}>
          <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
          <path d="m9 12 2 2 4-4" />
        </svg>
      );
    case "activity":
      return (
        <svg {...common}>
          <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
        </svg>
      );
    case "check":
      return (
        <svg {...common}>
          <path d="M9 11l3 3L22 4" />
          <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
        </svg>
      );
  }
}

export function DashboardLayout({
  portal,
  workspaceLabel,
  liveText,
  liveTitle,
  pageTitle,
  pageSubtitle,
  navItems,
  activeNav,
  onSelectNav,
  kpis,
  topActions,
  sidebarExtra,
  error,
  onSignOut,
  children,
}: DashboardLayoutProps) {
  const [drawerOpen, setDrawerOpen] = useState(false);

  return (
    <div className="min-h-screen flex bg-slate-100 text-slate-900 print:block print:bg-white">
      {drawerOpen ? (
        <button
          type="button"
          className="fixed inset-0 z-30 bg-slate-950/50 lg:hidden print:hidden"
          aria-label="Close navigation menu"
          onClick={() => setDrawerOpen(false)}
        />
      ) : null}

      <aside
        aria-label="Dashboard navigation"
        className={`fixed inset-y-0 left-0 z-40 flex w-72 flex-none flex-col gap-5 overflow-y-auto border-r border-slate-800/80 bg-gradient-to-b from-[#0b192c] to-[#0f233d] px-3.5 py-4 text-slate-200 shadow-2xl transition-transform duration-200 lg:sticky lg:top-0 lg:h-screen lg:translate-x-0 lg:shadow-none print:hidden ${
          drawerOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="flex items-center gap-2.5 border-b border-white/10 px-2 pb-3.5">
          <div
            className="grid h-9 w-9 flex-none place-items-center rounded-xl border border-sky-300/30 bg-sky-400/15 text-sky-300"
            aria-hidden="true"
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1">
              <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
              <circle cx="12" cy="11" r="2.5" />
            </svg>
          </div>
          <div className="min-w-0 flex-1">
            <strong className="block truncate text-sm font-bold text-slate-50">Proctor Assessment</strong>
            <span className="block text-[11px] font-semibold uppercase tracking-wider text-slate-300/75">
              {workspaceLabel}
            </span>
          </div>
          <span
            title={liveTitle}
            className="inline-flex flex-none items-center gap-1.5 rounded-full bg-emerald-400/15 px-2 py-0.5 text-[11px] font-bold uppercase tracking-wider text-emerald-300"
          >
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
            {liveText}
          </span>
        </div>

        <div className="grid gap-2">
          <span className="px-2.5 text-[11px] font-bold uppercase tracking-widest text-slate-400/80">
            Sections
          </span>
          <nav className="grid gap-1" role="tablist" aria-orientation="vertical" aria-label={workspaceLabel}>
            {navItems.map((item) => {
              const active = item.id === activeNav;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => {
                    onSelectNav(item.id);
                    setDrawerOpen(false);
                  }}
                  className={`flex w-full items-center gap-3 rounded-xl border px-2.5 py-2.5 text-left transition ${
                    active
                      ? "border-blue-400/35 bg-gradient-to-r from-blue-600/25 to-blue-500/10 text-white shadow-[inset_3px_0_0_#60a5fa]"
                      : "border-transparent text-slate-300 hover:bg-white/5 hover:text-white"
                  }`}
                >
                  <span
                    className={`grid h-8 w-8 flex-none place-items-center rounded-lg transition ${
                      active ? "bg-blue-600 text-white" : "bg-white/5 text-slate-400"
                    }`}
                  >
                    <NavIcon name={item.icon} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <strong className="block text-[13.5px] font-semibold leading-tight">{item.label}</strong>
                    {item.description ? (
                      <small className="block truncate text-[11.5px] text-slate-400">
                        {item.description}
                      </small>
                    ) : null}
                  </span>
                  {item.badge !== undefined ? (
                    <span
                      className={`flex-none rounded-full px-2 py-0.5 text-[11px] font-bold tabular-nums ${
                        BADGE_TONE[item.badgeTone ?? "neutral"]
                      }`}
                    >
                      {item.badge}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </nav>
        </div>

        {sidebarExtra}

        <div className="mt-auto grid gap-3 border-t border-white/10 pt-3.5">
          <div className="grid gap-1.5">
            <span className="px-2.5 text-[11px] font-bold uppercase tracking-widest text-slate-400/80">
              Portals
            </span>
            <div className="grid gap-1">
              <a
                href="#/proctor"
                className={`block rounded-lg px-2.5 py-1.5 text-[13px] font-semibold no-underline transition ${
                  portal === "proctor"
                    ? "bg-white/10 text-white"
                    : "text-slate-400 hover:bg-white/5 hover:text-slate-100"
                }`}
              >
                Proctor console
              </a>
              <a
                href="#/admin"
                className={`block rounded-lg px-2.5 py-1.5 text-[13px] font-semibold no-underline transition ${
                  portal === "admin"
                    ? "bg-white/10 text-white"
                    : "text-slate-400 hover:bg-white/5 hover:text-slate-100"
                }`}
              >
                Admin panel
              </a>
              <a
                href="#/"
                className="block rounded-lg px-2.5 py-1.5 text-[13px] font-semibold text-slate-400 no-underline transition hover:bg-white/5 hover:text-slate-100"
              >
                Candidate portal
              </a>
            </div>
          </div>

          <button
            type="button"
            onClick={onSignOut}
            className="w-full rounded-lg border border-white/20 bg-white/5 px-3 py-2 text-[13px] font-semibold text-slate-200 transition hover:border-red-400/40 hover:bg-red-500/15 hover:text-white"
          >
            Sign out of {portal === "admin" ? "Admin" : "Proctor"}
          </button>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 bg-white px-4 py-3.5 lg:px-7 print:hidden">
          <div className="flex min-w-0 items-center gap-3">
            <button
              type="button"
              aria-label="Open navigation menu"
              onClick={() => setDrawerOpen((prev) => !prev)}
              className="grid h-9 w-9 flex-none place-items-center rounded-lg border border-slate-300 bg-white text-slate-900 lg:hidden"
            >
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <line x1="3" y1="6" x2="21" y2="6" />
                <line x1="3" y1="12" x2="21" y2="12" />
                <line x1="3" y1="18" x2="21" y2="18" />
              </svg>
            </button>
            <div className="min-w-0">
              <p className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
                {workspaceLabel} <span className="mx-1 text-slate-400">/</span> {pageTitle}
              </p>
              <h1 className="text-xl font-bold tracking-tight text-slate-900">{pageTitle}</h1>
              <p className="mt-0.5 text-xs text-slate-500">{pageSubtitle}</p>
            </div>
          </div>
          {topActions ? <div className="flex flex-wrap items-center gap-2.5">{topActions}</div> : null}
        </header>

        <main className="mx-auto grid w-full max-w-[1640px] gap-5 px-4 py-5 pb-10 lg:px-7 print:max-w-none print:p-0">
          {error ? <p className={UI.errorBox}>{error}</p> : null}

          {kpis && kpis.length > 0 ? (
            <section
              aria-label="Workspace metrics"
              className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-4 print:hidden"
            >
              {kpis.map((kpi) => {
                const tone = kpi.tone ?? "default";
                return (
                  <div
                    key={kpi.label}
                    className={`grid gap-1.5 rounded-xl border border-slate-200 border-t-[3px] bg-white px-4 py-4 shadow-xs ${KPI_BORDER[tone]}`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11.5px] font-bold uppercase tracking-wider text-slate-500">
                        {kpi.label}
                      </span>
                      {kpi.icon ? (
                        <span
                          aria-hidden="true"
                          className={`grid h-7 w-7 place-items-center rounded-lg ${KPI_ICON_TONE[tone]}`}
                        >
                          <NavIcon name={kpi.icon} />
                        </span>
                      ) : null}
                    </div>
                    <strong className="text-3xl font-bold leading-none tabular-nums text-[#0e2744]">
                      {kpi.value}
                    </strong>
                    <span className="text-xs text-slate-500">{kpi.sub}</span>
                  </div>
                );
              })}
            </section>
          ) : null}

          <div className="grid min-w-0 gap-5">{children}</div>
        </main>
      </div>
    </div>
  );
}
