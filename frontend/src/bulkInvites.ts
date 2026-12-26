import type { BulkInviteItemInput, InviteRecord } from "./api";

export interface BulkInviteParseResult {
  format: "csv" | "lines" | "empty";
  items: BulkInviteItemInput[];
  errors: string[];
}

export const BULK_INVITE_CSV_TEMPLATE = [
  "candidate_name,skill,question_count,profile_id,max_uses,expires_hours",
  "Asha Rao,Python,30,hiring,1,48",
  "Vikram Sen,SQL,30,hiring,1,72",
  "Neha Patel,JavaScript,25,hiring,1,48",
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
    } else if (ch !== "\r") {
      cell += ch;
    }
  }
  row.push(cell.trim());
  if (row.some((col) => col.length > 0)) rows.push(row);
  return rows;
}

function normalizeHeader(header: string): string {
  return header.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function parseIntField(raw: string | undefined, label: string, min: number, max: number, rowLabel: string, errors: string[]): number | undefined {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return undefined;
  const num = Number(trimmed);
  if (!Number.isInteger(num) || num < min || num > max) {
    errors.push(`${rowLabel}: ${label} must be a whole number between ${min} and ${max}.`);
    return undefined;
  }
  return num;
}

export function parseBulkInviteInput(raw: string): BulkInviteParseResult {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { format: "empty", items: [], errors: [] };
  }

  const hasComma = trimmed.includes(",");
  const hasTab = trimmed.includes("\t");
  const delimiter = hasTab && !hasComma ? "\t" : ",";
  const rows = splitDelimitedRows(trimmed, delimiter);
  const errors: string[] = [];

  if (rows.length === 0) {
    return { format: "empty", items: [], errors: [] };
  }

  const firstHeaders = rows[0].map(normalizeHeader);
  const headerIdx = {
    name: firstHeaders.findIndex((h) => ["candidatename", "candidate", "name", "student", "studentname", "fullname", "email"].includes(h)),
    skill: firstHeaders.findIndex((h) => ["skill", "topic", "subject"].includes(h)),
    questionCount: firstHeaders.findIndex((h) => ["questioncount", "questions", "qcount", "count"].includes(h)),
    profileId: firstHeaders.findIndex((h) => ["profileid", "profile", "securityprofile", "mode"].includes(h)),
    maxUses: firstHeaders.findIndex((h) => ["maxuses", "uses", "limit"].includes(h)),
    expiresHours: firstHeaders.findIndex((h) => ["expireshours", "expires", "expiryhours", "hours", "ttlhours"].includes(h)),
  };

  const hasHeader =
    headerIdx.name >= 0 ||
    headerIdx.skill >= 0 ||
    headerIdx.questionCount >= 0 ||
    headerIdx.profileId >= 0 ||
    headerIdx.maxUses >= 0 ||
    headerIdx.expiresHours >= 0;

  const isPlainLines = !hasComma && !hasTab && !hasHeader;
  const dataRows = hasHeader ? rows.slice(1) : rows;
  const items: BulkInviteItemInput[] = [];

  dataRows.forEach((cols, idx) => {
    const rowLabel = `Row ${hasHeader ? idx + 2 : idx + 1}`;
    const item: BulkInviteItemInput = {};

    if (hasHeader) {
      if (headerIdx.name >= 0 && cols[headerIdx.name]) item.candidateName = cols[headerIdx.name];
      if (headerIdx.skill >= 0 && cols[headerIdx.skill]) item.skill = cols[headerIdx.skill];
      if (headerIdx.profileId >= 0 && cols[headerIdx.profileId]) item.profileId = cols[headerIdx.profileId].toLowerCase();
      if (headerIdx.questionCount >= 0) {
        const q = parseIntField(cols[headerIdx.questionCount], "question_count", 1, 200, rowLabel, errors);
        if (q !== undefined) item.questionCount = q;
      }
      if (headerIdx.maxUses >= 0) {
        const u = parseIntField(cols[headerIdx.maxUses], "max_uses", 1, 100, rowLabel, errors);
        if (u !== undefined) item.maxUses = u;
      }
      if (headerIdx.expiresHours >= 0) {
        const h = parseIntField(cols[headerIdx.expiresHours], "expires_hours", 1, 720, rowLabel, errors);
        if (h !== undefined) item.expiresHours = h;
      }
    } else if (isPlainLines) {
      if (cols[0]) item.candidateName = cols[0];
    } else {
      if (cols[0]) item.candidateName = cols[0];
      if (cols[1]) item.skill = cols[1];
      if (cols[2]) {
        const q = parseIntField(cols[2], "question_count", 1, 200, rowLabel, errors);
        if (q !== undefined) item.questionCount = q;
      }
      if (cols[3]) item.profileId = cols[3].toLowerCase();
    }

    if (item.candidateName || item.skill || item.profileId || item.questionCount || item.maxUses || item.expiresHours) {
      items.push(item);
    }
  });

  if (items.length > 500) {
    errors.push(`Found ${items.length} rows; generate at most 500 invites per batch.`);
  }
  if (items.length === 0 && errors.length === 0) {
    errors.push("No invite rows found in the uploaded CSV or list.");
  }

  return {
    format: isPlainLines ? "lines" : "csv",
    items,
    errors,
  };
}

function escapeCsvCell(value: string, sanitizeFormula = false): string {
  const safe = sanitizeFormula && /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  if (/[",\r\n]/.test(safe)) {
    return `"${safe.replace(/"/g, '""')}"`;
  }
  return safe;
}

export function resolveInviteShareUrl(invite: InviteRecord, origin = ""): string {
  if (invite.inviteUrl) return invite.inviteUrl;
  const token = invite.inviteToken || invite.code;
  const cleanOrigin = origin.replace(/\/+$/, "");
  return cleanOrigin ? `${cleanOrigin}/?invite=${encodeURIComponent(token)}` : `?invite=${encodeURIComponent(token)}`;
}

export function invitesToCsv(invites: InviteRecord[], origin = ""): string {
  const header = [
    "candidate_name",
    "code",
    "skill",
    "profile_id",
    "question_count",
    "max_uses",
    "expires_at",
    "invite_url",
    "invite_token",
  ].join(",");

  const lines = invites.map((inv) => {
    const shareUrl = resolveInviteShareUrl(inv, origin);
    const cols = [
      escapeCsvCell(inv.candidateName ?? "", true),
      escapeCsvCell(inv.code),
      escapeCsvCell(inv.skill ?? "All skills", true),
      escapeCsvCell(inv.profileId),
      escapeCsvCell(inv.questionCount ? String(inv.questionCount) : "auto"),
      escapeCsvCell(String(inv.maxUses)),
      escapeCsvCell(inv.expiresAt ?? ""),
      escapeCsvCell(shareUrl),
      escapeCsvCell(inv.inviteToken ?? inv.code),
    ];
    return cols.join(",");
  });

  return [header, ...lines].join("\r\n");
}
