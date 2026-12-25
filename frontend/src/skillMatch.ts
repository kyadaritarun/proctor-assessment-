export interface SkillCatalogEntry {
  skill: string;
  count: number;
  total?: number;
}

export interface SkillAnalysis {
  query: string;
  exactMatch: SkillCatalogEntry | null;
  exists: boolean;
  hasReadyQuestions: boolean;
  suggestions: SkillCatalogEntry[];
}

const ALIAS_GROUPS: readonly (readonly string[])[] = [
  ["sql", "mysql", "postgresql", "postgres", "psql", "tsql", "plsql"],
  ["python", "py"],
  ["javascript", "js", "ecmascript"],
  ["typescript", "ts"],
  ["node", "nodejs", "node.js"],
  ["react", "reactjs", "react.js"],
  ["express", "expressjs", "express.js"],
  ["next", "nextjs", "next.js"],
  ["vue", "vuejs", "vue.js"],
  ["angular", "angularjs"],
  ["nest", "nestjs", "nest.js"],
  ["mongo", "mongodb"],
  ["docker", "containers"],
  ["kubernetes", "k8s"],
  ["csharp", "c#", "dotnet", ".net"],
  ["cpp", "c++"],
  ["golang", "go"],
  ["aws", "amazon web services"],
  ["gcp", "google cloud"],
];

function compact(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9+#]/g, "");
}

function stripJsSuffix(token: string): string {
  return token.length > 3 && token.endsWith("js") ? token.slice(0, -2) : token;
}

function aliasGroupIndex(text: string): number {
  const clean = text.trim().toLowerCase();
  const squashed = compact(clean);
  const base = stripJsSuffix(squashed);
  for (let i = 0; i < ALIAS_GROUPS.length; i += 1) {
    const group = ALIAS_GROUPS[i];
    if (group.some((item) => item === clean || compact(item) === squashed || compact(item) === base)) {
      return i;
    }
  }
  return -1;
}

function levenshtein(a: string, b: string): number {
  const m = a.length;
  const n = b.length;
  if (m === 0) return n;
  if (n === 0) return m;
  const dp: number[] = Array.from({ length: n + 1 }, (_, j) => j);
  for (let i = 1; i <= m; i += 1) {
    let prev = dp[0];
    dp[0] = i;
    for (let j = 1; j <= n; j += 1) {
      const temp = dp[j];
      if (a[i - 1] === b[j - 1]) {
        dp[j] = prev;
      } else {
        dp[j] = 1 + Math.min(prev, dp[j], dp[j - 1]);
      }
      prev = temp;
    }
  }
  return dp[n];
}

function scoreMatch(queryRaw: string, candidateRaw: string): number {
  const qLower = queryRaw.trim().toLowerCase();
  const cLower = candidateRaw.trim().toLowerCase();
  if (!qLower || !cLower || qLower === cLower) return 0;

  const qCompact = compact(qLower);
  const cCompact = compact(cLower);
  if (!qCompact || !cCompact) return 0;

  if (qCompact === cCompact) return 100;
  if (stripJsSuffix(qCompact) === stripJsSuffix(cCompact)) return 92;

  const qGroup = aliasGroupIndex(qLower);
  const cGroup = aliasGroupIndex(cLower);
  if (qGroup !== -1 && qGroup === cGroup) return 85;

  if (cLower.startsWith(qLower) || cCompact.startsWith(qCompact)) return 75;
  if (qLower.startsWith(cLower) || qCompact.startsWith(cCompact)) return 70;
  if (qCompact.length >= 2 && (cCompact.includes(qCompact) || qCompact.includes(cCompact))) return 60;

  const maxLen = Math.max(qCompact.length, cCompact.length);
  if (qCompact.length >= 3 && maxLen >= 3) {
    const dist = levenshtein(qCompact, cCompact);
    const maxAllowed = maxLen <= 4 ? 1 : 2;
    if (dist <= maxAllowed) return 50 - dist * 8;
  }

  return 0;
}

export function analyzeSkillInput(
  rawQuery: string,
  catalog: readonly SkillCatalogEntry[],
  limit = 5,
): SkillAnalysis {
  const query = rawQuery.trim();
  if (!query) {
    return {
      query: "",
      exactMatch: null,
      exists: false,
      hasReadyQuestions: false,
      suggestions: [],
    };
  }

  const lowerQuery = query.toLowerCase();
  const exactMatch = catalog.find((entry) => entry.skill.trim().toLowerCase() === lowerQuery) ?? null;

  const scored: Array<{ entry: SkillCatalogEntry; score: number }> = [];
  for (const entry of catalog) {
    const s = scoreMatch(query, entry.skill);
    if (s > 0) {
      const readyBoost = entry.count > 0 ? 5 : 0;
      scored.push({ entry, score: s + readyBoost });
    }
  }

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    if (b.entry.count !== a.entry.count) return b.entry.count - a.entry.count;
    return a.entry.skill.localeCompare(b.entry.skill);
  });

  return {
    query,
    exactMatch,
    exists: Boolean(exactMatch),
    hasReadyQuestions: Boolean(exactMatch && exactMatch.count > 0),
    suggestions: scored.slice(0, limit).map((item) => item.entry),
  };
}
