import { useEffect, useState } from "react";
import { listIdChecks, reviewIdCheck, type IdCheckRecord } from "./api";

export function IdCheckQueue() {
  const [rows, setRows] = useState<IdCheckRecord[]>([]);
  const [error, setError] = useState("");

  function refresh() {
    void listIdChecks()
      .then(setRows)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Could not load ID checks."));
  }

  useEffect(() => {
    refresh();
    const id = window.setInterval(refresh, 4000);
    return () => window.clearInterval(id);
  }, []);

  return (
    <section className="panel-card">
      <header className="panel-head">
        <div>
          <h2>Centre ID checks</h2>
          <p className="quiet-note">PAN and Aadhaar photos are checked automatically. Staff can still reject a bad upload.</p>
        </div>
        <button type="button" className="quiet" onClick={refresh}>Refresh</button>
      </header>
      {error ? <p className="error">{error}</p> : null}
      <div className="id-check-grid">
        {rows.map((row) => (
          <article key={row.id} className="id-check-card">
            {row.idShot ? <img src={row.idShot} alt={`Government ID for ${row.candidateName}`} /> : <p>No photo</p>}
            <strong>{row.candidateName}</strong>
            <span className="quiet-note">{row.id} · {row.status}{row.documentType ? ` · ${row.documentType}` : ""}</span>
            {row.message ? <span className="quiet-note">{row.message}</span> : null}
            {row.status !== "rejected" ? (
              <div className="actions">
                {row.status !== "approved" ? (
                  <button type="button" className="primary" onClick={() => void reviewIdCheck(row.id, "approved").then(refresh)}>
                    Approve
                  </button>
                ) : null}
                <button type="button" className="quiet" onClick={() => void reviewIdCheck(row.id, "rejected").then(refresh)}>
                  Reject
                </button>
              </div>
            ) : null}
          </article>
        ))}
        {rows.length === 0 ? <p className="quiet-note">No ID checks yet.</p> : null}
      </div>
    </section>
  );
}
