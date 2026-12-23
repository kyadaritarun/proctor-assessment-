"""Multi-provider AI agent Q&A generator for missing or exhausted assessment skills.

Supports Groq, OpenAI, Google Gemini, Antigravity (Gemini or OpenAI-compatible gateway),
and any custom OpenAI-compatible endpoint configured via environment variables or Admin settings.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable

import httpx

PROVIDER_IDS = ("antigravity", "groq", "openai", "gemini", "custom")
TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
GEMINI_FALLBACK_CODES = frozenset({404, 429, 500, 502, 503, 504})
GEMINI_FALLBACK_MODELS = (
    "gemini-flash-latest",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
)


def _clean_json_text(raw: str) -> str:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    return text


def _mask_key(key: str) -> str:
    clean = key.strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}...{clean[-4:]}"


def sanitize_error(err: object, secrets: tuple[str, ...] | list[str] = ()) -> str:
    """Scrubs API keys and auth tokens from HTTP or provider error strings."""
    text = str(err)
    text = re.sub(r"([?&](?:key|api_key)=)[^&\s'\"\\)]+", r"\1[REDACTED]", text, flags=re.IGNORECASE)
    text = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", r"\1[REDACTED]", text, flags=re.IGNORECASE)
    for raw_secret in secrets:
        secret = (raw_secret or "").strip()
        if len(secret) >= 6 and secret in text:
            text = text.replace(secret, _mask_key(secret))
    return text


def resolve_ai_config(overrides: dict[str, str] | None = None) -> dict[str, object]:
    """Merges environment defaults with runtime Admin settings overrides."""
    ov = overrides or {}

    def pick(setting_key: str, env_key: str, default: str = "") -> str:
        val = (ov.get(setting_key) or "").strip()
        if val:
            return val
        return (os.environ.get(env_key) or default).strip()

    preferred = pick("ai_provider", "PROCTOR_AI_PROVIDER", "auto").lower()
    if preferred not in {"auto", *PROVIDER_IDS}:
        preferred = "auto"

    try:
        batch_count = max(1, min(50, int(pick("ai_question_count", "PROCTOR_AI_COUNT", "30"))))
    except ValueError:
        batch_count = 30

    providers: dict[str, dict[str, str]] = {
        "antigravity": {
            "label": "Antigravity",
            "apiKey": pick("ai_key_antigravity", "ANTIGRAVITY_API_KEY"),
            "baseUrl": pick("ai_antigravity_base_url", "ANTIGRAVITY_BASE_URL"),
            "model": pick("ai_antigravity_model", "ANTIGRAVITY_MODEL", "gemini-3.5-flash-lite"),
        },
        "groq": {
            "label": "Groq",
            "apiKey": pick("ai_key_groq", "GROQ_API_KEY"),
            "baseUrl": "https://api.groq.com/openai/v1",
            "model": pick("ai_groq_model", "GROQ_MODEL", "llama-3.3-70b-versatile"),
        },
        "openai": {
            "label": "OpenAI",
            "apiKey": pick("ai_key_openai", "OPENAI_API_KEY"),
            "baseUrl": pick("ai_openai_base_url", "OPENAI_BASE_URL", "https://api.openai.com/v1"),
            "model": pick("ai_openai_model", "OPENAI_MODEL", "gpt-4o-mini"),
        },
        "gemini": {
            "label": "Google Gemini",
            "apiKey": pick("ai_key_gemini", "GEMINI_API_KEY"),
            "baseUrl": "https://generativelanguage.googleapis.com/v1beta",
            "model": pick("ai_gemini_model", "GEMINI_MODEL", "gemini-3.5-flash-lite"),
        },
        "custom": {
            "label": "Custom AI Endpoint",
            "apiKey": pick("ai_key_custom", "AI_CUSTOM_API_KEY"),
            "baseUrl": pick("ai_custom_base_url", "AI_CUSTOM_BASE_URL"),
            "model": pick("ai_custom_model", "AI_CUSTOM_MODEL", "gpt-4o-mini"),
        },
    }

    return {
        "preferredProvider": preferred,
        "defaultCount": batch_count,
        "providers": providers,
    }


def provider_public_summary(overrides: dict[str, str] | None = None) -> dict[str, object]:
    """Returns safe status metadata without ever exposing full secret keys."""
    cfg = resolve_ai_config(overrides)
    providers: dict[str, dict[str, str]] = cfg["providers"]  # type: ignore[assignment]
    summary = []
    for pid in PROVIDER_IDS:
        info = providers[pid]
        key = info["apiKey"]
        ready = bool(key) and (pid != "custom" or bool(info["baseUrl"]))
        summary.append(
            {
                "id": pid,
                "label": info["label"],
                "configured": ready,
                "maskedKey": _mask_key(key),
                "model": info["model"],
                "baseUrl": info["baseUrl"] if pid in {"antigravity", "custom"} else "",
            }
        )
    return {
        "preferredProvider": cfg["preferredProvider"],
        "defaultCount": cfg["defaultCount"],
        "anyConfigured": any(item["configured"] for item in summary),
        "providers": summary,
    }


def _build_prompt(
    skill: str,
    count: int,
    exclude_prompts: list[str],
    written_target: int | None = None,
) -> tuple[str, str]:
    if written_target is None:
        written_target = 2 if count >= 20 else (1 if count >= 4 else 0)
    written_target = max(0, min(count, written_target))
    choice_target = count - written_target
    avoid_block = ""
    if exclude_prompts:
        trimmed = [f"- {p[:140]}" for p in exclude_prompts[-45:]]
        avoid_block = "\nDo NOT repeat or paraphrase any of these already-used questions:\n" + "\n".join(trimmed)

    system_msg = (
        "You are a senior technical & operational assessment author with decades of experience. "
        "Always respond with valid JSON only (no prose before or after)."
    )
    user_msg = (
        f"Create {count} original, practical assessment questions for the skill '{skill}'.\n"
        f"- Include exactly {choice_target} multiple-choice questions (`kind`: \"choice\") and "
        f"{written_target} open written scenario question(s) (`kind`: \"written\").\n"
        "- For each choice question, provide exactly 4 clear options with ids \"a\", \"b\", \"c\", \"d\" and a verified "
        "\"answer\" set to one of \"a\", \"b\", \"c\", or \"d\".\n"
        "- Avoid trick wording, ambiguous answers, or duplicate concepts.\n"
        f"{avoid_block}\n"
        'Return strictly a JSON array of objects with schema:\n'
        '[{"kind":"choice","prompt":"...","options":[{"id":"a","label":"..."},{"id":"b","label":"..."},'
        '{"id":"c","label":"..."},{"id":"d","label":"..."}],"answer":"a"}]'
    )
    return system_msg, user_msg


def parse_generated_items(raw_text: str, skill: str, max_items: int) -> list[dict[str, object]]:
    cleaned = _clean_json_text(raw_text)
    parsed: Any = json.loads(cleaned)
    if isinstance(parsed, dict):
        for candidate_key in ("questions", "items", "data"):
            if isinstance(parsed.get(candidate_key), list):
                parsed = parsed[candidate_key]
                break
    if not isinstance(parsed, list):
        raise ValueError("AI response did not contain a JSON list of questions.")

    normalized: list[dict[str, object]] = []
    seen_prompts: set[str] = set()
    letters = ("a", "b", "c", "d", "e", "f")

    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        prompt = str(entry.get("prompt") or entry.get("question") or "").strip()
        if not prompt or len(prompt) < 8:
            continue
        norm_prompt = prompt.casefold()
        if norm_prompt in seen_prompts:
            continue

        raw_kind = str(entry.get("kind") or entry.get("type") or "choice").strip().lower()
        kind = "written" if raw_kind in {"written", "essay", "open", "subjective"} else "choice"

        if kind == "written":
            seen_prompts.add(norm_prompt)
            normalized.append(
                {
                    "kind": "written",
                    "skill": skill,
                    "prompt": prompt[:780],
                    "options": [],
                    "answer": None,
                }
            )
        else:
            raw_opts = entry.get("options")
            options: list[dict[str, str]] = []
            if isinstance(raw_opts, list):
                for idx, opt in enumerate(raw_opts[:6]):
                    if isinstance(opt, dict):
                        oid = str(opt.get("id") or letters[idx]).strip().lower()[:4]
                        lbl = str(opt.get("label") or opt.get("text") or "").strip()
                    else:
                        oid = letters[idx]
                        lbl = str(opt).strip()
                    if oid and lbl:
                        options.append({"id": oid, "label": lbl[:240]})
            if len(options) < 2:
                continue

            raw_ans = str(entry.get("answer") or entry.get("correct") or "").strip()
            ans_lower = raw_ans.lower().removeprefix("option ").strip()
            opt_ids = [o["id"] for o in options]
            resolved_ans: str | None = None
            if ans_lower in opt_ids:
                resolved_ans = ans_lower
            else:
                for o in options:
                    if o["label"].casefold() == raw_ans.casefold():
                        resolved_ans = o["id"]
                        break
            if not resolved_ans:
                continue

            seen_prompts.add(norm_prompt)
            normalized.append(
                {
                    "kind": "choice",
                    "skill": skill,
                    "prompt": prompt[:780],
                    "options": options,
                    "answer": resolved_ans,
                }
            )

        if len(normalized) >= max_items:
            break

    if not normalized:
        raise ValueError("AI agent returned 0 valid questions after schema validation.")
    return normalized


def _retry_sleep(attempt: int, retry_after: str | None, base_delay: float) -> None:
    if base_delay <= 0:
        return
    delay = base_delay * (2**attempt)
    if retry_after:
        try:
            delay = float(retry_after)
        except ValueError:
            pass
    time.sleep(max(0.25, min(4.0, delay)))


def _post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    http_post: Callable[..., Any] | None = None,
    max_attempts: int = 2,
    retry_delay: float | None = None,
) -> dict[str, Any]:
    delay_base = (0.0 if http_post is not None else 0.9) if retry_delay is None else retry_delay
    attempts = max(1, max_attempts)
    last_exc: Exception | None = None

    for attempt in range(attempts):
        try:
            if http_post is not None:
                resp = http_post(url, headers=headers, json=payload, timeout=60.0)
                resp.raise_for_status()
                return resp.json()
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            if exc.response.status_code in TRANSIENT_HTTP_CODES and attempt + 1 < attempts:
                _retry_sleep(attempt, exc.response.headers.get("retry-after"), delay_base)
                continue
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                _retry_sleep(attempt, None, delay_base)
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("HTTP POST failed without response.")


def _call_openai_compatible(
    base_url: str,
    api_key: str,
    model: str,
    system_msg: str,
    user_msg: str,
    http_post: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ],
        "temperature": 0.4,
        "max_tokens": 8192,
    }
    data = _post_json(endpoint, headers, payload, http_post=http_post, max_attempts=3)
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("AI provider returned no completion choices.")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    if not content:
        raise ValueError("AI provider returned an empty message.")
    return str(content), model


def _extract_gemini_text(data: dict[str, Any]) -> str:
    candidates = data.get("candidates") or []
    if not candidates:
        block_reason = (data.get("promptFeedback") or {}).get("blockReason")
        if block_reason:
            raise ValueError(f"Gemini API returned no candidates ({block_reason}).")
        raise ValueError("Gemini API returned no candidates.")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(
        str(part.get("text", ""))
        for part in parts
        if isinstance(part, dict) and not part.get("thought")
    )
    if not text:
        text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
    if not text:
        raise ValueError("Gemini API returned empty content.")
    return text


def _call_gemini(
    api_key: str,
    model: str,
    system_msg: str,
    user_msg: str,
    http_post: Callable[..., Any] | None = None,
) -> tuple[str, str]:
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    payload = {
        "systemInstruction": {"parts": [{"text": system_msg}]},
        "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 8192, "responseMimeType": "application/json"},
    }
    candidates_models: list[str] = []
    for candidate in (model, *GEMINI_FALLBACK_MODELS):
        clean_model = (candidate or "").strip()
        if clean_model and clean_model not in candidates_models:
            candidates_models.append(clean_model)

    last_exc: Exception | None = None
    for idx, candidate_model in enumerate(candidates_models):
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{candidate_model}:generateContent"
        try:
            data = _post_json(endpoint, headers, payload, http_post=http_post, max_attempts=2)
            return _extract_gemini_text(data), candidate_model
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            if exc.response.status_code in GEMINI_FALLBACK_CODES and idx + 1 < len(candidates_models):
                continue
            raise
        except (httpx.TimeoutException, httpx.TransportError, ValueError, json.JSONDecodeError) as exc:
            last_exc = exc
            if idx + 1 < len(candidates_models):
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise ValueError("Gemini API failed without response.")


def _call_provider_once(
    pid: str,
    info: dict[str, str],
    system_msg: str,
    user_msg: str,
    http_post: Callable[..., Any] | None = None,
    model_override: str | None = None,
) -> tuple[str, str]:
    api_key = info["apiKey"]
    model = (model_override or info["model"]).strip()
    base_url = info["baseUrl"]
    if pid == "gemini" or (pid == "antigravity" and not base_url):
        return _call_gemini(api_key, model, system_msg, user_msg, http_post=http_post)
    return _call_openai_compatible(base_url, api_key, model, system_msg, user_msg, http_post=http_post)


def generate_questions_with_ai(
    skill: str,
    count: int | None = None,
    exclude_prompts: list[str] | None = None,
    overrides: dict[str, str] | None = None,
    http_post: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """Generates validated Q&As for `skill` in reliable batches (up to 50 items) via configured AI provider(s)."""
    cfg = resolve_ai_config(overrides)
    providers: dict[str, dict[str, str]] = cfg["providers"]  # type: ignore[assignment]
    preferred = str(cfg["preferredProvider"])
    target_count = max(1, min(50, int(count if count is not None else cfg["defaultCount"])))

    order = list(PROVIDER_IDS)
    if preferred != "auto" and preferred in providers:
        order = [preferred, *[p for p in PROVIDER_IDS if p != preferred]]

    configured_order = [
        pid
        for pid in order
        if providers[pid]["apiKey"] and (pid != "custom" or providers[pid]["baseUrl"])
    ]
    if not configured_order:
        raise RuntimeError(
            "No AI agent API key is configured. Add ANTIGRAVITY_API_KEY, GROQ_API_KEY, OPENAI_API_KEY, "
            "or GEMINI_API_KEY in backend/.env or Admin Panel -> AI Agent."
        )

    all_secrets = [providers[p]["apiKey"] for p in PROVIDER_IDS if providers[p]["apiKey"]]
    errors: list[str] = []

    for pid in configured_order:
        info = providers[pid]
        active_model = info["model"]
        collected: list[dict[str, object]] = []
        avoid_list = list(exclude_prompts or [])
        seen_norms = {p.strip().casefold() for p in avoid_list}
        try:
            max_batches = max(1, (target_count + 14) // 15 + 1)
            for batch_idx in range(max_batches):
                remaining = target_count - len(collected)
                if remaining <= 0:
                    break
                ask_count = min(15, remaining) if target_count > 15 else remaining
                written_want = (2 if target_count >= 20 else 1) if (batch_idx == 0 and ask_count >= 4) else 0
                system_msg, user_msg = _build_prompt(skill, ask_count, avoid_list, written_target=written_want)
                try:
                    raw_text, model_used = _call_provider_once(
                        pid, info, system_msg, user_msg, http_post=http_post, model_override=active_model
                    )
                    active_model = model_used
                except Exception as batch_exc:
                    is_transient = isinstance(batch_exc, (httpx.TimeoutException, httpx.TransportError)) or (
                        isinstance(batch_exc, httpx.HTTPStatusError)
                        and batch_exc.response.status_code in TRANSIENT_HTTP_CODES
                    )
                    if is_transient and ask_count > 6:
                        smaller_count = 6
                        small_sys, small_user = _build_prompt(skill, smaller_count, avoid_list, written_target=0)
                        raw_text, model_used = _call_provider_once(
                            pid, info, small_sys, small_user, http_post=http_post, model_override=active_model
                        )
                        active_model = model_used
                        ask_count = smaller_count
                    elif collected:
                        break
                    else:
                        raise

                parsed_batch = parse_generated_items(raw_text, skill, ask_count)
                added_here = 0
                for item in parsed_batch:
                    p_str = str(item["prompt"])
                    norm = p_str.strip().casefold()
                    if norm in seen_norms:
                        continue
                    seen_norms.add(norm)
                    avoid_list.append(p_str)
                    collected.append(item)
                    added_here += 1
                    if len(collected) >= target_count:
                        break
                if target_count <= 15 or added_here == 0:
                    break

            if not collected:
                raise ValueError("AI provider returned only duplicate questions.")
            return {
                "provider": pid,
                "model": active_model,
                "skill": skill,
                "items": collected,
            }
        except Exception as exc:
            clean_msg = sanitize_error(exc, all_secrets)
            if "503" in clean_msg or "429" in clean_msg or "Service Unavailable" in clean_msg:
                clean_msg = f"{clean_msg} [upstream temporarily overloaded; retry shortly]"
            errors.append(f"{pid}: {clean_msg}")
            if preferred != "auto":
                break

    raise RuntimeError("AI question generation failed (" + "; ".join(errors) + ")")
