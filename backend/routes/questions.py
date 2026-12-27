"""Question bank normalization, assignment, scoring, bulk upload, and CRUD routes."""

from __future__ import annotations

import json
import random
import re
import sqlite3

from fastapi import APIRouter, Header, HTTPException

from core import config, database
from core.schemas import BulkQuestionsIn, QuestionIn, QuestionOut, ReleaseQuestionsIn
from routes import auth

router = APIRouter()


def normalize_skill(raw: str | None, default: str = "General") -> str:
    clean = " ".join((raw or "").strip().split())
    return clean[:60] if clean else default


def normalize_skill_filter(raw: str | None) -> str | None:
    clean = " ".join((raw or "").strip().split())
    if not clean or clean.lower() == "all":
        return None
    return clean[:60]


def make_question_slug(skill: str, prompt: str, existing_ids: set[str]) -> str:
    base_parts = re.findall(r"[a-z0-9]+", f"{skill} {prompt}".lower())[:4]
    stem = "-".join(base_parts) or "item"
    stem = stem[:32].strip("-") or "item"
    candidate = stem
    seq = 2
    while candidate in existing_ids:
        candidate = f"{stem[:26]}-{seq}"
        seq += 1
    existing_ids.add(candidate)
    return candidate


def choice_key(conn: sqlite3.Connection, allowed_ids: set[str] | None = None) -> dict[str, str]:
    if allowed_ids is not None:
        if not allowed_ids:
            return {}
        ids = list(allowed_ids)
        placeholders = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT id, answer FROM questions WHERE kind = 'choice' AND answer IS NOT NULL AND answer != '' AND id IN ({placeholders})",
            tuple(ids),
        ).fetchall()
        return {row["id"]: row["answer"] for row in rows}
    rows = conn.execute(
        "SELECT id, answer FROM questions WHERE kind = 'choice' AND answer IS NOT NULL AND answer != ''"
    ).fetchall()
    return {row["id"]: row["answer"] for row in rows}


def score_answers(
    conn: sqlite3.Connection,
    answers: dict[str, str],
    question_order_json: str | None = None,
) -> tuple[int, int]:
    allowed_ids: set[str] | None = None
    if question_order_json:
        try:
            items = json.loads(question_order_json)
            allowed_ids = {str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")}
        except Exception:
            allowed_ids = None
    key = choice_key(conn, allowed_ids)
    correct = sum(1 for question_id, expected in key.items() if answers.get(question_id) == expected)
    return correct, len(key)


def get_questions_per_sitting(conn) -> int:  # type: ignore[no-untyped-def]
    row = conn.execute("SELECT value FROM settings WHERE key = 'questions_per_sitting'").fetchone()
    if row and row["value"]:
        try:
            return max(0, int(row["value"]))
        except ValueError:
            pass
    return config.QUESTIONS_PER_ATTEMPT_DEFAULT


def build_question_order(
    conn,  # type: ignore[no-untyped-def]
    attempt_id: str,
    candidate_name: str,
    skill: str | None = None,
    limit_count: int | None = None,
) -> list[dict[str, object]]:
    """Assigns strictly unassigned questions to a sitting so no two students share the same question."""
    skill_filter = normalize_skill_filter(skill)
    effective_limit = limit_count if (limit_count is not None and limit_count > 0) else get_questions_per_sitting(conn)
    rng = random.Random(attempt_id)
    assigned_at = config.now_iso()

    if isinstance(conn, database.PgConnection):
        limit_clause = "LIMIT ?" if effective_limit > 0 else ""
        if skill_filter:
            params: list[object] = [skill_filter]
            if effective_limit > 0:
                params.append(effective_limit)
            params.extend([candidate_name, attempt_id, assigned_at])
            claimed = conn.execute(
                f"""
                WITH picked AS (
                    SELECT id
                    FROM questions
                    WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL
                    ORDER BY RANDOM()
                    {limit_clause}
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE questions AS q
                SET assigned_to = ?, assigned_attempt_id = ?, assigned_at = ?
                FROM picked
                WHERE q.id = picked.id
                RETURNING q.id, q.kind, q.options_json
                """,
                tuple(params),
            ).fetchall()
        else:
            params = []
            if effective_limit > 0:
                params.append(effective_limit)
            params.extend([candidate_name, attempt_id, assigned_at])
            claimed = conn.execute(
                f"""
                WITH picked AS (
                    SELECT id
                    FROM questions
                    WHERE assigned_to IS NULL
                    ORDER BY RANDOM()
                    {limit_clause}
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE questions AS q
                SET assigned_to = ?, assigned_attempt_id = ?, assigned_at = ?
                FROM picked
                WHERE q.id = picked.id
                RETURNING q.id, q.kind, q.options_json
                """,
                tuple(params),
            ).fetchall()

        if not claimed:
            if skill_filter:
                total_rows = int(
                    conn.execute("SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?)", (skill_filter,)).fetchone()["n"]
                )
            else:
                total_rows = int(conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"])
            if total_rows == 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"No questions found for skill '{skill_filter}'" if skill_filter else "Question bank is empty.",
                )
            target = f"for skill '{skill_filter}'" if skill_filter else "in the Question Bank"
            raise HTTPException(
                status_code=409,
                detail=f"All questions {target} have already been assigned to other students. Upload new Q&As or reset assignments in #/admin.",
            )

        order: list[dict[str, object]] = []
        for row in claimed:
            opt_ids = [opt["id"] for opt in json.loads(row["options_json"] or "[]")]
            if row["kind"] == "choice":
                rng.shuffle(opt_ids)
            order.append({"id": row["id"], "options": opt_ids})
        return order

    if skill_filter:
        total_rows = int(
            conn.execute("SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?)", (skill_filter,)).fetchone()["n"]
        )
        rows = conn.execute(
            """
            SELECT id, kind, options_json
            FROM questions
            WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL
            ORDER BY position, id
            """,
            (skill_filter,),
        ).fetchall()
    else:
        total_rows = int(conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"])
        rows = conn.execute(
            """
            SELECT id, kind, options_json
            FROM questions
            WHERE assigned_to IS NULL
            ORDER BY position, id
            """
        ).fetchall()

    if total_rows == 0:
        raise HTTPException(
            status_code=400,
            detail=f"No questions found for skill '{skill_filter}'" if skill_filter else "Question bank is empty.",
        )
    if not rows:
        target = f"for skill '{skill_filter}'" if skill_filter else "in the Question Bank"
        raise HTTPException(
            status_code=409,
            detail=f"All questions {target} have already been assigned to other students. Upload new Q&As or reset assignments in #/admin.",
        )

    shuffled_rows = list(rows)
    rng.shuffle(shuffled_rows)
    pool_limit = effective_limit if effective_limit > 0 else len(shuffled_rows)

    order = []
    for row in shuffled_rows:
        if len(order) >= pool_limit:
            break
        cur = conn.execute(
            """
            UPDATE questions
            SET assigned_to = ?, assigned_attempt_id = ?, assigned_at = ?
            WHERE id = ? AND assigned_to IS NULL
            """,
            (candidate_name, attempt_id, assigned_at, row["id"]),
        )
        if getattr(cur, "rowcount", 1) == 0:
            continue
        opt_ids = [opt["id"] for opt in json.loads(row["options_json"] or "[]")]
        if row["kind"] == "choice":
            rng.shuffle(opt_ids)
        order.append({"id": row["id"], "options": opt_ids})

    if not order:
        raise HTTPException(
            status_code=409,
            detail="No unassigned questions remained while starting your exam. Please try again or contact Admin.",
        )
    return order


def question_out(row, include_answer: bool, option_order: list[str] | None = None) -> QuestionOut:  # type: ignore[no-untyped-def]
    options = json.loads(row["options_json"] or "[]")
    if option_order and row["kind"] == "choice":
        by_id = {opt["id"]: opt for opt in options}
        ordered = [by_id[oid] for oid in option_order if oid in by_id]
        for opt in options:
            if opt["id"] not in option_order:
                ordered.append(opt)
        options = ordered
    keys = row.keys()
    skill = str(row["skill"]).strip() if "skill" in keys and row["skill"] else "General"
    return QuestionOut(
        id=row["id"],
        kind=row["kind"],
        skill=skill,
        prompt=row["prompt"],
        options=options,
        position=row["position"],
        answer=row["answer"] if include_answer else None,
        assignedTo=row["assigned_to"] if include_answer and "assigned_to" in keys else None,
        assignedAttemptId=row["assigned_attempt_id"] if include_answer and "assigned_attempt_id" in keys else None,
        assignedAt=row["assigned_at"] if include_answer and "assigned_at" in keys else None,
    )


def check_question(body: QuestionIn) -> None:
    if body.kind not in {"choice", "written"}:
        raise HTTPException(status_code=400, detail="Question kind must be choice or written")
    if body.kind == "written":
        return
    if len(body.options) < 2:
        raise HTTPException(status_code=400, detail="A choice question needs at least two options")
    ids = {option.get("id", "") for option in body.options}
    if not body.answer or body.answer not in ids:
        raise HTTPException(status_code=400, detail="The answer must match an option")


@router.post("/api/admin/questions/release")
def release_assigned_questions(
    body: ReleaseQuestionsIn,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    role = auth.require_staff(authorization)
    qid = body.questionId.strip() if body.questionId else None
    skill_filter = normalize_skill_filter(body.skill)
    with database.open_db() as conn:
        if qid:
            cur = conn.execute(
                "UPDATE questions SET assigned_to = NULL, assigned_attempt_id = NULL, assigned_at = NULL WHERE id = ? AND assigned_to IS NOT NULL",
                (qid,),
            )
            target = qid
        elif skill_filter:
            cur = conn.execute(
                "UPDATE questions SET assigned_to = NULL, assigned_attempt_id = NULL, assigned_at = NULL WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NOT NULL",
                (skill_filter,),
            )
            target = skill_filter
        else:
            cur = conn.execute(
                "UPDATE questions SET assigned_to = NULL, assigned_attempt_id = NULL, assigned_at = NULL WHERE assigned_to IS NOT NULL"
            )
            target = "All skills"
        released = int(getattr(cur, "rowcount", 0) or 0)
        database.record_audit(conn, role, "questions_released", target, f"Released {released} assigned question(s).")
        conn.commit()
        rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    return {"released": released, "questions": [question_out(row, True) for row in rows]}


@router.get("/api/questions", response_model=list[QuestionOut])
def list_questions(
    skill: str | None = None,
    authorization: str | None = Header(default=None),
) -> list[QuestionOut]:
    auth.require_staff(authorization)
    skill_filter = normalize_skill_filter(skill)
    with database.open_db() as conn:
        if skill_filter:
            rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    return [question_out(row, False) for row in rows]


@router.get("/api/admin/questions", response_model=list[QuestionOut])
def list_questions_staff(
    skill: str | None = None,
    authorization: str | None = Header(default=None),
) -> list[QuestionOut]:
    auth.require_staff(authorization)
    skill_filter = normalize_skill_filter(skill)
    with database.open_db() as conn:
        if skill_filter:
            rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    return [question_out(row, True) for row in rows]


@router.post("/api/admin/questions", response_model=QuestionOut)
def create_question(body: QuestionIn, authorization: str | None = Header(default=None)) -> QuestionOut:
    role = auth.require_staff(authorization)
    check_question(body)
    skill_val = normalize_skill(body.skill)
    with database.open_db() as conn:
        existing_ids = {r["id"] for r in conn.execute("SELECT id FROM questions").fetchall()}
        qid = body.id.strip() or make_question_slug(skill_val, body.prompt, existing_ids)
        if conn.execute("SELECT id FROM questions WHERE id = ?", (qid,)).fetchone():
            raise HTTPException(status_code=409, detail="A question with that id already exists")
        position = body.position or int(conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM questions").fetchone()["n"])
        conn.execute(
            """
            INSERT INTO questions (id, kind, skill, prompt, options_json, answer, position)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (qid, body.kind, skill_val, body.prompt.strip(), json.dumps(body.options), body.answer, position),
        )
        database.record_audit(conn, role, "question_created", qid, f"Skill {skill_val}, kind {body.kind}.")
        conn.commit()
        row = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
    return question_out(row, True)


@router.put("/api/admin/questions/{question_id}", response_model=QuestionOut)
def update_question(question_id: str, body: QuestionIn, authorization: str | None = Header(default=None)) -> QuestionOut:
    role = auth.require_staff(authorization)
    check_question(body)
    skill_val = normalize_skill(body.skill)
    with database.open_db() as conn:
        if conn.execute("SELECT id FROM questions WHERE id = ?", (question_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Question not found")
        conn.execute(
            """
            UPDATE questions
            SET kind = ?, skill = ?, prompt = ?, options_json = ?, answer = ?, position = ?
            WHERE id = ?
            """,
            (body.kind, skill_val, body.prompt.strip(), json.dumps(body.options), body.answer, body.position, question_id),
        )
        database.record_audit(conn, role, "question_updated", question_id, f"Skill {skill_val}, kind {body.kind}.")
        conn.commit()
        row = conn.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
    return question_out(row, True)


@router.delete("/api/admin/questions/{question_id}")
def delete_question(question_id: str, authorization: str | None = Header(default=None)) -> dict[str, str]:
    role = auth.require_staff(authorization)
    with database.open_db() as conn:
        row = conn.execute("SELECT id, skill FROM questions WHERE id = ?", (question_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Question not found")
        conn.execute("DELETE FROM questions WHERE id = ?", (question_id,))
        database.record_audit(conn, role, "question_deleted", question_id, f"Deleted from skill {row['skill']}.")
        conn.commit()
    return {"deleted": question_id}


@router.post("/api/admin/questions/bulk")
def bulk_upload_questions(body: BulkQuestionsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    default_skill = normalize_skill(body.skill)
    prepared: list[tuple[str, str, str, str, list[dict[str, str]], str | None, int | None]] = []

    with database.open_db() as conn:
        if body.replaceSkill and default_skill.lower() != "all":
            conn.execute("DELETE FROM questions WHERE LOWER(skill) = LOWER(?)", (default_skill,))
        existing_rows = conn.execute("SELECT id FROM questions").fetchall()
        existing_ids = {r["id"] for r in existing_rows}
        next_pos = int(conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM questions").fetchone()["n"])

        for idx, item in enumerate(body.items, start=1):
            item_skill = (
                normalize_skill(item.skill, default_skill)
                if default_skill.lower() == "all" or not default_skill
                else default_skill
            )
            kind = item.kind.strip().lower()
            q_check = QuestionIn(
                id=item.id.strip() or f"tmp-{idx}",
                kind=kind,
                skill=item_skill,
                prompt=item.prompt.strip(),
                options=item.options,
                answer=item.answer,
                position=item.position or next_pos,
            )
            try:
                check_question(q_check)
            except HTTPException as exc:
                raise HTTPException(status_code=400, detail=f"Row {idx}: {exc.detail}") from exc

            raw_id = item.id.strip()
            qid = raw_id if raw_id else make_question_slug(item_skill, item.prompt, existing_ids)
            pos = item.position if item.position and item.position > 0 else next_pos
            next_pos = max(next_pos + 1, pos + 1)
            prepared.append(
                (
                    qid,
                    kind,
                    item_skill,
                    item.prompt.strip(),
                    item.options if kind == "choice" else [],
                    item.answer if kind == "choice" else None,
                    pos,
                )
            )

        initial_db_ids = set(existing_ids)
        created = 0
        updated = 0
        upsert_rows: list[tuple[object, ...]] = []
        for qid, kind, item_skill, prompt, options, answer, pos in prepared:
            if qid in initial_db_ids:
                updated += 1
            else:
                created += 1
                initial_db_ids.add(qid)
            upsert_rows.append((qid, kind, item_skill, prompt, json.dumps(options), answer, pos))

        conn.executemany(
            """
            INSERT INTO questions (id, kind, skill, prompt, options_json, answer, position)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              kind = excluded.kind,
              skill = excluded.skill,
              prompt = excluded.prompt,
              options_json = excluded.options_json,
              answer = excluded.answer,
              position = excluded.position
            """,
            upsert_rows,
        )

        database.record_audit(
            conn,
            role,
            "questions_bulk_uploaded",
            default_skill,
            f"Uploaded {len(prepared)} Q&As ({created} new, {updated} updated; replaceSkill={body.replaceSkill}).",
        )
        conn.commit()
        rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()

    return {
        "skill": default_skill,
        "uploaded": len(prepared),
        "created": created,
        "updated": updated,
        "questions": [question_out(row, True) for row in rows],
    }
