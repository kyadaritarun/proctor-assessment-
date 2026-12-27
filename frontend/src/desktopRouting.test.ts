import { describe, expect, it } from "vitest";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { resolveApiUrl } from "./api";
import { buildPhoneRoomLink } from "./RoomStep";
// @ts-expect-error build-exe.mjs is plain Node ESM without .d.ts
import { buildDesktopPayload, loadFrontendModeEnv } from "../electron/build-exe.mjs";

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
});
