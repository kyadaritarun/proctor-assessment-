import { describe, expect, it } from "vitest";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { resolveApiUrl } from "./api";
import { buildPhoneRoomLink } from "./RoomStep";
// @ts-expect-error build-exe.mjs is plain Node ESM without .d.ts
import { buildDesktopPayload, loadFrontendModeEnv } from "../electron/build-exe.mjs";
// @ts-expect-error apiProxy.cjs is CommonJS without .d.ts
import apiProxy from "../electron/apiProxy.cjs";

describe("Website and desktop .exe routing", () => {
  it("uses direct API_BASE on the website and relative /api proxy inside packaged Electron", () => {
    // Web browser on assessment.adthentic.ai calls configured API base directly
    expect(
      resolveApiUrl("/api/health", "https://assessmentbackend.adthentic.ai", false, "https://assessment.adthentic.ai"),
    ).toBe("https://assessmentbackend.adthentic.ai/api/health");

    // Packaged .exe serves from 127.0.0.1:<port> and proxies /api through main.cjs with HMAC headers
    expect(
      resolveApiUrl("/api/health", "https://assessmentbackend.adthentic.ai", true, "http://127.0.0.1:54321"),
    ).toBe("/api/health");
  });

  it("rewrites Step 5 mobile QR link to public appUrl when running inside packaged Electron", () => {
    // Website keeps its own origin
    expect(
      buildPhoneRoomLink("RM-1", "tok1", "https://assessment.adthentic.ai", "/", "https://assessment.adthentic.ai", false),
    ).toBe("https://assessment.adthentic.ai/#/room?session=RM-1&token=tok1");

    // Packaged .exe rewrites 127.0.0.1:<port> to public website URL so phone QR scan works
    expect(
      buildPhoneRoomLink("RM-1", "tok1", "http://127.0.0.1:54321", "/", "https://assessment.adthentic.ai", true),
    ).toBe("https://assessment.adthentic.ai/#/room?session=RM-1&token=tok1");

    // Local dev without public appUrl keeps local origin
    expect(
      buildPhoneRoomLink("RM-1", "tok1", "http://localhost:5173", "/", "", false),
    ).toBe("http://localhost:5173/#/room?session=RM-1&token=tok1");
  });

  it("selects .env and .env.dev profiles cleanly (and aliases prod to .env.dev)", () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "pa-env-"));
    try {
      fs.writeFileSync(path.join(tmp, ".env"), "PROCTOR_API_URL=http://127.0.0.1:8000\nPROCTOR_DESKTOP_SECRET=local-sec\n");
      fs.writeFileSync(
        path.join(tmp, ".env.dev"),
        "PROCTOR_API_URL=https://dev-api.example\nVITE_APP_URL=https://dev.example\nCSC_LINK=C:\\cert.pfx\n",
      );

      const localCfg = buildDesktopPayload(loadFrontendModeEnv("local", tmp).env);
      expect(localCfg.apiUrl).toBe("http://127.0.0.1:8000");

      const devRes = loadFrontendModeEnv("dev", tmp);
      expect(buildDesktopPayload(devRes.env).apiUrl).toBe("https://dev-api.example");
      expect(buildDesktopPayload(devRes.env).desktopSecret).toBe("local-sec");
      expect(devRes.env.CSC_LINK).toBe("C:\\cert.pfx");

      // prod falls back cleanly to .env.dev when no separate .env.prod exists
      const prodAlias = loadFrontendModeEnv("prod", tmp);
      expect(prodAlias.mode).toBe("dev");
      expect(buildDesktopPayload(prodAlias.env).apiUrl).toBe("https://dev-api.example");
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  });

  it("proxies GET and POST requests without premature close abort and attaches HMAC desktop headers", async () => {
    const received: { method: string | undefined; origin: string | undefined; sig: string | undefined; body: string }[] = [];
    const upstream = http.createServer((req, res) => {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        received.push({
          method: req.method,
          origin: req.headers.origin,
          sig: typeof req.headers["x-proctor-client-sig"] === "string" ? req.headers["x-proctor-client-sig"] : undefined,
          body: Buffer.concat(chunks).toString("utf8"),
        });
        res.writeHead(200, { "Content-Type": "application/json" });
        setTimeout(() => res.end(JSON.stringify({ ok: true, method: req.method })), 25);
      });
    });

    await new Promise<void>((resolve) => upstream.listen(0, "127.0.0.1", resolve));
    const upstreamPort = (upstream.address() as { port: number }).port;
    const proxy = http.createServer((req, res) => {
      apiProxy.proxyApiRequest(req, res, `http://127.0.0.1:${upstreamPort}`, {
        clientVersion: "0.1.0",
        desktopSecret: "test-secret",
      });
    });
    await new Promise<void>((resolve) => proxy.listen(0, "127.0.0.1", resolve));
    const proxyPort = (proxy.address() as { port: number }).port;

    try {
      const getRes = await fetch(`http://127.0.0.1:${proxyPort}/api/health`, {
        headers: { Origin: `http://127.0.0.1:${proxyPort}` },
      });
      expect(getRes.status).toBe(200);
      expect(await getRes.json()).toEqual({ ok: true, method: "GET" });

      const postRes = await fetch(`http://127.0.0.1:${proxyPort}/api/invites/verify`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: "PA-TEST" }),
      });
      expect(postRes.status).toBe(200);
      expect(received[0].origin).toBeUndefined();
      expect(received[0].sig).toMatch(/^[a-f0-9]{64}$/);
      expect(received[1].body).toBe('{"code":"PA-TEST"}');
    } finally {
      proxy.close();
      upstream.close();
    }
  });

  it("allows display-capture, media, clipboard, and fullscreen permissions only for app origin", () => {
    const allowed = "http://127.0.0.1:54321";
    expect(apiProxy.isAllowedAppPermission("display-capture", `${allowed}/#/room`, allowed)).toBe(true);
    expect(apiProxy.isAllowedAppPermission("media", allowed, allowed)).toBe(true);
    expect(apiProxy.isAllowedAppPermission("clipboard-sanitized-write", allowed, allowed)).toBe(true);
    expect(apiProxy.isAllowedAppPermission("window-management", allowed, allowed)).toBe(true);
    expect(apiProxy.isAllowedAppPermission("display-capture", "https://evil.example", allowed)).toBe(false);
    expect(apiProxy.isAllowedAppPermission("geolocation", allowed, allowed)).toBe(false);
  });
});
