"""Comprehensive tests for OCR accuracy, ingredient isolation, nutrition parsing,
score reliability, warnings, multi-image uploads, and scan results layout.
"""

import io
import os
import unittest
from PIL import Image, ImageDraw, ImageFont

from app import create_app, db
from app.models.user import User
from app.models.ingredient import Scan
from app.services.ocr_service import OCRService
from app.services.analyzer_service import (
    IngredientAnalyzer,
    extract_nutrition_facts,
    generate_child_age_groups_4,
    build_structured_warnings,
    is_ocr_artifact,
    is_nutrition_or_metadata_token,
)
from database import load_all_ingredients


class TestOCRAndScanResultsFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app('testing')
        with cls.app.app_context():
            db.create_all()
            load_all_ingredients(cls.app)

    def setUp(self):
        self.app = self.__class__.app
        self.app_context = self.app.app_context()
        self.app_context.push()
        self.client = self.app.test_client()
        self.analyzer = IngredientAnalyzer()

        db.session.query(Scan).delete()
        db.session.query(User).delete()
        db.session.commit()

        self.user = User(username='qa_tester', email='qa@example.com')
        self.user.set_password('StrongPass123!')
        db.session.add(self.user)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.app_context.pop()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.session.remove()
            db.drop_all()

    def login(self):
        return self.client.post('/auth/login', data={
            'username': 'qa_tester',
            'password': 'StrongPass123!'
        }, follow_redirects=True)

    @staticmethod
    def _make_label_image_bytes(lines, rotate_deg=0, size=(900, 420)):
        img = Image.new('RGB', size, color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default()
        y = 30
        for line in lines:
            draw.text((30, y), line, fill=(15, 15, 15), font=font)
            y += 32
        if rotate_deg:
            img = img.rotate(rotate_deg, expand=True, fillcolor=(255, 255, 255))
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        buf.seek(0)
        return buf

    def test_01_ocr_garbage_never_treated_as_food_or_allergens(self):
        """OCR garbage like 'ee a pate ing', 'Enegs', 'conttrion 15 RDA', 'energyi29%' is rejected."""
        garbage_samples = [
            "ee a pate ing",
            "Enegs",
            "conttrion 15 RDA",
            "energyi29%",
        ]
        for g in garbage_samples:
            self.assertTrue(
                is_ocr_artifact(g) or is_nutrition_or_metadata_token(g),
                f"Expected '{g}' to be classified as OCR/nutrition noise"
            )
            item, conf, status = self.analyzer.match_ingredient_detailed(g)
            self.assertIsNone(item, f"Garbage '{g}' falsely matched to '{item}'")
            self.assertEqual(status, 'OCR issue')

        res = self.analyzer.analyze(", ".join(garbage_samples))
        self.assertEqual(len(res['detected_ingredients']), 0)
        self.assertEqual(len(res['flagged_allergens']), 0)
        self.assertFalse(res['is_score_reliable'])
        self.assertFalse(res['ocr_quality']['is_reliable'])
        self.assertEqual(res['score_breakdown']['is_reliable'], False)
        self.assertGreaterEqual(len(res['ocr_artifacts']), 1)

        # Verify results page displays graceful OCR failure & Score unavailable (never dash)
        self.login()
        resp = self.client.post('/scan', data={
            'product_name': 'Garbled Package',
            'raw_text': ", ".join(garbage_samples),
        }, follow_redirects=True)
        html = resp.get_data(as_text=True)
        self.assertIn('Ingredient list could not be reliably read', html)
        self.assertIn('Score unavailable', html)
        self.assertIn('Nutrition information unavailable', html)
        for age in res['child_age_groups_4']:
            self.assertEqual(age['status'], 'Insufficient Information')

    def test_02_section_isolation_removes_nutrition_and_mfg_noise(self):
        """Ingredients section is isolated so nutrition rows and mfg info do not become ingredients."""
        full_label = """CRISPY OAT BISCUITS
Ingredients: Rolled Oats, Wheat Flour, Sugar, Palm Oil, Salt, Citric Acid (E330).
Nutrition Facts Per 100g | Per Serving (30g)
Energy: 420 kcal  126 kcal (6% RDA)
Protein: 8.5 g  2.5 g
Carbohydrates: 64.0 g  19.2 g
Total Sugars: 18.0 g  5.4 g (11% RDA)
Added Sugars: 12.0 g  3.6 g
Total Fat: 14.0 g  4.2 g
Saturated Fat: 6.2 g  1.9 g (9% RDA)
Trans Fat: 0.0 g  0.0 g
Dietary Fibre: 5.2 g  1.6 g
Sodium: 460 mg  138 mg
Salt: 1.15 g  0.35 g
Manufactured by: Example Foods Pvt Ltd. Best Before 12 months. MRP Rs. 50.
"""
        res = self.analyzer.analyze(full_label)
        matched_names = [i['matched_name'] for i in res['detected_ingredients']]
        self.assertIn('Oats', matched_names)
        self.assertIn('Wheat flour', matched_names)
        self.assertIn('Sugar', matched_names)
        self.assertIn('Citric acid', matched_names)
        self.assertNotIn('Best Before 12 months', matched_names)
        self.assertNotIn('MRP Rs. 50', matched_names)
        self.assertEqual(res['unrecognized_count'], 0)
        self.assertTrue(res['is_score_reliable'])

        nut = res['nutrition_facts']
        self.assertTrue(nut['is_available'])
        self.assertEqual(nut['present_count'], 11)
        by_key = {n['key']: n for n in nut['items']}
        self.assertEqual(by_key['calories']['value'], '420 kcal')
        self.assertEqual(by_key['calories']['per_serving'], '126 kcal')
        self.assertEqual(by_key['total_sugars']['value'], '18.0 g')
        self.assertTrue(by_key['total_sugars']['is_high'])
        self.assertEqual(by_key['added_sugars']['value'], '12.0 g')
        self.assertEqual(by_key['saturated_fat']['value'], '6.2 g')
        self.assertTrue(by_key['saturated_fat']['is_high'])
        self.assertEqual(by_key['trans_fat']['value'], '0.0 g')
        self.assertEqual(by_key['dietary_fibre']['value'], '5.2 g')
        self.assertEqual(by_key['sodium']['value'], '460 mg')
        self.assertTrue(by_key['sodium']['is_high'])
        self.assertEqual(by_key['salt']['value'], '1.15 g')

    def test_03_nutrition_parser_never_confuses_rda_percent_as_grams(self):
        """Percentage / RDA strings like 'energyi29%' or '15% RDA' are never extracted as gram/kcal quantities."""
        noisy = "conttrion 15 RDA, energyi29%, Sugars 12% RDA"
        nut = extract_nutrition_facts(noisy)
        self.assertFalse(nut['is_available'])
        self.assertEqual(nut['unavailable_message'], 'Nutrition information unavailable')

    def test_04_unidentified_ingredient_clean_ui_separation(self):
        """Unrecognized ingredients display 'Unrecognized ingredient' without mixing raw OCR into descriptions."""
        self.login()
        resp = self.client.post('/scan', data={
            'product_name': 'Herb Snack',
            'raw_text': 'Wheat Flour, RareAmazonianBerryPowder, Salt',
        }, follow_redirects=True)
        html = resp.get_data(as_text=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Unrecognized ingredient', html)
        self.assertIn('RareAmazonianBerryPowder', html)
        self.assertIn('2 Verified Ingredients', html)
        self.assertIn('1 Unverified Ingredients', html)
        # Child suitability must not blindly say 'Suitable' when an ingredient is unverified
        self.assertIn('Insufficient Information', html)
        # Raw text should NOT appear inside the standard descriptive field
        self.assertNotIn('Unidentified ingredient token ("RareAmazonianBerryPowder")', html)

    def test_05_real_image_and_multi_image_upload_with_partial_corruption(self):
        """Real PNG label image + second nutrition image + corrupted 3rd file combines cleanly via OCR."""
        if not OCRService.is_tesseract_available(self.app.config.get('TESSERACT_CMD')):
            self.skipTest("Tesseract binary not available in test environment.")

        self.login()
        img1 = self._make_label_image_bytes([
            "INGREDIENTS: Wheat Flour, Sugar, Salt, Citric Acid (E330)"
        ])
        img2 = self._make_label_image_bytes([
            "Nutrition Facts per 100g",
            "Energy: 380 kcal",
            "Protein: 9 g",
            "Total Sugars: 14 g",
            "Sodium: 320 mg"
        ])
        corrupt = io.BytesIO(b"not-a-valid-image-bytes")

        resp = self.client.post('/scan', data={
            'product_name': 'Multi Photo Cracker',
            'label_image': [
                (img1, 'front_ingredients.png'),
                (img2, 'back_nutrition.png'),
                (corrupt, 'broken.png'),
            ],
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('Multi Photo Cracker', html)
        self.assertIn('Skipped unreadable file(s)', html)
        self.assertIn('overview-top-grid', html)
        self.assertIn('child-age-grid', html)
        self.assertIn('nutr-warn-grid', html)

    def test_06_results_page_layout_classes_and_responsive_structure(self):
        """Scan results HTML contains responsive grid classes, expandable rows, mobile cards, and balanced structure."""
        self.login()
        resp = self.client.post('/scan', data={
            'product_name': 'Balanced Family Cereal',
            'raw_text': 'Ingredients: Rolled Oats, Wheat Flour, Sugar, Salt\nNutrition Facts per 100g: Calories: 370 kcal, Protein: 8g, Sodium: 420mg',
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        # Layout & Grid structures
        for cls_name in [
            'overview-top-grid',
            'child-age-grid',
            'ingredient-table-wrap',
            'ingredient-expand-panel',
            'ingredient-mobile-card',
            'nutr-warn-grid',
        ]:
            self.assertIn(cls_name, html, f"Missing expected layout class '{cls_name}'")

        # Health score MUST NOT fall back to missing/unavailable when verified ingredients exist
        self.assertNotIn('Score unavailable', html)
        self.assertIn('Scoring Methodology', html)
        self.assertIn('High Sodium / Salt Content', html)


if __name__ == '__main__':
    unittest.main()
