import io
import sys
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from services import id_proof


def jpeg_shot(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    import base64

    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


class IdProofTests(unittest.TestCase):
    def test_ocr_text_accepts_pan_and_aadhaar_and_rejects_other_text(self) -> None:
        pan = id_proof.classify_ocr_text("INCOME TAX DEPARTMENT PERMANENT ACCOUNT NUMBER ABCDE1234F")
        self.assertTrue(pan["ok"])
        self.assertEqual(pan["documentType"], "pan")

        aadhaar = id_proof.classify_ocr_text("Government of India UIDAI Aadhaar 2345 6789 0123")
        self.assertTrue(aadhaar["ok"])
        self.assertEqual(aadhaar["documentType"], "aadhaar")

        other = id_proof.classify_ocr_text("Family picnic photo at the park")
        self.assertFalse(other["ok"])
        self.assertEqual(other["documentType"], "other")

        pan_with_india = id_proof.classify_ocr_text(
            "INCOME TAX DEPARTMENT GOVERNMENT OF INDIA SAMPLE NAME ABCDE1234F"
        )
        self.assertTrue(pan_with_india["ok"])
        self.assertEqual(pan_with_india["documentType"], "pan")

        glued_aadhaar = id_proof.classify_ocr_text(
            "GovernmentofIndia\n/DOB:01/01/1990\n/FEMALE\n234567890123\nVID:1111222233334444"
        )
        self.assertTrue(glued_aadhaar["ok"])
        self.assertEqual(glued_aadhaar["documentType"], "aadhaar")

        letter = id_proof.classify_ocr_text(
            "Unique Identification Authority of India Enrolment No 1234 Your Aadhaar No 2345 6789 0123"
        )
        self.assertTrue(letter["ok"])
        self.assertEqual(letter["documentType"], "aadhaar")

    def test_model_json_requires_a_readable_pan_or_aadhaar(self) -> None:
        accepted = id_proof.result_from_model({"document": "pan", "readable": True, "reason": "card"})
        self.assertTrue(accepted["ok"])
        blurry = id_proof.result_from_model({"document": "aadhaar", "readable": False, "reason": "blur"})
        self.assertFalse(blurry["ok"])
        other = id_proof.result_from_model(id_proof.parse_model_json('```json\n{"document":"other","readable":true}\n```'))
        self.assertFalse(other["ok"])

    def test_tiny_or_blank_images_are_rejected_before_vision(self) -> None:
        tiny = Image.new("RGB", (40, 40), (20, 80, 160))
        with self.assertRaises(ValueError):
            id_proof.inspect_image(__import__("base64").b64decode(jpeg_shot(tiny).split(",", 1)[1]))

        blank = Image.new("RGB", (400, 250), (250, 250, 250))
        self.assertTrue(id_proof.image_too_unclear(blank))

        card = Image.new("RGB", (420, 260), (32, 78, 140))
        draw = ImageDraw.Draw(card)
        draw.rectangle((20, 20, 400, 240), outline=(240, 240, 240), width=4)
        draw.text((40, 80), "INCOME TAX DEPARTMENT", fill=(255, 255, 255))
        self.assertFalse(id_proof.image_too_unclear(card))

    def test_id_check_accepts_pan_text_without_an_ai_key(self) -> None:
        card = Image.new("RGB", (420, 260), (32, 78, 140))
        draw = ImageDraw.Draw(card)
        draw.rectangle((20, 20, 400, 240), outline=(240, 240, 240), width=4)
        draw.text((40, 80), "INCOME TAX DEPARTMENT", fill=(255, 255, 255))

        def fake_read(_image: Image.Image) -> str:
            return "INCOME TAX DEPARTMENT PERMANENT ACCOUNT NUMBER ABCDE1234F"

        old_read = id_proof.read_card_text
        id_proof.read_card_text = fake_read  # type: ignore[method-assign]
        try:
            result = id_proof.analyze_id_proof(jpeg_shot(card))
        finally:
            id_proof.read_card_text = old_read
        self.assertTrue(result["ok"])
        self.assertEqual(result["documentType"], "pan")


if __name__ == "__main__":
    unittest.main()
