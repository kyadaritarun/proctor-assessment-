import { describe, expect, it } from "vitest";
import { isEntireScreenShare } from "../../src/media-and-lockdown/sessionMedia";

const screen = { width: 1920, height: 1080 };

describe("entire screen share", () => {
  it("accepts a monitor share", () => {
    expect(isEntireScreenShare({ displaySurface: "monitor", width: 1280, height: 720 }, screen)).toBe(true);
  });

  it("rejects a Chrome tab or a window", () => {
    expect(isEntireScreenShare({ displaySurface: "browser", width: 1920, height: 1080 }, screen)).toBe(false);
    expect(isEntireScreenShare({ displaySurface: "window", width: 1920, height: 1080 }, screen)).toBe(false);
  });

  it("uses capture size when the browser does not name the surface", () => {
    expect(isEntireScreenShare({ width: 1920, height: 1080 }, screen)).toBe(true);
    expect(isEntireScreenShare({ width: 900, height: 600 }, screen)).toBe(false);
  });
});
