"""Comprehensive tests for Ingredient Normalization, Compound/Grouped Parsing, Aliases, External Lookup, and Auto-DB Persistence."""

import io
import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw

from app import create_app, db
from app.models.ingredient import ExternalIngredientCache, Ingredient, IngredientAlias, Scan, ScanImage
from app.models.user import User
from app.services import ingredient_resolution_service as res_svc
from app.services.analyzer_service import IngredientAnalyzer
from app.services.ingredient_resolution_service import (
    MultiSourceExternalLookup,
    normalize_ingredient_expression,
    parse_compound_or_grouped_expression,
    persist_verified_external_ingredient,
)
from app.services.ocr_service import OCRService
from database import load_all_ingredients


class TestIngredientNormalizationAndParsing(unittest.TestCase):
    """Unit tests for normalization and compound/grouped expression parsing."""

    def test_normalization_preserves_original_and_handles_abbreviations_and_ocr(self):
        expr = normalize_ingredient_expression('  Nat. Flavour – (12.5%)  ')
        self.assertEqual(expr['original_text'], 'Nat. Flavour – (12.5%)')
        self.assertEqual(expr['primary_percentage'], '12.5%')
        self.assertIn('natural', expr['search_text'])
        self.assertIn('flavor', expr['search_text'])

        ocr_expr = normalize_ingredient_expression('Sa1t')
        self.assertEqual(ocr_expr['ocr_fixed_text'], 'salt')

    def test_grouped_and_compound_expressions_parsed_correctly(self):
        dry = parse_compound_or_grouped_expression('Dry Fruits')
        self.assertEqual(dry['kind'], 'ingredient_group')
        self.assertEqual(dry['head'], 'Dry Fruits')

        nuts_raisins = parse_compound_or_grouped_expression('Nuts & Seeds (12%) Raisins')
        self.assertEqual(nuts_raisins['kind'], 'grouped_with_constituents')
        self.assertEqual(nuts_raisins['head'], 'Nuts & Seeds')
        self.assertEqual(nuts_raisins['percentage'], '12%')
        self.assertEqual(nuts_raisins['constituents'], ['Raisins'])

        chips = parse_compound_or_grouped_expression('Chocolate Chips (Sugar, Cocoa Butter, Soy Lecithin)')
        self.assertEqual(chips['kind'], 'compound_ingredient')
        self.assertEqual(chips['head'], 'Chocolate Chips')
        self.assertEqual(chips['constituents'], ['Sugar', 'Cocoa Butter', 'Soy Lecithin'])


class TestIngredientResolutionPipeline(unittest.TestCase):
    """Integration tests with DB, aliases, external lookup, auto-persistence, and UI."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app('testing')
        with cls.app.app_context():
            db.create_all()
            load_all_ingredients(cls.app)

    def setUp(self):
        res_svc._MEM_EXTERNAL_CACHE.clear()
        self.app = self.__class__.app
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.client = self.app.test_client()

        ExternalIngredientCache.query.delete()
        ScanImage.query.delete()
        Scan.query.delete()
        User.query.filter_by(username='res_tester').delete()
        db.session.commit()

        user = User(username='res_tester', email='res_tester@test.com')
        user.set_password('Password123!')
        db.session.add(user)
        db.session.commit()
        self.client.post('/auth/login', data={'username': 'res_tester', 'password': 'Password123!'}, follow_redirects=True)

        self.analyzer = IngredientAnalyzer()
        self.analyzer.refresh_catalog()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def test_dry_fruits_and_nuts_seeds_raisins_resolved_never_unrecognized(self):
        res = self.analyzer.analyze('Ingredients: Rolled Oats, Dry Fruits, Nuts & Seeds (12%) Raisins')
        by_raw = {i['raw_token']: i for i in res['detected_ingredients']}

        dry_item = by_raw['Dry Fruits']
        self.assertFalse(dry_item['is_unrecognized'])
        self.assertEqual(dry_item['identification_status'], 'Ingredient group')
        self.assertIn('dehydrated', dry_item['what_it_does'].lower())

        nuts_item = by_raw['Nuts & Seeds (12%) Raisins']
        self.assertFalse(nuts_item['is_unrecognized'])
        self.assertEqual(nuts_item['identification_status'], 'Ingredient group')
        self.assertEqual(nuts_item['percentage'], '12%')
        self.assertEqual(len(nuts_item['constituents']), 1)
        self.assertEqual(nuts_item['constituents'][0]['name'], 'Raisins')
        self.assertTrue(nuts_item['constituents'][0]['is_verified'])
        self.assertTrue(nuts_item['choking_hazard'])

    def test_compound_and_partial_compound_safety_handling(self):
        res = self.analyzer.analyze(
            'Ingredients: Chocolate Chips (Sugar, Cocoa Butter, Soy Lecithin), Mystery Blend (Sugar, UnobtainiumXyzzq99)'
        )
        by_raw = {i['raw_token']: i for i in res['detected_ingredients']}

        choco = by_raw['Chocolate Chips (Sugar, Cocoa Butter, Soy Lecithin)']
        self.assertFalse(choco['is_unrecognized'])
        self.assertEqual(choco['identification_status'], 'Compound ingredient')
        self.assertEqual(len(choco['constituents']), 3)
        self.assertIn('Soy', res['flagged_allergens'])

        partial = by_raw['Mystery Blend (Sugar, UnobtainiumXyzzq99)']
        self.assertEqual(partial['identification_status'], 'Partially identified ingredient')
        # Must NEVER falsely claim Safe when a sub-ingredient is unverified
        self.assertEqual(partial['safety_status'], 'Insufficient information')

    def test_scientific_and_regional_aliases_match_canonical_ingredient(self):
        res = self.analyzer.analyze('Ingredients: Vitis vinifera, Kishmish, Badam')
        matched_names = [i['matched_name'] for i in res['detected_ingredients']]
        self.assertIn('Raisin', matched_names)
        self.assertIn('Almond', matched_names)
        self.assertIn('Tree Nuts', res['flagged_allergens'])

    def test_external_lookup_auto_persists_and_prevents_duplicates(self):
        # Ensure 'Amaranth' is not already seeded
        existing = Ingredient.query.filter(db.func.lower(Ingredient.name) == 'amaranth').first()
        if existing:
            db.session.delete(existing)
            db.session.commit()
            self.analyzer.refresh_catalog()

        mock_ext = {
            'name': 'Amaranth',
            'aliases': ['amaranth grain', 'rajgira'],
            'scientific_name': 'Amaranthus',
            'category': 'Cereal Grains',
            'safety_level': 'Safe',
            'ingredient_type': 'food',
            'diet_flags': 'vegan,vegetarian',
            'allergen_tag': '',
            'what_is_it': 'Ancient pseudocereal grain documented in USDA FoodData Central.',
            'why_used': 'Provides plant protein, fibre, and crunch.',
            'common_uses': 'Multigrain cereals and bars.',
            'health_effects': 'Nutritious whole grain.',
            'external_source': 'USDA FoodData Central',
            'external_id': '170684',
            'source_attribution': 'USDA FoodData Central',
            'verification_status': 'external_verified',
        }

        with patch.object(MultiSourceExternalLookup, 'lookup', return_value=mock_ext) as mock_lookup:
            # First scan discovers & persists Amaranth immediately for this scan
            res1 = self.analyzer.analyze('Ingredients: Amaranth')
            self.assertEqual(mock_lookup.call_count, 1)
            item1 = res1['detected_ingredients'][0]
            self.assertFalse(item1['is_unrecognized'])
            self.assertEqual(item1['matched_name'], 'Amaranth')
            self.assertEqual(item1['external_source'], 'USDA FoodData Central')

            # Verify DB persistence & alias rows
            saved = Ingredient.query.filter(db.func.lower(Ingredient.name) == 'amaranth').all()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].external_source, 'USDA FoodData Central')
            alias_hit = IngredientAlias.query.filter_by(alias_normalized='rajgira').first()
            self.assertIsNotNone(alias_hit)

            # Second scan via alias resolves locally WITHOUT calling external API again or duplicating rows
            mock_lookup.reset_mock()
            res2 = self.analyzer.analyze('Ingredients: Rajgira')
            self.assertEqual(mock_lookup.call_count, 0)
            self.assertEqual(res2['detected_ingredients'][0]['matched_name'], 'Amaranth')
            self.assertEqual(Ingredient.query.filter(db.func.lower(Ingredient.name) == 'amaranth').count(), 1)

    def test_external_api_failure_handled_gracefully_without_crashing(self):
        with patch.object(MultiSourceExternalLookup, '_get_json', return_value=None):
            res = self.analyzer.analyze('Ingredients: Oats, UnknownExoticRootXYZ123')
        names = [i['matched_name'] for i in res['detected_ingredients']]
        self.assertIn('Oats', names)
        unk = next(i for i in res['detected_ingredients'] if i['raw_token'] == 'UnknownExoticRootXYZ123')
        self.assertTrue(unk['is_unrecognized'])
        self.assertEqual(unk['identification_status'], 'Information unavailable')
        self.assertEqual(unk['safety_status'], 'Insufficient information')

    def test_end_to_end_results_ui_displays_group_and_constituent_statuses(self):
        def _png_bytes(color):
            img = Image.new('RGB', (300, 120), color=color)
            buf = io.BytesIO()
            img.save(buf, format='PNG')
            buf.seek(0)
            return buf

        with patch.object(OCRService, 'extract_text', side_effect=[
            'Product Name: Muesli Fruit & Nut\nIngredients: Rolled Oats, Dry Fruits',
            'Ingredients: Dry Fruits, Nuts & Seeds (12%) Raisins, Honey',
        ]):
            resp = self.client.post('/scan', data={
                'product_name': '',
                'label_image': [(_png_bytes((255, 255, 255)), 'side1.png'), (_png_bytes((240, 240, 240)), 'side2.png')],
            }, content_type='multipart/form-data', follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('Ingredient group', html)
        self.assertIn('Dry Fruits', html)
        self.assertIn('Nuts &amp; Seeds (12%)', html)
        self.assertIn('Raisins', html)
        self.assertNotIn('Label text: Dry Fruits', html)
        self.assertNotIn('Label text: Nuts &amp; Seeds (12%) Raisins', html)


if __name__ == '__main__':
    unittest.main()
