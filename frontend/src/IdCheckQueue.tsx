import { useEffect, useMemo, useState } from "react";
import { listIdChecks, reviewIdCheck, type IdCheckRecord } from "./api";
import { pillClass, UI } from "./ui";

type StatusFilter = "all" | "approved" | "rejected";

function formatWhen(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function IdCheckQueue({
  onOpenSession,
}: {
  onOpenSession?: (attemptId: string) => void;
}) {
  const [rows, setRows] = useState<IdCheckRecord[]>([]);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [zoomRow, setZoomRow] = useState<IdCheckRecord | null>(null);
  const [error, setError] = useState("");

  function refresh() {
    void listIdChecks()
      .then((next) => {
        setRows(next);
        setError("");
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Could not load ID checks."));
  }

  useEffect(() => {
    const pull = () => {
      if (!document.hidden) refresh();
    };
    const onVis = () => {
      if (!document.hidden) refresh();
    };
    refresh();
    const id = window.setInterval(pull, 8000);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, []);

  const needle = query.trim().toLowerCase();
  const filteredRows = useMemo(() => {
    return rows.filter((row) => {
      if (statusFilter !== "all" && row.status !== statusFilter) return false;
      if (!needle) return true;
      const hay = [
        row.id,
        row.candidateName,
        row.inviteCode,
        row.attemptId,
        row.documentType,
        row.attemptSkill,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(needle);
    });
  }, [rows, statusFilter, needle]);

  return (
    <section className={UI.card}>
      <header className={UI.cardHead}>
        <div>
          <h2 className={UI.cardTitle}>ID Lookup &amp; Verification Queue ({filteredRows.length})</h2>
          <p className={UI.cardSub}>
            Search any ID check code (e.g. <span className={UI.mono}>ID-90716627</span>), candidate name, invite code, or sitting ID to identify who uploaded it.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative">
            <input
              type="search"
              placeholder="Search ID-..., name, or PA-..."
              aria-label="Search ID checks by code, candidate name, or attempt ID"
              className="h-9 w-72 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-600 focus:outline-none focus:ring-3 focus:ring-blue-600/15"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </div>
          <div className="inline-flex gap-0.5 rounded-lg bg-slate-100 p-1" role="group" aria-label="Filter ID status">
            {(
              [
                ["all", "All"],
                ["approved", "Approved"],
                ["rejected", "Rejected"],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setStatusFilter(key)}
                className={`rounded-md px-2.5 py-1 text-xs font-semibold transition ${
                  statusFilter === key
                    ? "bg-white text-[#0e2744] shadow-2xs"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
          <button type="button" className={UI.btnSecondary} onClick={refresh}>
            Refresh
          </button>
        </div>
      </header>

      <div className="p-5">
        {error ? <p className={`mb-4 ${UI.errorBox}`}>{error}</p> : null}

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
          {filteredRows.map((row) => {
            const exactIdMatch = Boolean(needle) && row.id.toLowerCase() === needle;
            return (
              <article
                key={row.id}
                className={`grid gap-2.5 rounded-xl border bg-white p-3.5 shadow-2xs transition ${
                  exactIdMatch
                    ? "border-blue-500 ring-2 ring-blue-500/20"
                    : "border-slate-200 hover:border-slate-300"
                }`}
              >
                {row.idShot ? (
                  <button
                    type="button"
                    onClick={() => setZoomRow(row)}
                    title="Click to zoom ID photo"
                    className="group relative h-44 w-full overflow-hidden rounded-lg bg-[#0e2744]"
                  >
                    <img
                      src={row.idShot}
                      alt={`Government ID for ${row.candidateName}`}
                      className="h-full w-full object-cover transition group-hover:scale-[1.02]"
                    />
                    <span className="absolute right-2 bottom-2 rounded-md bg-slate-950/75 px-2 py-0.5 text-[11px] font-semibold text-white">
                      Zoom
                    </span>
                  </button>
                ) : (
                  <div className="grid h-44 place-items-center rounded-lg bg-slate-100 text-xs text-slate-500">
                    No photo
                  </div>
                )}

                <div className="flex items-start justify-between gap-2 pt-0.5">
                  <div className="min-w-0">
                    <strong className="block truncate text-sm font-bold text-[#0e2744]">
                      {row.candidateName}
                    </strong>
                    <span className={UI.mono}>{row.id}</span>
                  </div>
                  <span
                    className={pillClass(
                      row.status === "approved" ? "live" : row.status === "rejected" ? "danger" : "warn",
                    )}
                  >
                    {row.status}
                  </span>
                </div>

                <dl className="grid gap-1 rounded-lg border border-slate-100 bg-slate-50/70 p-2.5 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <dt className="text-slate-500">Document</dt>
                    <dd className="font-semibold uppercase text-slate-800">{row.documentType || "ID"}</dd>
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <dt className="text-slate-500">Uploaded</dt>
                    <dd className="text-slate-700">{formatWhen(row.createdAt)}</dd>
                  </div>
                  {row.inviteCode ? (
                    <div className="flex items-center justify-between gap-2">
                      <dt className="text-slate-500">Invite</dt>
                      <dd className="font-mono text-slate-700">{row.inviteCode}</dd>
                    </div>
                  ) : null}
                  <div className="flex items-center justify-between gap-2">
                    <dt className="text-slate-500">Sitting</dt>
                    <dd className="text-right">
                      {row.attemptId ? (
                        onOpenSession ? (
                          <button
                            type="button"
                            className="font-mono font-semibold text-blue-700 underline hover:text-blue-900"
                            onClick={() => onOpenSession(row.attemptId!)}
                          >
                            {row.attemptId}
                          </button>
                        ) : (
                          <span className="font-mono font-semibold text-[#0e2744]">
                            {row.attemptId}
                            {row.attemptSkill ? ` · ${row.attemptSkill}` : ""}
                          </span>
                        )
                      ) : (
                        <span className="text-slate-400">Not linked yet</span>
                      )}
                    </dd>
                  </div>
                </dl>

                {row.message ? <p className="text-xs text-slate-500">{row.message}</p> : null}

                {row.status !== "rejected" ? (
                  <div className="mt-auto flex flex-wrap gap-2 pt-1">
                    {row.status !== "approved" ? (
                      <button
                        type="button"
                        className={UI.miniPrimary}
                        onClick={() => void reviewIdCheck(row.id, "approved").then(refresh)}
                      >
                        Approve
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className={UI.miniSubtle}
                      onClick={() => void reviewIdCheck(row.id, "rejected").then(refresh)}
                    >
                      Reject
                    </button>
                  </div>
                ) : null}
              </article>
            );
          })}

          {filteredRows.length === 0 ? (
            <div className="col-span-full grid gap-2 py-10 text-center">
              <p className="text-sm font-medium text-slate-600">
                {rows.length === 0
                  ? "No ID checks recorded yet."
                  : `No ID check matched "${query || statusFilter}".`}
              </p>
              {query || statusFilter !== "all" ? (
                <div>
                  <button
                    type="button"
                    className={UI.btnSecondary}
                    onClick={() => {
                      setQuery("");
                      setStatusFilter("all");
                    }}
                  >
                    Clear search &amp; filters
                  </button>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      {zoomRow?.idShot ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`ID photo for ${zoomRow.candidateName}`}
          className="fixed inset-0 z-50 grid place-items-center bg-slate-950/75 p-4"
          onClick={() => setZoomRow(null)}
        >
          <div
            className="grid w-full max-w-2xl gap-3 rounded-xl bg-white p-4 shadow-2xl"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 border-b border-slate-200 pb-2.5">
              <div>
                <strong className="text-base font-bold text-[#0e2744]">{zoomRow.candidateName}</strong>
                <p className={UI.mono}>
                  {zoomRow.id} · {zoomRow.documentType || "ID"}
                  {zoomRow.attemptId ? ` · Sitting ${zoomRow.attemptId}` : ""}
                </p>
              </div>
              <button type="button" className={UI.btnSecondary} onClick={() => setZoomRow(null)}>
                Close
              </button>
            </div>
            <img
              src={zoomRow.idShot}
              alt={`Full size ID for ${zoomRow.candidateName}`}
              className="max-h-[70vh] w-full rounded-lg bg-[#07121f] object-contain"
            />
          </div>
        </div>
      ) : null}
    </section>
  );
}
