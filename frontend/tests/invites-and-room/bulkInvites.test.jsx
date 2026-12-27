import { describe, expect, it } from "vitest";
import {
  BULK_INVITE_CSV_TEMPLATE,
  buildInviteIcs,
  buildMailtoInviteUrl,
  invitesToCsv,
  parseBulkInviteInput,
  resolveInviteShareUrl,
} from "../../src/room-and-invites/bulkInvites";

describe("bulkInvites CSV helpers", () => {
  it("parses the CSV template with per-row skill and question count overrides", () => {
    const res = parseBulkInviteInput(BULK_INVITE_CSV_TEMPLATE);
    expect(res.format).toBe("csv");
    expect(res.errors).toEqual([]);
    expect(res.items).toHaveLength(3);
    expect(res.items[0]).toEqual({
      candidateName: "Asha Rao",
      skill: "Python",
      questionCount: 30,
      profileId: "hiring",
      maxUses: 1,
      expiresHours: 48,
    });
    expect(res.items[2].questionCount).toBe(25);
  });

  it("parses plain candidate names one per line", () => {
    const res = parseBulkInviteInput("Asha Rao\nVikram Sen\nNeha Patel");
    expect(res.format).toBe("lines");
    expect(res.errors).toEqual([]);
    expect(res.items).toEqual([
      { candidateName: "Asha Rao" },
      { candidateName: "Vikram Sen" },
      { candidateName: "Neha Patel" },
    ]);
  });

  it("rejects out-of-range counts and batches exceeding 500 links", () => {
    const badRange = parseBulkInviteInput("candidate_name,question_count\nAsha,999");
    expect(badRange.errors[0]).toMatch(/question_count/i);

    const lines501 = Array.from({ length: 501 }, (_, i) => `Candidate ${i + 1}`).join("\n");
    const tooMany = parseBulkInviteInput(lines501);
    expect(tooMany.errors[0]).toMatch(/500/);
  });

  it("exports signed invites CSV safely with formula neutralization and share URLs", () => {
    const records = [
      {
        code: "PA-1111-2222-3333",
        inviteToken: "INV1.abc.def",
        inviteUrl: "https://assessment.adthentic.ai/?invite=INV1.abc.def",
        candidateName: '=HYPERLINK("http://evil")',
        profileId: "hiring",
        skill: "SQL",
        questionCount: 30,
        hasRefShot: false,
        maxUses: 1,
        usedCount: 0,
        expiresAt: "2026-12-30T10:00:00+00:00",
      },
      {
        code: "PA-4444-5555-6666",
        candidateName: "Rohan, K",
        profileId: "hiring",
        hasRefShot: false,
        maxUses: 1,
        usedCount: 0,
        expiresAt: "2026-12-30T10:00:00+00:00",
      },
    ];
    expect(resolveInviteShareUrl(records[1], "https://assessment.adthentic.ai/")).toBe(
      "https://assessment.adthentic.ai/?invite=PA-4444-5555-6666",
    );
    const csv = invitesToCsv(records, "https://assessment.adthentic.ai");
    expect(csv).toContain("\"'=HYPERLINK");
    expect(csv).toContain("https://assessment.adthentic.ai/?invite=INV1.abc.def");
    expect(csv).toContain('"Rohan, K"');
  });

  it("parses email, scheduled start, and pass/trust cutoffs cleanly", () => {
    const raw = [
      "candidate_name,email,skill,pass_score_percent,min_trust_score,starts_at",
      "Maya Lin,maya@example.com,Node,72.5,80,2026-12-30T10:00:00Z",
    ].join("\n");
    const res = parseBulkInviteInput(raw);
    expect(res.errors).toEqual([]);
    expect(res.items).toEqual([
      {
        candidateName: "Maya Lin",
        candidateEmail: "maya@example.com",
        skill: "Node",
        passScorePercent: 72.5,
        minTrustScore: 80,
        startsAt: "2026-12-30T10:00:00.000Z",
      },
    ]);

    const bad = parseBulkInviteInput("candidate_name,email,pass_score_percent\nSam,not-an-email,150");
    expect(bad.errors.length).toBe(2);
  });

  it("builds valid RFC-5545 .ics calendar invites and mailto URLs", () => {
    const inv = {
      code: "PA-9999-AAAA-BBBB",
      inviteUrl: "https://assessment.adthentic.ai/?invite=tok",
      candidateName: "Maya Lin",
      candidateEmail: "maya@example.com",
      skill: "React",
      profileId: "senior",
      startsAt: "2026-12-30T10:00:00Z",
      expiresAt: "2026-12-31T10:00:00Z",
    };
    const ics = buildInviteIcs(inv);
    expect(ics).toContain("BEGIN:VCALENDAR");
    expect(ics).toContain("BEGIN:VEVENT");
    expect(ics).toContain("UID:PA-9999-AAAA-BBBB@proctor-assessment");
    expect(ics).toContain("DTSTART:20261230T100000Z");
    expect(ics).toContain("DTEND:20261230T103500Z");
    expect(ics).toContain("ATTENDEE;CN=Maya Lin;RSVP=TRUE:mailto:maya@example.com");

    const mailto = buildMailtoInviteUrl(inv, "", "Assessment Slot", "Join 5 min early.");
    expect(mailto).toContain("mailto:maya%40example.com");
    expect(mailto).toContain("Assessment%20Slot");
    expect(mailto).toContain("PA-9999-AAAA-BBBB");
  });
});
