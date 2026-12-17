"""Comprehensive unit and route tests for Intelligent Better Product Alternatives."""

import json
import unittest
from unittest.mock import patch

from app import create_app, db
from app.models.ingredient import ProductSearchCache, Scan
from app.models.user import User
from app.services import recommendation_service as rec_svc
from app.services.recommendation_service import (
    OpenFoodFactsClient,
    build_comparison_matrix,
    classify_product_category,
    generate_better_alternatives,
    normalize_off_product,
    normalize_scanned_product,
)
from database import load_all_ingredients


def _make_off_cereal(
    code,
    name,
    brand,
    sugar,
    fibre,
    protein,
    sodium_g,
    sat_fat,
    calories,
    ingredients='Whole grain oats',
    allergens=None,
    labels=None,
    analysis_tags=None,
    categories_tags=None,
    image_url='https://images.openfoodfacts.org/example.jpg',
):
    return {
        'code': code,
        'product_name': name,
        'brands': brand,
        'categories_tags': categories_tags if categories_tags is not None else ['en:breakfast-cereals'],
        'nutriments': {
            'energy-kcal_100g': calories,
            'sugars_100g': sugar,
            'fiber_100g': fibre,
            'proteins_100g': protein,
            'sodium_100g': sodium_g,
            'saturated-fat_100g': sat_fat,
            'fat_100g': sat_fat + 1.0,
        },
        'ingredients_text': ingredients,
        'allergens_tags': allergens if allergens is not None else [],
        'labels_tags': labels if labels is not None else [],
        'ingredients_analysis_tags': analysis_tags if analysis_tags is not None else [],
        'additives_tags': [],
        'image_front_small_url': image_url,
    }


class TestBetterProductAlternativesService(unittest.TestCase):
    """Service-layer unit tests for classification, normalization, filtering, and ranking."""

    def setUp(self):
        rec_svc._MEMORY_CACHE.clear()

    def test_category_classification_coverage_and_non_food(self):
        cereal = classify_product_category('Kellogg Corn Flakes', [{'matched_name': 'Corn'}])
        self.assertEqual(cereal['category_key'], 'breakfast_cereal')
        self.assertTrue(cereal['is_confident'])

        chips = classify_product_category('Salted Potato Chips', [{'matched_name': 'Potato'}])
        self.assertEqual(chips['category_key'], 'chips_snacks')

        noodles = classify_product_category('Masala Instant Noodles', [{'matched_name': 'Tastemaker'}])
        self.assertEqual(noodles['category_key'], 'instant_noodles')

        soda = classify_product_category('Classic Cola Soft Drink', [{'matched_name': 'Carbonated Water'}])
        self.assertEqual(soda['category_key'], 'soft_drinks')

        cosmetic = classify_product_category('Herbal Anti-Dandruff Shampoo', [])
        self.assertTrue(cosmetic['is_non_food'])
        self.assertIsNone(cosmetic['category_key'])

        uncertain = classify_product_category('Mystery Homemade Special Blend', [])
        self.assertFalse(uncertain['is_confident'])
        self.assertTrue(uncertain['requires_confirmation'])

    def test_per_serving_normalization_with_and_without_explicit_weight(self):
        # Explicit 30g serving should scale accurately to per-100g (factor 10/3)
        raw_with_weight = (
            'Serving Size: 30g\n'
            'Nutrition Facts Per Serving:\n'
            'Calories: 120 kcal\n'
            'Total Sugars: 9g\n'
            'Sodium: 150mg\n'
            'Protein: 3g\n'
        )
        norm_ok = normalize_scanned_product('Sweet Cereal', analysis_result={}, extracted_text=raw_with_weight)
        self.assertTrue(norm_ok['normalized_from_serving'])
        self.assertTrue(norm_ok['is_sufficient_for_scoring'])
        self.assertAlmostEqual(norm_ok['nutrients']['calories'], 400.0, delta=1.0)
        self.assertAlmostEqual(norm_ok['nutrients']['sugar'], 30.0, delta=0.2)
        self.assertAlmostEqual(norm_ok['nutrients']['sodium'], 500.0, delta=1.0)

        # Ambiguous serving ("1 pack") without explicit gram weight must NOT leak into per-100g
        raw_no_weight = (
            'Serving Size: 1 pack\n'
            'Per serving: Calories: 120 kcal\n'
            'Sugar: 9g per serve\n'
            'Sodium: 150mg per serving\n'
        )
        norm_missing = normalize_scanned_product('Sweet Cereal', analysis_result={}, extracted_text=raw_no_weight)
        self.assertFalse(norm_missing['normalized_from_serving'])
        self.assertIsNone(norm_missing['nutrients']['sugar'])
        self.assertFalse(norm_missing['is_sufficient_for_scoring'])
        self.assertIsNotNone(norm_missing['serving_note'])

    def test_sugary_cereal_recommendations_dedup_and_wrong_category_rejection(self):
        scanned_text = (
            'Nutrition Facts per 100g: Calories: 390 kcal, Total Sugars: 28g, '
            'Added Sugars: 22g, Protein: 5g, Saturated Fat: 2g, Dietary Fibre: 2g, Sodium: 480mg\n'
            'Ingredients: Corn Grits, Sugar, Salt, Barley Malt Extract'
        )
        candidates = [
            # Same product as scanned -> must be excluded
            _make_off_cereal('1001', 'Kelloggs Frosted Corn Flakes', 'Kelloggs', 28, 2, 5, 0.48, 2, 390),
            # Unrelated category leaking into response -> must be rejected
            _make_off_cereal('1002', 'Fizz Cola', 'ColaCo', 0, 0, 0, 0.01, 0, 1, categories_tags=['en:sodas']),
            # Insufficient nutrition record -> must be dropped
            {'code': '1003', 'product_name': 'Incomplete Cereal', 'categories_tags': ['en:breakfast-cereals'], 'nutriments': {'sugars_100g': 4}},
            # Healthy rolled oats (duplicated barcode) -> only 1 kept
            _make_off_cereal('2001', 'Organic Rolled Oats', 'Quaker', 1.2, 10.5, 13.0, 0.01, 1.2, 370, labels=['en:vegan']),
            _make_off_cereal('2001', 'Organic Rolled Oats Duplicate', 'Quaker', 1.2, 10.5, 13.0, 0.01, 1.2, 370),
            # Healthy multigrain flakes (near-duplicate name under same brand)
            _make_off_cereal('2002', 'High Fibre Bran Flakes', 'NaturePath', 6.5, 11.0, 9.5, 0.18, 0.6, 330, allergens=['en:gluten']),
            # Worse sugary cereal -> must NOT be recommended
            _make_off_cereal('2003', 'Ultra Candy Crunch', 'SweetCo', 38.0, 1.0, 3.5, 0.60, 5.0, 440),
        ]

        result = generate_better_alternatives(
            product_name='Frosted Corn Flakes',
            extracted_text=scanned_text,
            prefetched_products=candidates,
        )

        self.assertEqual(result['status'], 'ready')
        self.assertEqual(result['category']['category_key'], 'breakfast_cereal')
        ids = [a['barcode'] for a in result['alternatives']]
        self.assertIn('2001', ids)
        self.assertIn('2002', ids)
        self.assertNotIn('1001', ids)
        self.assertNotIn('1002', ids)
        self.assertNotIn('1003', ids)
        self.assertNotIn('2003', ids)
        self.assertEqual(ids.count('2001'), 1)

        self.assertIn('best_overall', result['categorized_picks'])
        self.assertEqual(result['categorized_picks']['best_overall']['product_id'], '2001')
        self.assertIn('lower_sugar', result['categorized_picks'])
        self.assertIn('higher_fibre', result['categorized_picks'])

    def test_soft_drink_artificial_sweetener_nuance(self):
        scanned_text = (
            'Nutrition Facts per 100ml: Calories: 44 kcal, Total Sugars: 10.8g, Added Sugars: 10.8g, Sodium: 12mg\n'
            'Ingredients: Carbonated Water, Sugar, Caramel Color, Caffeine'
        )
        candidates = [
            {
                'code': '3001',
                'product_name': 'Unsweetened Lemon Sparkling Water',
                'brands': 'PureFizz',
                'categories_tags': ['en:sparkling-waters', 'en:carbonated-drinks'],
                'nutriments': {'energy-kcal_100g': 0, 'sugars_100g': 0, 'added-sugars_100g': 0, 'sodium_100g': 0.002},
                'ingredients_text': 'Carbonated water, natural lemon flavour',
                'labels_tags': ['en:vegan'],
                'allergens_tags': [],
                'additives_tags': [],
            },
            {
                'code': '3002',
                'product_name': 'Diet Cola Zero',
                'brands': 'ColaBrand',
                'categories_tags': ['en:sodas'],
                'nutriments': {'energy-kcal_100g': 1, 'sugars_100g': 0, 'added-sugars_100g': 0, 'sodium_100g': 0.01},
                'ingredients_text': 'Carbonated water, Aspartame, Acesulfame K, Caramel color',
                'labels_tags': ['en:vegan'],
                'allergens_tags': [],
                'additives_tags': ['en:e951', 'en:e950'],
            },
        ]
        result = generate_better_alternatives(
            product_name='Regular Cola Soft Drink',
            extracted_text=scanned_text,
            prefetched_products=candidates,
        )
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(result['alternatives'][0]['barcode'], '3001')
        diet_cola = next(a for a in result['alternatives'] if a['barcode'] == '3002')
        self.assertTrue(diet_cola['contains_artificial_sweeteners'])
        self.assertTrue(any('artificial sweeteners' in w.lower() for w in diet_cola['warnings']))

    def test_strict_diet_and_allergen_filtering(self):
        scanned_text = 'Nutrition per 100g: Calories: 490 kcal, Total Sugars: 25g, Saturated Fat: 11g, Sodium: 420mg, Protein: 5g'
        candidates = [
            {
                'code': '4001',
                'product_name': 'Oat Digestive Biscuits',
                'brands': 'HealthBake',
                'categories_tags': ['en:biscuits'],
                'nutriments': {'energy-kcal_100g': 410, 'sugars_100g': 10, 'saturated-fat_100g': 2.5, 'sodium_100g': 0.2, 'fiber_100g': 7.5, 'proteins_100g': 8.0},
                'ingredients_text': 'Whole grain oats, whole wheat flour, sunflower oil',
                'allergens_tags': ['en:gluten'],
                'labels_tags': ['en:vegan'],
                'additives_tags': [],
            },
            {
                'code': '4002',
                'product_name': 'Milk Chocolate Oat Cookies',
                'brands': 'SweetCo',
                'categories_tags': ['en:cookies'],
                'nutriments': {'energy-kcal_100g': 430, 'sugars_100g': 14, 'saturated-fat_100g': 5.0, 'sodium_100g': 0.2, 'fiber_100g': 5.0, 'proteins_100g': 7.0},
                'ingredients_text': 'Oats, wheat flour, whole milk powder, cocoa butter',
                'allergens_tags': ['en:milk', 'en:gluten'],
                'labels_tags': [],  # unverified vegan!
                'additives_tags': [],
            },
        ]

        res_vegan_milk_free = generate_better_alternatives(
            product_name='Butter Cookies Biscuits',
            extracted_text=scanned_text,
            user_allergies=['milk'],
            user_diet='vegan',
            prefetched_products=candidates,
        )
        self.assertEqual([a['barcode'] for a in res_vegan_milk_free['alternatives']], ['4001'])

        res_no_gluten = generate_better_alternatives(
            product_name='Butter Cookies Biscuits',
            extracted_text=scanned_text,
            user_allergies=['gluten'],
            prefetched_products=candidates,
        )
        self.assertEqual(res_no_gluten['status'], 'no_alternatives')

    def test_api_failure_handled_gracefully(self):
        scanned_text = 'Nutrition per 100g: Calories: 520 kcal, Total Sugars: 2g, Saturated Fat: 9g, Sodium: 780mg, Protein: 6g'
        with patch.object(OpenFoodFactsClient, '_http_get_json', side_effect=RuntimeError('Connection timed out')):
            res = generate_better_alternatives(
                product_name='Classic Salted Potato Chips',
                extracted_text=scanned_text,
                refresh=True,
            )
        self.assertEqual(res['status'], 'api_error')
        self.assertIn('temporarily unreachable', res['error_message'])

    def test_comparison_matrix_builder(self):
        scanned = normalize_scanned_product(
            'Salted Chips',
            extracted_text='Nutrition per 100g: Calories: 530 kcal, Total Sugars: 2g, Saturated Fat: 10g, Total Fat: 34g, Sodium: 720mg, Protein: 6g, Dietary Fibre: 3g',
            category_info={'category_key': 'chips_snacks', 'display_name': 'Chips and Snacks', 'basis': 'per 100g'},
        )
        alt_raw = {
            'code': '5001',
            'product_name': 'Baked Lentil Crisps',
            'brands': 'CrunchLight',
            'categories_tags': ['en:salty-snacks'],
            'nutriments': {
                'energy-kcal_100g': 405,
                'sugars_100g': 2.5,
                'fat_100g': 11.0,
                'saturated-fat_100g': 1.2,
                'sodium_100g': 0.32,
                'proteins_100g': 13.0,
                'fiber_100g': 6.5,
            },
            'ingredients_text': 'Lentil flour, rice flour, sunflower oil, sea salt',
            'allergens_tags': [],
            'labels_tags': ['en:vegan'],
        }
        alt = normalize_off_product(alt_raw, 'chips_snacks')
        matrix = build_comparison_matrix(scanned, [alt])
        self.assertEqual(len(matrix['columns']), 2)
        sodium_row = next(r for r in matrix['rows'] if r['key'] == 'sodium')
        self.assertEqual(sodium_row['cells'][1]['indicator'], 'better')

    def test_healthy_product_still_receives_similar_alternatives(self):
        healthy_text = (
            'Nutrition Facts per 100g: Calories: 365 kcal, Total Sugars: 1.5g, '
            'Dietary Fibre: 10g, Protein: 13g, Saturated Fat: 1.0g, Sodium: 10mg\n'
            'Ingredients: Whole Grain Rolled Oats'
        )
        candidates = [
            _make_off_cereal('8101', 'Organic Steel Cut Oats', 'GrainMill', 1.2, 10.5, 13.5, 0.01, 1.1, 370, labels=['en:vegan']),
            _make_off_cereal('8102', 'Multigrain Muesli Unsweetened', 'PureHarvest', 3.5, 9.5, 11.5, 0.03, 1.2, 355, labels=['en:vegan']),
        ]
        result = generate_better_alternatives(
            product_name='Pure Rolled Oats Cereal',
            analysis_result={'safety_score': 95, 'has_conflict': False},
            extracted_text=healthy_text,
            prefetched_products=candidates,
        )
        self.assertEqual(result['status'], 'ready')
        self.assertTrue(result['is_scanned_healthy'])
        self.assertEqual(result['recommendation_mode'], 'healthy_comparison')
        self.assertIn('strong profile', result['mode_banner'])
        self.assertEqual(len(result['alternatives']), 2)
        self.assertIn('similar_products', result['categorized_picks'])


class TestBetterAlternativesRoutesAndCache(unittest.TestCase):
    """Route authorization, caching, JSON API, and SSR integration tests."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app('testing')
        with cls.app.app_context():
            db.create_all()
            load_all_ingredients(cls.app)

    def setUp(self):
        rec_svc._MEMORY_CACHE.clear()
        self.app = self.__class__.app
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.client = self.app.test_client()

        ProductSearchCache.query.delete()
        Scan.query.delete()
        User.query.filter(User.email.in_(['alt_owner@test.com', 'alt_other@test.com'])).delete()
        db.session.commit()

        self.owner = User(username='alt_owner', email='alt_owner@test.com')
        self.owner.set_password('Password123!')
        self.other = User(username='alt_other', email='alt_other@test.com')
        self.other.set_password('Password123!')
        db.session.add_all([self.owner, self.other])
        db.session.commit()

        self.scan = Scan(
            user_id=self.owner.id,
            product_name='Honey Frosted Corn Flakes',
            extracted_text=(
                'Ingredients: Corn, Sugar, Honey, Salt\n'
                'Nutrition Facts per 100g: Calories: 390 kcal, Total Sugars: 29g, '
                'Protein: 5g, Saturated Fat: 2g, Dietary Fibre: 2g, Sodium: 450mg'
            ),
            score=52,
            verdict='Caution',
        )
        db.session.add(self.scan)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        self.ctx.pop()

    def _login(self, username='alt_owner'):
        return self.client.post('/auth/login', data={'username': username, 'password': 'Password123!'}, follow_redirects=True)

    def test_auth_and_cross_user_access_blocked(self):
        unauth = self.client.get(f'/scan/{self.scan.id}/alternatives')
        self.assertEqual(unauth.status_code, 401)

        self._login('alt_other')
        forbidden = self.client.get(f'/scan/{self.scan.id}/alternatives')
        self.assertEqual(forbidden.status_code, 403)

    def test_alternatives_endpoints_and_persistent_db_cache(self):
        self._login('alt_owner')
        mock_payload = {
            'products': [
                _make_off_cereal('9001', 'Plain Rolled Oats', 'OatMill', 1.1, 10.0, 12.5, 0.01, 1.0, 365, labels=['en:vegan']),
                _make_off_cereal('9002', 'High Fibre Wheat Flakes', 'BranCo', 4.5, 11.5, 10.0, 0.14, 0.5, 340, allergens=['en:gluten']),
            ]
        }

        with patch.object(OpenFoodFactsClient, '_http_get_json', return_value=mock_payload) as mock_http:
            # 1. Cold call populates ProductSearchCache
            resp = self.client.get(f'/scan/{self.scan.id}/alternatives')
            self.assertEqual(resp.status_code, 200)
            data = json.loads(resp.data)
            self.assertEqual(data['status'], 'ready')
            self.assertEqual(len(data['alternatives']), 2)
            self.assertGreaterEqual(mock_http.call_count, 1)

            # Verify DB cache row was persisted
            cached_rows = ProductSearchCache.query.filter_by(category_slug='breakfast_cereal').all()
            self.assertEqual(len(cached_rows), 1)

            # Clear in-memory cache and ensure DB cache serves the next request with ZERO HTTP calls
            rec_svc._MEMORY_CACHE.clear()
            mock_http.reset_mock()
            resp_cached = self.client.get(f'/scan/{self.scan.id}/alternatives?focus=higher_fibre')
            self.assertEqual(resp_cached.status_code, 200)
            self.assertEqual(mock_http.call_count, 0)

            # 2. Side-by-side comparison endpoint
            cmp_resp = self.client.get(f'/scan/{self.scan.id}/alternatives/compare?ids=9001,9002')
            self.assertEqual(cmp_resp.status_code, 200)
            cmp_data = json.loads(cmp_resp.data)
            self.assertEqual(len(cmp_data['matrix']['columns']), 3)

            # 3. Detail endpoint
            detail_resp = self.client.get(f'/scan/{self.scan.id}/alternatives/detail/9001')
            self.assertEqual(detail_resp.status_code, 200)
            detail_data = json.loads(detail_resp.data)
            self.assertEqual(detail_data['alternative']['barcode'], '9001')

            # 4. SSR scan results page renders Better Alternatives UI cleanly from warm cache
            page_resp = self.client.get(f'/scan/{self.scan.id}/results')
            self.assertEqual(page_resp.status_code, 200)
            html = page_resp.get_data(as_text=True)
            self.assertIn('Alternative Products', html)
            self.assertIn('Compare Products Side by Side', html)
            self.assertIn('Plain Rolled Oats', html)

    def test_health_score_gauge_and_alternative_products_always_visible_across_scores(self):
        self._login('alt_owner')
        for score_val, ingredients_list in [
            (95, [{'matched_name': 'Oats', 'raw_token': 'Oats', 'safety_rating': 'Safe', 'safety_level': 'Safe', 'is_unrecognized': False, 'recognition_status': 'Recognized'}]),
            (80, [{'matched_name': 'Wheat Flour', 'raw_token': 'Wheat Flour', 'safety_rating': 'Safe', 'safety_level': 'Safe', 'is_unrecognized': False, 'recognition_status': 'Recognized'}]),
            (50, [{'matched_name': 'Sugar', 'raw_token': 'Sugar', 'safety_rating': 'Caution', 'safety_level': 'Caution', 'is_unrecognized': False, 'recognition_status': 'Recognized'}]),
            (25, [{'matched_name': 'Tartrazine', 'raw_token': 'Tartrazine', 'safety_rating': 'Harmful', 'safety_level': 'Harmful', 'is_unrecognized': False, 'recognition_status': 'Recognized'}]),
        ]:
            s = Scan(
                user_id=self.owner.id,
                product_name=f'Test Cereal {score_val}',
                extracted_text='Ingredients: Oats, Sugar',
                score=score_val,
                verdict='Clean & Safe' if score_val >= 80 else 'Moderate Caution',
                detected_ingredients=ingredients_list,
            )
            db.session.add(s)
            db.session.commit()

            resp = self.client.get(f'/scan/{s.id}/results')
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn('health-score-layout', html)
            self.assertIn('score-gauge-container', html)
            self.assertIn(f'<span class="score-gauge-value">{score_val}</span>', html)
            self.assertIn('<span class="score-gauge-denom">/100</span>', html)
            self.assertIn('id="betterAlternativesSection"', html)
            self.assertIn('Alternative Products', html)

        # Score unavailable case still shows balanced layout and Alternative Products section
        s_unavail = Scan(
            user_id=self.owner.id,
            product_name='Mystery Breakfast Cereal',
            extracted_text='Ingredients: MysteryPowderXYZ999',
            score=95,
            verdict='Clean & Safe',
            detected_ingredients=[{'raw_token': 'MysteryPowderXYZ999', 'is_unrecognized': True, 'recognition_status': 'Unidentified'}],
        )
        db.session.add(s_unavail)
        db.session.commit()
        resp_u = self.client.get(f'/scan/{s_unavail.id}/results')
        self.assertEqual(resp_u.status_code, 200)
        html_u = resp_u.get_data(as_text=True)
        self.assertIn('Score unavailable', html_u)
        self.assertIn('health-score-layout', html_u)
        self.assertIn('Alternative Products', html_u)

    def test_search_alicious_list_fields_and_multi_strategy_fallback(self):
        # 1. Search-a-licious hits often have brands/categories/allergens as lists
        raw_list_prod = {
            'code': '777001',
            'product_name': 'Organic Rolled Oats',
            'brands': ['Nature Grain', 'GrainCo'],
            'categories': ['Breakfast cereals', 'Oats'],
            'nutriments': {
                'energy-kcal_100g': 370,
                'sugars_100g': 1.2,
                'fat_100g': 6.5,
                'saturated-fat_100g': 1.1,
                'sodium_100g': 0.01,
                'proteins_100g': 13.0,
                'fiber_100g': 10.0,
            },
            'ingredients_text': '100% Wholegrain Rolled Oats',
            'allergens': ['en:gluten'],
            'labels_tags': ['en:vegan'],
        }
        cand = normalize_off_product(raw_list_prod, 'breakfast_cereal')
        self.assertIsNotNone(cand)
        self.assertEqual(cand['brand'], 'Nature Grain')
        self.assertIn('Gluten', cand['allergens'])

        # 2. Multi-strategy fallback: OFF v2 search fails (503) -> Search-a-licious + Product v2 succeeds
        def mock_http(url, timeout=6.0, retries=1):
            if 'world.openfoodfacts.org/api/v2/search' in url:
                raise RuntimeError('HTTP 503: Service Temporarily Unavailable')
            if 'search.openfoodfacts.org/search' in url:
                return {'hits': [{'code': '777001', 'product_name': 'Organic Rolled Oats'}]}
            if 'world.openfoodfacts.org/api/v2/product/777001.json' in url:
                return {'status': 1, 'product': raw_list_prod}
            return {}

        off_client = OpenFoodFactsClient()
        with patch.object(off_client, '_http_get_json', side_effect=mock_http):
            prods, err = off_client.search_category_products('breakfast_cereal', product_name='Oats', refresh=True)
        self.assertIsNone(err)
        self.assertGreaterEqual(len(prods), 1)
        self.assertEqual(prods[0]['code'], '777001')

        # 3. USDA FoodData Central fallback when both OFF search endpoints return empty/fail
        def mock_usda_only(url, timeout=6.0, retries=1):
            if 'api.nal.usda.gov/fdc/v1/foods/search' in url:
                return {
                    'foods': [{
                        'fdcId': 998877,
                        'description': 'Steel Cut Oats',
                        'brandOwner': 'USDA Mill',
                        'foodCategory': 'Breakfast Cereals',
                        'ingredients': 'Whole grain oats',
                        'foodNutrients': [
                            {'nutrientName': 'Energy', 'unitName': 'KCAL', 'value': 375},
                            {'nutrientName': 'Total Sugars', 'unitName': 'G', 'value': 1.0},
                            {'nutrientName': 'Protein', 'unitName': 'G', 'value': 12.5},
                            {'nutrientName': 'Fiber, total dietary', 'unitName': 'G', 'value': 9.8},
                            {'nutrientName': 'Sodium, Na', 'unitName': 'MG', 'value': 5.0},
                            {'nutrientName': 'Fatty acids, total saturated', 'unitName': 'G', 'value': 1.0},
                        ],
                    }]
                }
            raise RuntimeError('OFF unavailable')

        with patch.object(off_client, '_http_get_json', side_effect=mock_usda_only):
            usda_prods, usda_err = off_client.search_category_products('breakfast_cereal', refresh=True)
        self.assertIsNone(usda_err)
        self.assertGreaterEqual(len(usda_prods), 1)
        self.assertEqual(usda_prods[0]['_source_name'], 'USDA FoodData Central')

    def test_stale_cache_fallback_and_diagnostic_statuses(self):
        from datetime import datetime, timedelta, timezone
        off_client = OpenFoodFactsClient()
        expired_entry = ProductSearchCache(
            cache_key=off_client._build_cache_key('chips_snacks'),
            category_slug='chips_snacks',
            products=[{
                'code': '3331',
                'product_name': 'Baked Chickpea Puffs',
                'brands': 'GoodCrisp',
                'categories_tags': ['en:salty-snacks'],
                'nutriments': {'energy-kcal_100g': 410, 'sugars_100g': 2.0, 'fat_100g': 10.0, 'saturated-fat_100g': 1.0, 'sodium_100g': 0.3, 'proteins_100g': 14.0, 'fiber_100g': 6.0},
                'ingredients_text': 'Chickpea flour, sunflower oil, sea salt',
                'labels_tags': ['en:vegan'],
                'allergens_tags': [],
            }],
            expires_at=datetime.now(timezone.utc) - timedelta(hours=2),
        )
        db.session.add(expired_entry)
        db.session.commit()

        with patch.object(off_client, '_http_get_json', side_effect=RuntimeError('Connection timed out')):
            prods, err = off_client.search_category_products('chips_snacks', refresh=True)
        self.assertIsNone(err)
        self.assertEqual(len(prods), 1)
        self.assertEqual(prods[0]['code'], '3331')

        # Diagnostic notices: insufficient nutrition & current filters
        no_nutr_res = generate_better_alternatives(
            product_name='Honey Oat Cereal',
            extracted_text='Ingredients: Oats, Honey',
            prefetched_products=[{'code': '11', 'product_name': 'Empty Cereal', 'nutriments': {}}],
        )
        self.assertEqual(no_nutr_res['status'], 'no_alternatives')
        self.assertIn('sufficient nutritional data', no_nutr_res['notice'].lower())

        cereal_cand = _make_off_cereal('12', 'Dairy Milk Crunch', 'SweetCo', 12.0, 4.0, 7.0, 0.2, 2.0, 390, allergens=['en:milk'], labels=[])
        filtered_res = generate_better_alternatives(
            product_name='Honey Oat Cereal',
            extracted_text='Ingredients: Oats, Sugar',
            prefetched_products=[cereal_cand],
            filter_options={'exclude_allergens': ['milk']},
        )
        self.assertEqual(filtered_res['status'], 'no_alternatives')
        self.assertIn('current filters', filtered_res['notice'].lower())

    def test_adaptive_nutr_warn_stack_fills_left_empty_space(self):
        self._login('alt_owner')
        # Product with NO nutrition facts (short left column) and multiple warnings/allergens (tall right column)
        s = Scan(
            user_id=self.owner.id,
            product_name='Artificially Coloured Candy',
            extracted_text='Ingredients: Sugar, Glucose Syrup, Tartrazine, Allura Red, Sodium Benzoate, Milk Solids',
            score=28,
            verdict='High Risk',
            detected_ingredients=[
                {'matched_name': 'Sugar', 'raw_token': 'Sugar', 'safety_rating': 'Caution', 'safety_level': 'Caution', 'is_unrecognized': False, 'recognition_status': 'Recognized'},
                {'matched_name': 'Tartrazine', 'raw_token': 'Tartrazine', 'safety_rating': 'Harmful', 'safety_level': 'Harmful', 'is_unrecognized': False, 'recognition_status': 'Recognized'},
                {'matched_name': 'Allura Red', 'raw_token': 'Allura Red', 'safety_rating': 'Harmful', 'safety_level': 'Harmful', 'is_unrecognized': False, 'recognition_status': 'Recognized'},
                {'matched_name': 'Sodium Benzoate', 'raw_token': 'Sodium Benzoate', 'safety_rating': 'Caution', 'safety_level': 'Caution', 'is_unrecognized': False, 'recognition_status': 'Recognized'},
                {'matched_name': 'Milk Solids', 'raw_token': 'Milk Solids', 'safety_rating': 'Safe', 'safety_level': 'Safe', 'is_unrecognized': False, 'recognition_status': 'Recognized'},
            ],
        )
        db.session.add(s)
        db.session.commit()
        resp = self.client.get(f'/scan/{s.id}/results')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('nutr-warn-stack', html)
        self.assertIn('Can I consume or use this product regularly?', html)
        # Ensure it was placed inside the stacked column rather than duplicated
        self.assertEqual(html.count('Can I consume or use this product regularly?'), 1)


if __name__ == '__main__':
    unittest.main()
