import { describe, expect, it } from "vitest";
import { analyzeSkillInput, type SkillCatalogEntry } from "./skillMatch";

const SAMPLE_CATALOG: SkillCatalogEntry[] = [
  { skill: "SQL", count: 30, total: 30 },
  { skill: "Python", count: 0, total: 30 },
  { skill: "node", count: 23, total: 23 },
  { skill: "node.js", count: 21, total: 21 },
  { skill: "express", count: 30, total: 30 },
  { skill: "mongo", count: 11, total: 11 },
];

describe("analyzeSkillInput", () => {
  it("detects an exact existing skill and whether unused questions are ready", () => {
    const sql = analyzeSkillInput("sql", SAMPLE_CATALOG);
    expect(sql.exists).toBe(true);
    expect(sql.hasReadyQuestions).toBe(true);
    expect(sql.exactMatch?.skill).toBe("SQL");

    const py = analyzeSkillInput("Python", SAMPLE_CATALOG);
    expect(py.exists).toBe(true);
    expect(py.hasReadyQuestions).toBe(false);
    expect(py.exactMatch?.total).toBe(30);
  });

  it("suggests existing skills for aliases, dot/space variants, and typos", () => {
    const nodejs = analyzeSkillInput("nodejs", SAMPLE_CATALOG);
    expect(nodejs.exists).toBe(false);
    const names = nodejs.suggestions.map((s) => s.skill);
    expect(names).toContain("node");
    expect(names).toContain("node.js");

    const mongo = analyzeSkillInput("mongodb", SAMPLE_CATALOG);
    expect(mongo.suggestions[0]?.skill).toBe("mongo");

    const pyTypo = analyzeSkillInput("pyton", SAMPLE_CATALOG);
    expect(pyTypo.suggestions.some((s) => s.skill === "Python")).toBe(true);

    const expressVariant = analyzeSkillInput("express.js", SAMPLE_CATALOG);
    expect(expressVariant.suggestions[0]?.skill).toBe("express");
  });

  it("returns empty suggestions when skill does not match anything in database", () => {
    const unseen = analyzeSkillInput("Kubernetes", SAMPLE_CATALOG);
    expect(unseen.exists).toBe(false);
    expect(unseen.hasReadyQuestions).toBe(false);
    expect(unseen.suggestions).toEqual([]);
  });
});
