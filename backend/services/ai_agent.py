"""Multi-provider AI agent Q&A generator for missing or exhausted assessment skills.

Supports Groq, OpenAI, Google Gemini, Antigravity (Gemini or OpenAI-compatible gateway),
and any custom OpenAI-compatible endpoint configured via environment variables or Admin settings.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from threading import Lock
import time
from typing import Any, Callable

import httpx

PROVIDER_IDS = ("antigravity", "groq", "openai", "gemini", "custom")
TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})
GEMINI_FALLBACK_CODES = frozenset({404, 429, 500, 502, 503, 504})
GEMINI_FALLBACK_MODELS = (
    "gemini-flash-lite-latest",
    "gemini-3.6-flash",
    "gemini-flash-latest",
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
)
BATCH_FOCUS_ANGLES = (
    "core fundamentals, syntax, and standard usage",
    "applied real-world scenarios, design choices, and edge cases",
    "debugging, performance optimization, security, and troubleshooting",
)

_COOLDOWN_LOCK = Lock()
_MODEL_COOLDOWN_UNTIL: dict[str, float] = {}
_CLIENT_LOCK = Lock()
_SHARED_HTTP_CLIENT: httpx.Client | None = None


def _get_http_client() -> httpx.Client:
    global _SHARED_HTTP_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
            _SHARED_HTTP_CLIENT = httpx.Client(
                timeout=45.0,
                limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
            )
        return _SHARED_HTTP_CLIENT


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
    focus_hint: str | None = None,
    wrap_object: bool = False,
) -> tuple[str, str]:
    if written_target is None:
        written_target = 2 if count >= 20 else (1 if count >= 4 else 0)
    written_target = max(0, min(count, written_target))
    choice_target = count - written_target
    avoid_block = ""
    if exclude_prompts:
        trimmed = [f"- {p[:90]}" for p in exclude_prompts[-20:]]
        avoid_block = "\nDo NOT repeat or paraphrase:\n" + "\n".join(trimmed)
    focus_line = f"- Topic focus: {focus_hint}.\n" if focus_hint else ""
    schema_line = (
        'Return strictly a JSON object with a "questions" array:\n'
        '{"questions":[{"kind":"choice","prompt":"...","options":[{"id":"a","label":"..."},{"id":"b","label":"..."},'
        '{"id":"c","label":"..."},{"id":"d","label":"..."}],"answer":"a"}]}'
        if wrap_object
        else 'Return strictly a JSON array:\n'
        '[{"kind":"choice","prompt":"...","options":[{"id":"a","label":"..."},{"id":"b","label":"..."},'
        '{"id":"c","label":"..."},{"id":"d","label":"..."}],"answer":"a"}]'
    )

    system_msg = (
        "You are a senior technical & operational assessment author. "
        "Respond with valid JSON only (no markdown fences or commentary)."
    )
    user_msg = (
        f"Create {count} original assessment questions for '{skill}'.\n"
        f"{focus_line}"
        f"- Exactly {choice_target} MCQs (`kind`: \"choice\") and {written_target} open scenario(s) (`kind`: \"written\").\n"
        "- For each MCQ: 4 concise options (\"a\",\"b\",\"c\",\"d\", under 15 words each) and verified \"answer\".\n"
        "- Escape all internal quotes cleanly and keep stems concise (1-2 sentences).\n"
        f"{avoid_block}\n"
        f"{schema_line}"
    )
    return system_msg, user_msg


def _parse_json_lenient(raw_text: str) -> Any:
    cleaned = _clean_json_text(raw_text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as first_err:
        # Remove trailing commas before closing brackets/braces (common LLM glitch)
        repaired = re.sub(r",\s*([}\]])", r"\1", cleaned)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            pass

        # Try extracting outermost JSON array or object block
        for open_ch, close_ch in (("[", "]"), ("{", "}")):
            start = repaired.find(open_ch)
            end = repaired.rfind(close_ch)
            if start != -1 and end > start:
                try:
                    return json.loads(repaired[start : end + 1])
                except json.JSONDecodeError:
                    pass

        # Last-resort salvage: decode every intact {...} question object individually
        decoder = json.JSONDecoder()
        salvaged: list[dict[str, Any]] = []
        pos = 0
        length = len(repaired)
        while pos < length:
            brace = repaired.find("{", pos)
            if brace == -1:
                break
            try:
                obj, end_pos = decoder.raw_decode(repaired, brace)
                if isinstance(obj, dict) and ("prompt" in obj or "question" in obj):
                    salvaged.append(obj)
                    pos = end_pos
                    continue
                if isinstance(obj, dict) and any(isinstance(v, list) for v in obj.values()):
                    return obj
            except json.JSONDecodeError:
                pass
            pos = brace + 1
        if salvaged:
            return salvaged
        raise first_err


def parse_generated_items(raw_text: str, skill: str, max_items: int) -> list[dict[str, object]]:
    parsed: Any = _parse_json_lenient(raw_text)
    if isinstance(parsed, dict):
        for candidate_key in ("questions", "items", "data"):
            if isinstance(parsed.get(candidate_key), list):
                parsed = parsed[candidate_key]
                break
        else:
            first_list = next((v for v in parsed.values() if isinstance(v, list)), None)
            if first_list is not None:
                parsed = first_list
            elif "prompt" in parsed or "question" in parsed:
                parsed = [parsed]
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
    timeout_sec: float = 45.0,
) -> dict[str, Any]:
    delay_base = (0.0 if http_post is not None else 0.35) if retry_delay is None else retry_delay
    attempts = max(1, max_attempts)
    last_exc: Exception | None = None

    for attempt in range(attempts):
        try:
            if http_post is not None:
                resp = http_post(url, headers=headers, json=payload, timeout=timeout_sec)
                resp.raise_for_status()
                return resp.json()
            client = _get_http_client()
            resp = client.post(url, headers=headers, json=payload, timeout=timeout_sec)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            if exc.response.status_code in TRANSIENT_HTTP_CODES and attempt + 1 < attempts:
                _retry_sleep(attempt, exc.response.headers.get("retry-after"), delay_base)
                continue
            raise
        except httpx.TimeoutException as exc:
            last_exc = exc
            if timeout_sec < 120.0 and attempt + 1 < attempts:
                _retry_sleep(attempt, None, delay_base)
                continue
            raise
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                _retry_sleep(attempt, None, delay_base)
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("HTTP POST failed without response.")


def _is_local_ollama(pid: str, base_url: str) -> bool:
    if pid not in {"custom", "antigravity"} or not base_url:
        return False
    lower = base_url.lower()
    return ":11434" in lower or "ollama" in lower or "127.0.0.1" in lower or "localhost" in lower


def _call_openai_compatible(
    base_url: str,
    api_key: str,
    model: str,
    system_msg: str,
    user_msg: str,
    http_post: Callable[..., Any] | None = None,
    timeout_sec: float = 45.0,
    force_json_object: bool = False,
    temperature: float = 0.4,
) -> tuple[str, str]:
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    attempts = 2 if timeout_sec >= 120.0 else 3
    use_json_format = force_json_object
    data: dict[str, Any] | None = None
    for try_format in ([True, False] if use_json_format else [False]):
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_msg},
            ],
            "temperature": temperature,
            "max_tokens": 4096,
        }
        if try_format:
            payload["response_format"] = {"type": "json_object"}
        try:
            data = _post_json(
                endpoint,
                headers,
                payload,
                http_post=http_post,
                max_attempts=attempts,
                timeout_sec=timeout_sec,
            )
            break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400 and try_format:
                continue
            raise
    if data is None:
        raise ValueError("AI provider failed without response.")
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


def _gemini_generation_config(model: str, include_thinking: bool = True) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "temperature": 0.4,
        "maxOutputTokens": 4096,
        "responseMimeType": "application/json",
    }
    if not include_thinking:
        return cfg
    lower = model.lower()
    if "2.5" in lower or "2.0" in lower:
        cfg["thinkingConfig"] = {"thinkingBudget": 0}
    elif "lite" in lower or "3.5" in lower or "3.6" in lower:
        cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}
    elif "3." in lower or "flash-latest" in lower:
        cfg["thinkingConfig"] = {"thinkingLevel": "low"}
    return cfg


def _mark_model_cooldown(model: str, seconds: float) -> None:
    with _COOLDOWN_LOCK:
        _MODEL_COOLDOWN_UNTIL[model] = time.monotonic() + seconds


def _ordered_gemini_candidates(primary_model: str, apply_cooldown: bool) -> list[str]:
    ordered: list[str] = []
    for candidate in (primary_model, *GEMINI_FALLBACK_MODELS):
        clean_model = (candidate or "").strip()
        if clean_model and clean_model not in ordered:
            ordered.append(clean_model)
    if not apply_cooldown:
        return ordered
    now_mono = time.monotonic()
    with _COOLDOWN_LOCK:
        healthy = [m for m in ordered if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) <= now_mono]
    return healthy or ordered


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
    apply_cooldown = http_post is None
    candidates_models = _ordered_gemini_candidates(model, apply_cooldown=apply_cooldown)

    last_exc: Exception | None = None
    for idx, candidate_model in enumerate(candidates_models):
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{candidate_model}:generateContent"
        attempts_for_model = 2 if idx == 0 else 1
        for include_thinking in (True, False):
            payload = {
                "systemInstruction": {"parts": [{"text": system_msg}]},
                "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
                "generationConfig": _gemini_generation_config(candidate_model, include_thinking=include_thinking),
            }
            try:
                data = _post_json(
                    endpoint,
                    headers,
                    payload,
                    http_post=http_post,
                    max_attempts=attempts_for_model,
                )
                return _extract_gemini_text(data), candidate_model
            except httpx.HTTPStatusError as exc:
                last_exc = exc
                status = exc.response.status_code
                if status == 400 and include_thinking:
                    continue
                if status in GEMINI_FALLBACK_CODES:
                    if apply_cooldown:
                        _mark_model_cooldown(candidate_model, 300.0 if status == 404 else 90.0)
                    if idx + 1 < len(candidates_models):
                        break
                raise
            except (httpx.TimeoutException, httpx.TransportError, ValueError, json.JSONDecodeError) as exc:
                last_exc = exc
                if apply_cooldown:
                    _mark_model_cooldown(candidate_model, 60.0)
                if idx + 1 < len(candidates_models):
                    break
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
    timeout_sec: float = 45.0,
    force_json_object: bool = False,
    temperature: float = 0.4,
) -> tuple[str, str]:
    api_key = info["apiKey"]
    model = (model_override or info["model"]).strip()
    base_url = info["baseUrl"]
    if pid == "gemini" or (pid == "antigravity" and not base_url):
        return _call_gemini(api_key, model, system_msg, user_msg, http_post=http_post)
    return _call_openai_compatible(
        base_url,
        api_key,
        model,
        system_msg,
        user_msg,
        http_post=http_post,
        timeout_sec=timeout_sec,
        force_json_object=force_json_object,
        temperature=temperature,
    )


def _run_batch_request(
    pid: str,
    info: dict[str, str],
    skill: str,
    ask_count: int,
    written_want: int,
    avoid_list: list[str],
    focus_hint: str | None,
    http_post: Callable[..., Any] | None,
    model_override: str,
    timeout_sec: float = 45.0,
) -> tuple[list[dict[str, object]], str]:
    local_ollama = _is_local_ollama(pid, info["baseUrl"])
    system_msg, user_msg = _build_prompt(
        skill,
        ask_count,
        avoid_list,
        written_target=written_want,
        focus_hint=focus_hint,
        wrap_object=local_ollama,
    )
    last_parse_err: Exception | None = None
    for parse_try in range(2):
        temp = 0.4 if parse_try == 0 else 0.15
        try:
            raw_text, model_used = _call_provider_once(
                pid,
                info,
                system_msg,
                user_msg,
                http_post=http_post,
                model_override=model_override,
                timeout_sec=timeout_sec,
                force_json_object=local_ollama,
                temperature=temp,
            )
        except Exception as batch_exc:
            is_transient = isinstance(batch_exc, httpx.TransportError) or (
                isinstance(batch_exc, httpx.HTTPStatusError)
                and batch_exc.response.status_code in TRANSIENT_HTTP_CODES
            )
            if isinstance(batch_exc, httpx.TimeoutException) and timeout_sec >= 120.0:
                is_transient = False
            if is_transient and ask_count > 6:
                small_count = 6
                small_sys, small_user = _build_prompt(
                    skill,
                    small_count,
                    avoid_list,
                    written_target=min(1, written_want),
                    focus_hint=focus_hint,
                    wrap_object=local_ollama,
                )
                raw_text, model_used = _call_provider_once(
                    pid,
                    info,
                    small_sys,
                    small_user,
                    http_post=http_post,
                    model_override=model_override,
                    timeout_sec=timeout_sec,
                    force_json_object=local_ollama,
                    temperature=0.2,
                )
                return parse_generated_items(raw_text, skill, small_count), model_used
            raise

        try:
            return parse_generated_items(raw_text, skill, ask_count), model_used
        except (json.JSONDecodeError, ValueError) as exc:
            last_parse_err = exc
            if parse_try == 0:
                continue
            raise
    if last_parse_err is not None:
        raise last_parse_err
    raise ValueError("AI batch parsing failed.")


def generate_questions_with_ai(
    skill: str,
    count: int | None = None,
    exclude_prompts: list[str] | None = None,
    overrides: dict[str, str] | None = None,
    http_post: Callable[..., Any] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, object]:
    """Generates validated Q&As for `skill` using concurrent mini-batches (or sequential CPU-safe mode for local Ollama)."""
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
        local_cpu = _is_local_ollama(pid, info["baseUrl"])
        req_timeout = 180.0 if local_cpu else 45.0
        chunk_limit = 5 if local_cpu else 10
        collected: list[dict[str, object]] = []
        avoid_list = list(exclude_prompts or [])
        seen_norms = {p.strip().casefold() for p in avoid_list}
        try:
            chunk_sizes: list[int] = []
            rem = target_count
            while rem > 0:
                sz = min(chunk_limit, rem)
                chunk_sizes.append(sz)
                rem -= sz

            written_total = 2 if target_count >= 20 else (1 if target_count >= 4 else 0)
            batch_specs: list[tuple[int, int, str | None]] = []
            written_rem = written_total
            for idx, sz in enumerate(chunk_sizes):
                w = 1 if (written_rem > 0 and sz >= 4) else 0
                written_rem -= w
                focus = BATCH_FOCUS_ANGLES[idx % len(BATCH_FOCUS_ANGLES)] if len(chunk_sizes) > 1 else None
                batch_specs.append((sz, w, focus))
            if written_rem > 0 and batch_specs:
                sz0, w0, f0 = batch_specs[0]
                batch_specs[0] = (sz0, min(sz0, w0 + written_rem), f0)

            batch_errors: list[Exception] = []

            if local_cpu or len(batch_specs) == 1:
                for sz, w, focus in batch_specs:
                    if len(collected) >= target_count:
                        break
                    try:
                        items_here, model_used = _run_batch_request(
                            pid,
                            info,
                            skill,
                            sz,
                            w,
                            list(avoid_list),
                            focus,
                            http_post,
                            active_model,
                            timeout_sec=req_timeout,
                        )
                        active_model = model_used
                        for item in items_here:
                            p_str = str(item["prompt"])
                            norm = p_str.strip().casefold()
                            if norm in seen_norms:
                                continue
                            seen_norms.add(norm)
                            avoid_list.append(p_str)
                            collected.append(item)
                            if len(collected) >= target_count:
                                break
                        if on_progress is not None:
                            on_progress(len(collected), target_count)
                    except Exception as exc:
                        batch_errors.append(exc)
                        if not collected:
                            raise
                        break
            else:
                batch_results: list[tuple[list[dict[str, object]], str] | None] = [None] * len(batch_specs)
                with ThreadPoolExecutor(max_workers=min(3, len(batch_specs))) as pool:
                    futures = [
                        pool.submit(
                            _run_batch_request,
                            pid,
                            info,
                            skill,
                            min(12, sz + 2),
                            w,
                            list(avoid_list),
                            focus,
                            http_post,
                            active_model,
                            req_timeout,
                        )
                        for sz, w, focus in batch_specs
                    ]
                    for idx, fut in enumerate(futures):
                        try:
                            batch_results[idx] = fut.result()
                        except Exception as exc:
                            batch_errors.append(exc)

                for entry in batch_results:
                    if entry is None:
                        continue
                    items_here, model_used = entry
                    active_model = model_used
                    for item in items_here:
                        p_str = str(item["prompt"])
                        norm = p_str.strip().casefold()
                        if norm in seen_norms:
                            continue
                        seen_norms.add(norm)
                        avoid_list.append(p_str)
                        collected.append(item)
                        if len(collected) >= target_count:
                            break
                    if len(collected) >= target_count:
                        break

            if not collected:
                if batch_errors:
                    raise batch_errors[0]
                raise ValueError("AI provider returned only duplicate questions.")

            # Quick single top-up pass if deduplication or a dropped chunk left a shortfall
            if len(collected) < target_count and (local_cpu or len(batch_specs) > 1):
                shortfall = min(chunk_limit, target_count - len(collected))
                try:
                    topup_items, model_used = _run_batch_request(
                        pid,
                        info,
                        skill,
                        shortfall,
                        0,
                        list(avoid_list),
                        None,
                        http_post,
                        active_model,
                        timeout_sec=req_timeout,
                    )
                    active_model = model_used
                    for item in topup_items:
                        p_str = str(item["prompt"])
                        norm = p_str.strip().casefold()
                        if norm in seen_norms:
                            continue
                        seen_norms.add(norm)
                        avoid_list.append(p_str)
                        collected.append(item)
                        if len(collected) >= target_count:
                            break
                    if on_progress is not None:
                        on_progress(len(collected), target_count)
                except Exception:
                    pass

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
