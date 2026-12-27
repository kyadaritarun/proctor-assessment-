"""Checks whether an uploaded photo is a PAN card, an Aadhaar card, or a normal image."""

from __future__ import annotations

import base64
import io
import json
import re
import sys
from threading import Lock
from typing import Any

import httpx
import numpy as np
from PIL import Image, ImageFilter, ImageOps, ImageStat

from services import ai_agent

_OCR_ENGINE = None
_OCR_INIT_ERROR: str | None = None
_OCR_INIT_LOCK = Lock()

PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
PAN_HINTS = (
    "INCOME TAX",
    "PERMANENT ACCOUNT",
    "PAN CARD",
    "INCOME TAX DEPARTMENT",
    "E PAN",
    "EPAN",
)
AADHAAR_HINTS = (
    "AADHAAR",
    "AADHAR",
    "UIDAI",
    "UNIQUE IDENTIFICATION",
    "MERA AADHAAR",
    "GOVERNMENT OF INDIA",
    "GOVT OF INDIA",
    "ENROLMENT NO",
    "ENROLLMENT NO",
    "YOUR AADHAAR",
    "MAADHAAR",
    "VIRTUAL ID",
)
VISION_PROMPT = (
    "You check exam identity uploads. Look at the image and decide what it is.\n"
    "Return JSON only, with no markdown:\n"
    '{"document":"pan"|"aadhaar"|"other","readable":true|false,"reason":"short"}\n'
    "Rules:\n"
    "- document=pan only if this is a photo of an Indian PAN card.\n"
    "- document=aadhaar only if this is a photo of an Indian Aadhaar card.\n"
    "- document=other for a selfie, room photo, screenshot, blank image, or any other picture.\n"
    "- readable=false if the card is blurry, cropped, or the printed text cannot be read.\n"
    "- Do not return ID numbers, names, addresses, or dates of birth."
)
TEXT_PROMPT = (
    "You check exam identity uploads from OCR text read off the photo.\n"
    "Return JSON only, with no markdown:\n"
    '{"document":"pan"|"aadhaar"|"other","readable":true|false,"reason":"short"}\n'
    "Rules:\n"
    "- document=pan only if the text is from an Indian PAN card.\n"
    "- document=aadhaar only if the text is from an Indian Aadhaar card.\n"
    "- document=other for a selfie, room photo, screenshot, or any other picture.\n"
    "- readable=false if the card text is too incomplete to identify the document.\n"
    "- Do not return ID numbers, names, addresses, or dates of birth."
)
VISION_MODEL_HINTS = ("vision", "llava", "bakllava", "minicpm-v", "qwen2-vl", "qwen2.5-vl", "gpt-4o", "gpt-4.1", "gemini")


def decode_shot(shot: str) -> tuple[bytes, str]:
    raw = (shot or "").strip()
    mime = "image/jpeg"
    payload = raw
    if raw.startswith("data:") and "," in raw:
        header, payload = raw.split(",", 1)
        mime = header[5:].split(";")[0] or mime
    try:
        data = base64.b64decode(payload, validate=False)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("This file could not be opened as a photo. Upload a JPG or PNG picture of the PAN or Aadhaar card.") from exc
    if len(data) < 32:
        raise ValueError("This file could not be opened as a photo. Upload a JPG or PNG picture of the PAN or Aadhaar card.")
    return data, mime


def inspect_image(data: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)
        image.load()
    except Exception as exc:  # noqa: BLE001
        raise ValueError("Upload a clear photo of the PAN or Aadhaar card.") from exc
    if image.width < 120 or image.height < 120:
        raise ValueError("The ID photo is too small. Upload a closer photo of the card.")
    return image.convert("RGB")


def image_too_unclear(image: Image.Image) -> bool:
    sample = image.copy()
    sample.thumbnail((240, 240))
    gray = sample.convert("L")
    edges = gray.filter(ImageFilter.FIND_EDGES)
    sharpness = ImageStat.Stat(edges).var[0]
    brightness = ImageStat.Stat(gray).mean[0]
    return sharpness < 18 or brightness < 28 or brightness > 245


def _compact_ocr(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def classify_ocr_text(text: str) -> dict[str, object]:
    upper = re.sub(r"\s+", " ", (text or "").upper())
    compact = _compact_ocr(text)
    pan_hit = bool(PAN_RE.search(upper)) or bool(re.search(r"[A-Z]{5}[0-9]{4}[A-Z]", compact)) or any(
        hint.replace(" ", "") in compact for hint in PAN_HINTS
    )
    aadhaar_hit = (
        bool(re.search(r"(?<!\d)\d{12}(?!\d)", compact))
        or "VID" in compact
        or any(hint.replace(" ", "") in compact for hint in AADHAAR_HINTS)
    )
    if pan_hit and not aadhaar_hit:
        return {"ok": True, "documentType": "pan", "message": "PAN card accepted."}
    if aadhaar_hit and not pan_hit:
        return {"ok": True, "documentType": "aadhaar", "message": "Aadhaar card accepted."}
    if pan_hit and aadhaar_hit:
        if "AADHAAR" in compact or "UIDAI" in compact or "VID" in compact:
            return {"ok": True, "documentType": "aadhaar", "message": "Aadhaar card accepted."}
        return {"ok": True, "documentType": "pan", "message": "PAN card accepted."}
    return {
        "ok": False,
        "documentType": "other",
        "message": "This does not look like a PAN or Aadhaar card. Upload a clear photo of the card.",
    }


def parse_model_json(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("ID check returned an unreadable result.")
    parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("ID check returned an unreadable result.")
    return parsed


def result_from_model(payload: dict[str, Any]) -> dict[str, object]:
    document = str(payload.get("document") or "other").strip().lower()
    readable = bool(payload.get("readable"))
    if document in {"pan", "aadhaar"} and readable:
        label = "PAN card" if document == "pan" else "Aadhaar card"
        return {"ok": True, "documentType": document, "message": f"{label} accepted."}
    if document in {"pan", "aadhaar"} and not readable:
        label = "PAN card" if document == "pan" else "Aadhaar card"
        return {
            "ok": False,
            "documentType": document,
            "message": f"The {label} photo is not clear enough. Upload a sharper photo of the card.",
        }
    return {
        "ok": False,
        "documentType": "other",
        "message": "This does not look like a PAN or Aadhaar card. Upload a clear photo of the card.",
    }


def _jpeg_payload(image: Image.Image) -> tuple[str, str]:
    framed = image.copy()
    framed.thumbnail((1024, 1024))
    buffer = io.BytesIO()
    framed.save(buffer, format="JPEG", quality=82)
    return base64.b64encode(buffer.getvalue()).decode("ascii"), "image/jpeg"


def _configured_providers(overrides: dict[str, str] | None) -> list[tuple[str, dict[str, str]]]:
    cfg = ai_agent.resolve_ai_config(overrides)
    providers: dict[str, dict[str, str]] = cfg["providers"]  # type: ignore[assignment]
    preferred = str(cfg["preferredProvider"])
    order = list(ai_agent.PROVIDER_IDS)
    if preferred != "auto" and preferred in providers:
        order = [preferred, *[pid for pid in order if pid != preferred]]
    ordered: list[tuple[str, dict[str, str]]] = []
    for pid in order:
        info = providers.get(pid) or {}
        if info.get("apiKey") and (pid != "custom" or info.get("baseUrl")):
            ordered.append((pid, info))
    return ordered


def _supports_vision(pid: str, model: str) -> bool:
    if pid in {"gemini", "openai", "antigravity"}:
        return True
    lower = (model or "").lower()
    return any(hint in lower for hint in VISION_MODEL_HINTS)


def _vision_providers(overrides: dict[str, str] | None) -> list[tuple[str, dict[str, str]]]:
    return [(pid, info) for pid, info in _configured_providers(overrides) if _supports_vision(pid, info.get("model") or "")]


def _provider_timeout(pid: str, info: dict[str, str]) -> float:
    return 180.0 if ai_agent._is_local_ollama(pid, info.get("baseUrl") or "") else 45.0


def _classify_with_gemini(api_key: str, model: str, image_b64: str, mime: str) -> dict[str, Any]:
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": VISION_PROMPT},
                    {"inline_data": {"mime_type": mime, "data": image_b64}},
                ],
            }
        ],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 256},
    }
    data = ai_agent._post_json(
        endpoint,
        {"Content-Type": "application/json", "x-goog-api-key": api_key},
        payload,
        max_attempts=2,
        timeout_sec=45.0,
    )
    return parse_model_json(ai_agent._extract_gemini_text(data))


def _classify_with_openai(base_url: str, api_key: str, model: str, image_b64: str, mime: str) -> dict[str, Any]:
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 256,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": VISION_PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
                ],
            }
        ],
    }
    data = ai_agent._post_json(
        endpoint,
        {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        payload,
        max_attempts=2,
        timeout_sec=45.0,
    )
    choices = data.get("choices") or []
    content = ""
    if choices:
        message = choices[0].get("message") or {}
        raw = message.get("content")
        if isinstance(raw, list):
            content = "".join(str(part.get("text", "")) for part in raw if isinstance(part, dict))
        else:
            content = str(raw or "")
    return parse_model_json(content)


def _ocr_engine():
    global _OCR_ENGINE, _OCR_INIT_ERROR
    with _OCR_INIT_LOCK:
        if _OCR_ENGINE is None:
            try:
                try:
                    from rapidocr import RapidOCR
                except ImportError:
                    from rapidocr_onnxruntime import RapidOCR

                _OCR_ENGINE = RapidOCR()
                _OCR_INIT_ERROR = None
            except Exception as exc:  # noqa: BLE001
                _OCR_INIT_ERROR = f"{type(exc).__name__}: {exc}"
                print(f"[id_proof] RapidOCR failed to initialize: {_OCR_INIT_ERROR}", file=sys.stderr)
                raise
    return _OCR_ENGINE


def warmup_ocr_engine() -> None:
    """Pre-loads ONNX models and warms memory buffers so first candidate upload has zero cold-start lag."""
    try:
        eng = _ocr_engine()
        blank = np.full((64, 128, 3), 255, dtype=np.uint8)
        eng(blank, use_cls=False)
    except Exception:
        pass


def _resize_for_ocr(image: Image.Image, target_max: int = 900, min_upscale: int = 640) -> Image.Image:
    longest = max(image.size)
    if longest > target_max:
        scale = target_max / longest
        return image.resize(
            (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
            Image.Resampling.BILINEAR,
        )
    if longest < min_upscale:
        scale = 880 / max(1, longest)
        return image.resize(
            (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
            Image.Resampling.LANCZOS,
        )
    return image


def _extract_ocr_lines(raw_result: Any) -> list[str]:
    if hasattr(raw_result, "txts"):
        txts = getattr(raw_result, "txts")
        return [str(t) for t in (txts or ()) if t]
    items = raw_result[0] if isinstance(raw_result, tuple) and raw_result else raw_result
    lines: list[str] = []
    if items:
        for item in items:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1]:
                lines.append(str(item[1]))
    return lines


def _ocr_once(image: Image.Image) -> str:
    try:
        arr = np.asarray(image)
        raw_result = _ocr_engine()(arr, use_cls=False)
    except Exception:
        return ""
    return "\n".join(_extract_ocr_lines(raw_result))


def _ocr_variants(image: Image.Image):  # type: ignore[no-untyped-def]
    primary = _resize_for_ocr(image, target_max=900)
    yield primary
    yield ImageOps.autocontrast(primary)
    rotated_base = _resize_for_ocr(image, target_max=800, min_upscale=0)
    for angle in (90, 270, 180):
        yield rotated_base.rotate(angle, expand=True)


def read_card_text(image: Image.Image) -> str:
    best = ""
    for idx, variant in enumerate(_ocr_variants(image)):
        text = _ocr_once(variant)
        if _OCR_INIT_ERROR and _OCR_ENGINE is None:
            break
        if len(text) > len(best):
            best = text
        if text.strip() and classify_ocr_text(text).get("ok"):
            return text
        # If upright and contrast-enhanced passes already read clear non-ID text, skip 3 slow rotations.
        if idx == 1 and len(_compact_ocr(best)) >= 35:
            break
    return best


def classify_with_ocr(image: Image.Image) -> dict[str, object] | None:
    text = read_card_text(image)
    if not text.strip():
        return None
    return classify_ocr_text(text)


def classify_text_with_ai(text: str, overrides: dict[str, str] | None = None) -> dict[str, object]:
    last_error: Exception | None = None
    user_msg = f"{TEXT_PROMPT}\n\nOCR text:\n{(text or '').strip()[:4000]}"
    for pid, info in _configured_providers(overrides):
        try:
            raw, _model = ai_agent._call_provider_once(
                pid,
                info,
                "You classify exam ID OCR text. Return JSON only.",
                user_msg,
                timeout_sec=_provider_timeout(pid, info),
                force_json_object=ai_agent._is_local_ollama(pid, info.get("baseUrl") or ""),
                temperature=0.1,
            )
            return result_from_model(parse_model_json(raw))
        except (httpx.HTTPError, ValueError, KeyError, json.JSONDecodeError, RuntimeError) as exc:
            last_error = exc
            continue
    if last_error:
        raise ValueError("The ID checker could not finish. Try the same photo again.") from last_error
    raise ValueError("The ID checker could not finish. Try the same photo again.")


def classify_with_vision(image: Image.Image, overrides: dict[str, str] | None = None) -> dict[str, object]:
    image_b64, mime = _jpeg_payload(image)
    last_error: Exception | None = None
    for pid, info in _vision_providers(overrides):
        try:
            if pid == "gemini" or (pid == "antigravity" and not info.get("baseUrl")):
                parsed = _classify_with_gemini(info["apiKey"], info["model"], image_b64, mime)
            else:
                base_url = info.get("baseUrl") or "https://api.openai.com/v1"
                parsed = _classify_with_openai(base_url, info["apiKey"], info["model"], image_b64, mime)
            return result_from_model(parsed)
        except (httpx.HTTPError, ValueError, KeyError, json.JSONDecodeError) as exc:
            last_error = exc
            continue
    if last_error:
        raise ValueError("The ID checker could not finish. Try the same photo again.") from last_error
    raise ValueError("The ID checker could not finish. Try the same photo again.")


def analyze_id_proof(shot: str, overrides: dict[str, str] | None = None) -> dict[str, object]:
    data, _mime = decode_shot(shot)
    image = inspect_image(data)
    if image_too_unclear(image):
        return {
            "ok": False,
            "documentType": "other",
            "message": "The photo is too dark, bright, or blurry. Upload a clear photo of the PAN or Aadhaar card.",
        }
    ocr_text = read_card_text(image)
    if ocr_text.strip():
        return classify_ocr_text(ocr_text)
    if _OCR_INIT_ERROR:
        if _vision_providers(overrides):
            return classify_with_vision(image, overrides)
        raise ValueError("Automated ID OCR service is unavailable on the server. Contact an administrator.")
    return {
        "ok": False,
        "documentType": "other",
        "message": "This does not look like a PAN or Aadhaar card. Upload a clear photo of the card.",
    }
