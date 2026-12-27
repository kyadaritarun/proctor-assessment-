import { describe, expect, it } from "vitest";
import { BULK_CSV_TEMPLATE, parseBulkQuestions } from "../../src/assessment/bulkQuestions";

describe("bulk Q&A parser", () => {
  it("parses quoted CSV rows and auto-detects choice and written items", () => {
    const res = parseBulkQuestions(`\uFEFF${BULK_CSV_TEMPLATE}`, "Python");
    expect(res.format).toBe("csv");
    expect(res.errors).toEqual([]);
    expect(res.items).toHaveLength(3);
    expect(res.items[0]).toMatchObject({
      kind: "choice",
      skill: "Python",
      answer: "b",
      options: [
        { id: "a", label: "func" },
        { id: "b", label: "def" },
        { id: "c", label: "fn" },
        { id: "d", label: "lambda" },
      ],
    });
    expect(res.items[2]).toMatchObject({
      kind: "written",
      skill: "Python",
      options: [],
      answer: null,
    });
  });

  it("parses JSON question banks and normalizes answer formats", () => {
    const raw = JSON.stringify([
      {
        question: "Which clause filters rows before grouping?",
        optionA: "HAVING",
        optionB: "WHERE",
        optionC: "ORDER BY",
        optionD: "GROUP BY",
        answer: "WHERE",
      },
      {
        prompt: "Describe ACID transactions.",
        type: "written",
      },
    ]);
    const res = parseBulkQuestions(raw, "SQL");
    expect(res.format).toBe("json");
    expect(res.errors).toEqual([]);
    expect(res.items).toHaveLength(2);
    expect(res.items[0]).toMatchObject({ kind: "choice", skill: "SQL", answer: "b" });
    expect(res.items[1]).toMatchObject({ kind: "written", skill: "SQL", answer: null });
  });

  it("parses pasted Q&A text blocks and flags missing answers", () => {
    const raw = [
      "Q: What HTTP code means Not Found?",
      "A) 200",
      "B) 401",
      "C) 404",
      "D) 500",
      "Answer: C",
      "",
      "Q: Explain indexing in SQL.",
      "Type: written",
      "",
      "Q: Broken choice without answer",
      "A) Yes",
      "B) No",
    ].join("\n");

    const res = parseBulkQuestions(raw, "Web");
    expect(res.format).toBe("text");
    expect(res.items).toHaveLength(2);
    expect(res.items[0]).toMatchObject({ kind: "choice", skill: "Web", answer: "c" });
    expect(res.items[1]).toMatchObject({ kind: "written", skill: "Web" });
    expect(res.errors).toHaveLength(1);
    expect(res.errors[0]).toMatch(/Block 3/);
  });
});
