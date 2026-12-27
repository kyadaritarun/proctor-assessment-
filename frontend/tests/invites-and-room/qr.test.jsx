import { describe, expect, it } from "vitest";
import { encodeQr, getAlignmentPositions, qrSvgPath, qrToSvg } from "../../src/room-and-invites/qr";

describe("ISO QR encoder (EC Level M)", () => {
  it("encodes short payloads into Version 1 (21x21) with valid finder and timing patterns", () => {
    const qr = encodeQr("HELLO");
    expect(qr.version).toBe(1);
    expect(qr.size).toBe(21);
    expect(qr.modules).toHaveLength(21);
    expect(qr.modules[0]).toHaveLength(21);

    // Top-left 7x7 finder center (3,3) dark, ring (1,1) light, outer ring (0,0) dark
    expect(qr.modules[3][3]).toBe(true);
    expect(qr.modules[1][1]).toBe(false);
    expect(qr.modules[0][0]).toBe(true);
    // Separator around top-left finder
    expect(qr.modules[7][0]).toBe(false);
    expect(qr.modules[0][7]).toBe(false);
    // Timing pattern alternating at row 6 and col 6
    expect(qr.modules[6][8]).toBe(true);
    expect(qr.modules[6][9]).toBe(false);
    // Always-dark module at (8, size - 8)
    expect(qr.modules[qr.size - 8][8]).toBe(true);
  });

  it("scales versions cleanly for real mobile room links and embeds alignment and version blocks", () => {
    const shortRoomUrl = "https://assessment.adthentic.ai/#/room?session=RM-12345678&token=abcdef0123456789";
    const qr = encodeQr(shortRoomUrl);
    expect(qr.version).toBeGreaterThanOrEqual(5);
    expect(qr.version).toBeLessThanOrEqual(8);
    expect(qr.size).toBe(17 + qr.version * 4);
    expect(getAlignmentPositions(qr.version)[0]).toBe(6);

    const longRoomUrl =
      "https://assessment.adthentic.ai/exam/portal/#/room?session=RM-98765432&token=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    const qrV7Plus = encodeQr(longRoomUrl);
    expect(qrV7Plus.version).toBeGreaterThanOrEqual(7);
    expect(qrV7Plus.size).toBe(17 + qrV7Plus.version * 4);
  });

  it("throws a clear error when payload exceeds Version 16 capacity", () => {
    expect(() => encodeQr("A".repeat(451))).toThrow(/capacity/i);
  });

  it("renders crisp run-length SVG path and complete SVG markup", () => {
    const qr = encodeQr("https://assessment.adthentic.ai/#/room?session=RM-1&token=xyz");
    const path = qrSvgPath(qr);
    expect(path.startsWith("M")).toBe(true);
    expect(path).not.toContain("NaN");

    const svg = qrToSvg("https://assessment.adthentic.ai/#/room?session=RM-1&token=xyz");
    expect(svg).toContain('shape-rendering="crispEdges"');
    expect(svg).toContain(`viewBox="-3 -3 ${qr.size + 6} ${qr.size + 6}"`);
  });
});
