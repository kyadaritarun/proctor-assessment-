import { useEffect, useState, type ReactNode } from "react";
import { login, setStaffToken, staffTokenValue, type StaffPortal } from "./api";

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
    <div className="kiosk">
      <section className="sheet login-sheet">
        <header className="sheet-head">
          <div>
            <p className="mark">Proctor Assessment</p>
            <h1>{title}</h1>
          </div>
        </header>
        <form
          className="sheet-body"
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
          <p>Staff sign-in is required before candidate records can be opened.</p>
          <label className="field">
            <span>Password</span>
            <input type="password" value={password} autoComplete="current-password" onChange={(event) => setPassword(event.target.value)} />
          </label>
          {error ? <p className="error">{error}</p> : null}
          <div className="actions">
            <button type="submit" className="primary" disabled={password.length === 0}>Sign in</button>
            <a href="#/">Candidate check-in</a>
          </div>
        </form>
      </section>
    </div>
  );
}
