export const BULK_INVITE_CSV_TEMPLATE = [
  "candidate_name,skill,question_count,profile_id,max_uses,expires_hours",
  "Asha Rao,Python,30,hiring,1,48",
  "Vikram Sen,SQL,30,hiring,1,72",
  "Neha Patel,JavaScript,25,hiring,1,48",
].join("\r\n");

function splitDelimitedRows(text, delimiter) {
  const rows = [];
  let row = [];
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

function normalizeHeader(header) {
  return header.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function parseIntField(raw, label, min, max, rowLabel, errors) {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) return undefined;
  const num = Number(trimmed);
  if (!Number.isInteger(num) || num < min || num > max) {
    errors.push(`${rowLabel}: ${label} must be a whole number between ${min} and ${max}.`);
    return undefined;
  }
  return num;
}

export function parseBulkInviteInput(raw) {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { format: "empty", items: [], errors: [] };
  }

  const hasComma = trimmed.includes(",");
  const hasTab = trimmed.includes("\t");
  const delimiter = hasTab && !hasComma ? "\t" : ",";
  const rows = splitDelimitedRows(trimmed, delimiter);
  const errors = [];

  if (rows.length === 0) {
    return { format: "empty", items: [], errors: [] };
  }

  const firstHeaders = rows[0].map(normalizeHeader);
  const headerIdx = {
    name: firstHeaders.findIndex((h) => ["candidatename", "candidate", "name", "student", "studentname", "fullname"].includes(h)),
    email: firstHeaders.findIndex((h) => ["candidateemail", "email", "emailaddress"].includes(h)),
    skill: firstHeaders.findIndex((h) => ["skill", "topic", "subject"].includes(h)),
    questionCount: firstHeaders.findIndex((h) => ["questioncount", "questions", "qcount", "count"].includes(h)),
    profileId: firstHeaders.findIndex((h) => ["profileid", "profile", "securityprofile", "mode"].includes(h)),
    maxUses: firstHeaders.findIndex((h) => ["maxuses", "uses", "limit"].includes(h)),
    expiresHours: firstHeaders.findIndex((h) => ["expireshours", "expires", "expiryhours", "hours", "ttlhours"].includes(h)),
    passScorePercent: firstHeaders.findIndex((h) => ["passscorepercent", "passscore", "passcutoff", "cutoff", "minscore"].includes(h)),
    minTrustScore: firstHeaders.findIndex((h) => ["mintrustscore", "mintrust", "trustcutoff"].includes(h)),
    startsAt: firstHeaders.findIndex((h) => ["startsat", "opensat", "scheduledstart", "starttime"].includes(h)),
  };

  const hasHeader =
    headerIdx.name >= 0 ||
    headerIdx.email >= 0 ||
    headerIdx.skill >= 0 ||
    headerIdx.questionCount >= 0 ||
    headerIdx.profileId >= 0 ||
    headerIdx.maxUses >= 0 ||
    headerIdx.expiresHours >= 0 ||
    headerIdx.passScorePercent >= 0 ||
    headerIdx.minTrustScore >= 0 ||
    headerIdx.startsAt >= 0;

  const isPlainLines = !hasComma && !hasTab && !hasHeader;
  const dataRows = hasHeader ? rows.slice(1) : rows;
  const items = [];

  dataRows.forEach((cols, idx) => {
    const rowLabel = `Row ${hasHeader ? idx + 2 : idx + 1}`;
    const item = {};

    if (hasHeader) {
      if (headerIdx.name >= 0 && cols[headerIdx.name]) item.candidateName = cols[headerIdx.name];
      if (headerIdx.email >= 0 && cols[headerIdx.email]) {
        const em = cols[headerIdx.email].trim();
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(em)) {
          errors.push(`${rowLabel}: invalid email "${em}".`);
        } else {
          item.candidateEmail = em;
        }
      }
      if (headerIdx.skill >= 0 && cols[headerIdx.skill]) item.skill = cols[headerIdx.skill];
      if (headerIdx.profileId >= 0 && cols[headerIdx.profileId]) item.profileId = cols[headerIdx.profileId].toLowerCase();
      if (headerIdx.passScorePercent >= 0 && cols[headerIdx.passScorePercent]) {
        const num = Number(cols[headerIdx.passScorePercent]);
        if (!Number.isFinite(num) || num < 0 || num > 100) {
          errors.push(`${rowLabel}: pass_score_percent must be between 0 and 100.`);
        } else {
          item.passScorePercent = Math.round(num * 10) / 10;
        }
      }
      if (headerIdx.minTrustScore >= 0 && cols[headerIdx.minTrustScore]) {
        const num = Number(cols[headerIdx.minTrustScore]);
        if (!Number.isInteger(num) || num < 0 || num > 100) {
          errors.push(`${rowLabel}: min_trust_score must be an integer between 0 and 100.`);
        } else {
          item.minTrustScore = num;
        }
      }
      if (headerIdx.startsAt >= 0 && cols[headerIdx.startsAt]) {
        const ms = Date.parse(cols[headerIdx.startsAt]);
        if (Number.isNaN(ms)) {
          errors.push(`${rowLabel}: starts_at is not a valid date/time.`);
        } else {
          item.startsAt = new Date(ms).toISOString();
        }
      }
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

    if (item.candidateName || item.candidateEmail || item.skill || item.profileId || item.questionCount || item.maxUses || item.expiresHours) {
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

function escapeCsvCell(value, sanitizeFormula = false) {
  const safe = sanitizeFormula && /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  if (/[",\r\n]/.test(safe)) {
    return `"${safe.replace(/"/g, '""')}"`;
  }
  return safe;
}

function formatIcsUtc(dateLike) {
  const d = dateLike instanceof Date ? dateLike : new Date(dateLike);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}T${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}Z`;
}

function escapeIcsText(value) {
  return String(value ?? "")
    .replaceAll("\\", "\\\\")
    .replace(/\r?\n/g, "\\n")
    .replaceAll(",", "\\,")
    .replaceAll(";", "\\;");
}

const PROFILE_MINUTES = { hiring: 20, senior: 35, strict: 20, onboarding: 15 };

export function buildInviteIcs(invite, origin = "") {
  const shareUrl = resolveInviteShareUrl(invite, origin);
  const durationMin = PROFILE_MINUTES[invite.profileId] ?? 20;
  const startRaw = invite.startsAt || invite.createdAt || new Date().toISOString();
  const startMs = Number.isNaN(Date.parse(startRaw)) ? Date.now() : Date.parse(startRaw);
  const startDate = new Date(startMs);
  const endDate = new Date(startMs + durationMin * 60_000);
  const subject = `Proctor Assessment${invite.skill ? ` (${invite.skill})` : ""}`;
  const desc = [
    `Candidate: ${invite.candidateName || "Invited Candidate"}`,
    `Skill Focus: ${invite.skill || "General"}`,
    `Profile: ${invite.profileId || "hiring"} (${durationMin} minutes)`,
    `Invite Code: ${invite.code}`,
    `Join Assessment Link: ${shareUrl}`,
    ...(invite.expiresAt ? [`Link Expires At: ${invite.expiresAt}`] : []),
  ].join("\n");

  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//Proctor Assessment//Invite Delivery//EN",
    "CALSCALE:GREGORIAN",
    "METHOD:REQUEST",
    "BEGIN:VEVENT",
    `UID:${invite.code}@proctor-assessment`,
    `DTSTAMP:${formatIcsUtc(new Date())}`,
    `DTSTART:${formatIcsUtc(startDate)}`,
    `DTEND:${formatIcsUtc(endDate)}`,
    `SUMMARY:${escapeIcsText(subject)}`,
    `LOCATION:${escapeIcsText(shareUrl)}`,
    `URL:${shareUrl}`,
    `DESCRIPTION:${escapeIcsText(desc)}`,
    "STATUS:CONFIRMED",
    ...(invite.candidateEmail
      ? [`ATTENDEE;CN=${escapeIcsText(invite.candidateName || invite.candidateEmail)};RSVP=TRUE:mailto:${invite.candidateEmail}`]
      : []),
    "END:VEVENT",
    "END:VCALENDAR",
  ];
  return `${lines.join("\r\n")}\r\n`;
}

export function downloadInviteIcsFile(invite, origin = "") {
  const ics = buildInviteIcs(invite, origin);
  const blob = new Blob([ics], { type: "text/calendar;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${invite.code || "assessment"}-invite.ics`;
  link.click();
  URL.revokeObjectURL(url);
}

export function buildMailtoInviteUrl(invite, origin = "", customSubject = "", customNote = "") {
  const shareUrl = resolveInviteShareUrl(invite, origin);
  const skillLabel = invite.skill || "General Assessment";
  const subject = customSubject.trim() || `Your Proctor Assessment Invitation · ${skillLabel}`;
  const durationMin = PROFILE_MINUTES[invite.profileId] ?? 20;
  const lines = [
    `Hello ${invite.candidateName || "Candidate"},`,
    "",
    `You are invited to complete your ${skillLabel} assessment (${durationMin} min, ${invite.profileId || "hiring"} profile).`,
    ...(invite.startsAt ? [`Scheduled start window: ${new Date(invite.startsAt).toLocaleString()}`] : []),
    ...(invite.expiresAt ? [`Valid until: ${new Date(invite.expiresAt).toLocaleString()}`] : []),
    ...(customNote.trim() ? ["", customNote.trim()] : []),
    "",
    `Open your assessment link: ${shareUrl}`,
    `Backup invite code: ${invite.code}`,
  ];
  const recipient = encodeURIComponent(invite.candidateEmail || "");
  return `mailto:${recipient}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(lines.join("\n"))}`;
}

export function resolveInviteShareUrl(invite, origin = "") {
  if (invite.inviteUrl) return invite.inviteUrl;
  const token = invite.inviteToken || invite.code;
  const cleanOrigin = origin.replace(/\/+$/, "");
  return cleanOrigin ? `${cleanOrigin}/?invite=${encodeURIComponent(token)}` : `?invite=${encodeURIComponent(token)}`;
}

export function invitesToCsv(invites, origin = "") {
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
