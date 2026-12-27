"""Hiring cutoff settings, pass/fail/integrity verdict calculation, and cohort percentiles."""

from __future__ import annotations

from collections import defaultdict

from core import config


def get_cutoff_settings(conn) -> tuple[float, int]:  # type: ignore[no-untyped-def]
    rows = conn.execute(
        "SELECT key, value FROM settings WHERE key IN ('pass_score_percent', 'min_trust_score')"
    ).fetchall()
    by_key = {str(r["key"]): str(r["value"]) for r in rows}
    pass_pct = config.PASS_SCORE_PERCENT_DEFAULT
    min_trust = config.MIN_TRUST_SCORE_DEFAULT
    if by_key.get("pass_score_percent"):
        try:
            pass_pct = max(0.0, min(100.0, float(by_key["pass_score_percent"])))
        except ValueError:
            pass
    if by_key.get("min_trust_score"):
        try:
            min_trust = max(0, min(100, int(float(by_key["min_trust_score"]))))
        except ValueError:
            pass
    return round(pass_pct, 1), min_trust


def upsert_cutoff_settings(conn, pass_score_percent: float | None, min_trust_score: int | None) -> tuple[float, int]:  # type: ignore[no-untyped-def]
    current_pass, current_trust = get_cutoff_settings(conn)
    next_pass = round(max(0.0, min(100.0, float(pass_score_percent))), 1) if pass_score_percent is not None else current_pass
    next_trust = max(0, min(100, int(min_trust_score))) if min_trust_score is not None else current_trust
    for key, val in (
        ("pass_score_percent", str(next_pass)),
        ("min_trust_score", str(next_trust)),
    ):
        conn.execute(
            """
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (key, val),
        )
    return next_pass, next_trust


def compute_overall_percent(
    correct: int | None,
    choice_count: int | None,
    written_score: float | None,
    written_count: int,
) -> float | None:
    mc_total = int(choice_count or 0)
    w_total = max(0, int(written_count or 0))
    if mc_total > 0 and w_total > 0 and written_score is not None:
        earned = max(0.0, float(correct or 0) * 10.0 + float(written_score))
        maximum = float((mc_total + w_total) * 10)
        return round(min(100.0, (earned / maximum) * 100.0), 1)
    if mc_total > 0:
        return round(min(100.0, (max(0, int(correct or 0)) / mc_total) * 100.0), 1)
    if w_total > 0 and written_score is not None:
        return round(min(100.0, (max(0.0, float(written_score)) / (w_total * 10.0)) * 100.0), 1)
    return None


def evaluate_attempt_outcome(
    status: str,
    correct: int | None,
    choice_count: int | None,
    written_score: float | None,
    written_count: int,
    trust_score: int,
    pass_score_percent: float,
    min_trust_score: int,
) -> dict[str, object]:
    if status == "in_progress":
        return {
            "overallPercent": None,
            "passScorePercent": round(float(pass_score_percent), 1),
            "minTrustScore": int(min_trust_score),
            "verdict": "in_progress",
            "verdictLabel": "Live now",
        }

    overall = compute_overall_percent(correct, choice_count, written_score, written_count)
    if status == "terminated" or int(trust_score) < int(min_trust_score):
        verdict = "flagged"
        label = "Flagged · Integrity"
    elif written_count > 0 and written_score is None:
        verdict = "pending_review"
        label = "Pending grading"
    elif overall is not None and overall >= float(pass_score_percent):
        verdict = "passed"
        label = "Shortlisted"
    else:
        verdict = "failed"
        label = "Did not pass"

    return {
        "overallPercent": overall,
        "passScorePercent": round(float(pass_score_percent), 1),
        "minTrustScore": int(min_trust_score),
        "verdict": verdict,
        "verdictLabel": label,
    }


def compute_cohort_percentiles(entries: list[tuple[str, str | None, str, float | None]]) -> dict[str, float]:
    """Computes percentile rank (0-100) per closed attempt within its skill cohort."""
    by_cohort: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for aid, skill, status, pct in entries:
        if status == "in_progress" or pct is None:
            continue
        cohort_key = (skill or "all").strip().lower() or "all"
        by_cohort[cohort_key].append((aid, float(pct)))

    out: dict[str, float] = {}
    for cohort_items in by_cohort.values():
        n = len(cohort_items)
        if n == 0:
            continue
        if n == 1:
            out[cohort_items[0][0]] = 100.0
            continue
        scores = [s for _, s in cohort_items]
        for aid, score in cohort_items:
            below = sum(1 for other in scores if other < score)
            equal = sum(1 for other in scores if other == score)
            pct = ((below + 0.5 * max(0, equal - 1)) / max(1, n - 1)) * 100.0
            out[aid] = round(max(0.0, min(100.0, pct)), 1)
    return out
