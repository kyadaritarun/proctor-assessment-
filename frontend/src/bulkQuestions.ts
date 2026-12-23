export interface BulkDraftOption {
  id: string;
  label: string;
}

export interface BulkDraftQuestion {
  id?: string;
  kind: "choice" | "written";
  skill?: string;
  prompt: string;
  options: BulkDraftOption[];
  answer: string | null;
}

export interface BulkParseResult {
  format: "csv" | "json" | "text" | "empty";
  items: BulkDraftQuestion[];
  errors: string[];
}

export const COMMON_SKILLS = [
  "Operations",
  "Python",
  "SQL",
  "JavaScript",
  "Java",
  "Data Analysis",
  "Communication",
  "General",
] as const;

export const BULK_CSV_TEMPLATE = [
  "skill,kind,prompt,option_a,option_b,option_c,option_d,answer",
  'Python,choice,"Which keyword defines a function in Python?",func,def,fn,lambda,b',
  'Python,choice,"Which built-in returns the length of a list?",size(),len(),count(),length(),b',
  'Python,written,"Explain the difference between a list and a tuple in Python.",,,,,',
].join("\r\n");

function splitDelimitedRows(text: string, delimiter: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let inQuotes = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
      continue;
    }
    if (ch === '"') {
      inQuotes = true;
    } else if (ch === delimiter) {
      row.push(cell.trim());
      cell = "";
    } else if (ch === "\n") {
      row.push(cell.trim());
      if (row.some((col) => col.length > 0)) rows.push(row);
      row = [];
      cell = "";
    } else if (ch === "\r") {
      // Ignore CR; LF terminates row.
    } else {
      cell += ch;
    }
  }
  row.push(cell.trim());
  if (row.some((col) => col.length > 0)) rows.push(row);
  return rows;
}

function normalizeHeaderKey(header: string): string {
  return header.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function normalizeKind(raw: unknown, hasOptions: boolean): "choice" | "written" {
  const val = String(raw ?? "").trim().toLowerCase();
  if (val === "written" || val === "essay" || val === "text" || val === "subjective" || val === "open") {
    return "written";
  }
  if (val === "choice" || val === "mcq" || val === "multiplechoice") {
    return "choice";
  }
  return hasOptions ? "choice" : "written";
}

function resolveAnswerId(rawAnswer: unknown, options: BulkDraftOption[]): string | null {
  const raw = String(rawAnswer ?? "").trim();
  if (!raw) return null;
  const lower = raw.toLowerCase().replace(/^option\s+/, "").trim();
  if (options.some((opt) => opt.id === lower)) return lower;
  const numIdx = Number.parseInt(lower, 10);
  if (Number.isFinite(numIdx) && numIdx >= 1 && numIdx <= options.length) {
    return options[numIdx - 1].id;
  }
  const byLabel = options.find((opt) => opt.label.trim().toLowerCase() === raw.toLowerCase());
  return byLabel ? byLabel.id : null;
}

function parseJsonItems(cleaned: string, activeSkill: string): BulkParseResult {
  const errors: string[] = [];
  let parsed: unknown;
  try {
    parsed = JSON.parse(cleaned);
  } catch (err) {
    return {
      format: "json",
      items: [],
      errors: [`Invalid JSON: ${err instanceof Error ? err.message : "syntax error"}`],
    };
  }
  const rawList = Array.isArray(parsed)
    ? parsed
    : parsed && typeof parsed === "object" && Array.isArray((parsed as { questions?: unknown[] }).questions)
      ? (parsed as { questions: unknown[] }).questions
      : null;
  if (!rawList) {
    return { format: "json", items: [], errors: ["JSON must be an array of questions or { \"questions\": [...] }."] };
  }

  const items: BulkDraftQuestion[] = [];
  rawList.forEach((entry, idx) => {
    const rowNum = idx + 1;
    if (!entry || typeof entry !== "object") {
      errors.push(`Item ${rowNum}: expected an object.`);
      return;
    }
    const obj = entry as Record<string, unknown>;
    const prompt = String(obj.prompt ?? obj.question ?? "").trim();
    if (!prompt) {
      errors.push(`Item ${rowNum}: missing question prompt.`);
      return;
    }
    const options: BulkDraftOption[] = [];
    if (Array.isArray(obj.options)) {
      const letters = ["a", "b", "c", "d", "e", "f"];
      obj.options.forEach((opt, optIdx) => {
        if (typeof opt === "string" && opt.trim()) {
          options.push({ id: letters[optIdx] ?? String(optIdx + 1), label: opt.trim() });
        } else if (opt && typeof opt === "object") {
          const optObj = opt as Record<string, unknown>;
          const label = String(optObj.label ?? optObj.text ?? "").trim();
          const id = String(optObj.id ?? letters[optIdx] ?? String(optIdx + 1)).trim().toLowerCase();
          if (label) options.push({ id, label });
        }
      });
    } else {
      for (const letter of ["a", "b", "c", "d"]) {
        const val = String(obj[`option_${letter}`] ?? obj[`option${letter.toUpperCase()}`] ?? obj[letter] ?? "").trim();
        if (val) options.push({ id: letter, label: val });
      }
    }

    const kind = normalizeKind(obj.kind ?? obj.type, options.length >= 2);
    if (kind === "choice") {
      if (options.length < 2) {
        errors.push(`Item ${rowNum}: choice question needs at least 2 options.`);
        return;
      }
      const answer = resolveAnswerId(obj.answer ?? obj.correct ?? obj.correctAnswer, options);
      if (!answer) {
        errors.push(`Item ${rowNum}: invalid or missing correct answer.`);
        return;
      }
      items.push({
        id: obj.id ? String(obj.id).trim() : undefined,
        kind: "choice",
        skill: String(obj.skill ?? activeSkill).trim() || activeSkill,
        prompt,
        options,
        answer,
      });
    } else {
      items.push({
        id: obj.id ? String(obj.id).trim() : undefined,
        kind: "written",
        skill: String(obj.skill ?? activeSkill).trim() || activeSkill,
        prompt,
        options: [],
        answer: null,
      });
    }
  });

  return { format: "json", items, errors };
}

function parseTableRows(rows: string[][], activeSkill: string): BulkParseResult {
  const errors: string[] = [];
  const headerKeys = rows[0].map(normalizeHeaderKey);
  const col = (...names: string[]) => headerKeys.findIndex((h) => names.includes(h));

  const promptIdx = col("prompt", "question", "q", "questiontext");
  if (promptIdx === -1) {
    return {
      format: "csv",
      items: [],
      errors: ["CSV/TSV needs a 'prompt' or 'question' column header."],
    };
  }
  const kindIdx = col("kind", "type");
  const skillIdx = col("skill", "topic", "category");
  const idIdx = col("id", "qid");
  const optionsIdx = col("options");
  const optA = col("optiona", "a");
  const optB = col("optionb", "b");
  const optC = col("optionc", "c");
  const optD = col("optiond", "d");
  const answerIdx = col("answer", "correct", "correctanswer", "key");

  const items: BulkDraftQuestion[] = [];
  for (let r = 1; r < rows.length; r += 1) {
    const cells = rows[r];
    const rowNum = r + 1;
    const prompt = (cells[promptIdx] ?? "").trim();
    if (!prompt) continue;

    const options: BulkDraftOption[] = [];
    for (const [letter, idx] of [
      ["a", optA],
      ["b", optB],
      ["c", optC],
      ["d", optD],
    ] as const) {
      const val = idx >= 0 ? (cells[idx] ?? "").trim() : "";
      if (val) options.push({ id: letter, label: val });
    }
    if (options.length === 0 && optionsIdx >= 0 && cells[optionsIdx]) {
      const letters = ["a", "b", "c", "d", "e", "f"];
      cells[optionsIdx]
        .split(/\||;/)
        .map((s) => s.trim())
        .filter(Boolean)
        .forEach((label, idx) => options.push({ id: letters[idx] ?? String(idx + 1), label }));
    }

    const kind = normalizeKind(kindIdx >= 0 ? cells[kindIdx] : "", options.length >= 2);
    const rowSkill = skillIdx >= 0 && cells[skillIdx] ? cells[skillIdx].trim() : activeSkill;
    const rawId = idIdx >= 0 ? (cells[idIdx] ?? "").trim() : "";

    if (kind === "choice") {
      if (options.length < 2) {
        errors.push(`Row ${rowNum}: choice question needs at least 2 options.`);
        continue;
      }
      const rawAns = answerIdx >= 0 ? cells[answerIdx] : "";
      const answer = resolveAnswerId(rawAns, options);
      if (!answer) {
        errors.push(`Row ${rowNum}: missing or unrecognized answer "${rawAns}".`);
        continue;
      }
      items.push({
        id: rawId || undefined,
        kind: "choice",
        skill: rowSkill || activeSkill,
        prompt,
        options,
        answer,
      });
    } else {
      items.push({
        id: rawId || undefined,
        kind: "written",
        skill: rowSkill || activeSkill,
        prompt,
        options: [],
        answer: null,
      });
    }
  }

  return { format: "csv", items, errors };
}

function parseTextBlocks(cleaned: string, activeSkill: string): BulkParseResult {
  const blocks = cleaned
    .split(/\r?\n\s*\r?\n+/)
    .map((block) => block.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))
    .filter((lines) => lines.length > 0);

  const items: BulkDraftQuestion[] = [];
  const errors: string[] = [];

  blocks.forEach((lines, idx) => {
    const blockNum = idx + 1;
    let promptLines: string[] = [];
    const options: BulkDraftOption[] = [];
    let rawAnswer = "";
    let explicitType = "";

    for (const line of lines) {
      const optMatch = line.match(/^([A-Da-d])\s*[).:\]]\s+(.+)$/);
      const ansMatch = line.match(/^(?:answer|ans|correct|key)\s*[:\-]\s*(.+)$/i);
      const typeMatch = line.match(/^(?:type|kind)\s*[:\-]\s*(.+)$/i);
      if (typeMatch) {
        explicitType = typeMatch[1].trim();
      } else if (ansMatch) {
        rawAnswer = ansMatch[1].trim();
      } else if (optMatch && options.length > 0 || (optMatch && promptLines.length > 0)) {
        options.push({ id: optMatch[1].toLowerCase(), label: optMatch[2].trim() });
      } else {
        const strippedQ = promptLines.length === 0 ? line.replace(/^(?:q(?:uestion)?\s*\d*\s*[:.)\-]|^\d+[.)])\s+/i, "") : line;
        promptLines.push(strippedQ.trim());
      }
    }

    const prompt = promptLines.join(" ").trim();
    if (!prompt) {
      errors.push(`Block ${blockNum}: missing question text.`);
      return;
    }

    const kind = normalizeKind(explicitType, options.length >= 2);
    if (kind === "choice" && options.length >= 2) {
      const answer = resolveAnswerId(rawAnswer, options);
      if (!answer) {
        errors.push(`Block ${blockNum}: add "Answer: A/B/C/D" matching an option.`);
        return;
      }
      items.push({ kind: "choice", skill: activeSkill, prompt, options, answer });
    } else if (kind === "choice" && options.length < 2 && explicitType.toLowerCase() === "choice") {
      errors.push(`Block ${blockNum}: choice question needs at least 2 options (A) ... B) ...).`);
    } else {
      items.push({ kind: "written", skill: activeSkill, prompt, options: [], answer: null });
    }
  });

  return { format: "text", items, errors };
}

/** Parses pasted or uploaded Q&A content (JSON, CSV/TSV, or plain Q&A blocks) for bulk import. */
export function parseBulkQuestions(rawText: string, activeSkill: string): BulkParseResult {
  const cleaned = rawText.replace(/^\uFEFF/, "").trim();
  if (!cleaned) return { format: "empty", items: [], errors: [] };

  if (cleaned.startsWith("[") || cleaned.startsWith("{")) {
    return parseJsonItems(cleaned, activeSkill);
  }

  const firstLine = cleaned.split(/\r?\n/, 1)[0] ?? "";
  if (firstLine.includes("\t")) {
    const rows = splitDelimitedRows(cleaned, "\t");
    if (rows.length >= 2) return parseTableRows(rows, activeSkill);
  }
  if (firstLine.includes(",")) {
    const headerCells = splitDelimitedRows(firstLine, ",")[0]?.map(normalizeHeaderKey) ?? [];
    if (headerCells.some((h) => h === "prompt" || h === "question" || h === "q" || h === "questiontext")) {
      const rows = splitDelimitedRows(cleaned, ",");
      return parseTableRows(rows, activeSkill);
    }
  }

  return parseTextBlocks(cleaned, activeSkill);
}
