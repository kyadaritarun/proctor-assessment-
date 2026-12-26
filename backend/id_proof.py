"""Checks whether an uploaded photo is a PAN card, an Aadhaar card, or a normal image."""

from __future__ import annotations

import base64
import io
import json
import re
from typing import Any

import httpx
from PIL import Image, ImageFilter, ImageStat

import ai_agent

_OCR_ENGINE = None

PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
AADHAAR_RE = re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b")
PAN_HINTS = (
    "INCOME TAX",
    "PERMANENT ACCOUNT",
    "PAN CARD",
    "INCOME TAX DEPARTMENT",
)
AADHAAR_HINTS = (
    "AADHAAR",
    "AADHAR",
    "UIDAI",
    "UNIQUE IDENTIFICATION",
    "MERA AADHAAR",
    "GOVERNMENT OF INDIA",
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


def classify_ocr_text(text: str) -> dict[str, object]:
    upper = re.sub(r"\s+", " ", (text or "").upper())
    pan_hit = bool(PAN_RE.search(upper)) or any(hint in upper for hint in PAN_HINTS)
    aadhaar_hit = bool(AADHAAR_RE.search(upper.replace(" ", ""))) or any(hint in upper for hint in AADHAAR_HINTS)
    if pan_hit and not aadhaar_hit:
        return {"ok": True, "documentType": "pan", "message": "PAN card accepted."}
    if aadhaar_hit and not pan_hit:
        return {"ok": True, "documentType": "aadhaar", "message": "Aadhaar card accepted."}
    if pan_hit and aadhaar_hit:
        if "AADHAAR" in upper or "UIDAI" in upper:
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


def _vision_providers(overrides: dict[str, str] | None) -> list[tuple[str, dict[str, str]]]:
    cfg = ai_agent.resolve_ai_config(overrides)
    providers: dict[str, dict[str, str]] = cfg["providers"]  # type: ignore[assignment]
    ordered: list[tuple[str, dict[str, str]]] = []
    for pid in ("gemini", "openai", "antigravity"):
        info = providers.get(pid) or {}
        if info.get("apiKey"):
            ordered.append((pid, info))
    return ordered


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
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def read_card_text(image: Image.Image) -> str:
    try:
        result, _ = _ocr_engine()(image)
    except Exception:
        return ""
    lines: list[str] = []
    if result:
        for item in result:
            if len(item) >= 2 and item[1]:
                lines.append(str(item[1]))
    return "\n".join(lines)


def classify_with_ocr(image: Image.Image) -> dict[str, object] | None:
    text = read_card_text(image)
    if not text.strip():
        return None
    return classify_ocr_text(text)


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
    ocr_result = classify_with_ocr(image)
    if ocr_result and ocr_result.get("ok"):
        return ocr_result
    try:
        return classify_with_vision(image, overrides)
    except ValueError:
        if ocr_result:
            return ocr_result
        raise
