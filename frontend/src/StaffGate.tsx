import { useEffect, useState, type ReactNode } from "react";
import { login, setStaffToken, staffTokenValue, type StaffPortal } from "./api";
import { UI } from "./ui";

export function StaffGate({
  title,
  portal,
  children,
}: {
  title: string;
  portal: StaffPortal;
  children: ReactNode;
}) {
  const [token, setToken] = useState(() => staffTokenValue(portal));
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    setToken(staffTokenValue(portal));
    const sync = () => setToken(staffTokenValue(portal));
    window.addEventListener("pa-auth", sync);
    return () => window.removeEventListener("pa-auth", sync);
  }, [portal]);

  if (token) return children;

  return (
    <div className="min-h-screen grid place-items-center bg-slate-100 p-4">
      <section className="w-full max-w-md overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <header className="bg-[#0e2744] px-6 py-5 text-white">
          <p className="text-[11px] font-bold uppercase tracking-widest text-slate-300/80">
            Proctor Assessment
          </p>
          <h1 className="mt-1 text-xl font-bold">{title}</h1>
        </header>
        <form
          className="grid gap-4 p-6"
          onSubmit={(event) => {
            event.preventDefault();
            setError("");
            void login(password, portal)
              .then((result) => {
                setStaffToken(result.token, portal);
                setToken(result.token);
              })
              .catch(() => setError("That password did not open the staff pages."));
          }}
        >
          <p className="text-sm text-slate-600">
            Staff sign-in is required before candidate records can be opened.
          </p>
          <label className={UI.field}>
            <span className={UI.label}>Password</span>
            <input
              type="password"
              className={UI.input}
              value={password}
              autoComplete="current-password"
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          {error ? <p className={UI.errorBox}>{error}</p> : null}
          <div className="flex flex-wrap items-center gap-3 pt-1">
            <button type="submit" className={UI.btnPrimary} disabled={password.length === 0}>
              Sign in
            </button>
            <a href="#/" className="text-sm font-medium text-slate-600 underline hover:text-slate-900">
              Candidate check-in
            </a>
          </div>
        </form>
      </section>
    </div>
  );
}
