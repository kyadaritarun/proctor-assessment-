const crypto = require("node:crypto");
const http = require("node:http");
const https = require("node:https");

function signDesktopHeaders(method, pathname, clientVersion = "0.1.0", secret = "") {
  const clientHdr = `desktop/${clientVersion || "0.1.0"}`;
  const out = { "x-proctor-client": clientHdr };
  const cleanSecret = (secret || "").trim();
  if (cleanSecret) {
    const ts = String(Math.floor(Date.now() / 1000));
    const msg = `${clientHdr}|${ts}|${(method || "GET").toUpperCase()}|${pathname}`;
    out["x-proctor-client-ts"] = ts;
    out["x-proctor-client-sig"] = crypto.createHmac("sha256", cleanSecret).update(msg).digest("hex");
  }
  return out;
}

function proxyApiRequest(req, res, apiBase, options = {}) {
  const target = new URL(req.url || "/", apiBase);
  const client = target.protocol === "https:" ? https : http;
  const headers = {
    ...req.headers,
    host: target.host,
    ...signDesktopHeaders(req.method, target.pathname, options.clientVersion, options.desktopSecret),
  };
  delete headers.origin;
  delete headers.referer;

  const upstream = client.request(
    target,
    { method: req.method, headers },
    (upstreamRes) => {
      res.writeHead(upstreamRes.statusCode || 502, upstreamRes.headers);
      upstreamRes.pipe(res);
    },
  );
  // Only abort upstream if client disconnects BEFORE response finishes (not when req stream completes).
  res.on("close", () => {
    if (!res.writableFinished && !upstream.destroyed) upstream.destroy();
  });
  upstream.on("error", () => {
    if (!res.headersSent) res.writeHead(502, { "Content-Type": "application/json" });
    if (!res.writableEnded) res.end(JSON.stringify({ detail: "Session server offline" }));
  });
  req.pipe(upstream);
}

module.exports = {
  proxyApiRequest,
  signDesktopHeaders,
};
