"""Comprehensive unit and end-to-end tests for Multi-Image Scanning & Aggregation."""

import io
import json
import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw

from app import create_app, db
from app.models.ingredient import Scan, ScanImage
from app.models.user import User
from app.services.analyzer_service import IngredientAnalyzer
from app.services.multi_image_aggregator import (
    aggregate_scan_images,
    detect_product_mismatch,
    merge_ingredients_across_images,
    merge_nutrition_across_images,
)
from app.services.ocr_service import OCRService
from app.services.recommendation_service import OpenFoodFactsClient, generate_better_alternatives
from database import load_all_ingredients


def _dummy_png_bytes(color=(255, 255, 255), text='LABEL'):
    img = Image.new('RGB', (420, 180), color=color)
    draw = ImageDraw.Draw(img)
    draw.text((20, 20), text, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return buf


class TestMultiImageAggregationService(unittest.TestCase):
    """Service-layer tests for multi-image aggregation, conflict checks, and mismatch detection."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app('testing')
        with cls.app.app_context():
            db.create_all()
            load_all_ingredients(cls.app)

    def setUp(self):
        self.app = self.__class__.app
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.analyzer = IngredientAnalyzer()
        self.analyzer.refresh_catalog()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def test_five_image_packaged_product_aggregation_and_recommendations(self):
        image_results = [
            {
                'index': 1,
                'filename': 'front.jpg',
                'status': 'processed',
                'readability_score': 92.0,
                'raw_text': 'Product Name: Honey Oats Corn Flakes\nBrand: HarvestMill\nNet Weight: 400g',
                'sections': OCRService.detect_sections('Product Name: Honey Oats Corn Flakes\nBrand: HarvestMill\nNet Weight: 400g'),
                'roles': ['Product Info', 'Weight / Serving'],
            },
            {
                'index': 2,
                'filename': 'ingredients_top.jpg',
                'status': 'processed',
                'readability_score': 88.0,
                'raw_text': 'Ingredients: Whole Grain Oats, Wheat Flour, Sugar',
                'sections': OCRService.detect_sections('Ingredients: Whole Grain Oats, Wheat Flour, Sugar'),
                'roles': ['Ingredients'],
            },
            {
                'index': 3,
                'filename': 'ingredients_bottom.jpg',
                'status': 'processed',
                'readability_score': 85.0,
                'raw_text': 'Ingredients: Sugar, Honey, Palm Oil, Salt, Soy Lecithin',
                'sections': OCRService.detect_sections('Ingredients: Sugar, Honey, Palm Oil, Salt, Soy Lecithin'),
                'roles': ['Ingredients'],
            },
            {
                'index': 4,
                'filename': 'nutrition.jpg',
                'status': 'processed',
                'readability_score': 95.0,
                'raw_text': (
                    'Nutrition Facts per 100g\n'
                    'Serving Size: 30g\n'
                    'Energy: 410 kcal\n'
                    'Protein: 9g\n'
                    'Total Sugars: 24g\n'
                    'Dietary Fibre: 5.5g\n'
                    'Saturated Fat: 4.5g\n'
                    'Sodium: 340mg'
                ),
                'sections': OCRService.detect_sections('Nutrition Facts per 100g\nServing Size: 30g\nEnergy: 410 kcal'),
                'roles': ['Nutrition Facts'],
            },
            {
                'index': 5,
                'filename': 'allergens.jpg',
                'status': 'processed',
                'readability_score': 90.0,
                'raw_text': 'Allergy Advice: Contains Wheat and Soy. May Contain: Peanuts',
                'sections': OCRService.detect_sections('Allergy Advice: Contains Wheat and Soy. May Contain: Peanuts'),
                'roles': ['Allergens'],
            },
        ]

        agg = aggregate_scan_images(image_results, user_product_name='', analyzer=self.analyzer)
        self.assertEqual(agg['unified_product_name'], 'Honey Oats Corn Flakes')
        self.assertEqual(agg['metadata']['brand'], 'HarvestMill')
        self.assertEqual(agg['metadata']['net_weight'], '400g')
        self.assertFalse(agg['product_mismatch']['detected'])

        # Deduplicated ordered ingredient merging across Photos 2 & 3 (Sugar appears once)
        toks_lower = [t.lower() for t in agg['ingredients']['tokens']]
        self.assertEqual(toks_lower.count('sugar'), 1)
        for expected in ('whole grain oats', 'wheat flour', 'sugar', 'honey', 'palm oil', 'salt', 'soy lecithin'):
            self.assertIn(expected, toks_lower)

        # Nutrition provenance from Photo 4
        nf = agg['nutrition']['nutrition_facts']
        self.assertTrue(nf['is_available'])
        self.assertEqual(nf['basis'], 'per 100g')
        sugar_item = next(it for it in nf['items'] if it['key'] == 'total_sugars')
        self.assertAlmostEqual(sugar_item['amount'], 24.0)
        self.assertIn('Photo 4 (nutrition.jpg)', sugar_item['source_images'])

        # Combined allergens from Photo 5
        self.assertIn('Gluten', agg['allergens']['declared_allergens'])
        self.assertIn('Soy', agg['allergens']['declared_allergens'])
        self.assertIn('Peanuts', agg['allergens']['declared_allergens'])

        # Analyze unified text once and verify better alternatives use unified nutrition
        analysis = self.analyzer.analyze(agg['unified_extracted_text'])
        analysis['nutrition_facts'] = nf
        analysis['unified_metadata'] = agg['metadata']
        analysis['flagged_allergens'] = sorted(set(analysis['flagged_allergens']) | set(agg['allergens']['declared_allergens']))

        rec = generate_better_alternatives(
            product_name=agg['unified_product_name'],
            analysis_result=analysis,
            extracted_text=agg['unified_extracted_text'],
            prefetched_products=[
                {
                    'code': '7771',
                    'product_name': 'Plain Whole Rolled Oats',
                    'brands': 'PureGrain',
                    'categories_tags': ['en:breakfast-cereals'],
                    'nutriments': {
                        'energy-kcal_100g': 370,
                        'sugars_100g': 1.1,
                        'fiber_100g': 10.5,
                        'proteins_100g': 13.0,
                        'sodium_100g': 0.01,
                        'saturated-fat_100g': 1.2,
                    },
                    'ingredients_text': 'Whole grain rolled oats',
                    'allergens_tags': [],
                    'labels_tags': ['en:vegan'],
                }
            ],
        )
        self.assertEqual(rec['status'], 'ready')
        self.assertEqual(rec['alternatives'][0]['barcode'], '7771')

    def test_nutrition_conflict_and_basis_isolation(self):
        img_results = [
            {
                'index': 1,
                'filename': 'blurry_back.jpg',
                'status': 'processed',
                'readability_score': 35.0,
                'raw_text': 'Nutrition Facts per 100g\nEnergy: 380 kcal\nTotal Sugars: 6g\nSodium: 300mg',
            },
            {
                'index': 2,
                'filename': 'sharp_zoom.jpg',
                'status': 'processed',
                'readability_score': 94.0,
                'raw_text': 'Nutrition Facts per 100g\nEnergy: 380 kcal\nTotal Sugars: 22g\nSodium: 300mg',
            },
            {
                'index': 3,
                'filename': 'serving_panel.jpg',
                'status': 'processed',
                'readability_score': 70.0,
                'raw_text': 'Nutrition Facts per serving\nEnergy: 114 kcal\nTotal Sugars: 6.6g',
            },
        ]
        nut = merge_nutrition_across_images(img_results)
        self.assertIsNotNone(nut['mixed_basis_warning'])
        self.assertEqual(nut['nutrition_facts']['basis'], 'per 100g')
        # Should pick clearer Photo 2 (22g) AND record a conflict against Photo 1 (6g)
        sugar = next(it for it in nut['nutrition_facts']['items'] if it['key'] == 'total_sugars')
        self.assertAlmostEqual(sugar['amount'], 22.0)
        self.assertEqual(len(nut['conflicts']), 1)
        self.assertEqual(nut['conflicts'][0]['key'], 'total_sugars')

    def test_different_products_mismatch_detected(self):
        img1_text = 'Product Name: Kellogg Corn Flakes\nBrand: Kelloggs\nBarcode: 8901491100519'
        img2_text = 'Product Name: Lays Classic Salted Potato Chips\nBrand: Lays\nBarcode: 8901491100999'
        results = [
            {'index': 1, 'filename': 'box1.jpg', 'status': 'processed', 'readability_score': 80, 'raw_text': img1_text, 'sections': OCRService.detect_sections(img1_text)},
            {'index': 2, 'filename': 'pack2.jpg', 'status': 'processed', 'readability_score': 80, 'raw_text': img2_text, 'sections': OCRService.detect_sections(img2_text)},
        ]
        mismatch = detect_product_mismatch(results)
        self.assertTrue(mismatch['detected'])
        self.assertIn('8901491100519', mismatch['reason'])


class TestMultiImageEndToEndWorkflow(unittest.TestCase):
    """End-to-end route tests for multi-image UI, single-session persistence, and history."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app('testing')
        with cls.app.app_context():
            db.create_all()
            load_all_ingredients(cls.app)

    def setUp(self):
        self.app = self.__class__.app
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.client = self.app.test_client()

        ScanImage.query.delete()
        Scan.query.delete()
        User.query.filter_by(username='multi_user').delete()
        db.session.commit()

        user = User(username='multi_user', email='multi_user@test.com')
        user.set_password('Password123!')
        db.session.add(user)
        db.session.commit()
        self.client.post('/auth/login', data={'username': 'multi_user', 'password': 'Password123!'}, follow_redirects=True)

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def test_scan_upload_page_contains_multi_image_controls(self):
        resp = self.client.get('/scan')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('Scan Ingredients', html)
        self.assertIn('Scan Product', html)
        self.assertIn('Add More Images', html)
        self.assertIn('JPG, JPEG, PNG, WEBP', html)
        self.assertIn('multiple', html)

    def test_multi_image_scan_creates_single_scan_with_child_images_and_partial_failure_resilience(self):
        fake_texts = [
            'Brand: CrispHarvest\nProduct Name: Oat Digestive Biscuits\nNet Weight: 250g',
            'Ingredients: Whole Wheat Flour, Rolled Oats, Sugar, Salt',
            'No readable ingredient text could be detected from the image. Please ensure the label is well-lit, clearly in focus, and flat, or paste the ingredient text directly.',
            'Nutrition Facts per 100g\nEnergy: 420 kcal\nProtein: 8g\nTotal Sugars: 14g\nDietary Fibre: 6g\nSodium: 260mg\nContains: Wheat',
        ]

        with patch.object(OCRService, 'extract_text', side_effect=fake_texts):
            resp = self.client.post('/scan', data={
                'product_name': '',
                'label_image': [
                    (_dummy_png_bytes(text='front'), 'front.png'),
                    (_dummy_png_bytes(color=(245, 245, 245), text='ingredients'), 'ingredients.png'),
                    (_dummy_png_bytes(color=(20, 20, 20), text='blurry'), 'blurry.png'),
                    (_dummy_png_bytes(color=(235, 235, 235), text='nutrition'), 'nutrition.png'),
                ],
            }, content_type='multipart/form-data', follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        # Must create ONE unified Scan session (not 4 duplicate scans!)
        scans = Scan.query.all()
        self.assertEqual(len(scans), 1)
        scan = scans[0]
        self.assertEqual(scan.product_name, 'Oat Digestive Biscuits')
        self.assertEqual(scan.images.count(), 4)

        # Results page shows unified brand, photo count, nutrition provenance, and photo cards
        self.assertIn('Oat Digestive Biscuits', html)
        self.assertIn('CrispHarvest', html)
        self.assertIn('4 images', html)
        self.assertIn('Uploaded Packaging Images (4)', html)
        self.assertIn('Photo 4 (nutrition.png)', html)

        # History shows 1 entry with 4 photos badge
        hist_resp = self.client.get('/history')
        hist_html = hist_resp.get_data(as_text=True)
        self.assertIn('Oat Digestive Biscuits', hist_html)
        self.assertIn('4 photos', hist_html)

    def test_duplicate_image_and_product_mismatch_alert_rendered(self):
        same_bytes = _dummy_png_bytes(text='Product Name: Kellogg Corn Flakes').getvalue()
        diff_text_sides = [
            'Product Name: Kellogg Corn Flakes\nBrand: Kelloggs\nIngredients: Corn, Sugar, Salt',
            'Product Name: Lays Classic Potato Chips\nBrand: Lays\nIngredients: Potato, Palm Oil, Salt',
        ]
        with patch.object(OCRService, 'extract_text', side_effect=diff_text_sides):
            resp = self.client.post('/scan', data={
                'product_name': '',
                'label_image': [
                    (io.BytesIO(same_bytes), 'cereal1.png'),
                    (io.BytesIO(same_bytes), 'cereal1_copy.png'),
                    (_dummy_png_bytes(color=(220, 220, 220), text='chips'), 'chips.png'),
                ],
            }, content_type='multipart/form-data', follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('Different Products May Have Been Uploaded Together', html)
        self.assertIn('duplicate', html.lower())

    def test_real_multi_image_ocr_end_to_end_if_tesseract_installed(self):
        if not OCRService.is_tesseract_available(self.app.config.get('TESSERACT_CMD')):
            self.skipTest('Tesseract binary not installed in environment.')

        def _render_clear_label(lines):
            from PIL import ImageFont
            img = Image.new('RGB', (960, 380), color=(255, 255, 255))
            draw = ImageDraw.Draw(img)
            font = ImageFont.load_default()
            y = 30
            for line in lines:
                draw.text((30, y), line, fill=(10, 10, 10), font=font)
                y += 36
            buf = io.BytesIO()
            img.save(buf, format='PNG')
            buf.seek(0)
            return buf

        p1 = _render_clear_label(['Ingredients: Rolled Oats, Honey, Salt'])
        p2 = _render_clear_label([
            'Nutrition Facts per 100g',
            'Energy: 385 kcal',
            'Protein: 11 g',
            'Total Sugars: 16 g',
            'Sodium: 180 mg',
        ])
        p3 = _render_clear_label(['Contains: Oats. May Contain: Peanuts'])

        resp = self.client.post('/scan', data={
            'product_name': 'Honey Oat Breakfast Cereal',
            'label_image': [
                (p1, 'back_ingredients.png'),
                (p2, 'nutrition_table.png'),
                (p3, 'allergen_panel.png'),
            ],
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertEqual(Scan.query.count(), 1)
        scan = Scan.query.first()
        self.assertEqual(scan.images.count(), 3)
        self.assertIn('Honey Oat Breakfast Cereal', html)
        self.assertIn('385', html)


if __name__ == '__main__':
    unittest.main()
