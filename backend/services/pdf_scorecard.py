"""Pure-Python crisp multi-page PDF scorecard generator for candidate assessment reports."""

from __future__ import annotations

import textwrap

from core.schemas import AttemptOut


_CHAR_REPLACEMENTS = str.maketrans({
    "\u2014": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2022": "*",
    "\u2713": "OK",
    "\u2717": "X",
    "\u00b7": "|",
    "\u2192": "->",
})


def _safe_ascii(text: object) -> str:
    raw = str(text or "").translate(_CHAR_REPLACEMENTS)
    return raw.encode("latin-1", "replace").decode("latin-1")


def _pdf_escape(text: object) -> str:
    clean = _safe_ascii(text)
    return clean.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap_lines(text: object, width: int, max_lines: int = 10) -> list[str]:
    clean = " ".join(_safe_ascii(text).split())
    if not clean:
        return ["-"]
    lines = textwrap.wrap(clean, width=width, break_long_words=True, break_on_hyphens=False) or ["-"]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: max(1, width - 3)] + "..."
    return lines


def _verdict_palette(verdict: str) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    # Returns (fill_rgb, text_rgb)
    if verdict == "passed":
        return (0.91, 0.98, 0.94), (0.02, 0.47, 0.31)
    if verdict == "flagged":
        return (0.99, 0.92, 0.93), (0.72, 0.11, 0.17)
    if verdict == "pending_review":
        return (0.99, 0.96, 0.88), (0.68, 0.40, 0.04)
    if verdict == "failed":
        return (0.97, 0.93, 0.93), (0.62, 0.17, 0.17)
    return (0.93, 0.96, 0.99), (0.055, 0.153, 0.267)


class _PdfBuilder:
    PAGE_W = 595.0
    PAGE_H = 842.0
    MARGIN_X = 36.0
    BOTTOM_Y = 52.0

    def __init__(self) -> None:
        self.pages: list[list[str]] = [[]]
        self.y = self.PAGE_H - 36.0

    def _cmds(self) -> list[str]:
        return self.pages[-1]

    def ensure_space(self, needed: float) -> None:
        if self.y - needed < self.BOTTOM_Y:
            self.pages.append([])
            self.y = self.PAGE_H - 42.0

    def rect(self, x: float, y: float, w: float, h: float, fill=None, stroke=None, lw: float = 0.7) -> None:
        cmds = self._cmds()
        cmds.append("q")
        cmds.append(f"{lw:.2f} w")
        if fill is not None:
            cmds.append(f"{fill[0]:.3f} {fill[1]:.3f} {fill[2]:.3f} rg")
        if stroke is not None:
            cmds.append(f"{stroke[0]:.3f} {stroke[1]:.3f} {stroke[2]:.3f} RG")
        op = "B" if (fill is not None and stroke is not None) else ("f" if fill is not None else "S")
        cmds.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re {op}")
        cmds.append("Q")

    def text(self, x: float, y: float, msg: object, size: float = 10.0, bold: bool = False, rgb=(0.08, 0.13, 0.21)) -> None:
        font = "/F2" if bold else "/F1"
        self._cmds().append(
            f"BT {font} {size:.1f} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg 1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(msg)}) Tj ET"
        )

    def line(self, x1: float, y1: float, x2: float, y2: float, rgb=(0.84, 0.87, 0.91), lw: float = 0.7) -> None:
        self._cmds().append(f"q {lw:.2f} w {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S Q")

    def finalize(self) -> bytes:
        total = len(self.pages)
        for idx, cmds in enumerate(self.pages, start=1):
            cmds.append(f"q 0.50 w 0.84 0.87 0.91 RG 36.0 38.0 m 559.0 38.0 l S Q")
            cmds.append(
                f"BT /F1 8.0 Tf 0.42 0.47 0.55 rg 1 0 0 1 36.0 26.0 Tm (Proctor Assessment · Candidate Scorecard) Tj ET"
            )
            cmds.append(
                f"BT /F1 8.0 Tf 0.42 0.47 0.55 rg 1 0 0 1 508.0 26.0 Tm (Page {idx} of {total}) Tj ET"
            )

        objects: list[bytes] = []
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        # Reserve object 2 for Pages tree
        objects.append(b"")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")

        page_ids: list[int] = []
        for cmds in self.pages:
            stream = "\n".join(cmds).encode("latin-1", "replace")
            content_id = len(objects) + 1
            objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream")
            page_id = len(objects) + 1
            page_ids.append(page_id)
            objects.append(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.PAGE_W:.0f} {self.PAGE_H:.0f}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>".encode("ascii")
            )

        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

        chunks = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
        offsets = [0]
        for idx, body in enumerate(objects, start=1):
            offsets.append(sum(len(c) for c in chunks))
            chunks.append(f"{idx} 0 obj\n".encode("ascii") + body + b"\nendobj\n")

        xref_pos = sum(len(c) for c in chunks)
        chunks.append(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
        for off in offsets[1:]:
            chunks.append(f"{off:010d} 00000 n \n".encode("ascii"))
        chunks.append(
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )
        return b"".join(chunks)


def build_scorecard_pdf(attempt: AttemptOut) -> bytes:
    pdf = _PdfBuilder()
    navy = (0.055, 0.153, 0.267)
    slate = (0.36, 0.43, 0.51)
    border = (0.83, 0.87, 0.91)
    w_full = pdf.PAGE_W - pdf.MARGIN_X * 2

    # Header banner
    pdf.rect(pdf.MARGIN_X, pdf.y - 58, w_full, 58, fill=navy)
    pdf.text(pdf.MARGIN_X + 16, pdf.y - 22, "PROCTOR ASSESSMENT · CANDIDATE SCORECARD", size=9.0, bold=True, rgb=(0.65, 0.78, 0.95))
    pdf.text(pdf.MARGIN_X + 16, pdf.y - 42, attempt.candidateName, size=16.5, bold=True, rgb=(1.0, 1.0, 1.0))
    pdf.text(pdf.PAGE_W - pdf.MARGIN_X - 165, pdf.y - 22, f"Sitting: {attempt.id}", size=9.0, bold=True, rgb=(0.88, 0.93, 0.98))
    pdf.text(pdf.PAGE_W - pdf.MARGIN_X - 165, pdf.y - 38, f"Profile: {attempt.profileId}", size=8.5, rgb=(0.76, 0.84, 0.93))
    pdf.y -= 72

    # Verdict + Hiring KPI strip
    v_fill, v_txt = _verdict_palette(attempt.verdict)
    pdf.rect(pdf.MARGIN_X, pdf.y - 70, w_full, 70, fill=(0.98, 0.99, 1.0), stroke=border)
    pdf.rect(pdf.MARGIN_X + 12, pdf.y - 28, 178, 19, fill=v_fill, stroke=v_txt, lw=0.6)
    pdf.text(pdf.MARGIN_X + 20, pdf.y - 22, f"VERDICT: {attempt.verdictLabel.upper()}", size=8.8, bold=True, rgb=v_txt)

    overall_txt = f"{attempt.overallPercent:.1f}%" if attempt.overallPercent is not None else "Pending"
    mcq_txt = f"{attempt.correct}/{attempt.choiceCount}" if attempt.choiceCount else "N/A"
    written_max = attempt.writtenCount * 10
    written_txt = (
        f"{attempt.writtenScore}/{written_max}"
        if (attempt.writtenScore is not None and written_max > 0)
        else (f"Pending ({attempt.writtenCount})" if attempt.writtenCount > 0 else "N/A")
    )
    pct_txt = f"{attempt.cohortPercentile:.0f}th pct" if attempt.cohortPercentile is not None else "-"

    cols = [
        ("Overall Score", overall_txt, f"Cutoff >= {attempt.passScorePercent:.0f}%"),
        ("MCQ Check", mcq_txt, f"{attempt.wrongCount} wrong"),
        ("Written", written_txt, f"{attempt.writtenCount} prompt(s)"),
        ("Trust & Integrity", f"{attempt.trustScore}%", f"Min >= {attempt.minTrustScore}% · {attempt.riskLevel}"),
        ("Cohort Rank", pct_txt, f"Skill: {attempt.skill or 'All'}"),
    ]
    col_w = (w_full - 24) / len(cols)
    for idx, (label, val, sub) in enumerate(cols):
        cx = pdf.MARGIN_X + 14 + idx * col_w
        pdf.text(cx, pdf.y - 42, label, size=7.8, bold=True, rgb=slate)
        pdf.text(cx, pdf.y - 54, val, size=11.0, bold=True, rgb=navy)
        pdf.text(cx, pdf.y - 64, sub, size=7.2, rgb=slate)
    pdf.y -= 84

    # Session & verification metadata box
    pdf.rect(pdf.MARGIN_X, pdf.y - 48, w_full, 48, fill=(1.0, 1.0, 1.0), stroke=border)
    pdf.text(pdf.MARGIN_X + 12, pdf.y - 16, f"Assessment: {attempt.examTitle}   |   Status: {attempt.status}   |   Skill: {attempt.skill or 'All'}", size=9.0, bold=True, rgb=navy)
    pdf.text(pdf.MARGIN_X + 12, pdf.y - 30, f"Started: {attempt.startedAt}   |   Submitted: {attempt.submittedAt or '-'}", size=8.0, rgb=slate)
    pdf.text(
        pdf.MARGIN_X + 12,
        pdf.y - 42,
        f"ID Check: {attempt.idCheckId or 'Not recorded'}   |   Room Scan: {'Saved' if attempt.roomScanReady else 'None'}   |   Screen Chunks: {attempt.screenChunkCount}   |   Flags (Open/Total): {attempt.openFlagCount}/{attempt.flagCount}   |   Tab Exits: {attempt.leftCount}",
        size=7.8,
        rgb=slate,
    )
    pdf.y -= 64

    # Proctoring events summary (flagged / warnings first)
    pdf.text(pdf.MARGIN_X, pdf.y, "Proctoring & Integrity Timeline Summary", size=11.0, bold=True, rgb=navy)
    pdf.y -= 14
    important_events = [ev for ev in attempt.events if str(ev.get("level")) in {"flag", "live", "nudge"}][:8]
    if not important_events:
        pdf.rect(pdf.MARGIN_X, pdf.y - 24, w_full, 24, fill=(0.98, 0.99, 1.0), stroke=border)
        pdf.text(pdf.MARGIN_X + 12, pdf.y - 15, "No proctoring flags or warnings raised during this sitting.", size=8.5, rgb=(0.02, 0.47, 0.31))
        pdf.y -= 36
    else:
        for ev in important_events:
            pdf.ensure_space(24)
            lvl = str(ev.get("level", "")).upper()
            sig = str(ev.get("signal", ""))
            msg = str(ev.get("message", ""))
            rev = str(ev.get("review") or "open")
            line_txt = f"[{lvl} | {rev}] {sig}: {msg}"
            for line in _wrap_lines(line_txt, 96, max_lines=2):
                pdf.text(pdf.MARGIN_X + 8, pdf.y - 8, line, size=8.2, rgb=navy if lvl != "FLAG" else (0.72, 0.11, 0.17))
                pdf.y -= 11
        pdf.y -= 8

    # Checked Answer Sheet Breakdown
    pdf.ensure_space(54)
    pdf.text(pdf.MARGIN_X, pdf.y, f"Checked Answer Sheet ({len(attempt.answerSheet)} Items)", size=11.0, bold=True, rgb=navy)
    pdf.y -= 14

    if not attempt.answerSheet:
        pdf.rect(pdf.MARGIN_X, pdf.y - 24, w_full, 24, fill=(0.98, 0.99, 1.0), stroke=border)
        pdf.text(pdf.MARGIN_X + 12, pdf.y - 15, "Detailed checked answer sheet becomes available after submission.", size=8.5, rgb=slate)
        pdf.y -= 32
    else:
        for item in attempt.answerSheet:
            q_lines = _wrap_lines(f"Q{item.number}. [{item.skill}] {item.prompt}", 86, max_lines=3)
            ans_lines = _wrap_lines(f"Candidate: {item.selectedText}   |   Key: {item.correctText}", 88, max_lines=2)
            extra_written = []
            if item.kind == "written":
                w_label = f"{item.writtenScore}/10" if item.writtenScore is not None else "Pending"
                extra_written = [f"Written Score: {w_label}"]
            block_h = 12 + len(q_lines) * 11 + len(ans_lines) * 10 + len(extra_written) * 10
            pdf.ensure_space(block_h + 6)

            tag = item.result.upper()
            bg = (0.97, 0.99, 0.98) if item.result == "correct" else ((1.0, 0.96, 0.96) if item.result == "wrong" else (0.98, 0.99, 1.0))
            pdf.rect(pdf.MARGIN_X, pdf.y - block_h, w_full, block_h, fill=bg, stroke=border, lw=0.5)
            cur_y = pdf.y - 12
            tag_rgb = (0.02, 0.47, 0.31) if item.result == "correct" else ((0.72, 0.11, 0.17) if item.result == "wrong" else navy)
            pdf.text(pdf.PAGE_W - pdf.MARGIN_X - 74, cur_y, f"[{tag}]", size=8.0, bold=True, rgb=tag_rgb)

            for idx_q, ql in enumerate(q_lines):
                pdf.text(pdf.MARGIN_X + 8, cur_y, ql, size=8.5, bold=(idx_q == 0), rgb=navy)
                cur_y -= 11
            for al in ans_lines:
                pdf.text(pdf.MARGIN_X + 14, cur_y, al, size=8.0, rgb=slate)
                cur_y -= 10
            for wl in extra_written:
                pdf.text(pdf.MARGIN_X + 14, cur_y, wl, size=8.0, bold=True, rgb=navy)
                cur_y -= 10

            pdf.y -= block_h + 5

    return pdf.finalize()
