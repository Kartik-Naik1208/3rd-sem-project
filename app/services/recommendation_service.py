"""Intelligent real-data product recommendation and nutritional comparison service.

Identifies packaged food categories, fetches real alternatives from Open Food
Facts with caching and deduplication, normalizes nutrition strictly to
per-100g/100ml values, applies configurable category-specific scoring rules,
and generates explainable comparisons and side-by-side comparison matrices.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from rapidfuzz import fuzz

from app.services.analyzer_service import extract_nutrition_facts

logger = logging.getLogger(__name__)

OFF_SEARCH_URL = 'https://world.openfoodfacts.org/api/v2/search'
OFF_SEARCH_ALICIOUS_URL = 'https://search.openfoodfacts.org/search'
OFF_PRODUCT_V2_URL = 'https://world.openfoodfacts.org/api/v2/product/{code}.json'
USDA_FDC_SEARCH_URL = 'https://api.nal.usda.gov/fdc/v1/foods/search'
OFF_USER_AGENT = 'IngredientIQ/2.0 (https://ingredientiq-cymt.onrender.com)'
DEFAULT_TIMEOUT_SECONDS = 5.0
MEMORY_CACHE_TTL_SECONDS = 900  # 15 minutes
DB_CACHE_TTL_HOURS = 6

# Standard packaged food categories supported for real-data matching & scoring
CATEGORY_CATALOG = {
    'breakfast_cereal': {
        'display_name': 'Breakfast Cereal',
        'basis': 'per 100g',
        'name_keywords': [
            'corn flakes', 'cornflakes', 'breakfast cereal', 'cereal', 'muesli',
            'granola', 'oatmeal', 'rolled oats', 'steel cut oats', 'oats',
            'bran flakes', 'wheat flakes', 'chocos', 'puffed rice', 'porridge',
        ],
        'ingredient_keywords': ['rolled oats', 'whole grain oats', 'corn grits', 'wheat flakes', 'malted barley'],
        'off_tags': ['en:breakfast-cereals', 'en:cereals-and-their-products', 'en:mueslis', 'en:oat-flakes'],
        'off_search_terms': ['breakfast cereals', 'oats muesli granola'],
        'excluded_off_tags': ['en:sodas', 'en:sweetened-beverages', 'en:instant-noodles', 'en:shampoos'],
    },
    'biscuits_cookies': {
        'display_name': 'Biscuits and Cookies',
        'basis': 'per 100g',
        'name_keywords': [
            'biscuit', 'biscuits', 'cookie', 'cookies', 'cracker', 'crackers',
            'rusk', 'wafer', 'wafers', 'digestive', 'marie', 'shortbread',
            'oreo', 'bourbon', 'parle', 'good day',
        ],
        'ingredient_keywords': ['refined wheat flour', 'maida', 'raising agent', 'ammonium bicarbonate'],
        'off_tags': ['en:biscuits-and-cakes', 'en:biscuits', 'en:cookies', 'en:crackers'],
        'off_search_terms': ['biscuits cookies', 'digestive oat biscuits'],
        'excluded_off_tags': ['en:sodas', 'en:yogurts', 'en:instant-noodles'],
    },
    'chips_snacks': {
        'display_name': 'Chips and Snacks',
        'basis': 'per 100g',
        'name_keywords': [
            'potato chips', 'chips', 'crisps', 'tortilla', 'nachos', 'namkeen',
            'bhujia', 'mixture', 'popcorn', 'pretzel', 'cheese balls', 'puffs',
            'kurkure', 'lays', 'extruded snack', 'roasted makhana', 'fox nuts',
        ],
        'ingredient_keywords': ['potato', 'palmolein', 'edible vegetable oil', 'spices and condiments'],
        'off_tags': ['en:salty-snacks', 'en:chips-and-fries', 'en:crisps', 'en:appetizers'],
        'off_search_terms': ['salty snacks chips crisps', 'roasted snacks popcorn makhana'],
        'excluded_off_tags': ['en:sodas', 'en:fruit-juices', 'en:yogurts'],
    },
    'instant_noodles': {
        'display_name': 'Instant Noodles',
        'basis': 'per 100g',
        'name_keywords': [
            'instant noodles', 'instant noodle', 'ramen', 'maggi', 'cup noodles',
            'masala noodles', 'hakka noodles', 'yippee', 'top ramen', 'noodles',
        ],
        'ingredient_keywords': ['tastemaker', 'noodle cake', 'disodium guanylate', 'disodium inosinate'],
        'off_tags': ['en:instant-noodles', 'en:noodles'],
        'off_search_terms': ['instant noodles', 'whole wheat noodles'],
        'excluded_off_tags': ['en:sodas', 'en:chocolates', 'en:yogurts'],
    },
    'chocolate': {
        'display_name': 'Chocolate',
        'basis': 'per 100g',
        'name_keywords': [
            'dark chocolate', 'milk chocolate', 'chocolate bar', 'chocolate',
            'cocoa bar', 'truffle', 'praline', 'dairy milk', 'kitkat',
        ],
        'ingredient_keywords': ['cocoa butter', 'cocoa solids', 'cocoa mass'],
        'off_tags': ['en:chocolates', 'en:chocolate-bars', 'en:dark-chocolates', 'en:milk-chocolates'],
        'off_search_terms': ['dark chocolate', 'chocolates'],
        'excluded_off_tags': ['en:sodas', 'en:instant-noodles', 'en:salty-snacks'],
    },
    'bread': {
        'display_name': 'Bread',
        'basis': 'per 100g',
        'name_keywords': [
            'whole wheat bread', 'multigrain bread', 'brown bread', 'white bread',
            'sandwich bread', 'sourdough', 'baguette', 'bread', 'loaf', 'pav', 'bun',
        ],
        'ingredient_keywords': ['baker yeast', 'yeast', 'calcium propionate', 'bread improver'],
        'off_tags': ['en:breads', 'en:sliced-breads', 'en:wholemeal-breads'],
        'off_search_terms': ['whole wheat bread', 'breads'],
        'excluded_off_tags': ['en:sodas', 'en:chocolates', 'en:yogurts'],
    },
    'soft_drinks': {
        'display_name': 'Soft Drinks',
        'basis': 'per 100ml',
        'name_keywords': [
            'soft drink', 'carbonated drink', 'carbonated beverage', 'soda',
            'cola', 'pepsi', 'coca cola', 'sprite', 'fanta', 'thums up',
            'sparkling water', 'tonic water', 'energy drink', 'fizzy drink',
        ],
        'ingredient_keywords': ['carbonated water', 'phosphoric acid', 'caramel color', 'acesulfame'],
        'off_tags': ['en:sodas', 'en:carbonated-drinks', 'en:sweetened-beverages', 'en:sparkling-waters'],
        'off_search_terms': ['carbonated drinks', 'sparkling water unsweetened'],
        'excluded_off_tags': ['en:biscuits', 'en:chips-and-fries', 'en:breads'],
    },
    'fruit_juices': {
        'display_name': 'Fruit Juices',
        'basis': 'per 100ml',
        'name_keywords': [
            'fruit juice', 'apple juice', 'orange juice', 'mango juice',
            'mixed fruit juice', 'pineapple juice', 'pomegranate juice',
            '100% juice', 'fruit nectar', 'juice drink', 'juice',
        ],
        'ingredient_keywords': ['fruit concentrate', 'reconstituted juice', 'ascorbic acid'],
        'off_tags': ['en:fruit-juices', 'en:fruit-and-vegetable-juices', 'en:juices-and-nectars'],
        'off_search_terms': ['fruit juices 100%', 'fruit juices'],
        'excluded_off_tags': ['en:biscuits', 'en:breads', 'en:instant-noodles'],
    },
    'yogurt': {
        'display_name': 'Yogurt',
        'basis': 'per 100g',
        'name_keywords': [
            'greek yogurt', 'plain yogurt', 'flavored yogurt', 'flavoured yogurt',
            'yogurt', 'yoghurt', 'dahi', 'curd', 'probiotic curd', 'skyr',
        ],
        'ingredient_keywords': ['live cultures', 'lactobacillus', 'streptococcus thermophilus'],
        'off_tags': ['en:yogurts', 'en:greek-style-yogurts', 'en:fermented-milk-products'],
        'off_search_terms': ['plain greek yogurt', 'yogurts'],
        'excluded_off_tags': ['en:sodas', 'en:chocolates', 'en:instant-noodles'],
    },
    'dairy_products': {
        'display_name': 'Dairy Products',
        'basis': 'per 100g',
        'name_keywords': [
            'toned milk', 'full cream milk', 'skim milk', 'milk', 'paneer',
            'cheddar cheese', 'mozzarella', 'cheese spread', 'cheese slice',
            'salted butter', 'table butter', 'ghee', 'dairy', 'buttermilk', 'lassi',
        ],
        'ingredient_keywords': ['milk solids', 'milk fat', 'microbial rennet', 'vitamin a', 'vitamin d'],
        'off_tags': ['en:dairies', 'en:milks', 'en:cheeses', 'en:fermented-dairy-desserts'],
        'off_search_terms': ['dairies milk cheese', 'low fat dairy'],
        'excluded_off_tags': ['en:peanut-butters', 'en:sodas', 'en:instant-noodles'],
    },
    'protein_bars': {
        'display_name': 'Protein Bars',
        'basis': 'per 100g',
        'name_keywords': [
            'protein bar', 'energy bar', 'nutrition bar', 'granola bar',
            'cereal bar', 'whey bar', 'fitness bar',
        ],
        'ingredient_keywords': ['whey protein isolate', 'soy protein isolate', 'chicory root fibre'],
        'off_tags': ['en:protein-bars', 'en:cereal-bars', 'en:bars'],
        'off_search_terms': ['protein bars', 'cereal bars'],
        'excluded_off_tags': ['en:sodas', 'en:fruit-juices', 'en:sauces'],
    },
    'peanut_butter': {
        'display_name': 'Peanut Butter',
        'basis': 'per 100g',
        'name_keywords': [
            'peanut butter', 'almond butter', 'nut butter', 'creamy peanut butter',
            'crunchy peanut butter', 'unsweetened peanut butter',
        ],
        'ingredient_keywords': ['roasted peanuts', 'hydrogenated vegetable oil'],
        'off_tags': ['en:peanut-butters', 'en:nut-butters', 'en:legume-butters'],
        'off_search_terms': ['unsweetened peanut butter', 'peanut butters'],
        'excluded_off_tags': ['en:dairies', 'en:sodas', 'en:instant-noodles'],
    },
    'sauces': {
        'display_name': 'Sauces',
        'basis': 'per 100g',
        'name_keywords': [
            'tomato ketchup', 'ketchup', 'pasta sauce', 'soy sauce', 'chili sauce',
            'chilli sauce', 'hot sauce', 'schezwan', 'mayonnaise', 'mustard sauce',
            'bbq sauce', 'barbecue sauce', 'pizza sauce', 'sauce', 'condiment',
        ],
        'ingredient_keywords': ['tomato paste', 'xanthan gum', 'acetic acid', 'sodium benzoate'],
        'off_tags': ['en:sauces', 'en:tomato-sauces', 'en:ketchup', 'en:condiments'],
        'off_search_terms': ['tomato sauces ketchup', 'sauces'],
        'excluded_off_tags': ['en:chocolates', 'en:breakfast-cereals', 'en:yogurts'],
    },
    'frozen_foods': {
        'display_name': 'Frozen Foods',
        'basis': 'per 100g',
        'name_keywords': [
            'frozen peas', 'frozen fries', 'french fries', 'frozen nuggets',
            'chicken nuggets', 'veg nuggets', 'frozen pizza', 'frozen paratha',
            'frozen veggies', 'frozen food', 'ice cream',
        ],
        'ingredient_keywords': ['frozen', 'individually quick frozen'],
        'off_tags': ['en:frozen-foods', 'en:frozen-meals', 'en:frozen-vegetables'],
        'off_search_terms': ['frozen foods', 'frozen vegetables'],
        'excluded_off_tags': ['en:sodas', 'en:peanut-butters'],
    },
    'packaged_meals': {
        'display_name': 'Packaged Meals',
        'basis': 'per 100g',
        'name_keywords': [
            'ready to eat', 'packaged meal', 'ready meal', 'cup rice', 'biryani pack',
            'instant upma', 'instant poha', 'instant soup', 'meal kit', 'mac and cheese',
            'pasta meal', 'khichdi mix',
        ],
        'ingredient_keywords': ['dehydrated vegetables', 'maltodextrin', 'hydrolysed vegetable protein'],
        'off_tags': ['en:meals', 'en:prepared-meals', 'en:soups'],
        'off_search_terms': ['prepared meals', 'ready meals'],
        'excluded_off_tags': ['en:sodas', 'en:chocolates', 'en:peanut-butters'],
    },
}

NON_FOOD_KEYWORDS = (
    'shampoo', 'conditioner', 'body wash', 'face wash', 'cleanser', 'lotion',
    'moisturizer', 'sunscreen', 'soap', 'toothpaste', 'mouthwash', 'cosmetic',
    'serum', 'deodorant', 'perfume', 'hair oil',
)

# Configurable category-specific scoring rules (per 100g / 100ml).
# Each rule specifies weights across metrics plus benchmark ceilings/floors.
# For lower_better metrics: score = 100 at `ideal`, 0 at `poor`.
# For higher_better metrics: score = 0 at `poor`, 100 at `ideal`.
CATEGORY_SCORING_RULES = {
    'breakfast_cereal': {
        'weights': {'sugar': 30, 'added_sugar': 10, 'fibre': 22, 'protein': 15, 'sodium': 13, 'saturated_fat': 10},
        'bounds': {
            'sugar': ('lower', 5.0, 32.0),
            'added_sugar': ('lower', 0.0, 22.0),
            'fibre': ('higher', 1.5, 10.0),
            'protein': ('higher', 4.0, 14.0),
            'sodium': ('lower', 50.0, 550.0),
            'saturated_fat': ('lower', 0.5, 8.0),
        },
        'sweetener_penalty': 10,
    },
    'biscuits_cookies': {
        'weights': {'sugar': 28, 'saturated_fat': 24, 'calories': 14, 'sodium': 14, 'fibre': 12, 'protein': 8},
        'bounds': {
            'sugar': ('lower', 8.0, 35.0),
            'saturated_fat': ('lower', 2.0, 15.0),
            'calories': ('lower', 350.0, 540.0),
            'sodium': ('lower', 120.0, 550.0),
            'fibre': ('higher', 1.5, 9.0),
            'protein': ('higher', 4.0, 12.0),
        },
        'sweetener_penalty': 10,
    },
    'chips_snacks': {
        'weights': {'sodium': 32, 'saturated_fat': 22, 'total_fat': 16, 'calories': 16, 'fibre': 8, 'protein': 6},
        'bounds': {
            'sodium': ('lower', 150.0, 850.0),
            'saturated_fat': ('lower', 1.5, 14.0),
            'total_fat': ('lower', 5.0, 38.0),
            'calories': ('lower', 340.0, 560.0),
            'fibre': ('higher', 2.0, 9.0),
            'protein': ('higher', 4.0, 14.0),
        },
        'sweetener_penalty': 8,
    },
    'instant_noodles': {
        'weights': {'sodium': 36, 'saturated_fat': 22, 'calories': 14, 'protein': 14, 'fibre': 10, 'sugar': 4},
        'bounds': {
            'sodium': ('lower', 250.0, 1300.0),
            'saturated_fat': ('lower', 1.5, 12.0),
            'calories': ('lower', 300.0, 480.0),
            'protein': ('higher', 6.0, 14.0),
            'fibre': ('higher', 2.0, 9.0),
            'sugar': ('lower', 1.0, 8.0),
        },
        'sweetener_penalty': 8,
    },
    'chocolate': {
        'weights': {'sugar': 36, 'saturated_fat': 22, 'fibre': 18, 'protein': 14, 'calories': 10},
        'bounds': {
            'sugar': ('lower', 10.0, 55.0),
            'saturated_fat': ('lower', 8.0, 28.0),
            'fibre': ('higher', 2.0, 12.0),
            'protein': ('higher', 4.0, 12.0),
            'calories': ('lower', 450.0, 600.0),
        },
        'sweetener_penalty': 10,
    },
    'bread': {
        'weights': {'sodium': 28, 'fibre': 28, 'sugar': 18, 'protein': 18, 'saturated_fat': 8},
        'bounds': {
            'sodium': ('lower', 220.0, 650.0),
            'fibre': ('higher', 2.0, 8.5),
            'sugar': ('lower', 1.5, 8.0),
            'protein': ('higher', 6.0, 13.0),
            'saturated_fat': ('lower', 0.3, 4.0),
        },
        'sweetener_penalty': 8,
    },
    'soft_drinks': {
        'weights': {'sugar': 52, 'calories': 28, 'added_sugar': 12, 'sodium': 8},
        'bounds': {
            'sugar': ('lower', 0.5, 12.0),
            'calories': ('lower', 5.0, 50.0),
            'added_sugar': ('lower', 0.0, 11.0),
            'sodium': ('lower', 5.0, 60.0),
        },
        # Artificial sweeteners in soft drinks receive explicit penalty and nuance note
        'sweetener_penalty': 18,
    },
    'fruit_juices': {
        'weights': {'sugar': 42, 'calories': 24, 'added_sugar': 18, 'fibre': 10, 'sodium': 6},
        'bounds': {
            'sugar': ('lower', 4.0, 14.0),
            'calories': ('lower', 18.0, 60.0),
            'added_sugar': ('lower', 0.0, 8.0),
            'fibre': ('higher', 0.2, 2.5),
            'sodium': ('lower', 5.0, 60.0),
        },
        'sweetener_penalty': 16,
    },
    'yogurt': {
        'weights': {'sugar': 32, 'protein': 30, 'saturated_fat': 20, 'calories': 10, 'sodium': 8},
        'bounds': {
            'sugar': ('lower', 3.0, 16.0),
            'protein': ('higher', 3.0, 11.0),
            'saturated_fat': ('lower', 0.5, 6.0),
            'calories': ('lower', 50.0, 140.0),
            'sodium': ('lower', 35.0, 130.0),
        },
        'sweetener_penalty': 14,
    },
    'dairy_products': {
        'weights': {'saturated_fat': 30, 'protein': 26, 'sodium': 20, 'sugar': 14, 'calories': 10},
        'bounds': {
            'saturated_fat': ('lower', 1.0, 18.0),
            'protein': ('higher', 3.0, 22.0),
            'sodium': ('lower', 40.0, 750.0),
            'sugar': ('lower', 2.0, 12.0),
            'calories': ('lower', 45.0, 360.0),
        },
        'sweetener_penalty': 10,
    },
    'protein_bars': {
        'weights': {'protein': 34, 'sugar': 30, 'fibre': 18, 'saturated_fat': 12, 'sodium': 6},
        'bounds': {
            'protein': ('higher', 10.0, 35.0),
            'sugar': ('lower', 3.0, 28.0),
            'fibre': ('higher', 2.0, 12.0),
            'saturated_fat': ('lower', 1.5, 10.0),
            'sodium': ('lower', 80.0, 420.0),
        },
        'sweetener_penalty': 10,
    },
    'peanut_butter': {
        'weights': {'sugar': 30, 'sodium': 26, 'saturated_fat': 18, 'protein': 16, 'fibre': 10},
        'bounds': {
            'sugar': ('lower', 2.0, 14.0),
            'sodium': ('lower', 15.0, 450.0),
            'saturated_fat': ('lower', 6.0, 15.0),
            'protein': ('higher', 20.0, 30.0),
            'fibre': ('higher', 5.0, 10.0),
        },
        'sweetener_penalty': 12,
    },
    'sauces': {
        'weights': {'sodium': 38, 'sugar': 32, 'saturated_fat': 15, 'calories': 15},
        'bounds': {
            'sodium': ('lower', 180.0, 1200.0),
            'sugar': ('lower', 3.0, 26.0),
            'saturated_fat': ('lower', 0.2, 6.0),
            'calories': ('lower', 45.0, 260.0),
        },
        'sweetener_penalty': 12,
    },
    'frozen_foods': {
        'weights': {'sodium': 32, 'saturated_fat': 24, 'calories': 16, 'protein': 14, 'fibre': 10, 'sugar': 4},
        'bounds': {
            'sodium': ('lower', 120.0, 650.0),
            'saturated_fat': ('lower', 0.8, 9.0),
            'calories': ('lower', 70.0, 320.0),
            'protein': ('higher', 3.0, 16.0),
            'fibre': ('higher', 1.5, 7.0),
            'sugar': ('lower', 1.0, 10.0),
        },
        'sweetener_penalty': 8,
    },
    'packaged_meals': {
        'weights': {'sodium': 34, 'saturated_fat': 22, 'calories': 16, 'protein': 14, 'fibre': 10, 'sugar': 4},
        'bounds': {
            'sodium': ('lower', 180.0, 750.0),
            'saturated_fat': ('lower', 1.0, 10.0),
            'calories': ('lower', 90.0, 340.0),
            'protein': ('higher', 4.0, 16.0),
            'fibre': ('higher', 1.5, 7.0),
            'sugar': ('lower', 1.0, 10.0),
        },
        'sweetener_penalty': 8,
    },
}

DEFAULT_SCORING_RULE = CATEGORY_SCORING_RULES['packaged_meals']

ARTIFICIAL_SWEETENERS = (
    'aspartame', 'acesulfame', 'sucralose', 'saccharin', 'cyclamate',
    'neotame', 'advantame', 'e950', 'e951', 'e952', 'e954', 'e955', 'e961',
)

SYNTHETIC_DYES = (
    'tartrazine', 'sunset yellow', 'allura red', 'ponceau', 'carmoisine',
    'brilliant blue', 'quinolone yellow', 'e102', 'e104', 'e110', 'e122',
    'e124', 'e129', 'e133',
)

CONCERN_INGREDIENTS = (
    'hydrogenated', 'partially hydrogenated', 'palm oil', 'palmolein',
    'high fructose corn syrup', 'invert sugar', 'monosodium glutamate',
    'sodium nitrite', 'sodium benzoate', 'potassium bromate',
)

ALLERGEN_SYNONYMS = {
    'milk': ('milk', 'dairy', 'lactose', 'whey', 'casein', 'butter', 'cream', 'cheese', 'milk solids'),
    'gluten': ('gluten', 'wheat', 'barley', 'rye', 'maida', 'semolina', 'spelt'),
    'peanuts': ('peanut', 'peanuts', 'groundnut', 'groundnuts'),
    'nuts': ('almond', 'cashew', 'walnut', 'hazelnut', 'pistachio', 'pecan', 'tree nut'),
    'soy': ('soy', 'soya', 'soybean', 'soy lecithin'),
    'eggs': ('egg', 'eggs', 'albumen'),
    'sesame': ('sesame', 'tahini'),
    'fish': ('fish', 'anchovy', 'salmon', 'tuna'),
    'shellfish': ('shrimp', 'prawn', 'crab', 'lobster', 'crustacean', 'mollusc'),
    'sulfites': ('sulfite', 'sulphite', 'metabisulfite', 'metabisulphite'),
}

OFF_ALLERGEN_LABELS = {
    'en:milk': 'Milk',
    'en:gluten': 'Gluten',
    'en:wheat': 'Gluten (Wheat)',
    'en:peanuts': 'Peanuts',
    'en:nuts': 'Tree Nuts',
    'en:soybeans': 'Soy',
    'en:eggs': 'Eggs',
    'en:sesame-seeds': 'Sesame',
    'en:fish': 'Fish',
    'en:crustaceans': 'Shellfish',
    'en:sulphur-dioxide-and-sulphites': 'Sulfites',
    'en:mustard': 'Mustard',
}

# In-memory short-lived TTL cache keyed by cache_key -> (timestamp, list_of_products)
_MEMORY_CACHE: dict[str, tuple[float, list[dict]]] = {}


def get_category_options() -> list[dict]:
    """Return user-selectable list of supported packaged food categories."""
    return [
        {'key': key, 'label': meta['display_name'], 'basis': meta['basis']}
        for key, meta in CATEGORY_CATALOG.items()
    ]


def _normalize_text(value: str | None) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9\s]', ' ', (value or '').lower())).strip()


def classify_product_category(
    product_name: str | None,
    detected_list: list | None = None,
    extracted_text: str | None = None,
    category_override: str | None = None,
) -> dict:
    """Identify the scanned packaged food category and confidence score.

    Returns a dictionary containing category_key, display_name, confidence,
    is_confident, requires_confirmation, is_non_food, off_tags, and reason.
    """
    if category_override and category_override in CATEGORY_CATALOG:
        meta = CATEGORY_CATALOG[category_override]
        return {
            'category_key': category_override,
            'display_name': meta['display_name'],
            'basis': meta['basis'],
            'confidence': 1.0,
            'is_confident': True,
            'requires_confirmation': False,
            'is_non_food': False,
            'off_tags': list(meta['off_tags']),
            'reason': f"User selected category: {meta['display_name']}.",
        }

    name_norm = _normalize_text(product_name)
    detected_text = ' '.join(
        _normalize_text(item.get('matched_name') or item.get('raw_token') or '')
        for item in (detected_list or [])
    )
    ocr_norm = _normalize_text(extracted_text)[:1200]
    combined = f"{name_norm} {detected_text} {ocr_norm}".strip()

    if any(kw in name_norm for kw in NON_FOOD_KEYWORDS) or any(
        kw in detected_text for kw in ('sodium laureth sulfate', 'cocamidopropyl betaine', 'dimethicone')
    ):
        return {
            'category_key': None,
            'display_name': 'Personal Care / Non-Food',
            'basis': 'unavailable',
            'confidence': 0.9,
            'is_confident': False,
            'requires_confirmation': False,
            'is_non_food': True,
            'off_tags': [],
            'reason': 'This item appears to be a personal care or non-food product; food alternatives do not apply.',
        }

    scores: list[tuple[float, str, list[str]]] = []
    for key, meta in CATEGORY_CATALOG.items():
        score = 0.0
        matched_terms = []
        for kw in meta['name_keywords']:
            kw_norm = _normalize_text(kw)
            if not kw_norm:
                continue
            pattern = rf'\b{re.escape(kw_norm)}\b'
            weight_boost = 1.4 if ' ' in kw_norm else 1.0
            if re.search(pattern, name_norm):
                score += 4.0 * weight_boost
                matched_terms.append(kw)
            elif re.search(pattern, ocr_norm):
                score += 1.6 * weight_boost
                matched_terms.append(kw)
        for kw in meta['ingredient_keywords']:
            kw_norm = _normalize_text(kw)
            if kw_norm and kw_norm in combined:
                score += 1.5
                matched_terms.append(kw)
        if score > 0:
            scores.append((score, key, matched_terms))

    if not scores:
        return {
            'category_key': None,
            'display_name': 'Uncertain Category',
            'basis': 'per 100g',
            'confidence': 0.0,
            'is_confident': False,
            'requires_confirmation': True,
            'is_non_food': False,
            'off_tags': [],
            'reason': 'Could not confidently determine the food category from the product name or label. Please select a category below.',
        }

    scores.sort(reverse=True, key=lambda row: row[0])
    top_score, top_key, top_terms = scores[0]
    second_score = scores[1][0] if len(scores) > 1 else 0.0

    # Confidence combines absolute signal strength and margin over runner-up
    margin = top_score - second_score
    confidence = min(0.98, round((top_score / 8.0) * 0.65 + min(margin / 4.0, 1.0) * 0.35, 2))
    is_confident = top_score >= 3.2 and (confidence >= 0.45 or margin >= 2.0)

    meta = CATEGORY_CATALOG[top_key]
    unique_terms = list(dict.fromkeys(top_terms))[:4]
    if is_confident:
        reason = f"Identified as {meta['display_name']} from label signals ({', '.join(unique_terms)})."
    else:
        reason = (
            f"Best guess is {meta['display_name']}, though confidence is limited ({int(confidence * 100)}%). "
            "Confirm or switch category below to avoid unrelated comparisons."
        )

    return {
        'category_key': top_key,
        'display_name': meta['display_name'],
        'basis': meta['basis'],
        'confidence': confidence,
        'is_confident': is_confident,
        'requires_confirmation': not is_confident,
        'is_non_food': False,
        'off_tags': list(meta['off_tags']),
        'reason': reason,
    }


def _parse_serving_weight_grams_or_ml(serving_size_text: str | None) -> float | None:
    """Parse explicit numeric serving weight/volume in g or ml.

    Never converts ambiguous pack/piece counts without a unit weight.
    """
    if not serving_size_text:
        return None
    match = re.search(r'(\d+(?:\.\d+)?)\s*(g|gm|gms|grams|gram|ml)\b', str(serving_size_text).lower())
    if not match:
        return None
    try:
        val = float(match.group(1))
    except ValueError:
        return None
    if 3.0 <= val <= 1000.0:
        return val
    return None


def _compute_completeness(nutrients: dict) -> tuple[int, str, bool]:
    """Evaluate nutrient completeness across 7 tracked core metrics."""
    tracked = ('calories', 'sugar', 'protein', 'total_fat', 'saturated_fat', 'sodium', 'fibre')
    present = [k for k in tracked if nutrients.get(k) is not None]
    pct = int(round((len(present) / len(tracked)) * 100))
    if pct >= 85:
        label = 'High'
    elif pct >= 55:
        label = 'Moderate'
    elif pct >= 40:
        label = 'Limited'
    else:
        label = 'Insufficient'

    # Require at least 3 tracked nutrients AND at least one primary risk/benefit anchor
    has_anchor = any(nutrients.get(k) is not None for k in ('sugar', 'sodium', 'saturated_fat', 'calories'))
    is_sufficient = len(present) >= 3 and has_anchor
    return pct, label, is_sufficient


def normalize_scanned_product(
    product_name: str,
    analysis_result: dict | None = None,
    extracted_text: str | None = None,
    category_info: dict | None = None,
) -> dict:
    """Extract and strictly normalize scanned product nutrition to per-100g/100ml."""
    analysis = analysis_result or {}
    nutrition_facts = analysis.get('nutrition_facts')
    if not nutrition_facts and extracted_text:
        nutrition_facts = extract_nutrition_facts(extracted_text)
    nutrition_facts = nutrition_facts or {}

    items_by_key = {item.get('key'): item for item in (nutrition_facts.get('items') or []) if item.get('key')}
    raw_basis = (nutrition_facts.get('basis') or (category_info or {}).get('basis') or 'per 100g').lower()
    is_per_serving_only = (raw_basis == 'per serving')
    if '100ml' in raw_basis or (is_per_serving_only and (category_info or {}).get('basis') == 'per 100ml'):
        norm_basis = 'per 100ml'
    else:
        norm_basis = 'per 100g'

    serving_text = nutrition_facts.get('serving_size')
    serving_weight = _parse_serving_weight_grams_or_ml(serving_text)
    normalized_from_serving = False

    def _parse_numeric_and_unit(raw_val, fallback_unit: str) -> tuple[float | None, str]:
        if raw_val is None:
            return None, fallback_unit
        if isinstance(raw_val, (int, float)):
            return float(raw_val), fallback_unit
        m_val = re.match(r'\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]+)?', str(raw_val))
        if not m_val:
            return None, fallback_unit
        return float(m_val.group(1)), (m_val.group(2) or fallback_unit).lower()

    def _extract_value(key: str, is_sodium: bool = False, is_calories: bool = False) -> float | None:
        nonlocal normalized_from_serving
        item = items_by_key.get(key)
        if not item or not item.get('is_present'):
            return None

        unit = (item.get('unit') or ('mg' if is_sodium else ('kcal' if is_calories else 'g'))).lower()
        num = item.get('amount')

        if is_per_serving_only:
            # All extracted numbers on this label are per serving: only convert if g/ml weight is explicitly known
            if num is None or not serving_weight:
                return None
            num = float(num) * (100.0 / serving_weight)
            normalized_from_serving = True
        elif num is None and item.get('per_serving') is not None and serving_weight:
            ps_num, ps_unit = _parse_numeric_and_unit(item.get('per_serving'), unit)
            if ps_num is None:
                return None
            num = ps_num * (100.0 / serving_weight)
            unit = ps_unit
            normalized_from_serving = True

        if num is None:
            return None
        try:
            num = float(num)
        except (TypeError, ValueError):
            return None
        if num < 0:
            return None

        if is_calories and unit == 'kj':
            num = num / 4.184
        elif is_sodium and unit == 'g':
            num = num * 1000.0
        elif not is_sodium and not is_calories and unit == 'mg':
            num = num / 1000.0
        return round(num, 2)

    sodium_val = _extract_value('sodium', is_sodium=True)
    if sodium_val is None:
        salt_g = _extract_value('salt')
        if salt_g is not None:
            sodium_val = round(salt_g * 400.0, 2)

    nutrients = {
        'calories': _extract_value('calories', is_calories=True),
        'sugar': _extract_value('total_sugars'),
        'added_sugar': _extract_value('added_sugars'),
        'protein': _extract_value('protein'),
        'total_fat': _extract_value('total_fat'),
        'saturated_fat': _extract_value('saturated_fat'),
        'sodium': sodium_val,
        'fibre': _extract_value('dietary_fibre'),
        'carbohydrates': _extract_value('carbohydrates'),
    }

    # Drop invalid absurdly high macro values per 100g
    for macro in ('sugar', 'added_sugar', 'protein', 'total_fat', 'saturated_fat', 'fibre', 'carbohydrates'):
        if nutrients[macro] is not None and nutrients[macro] > 100.0:
            nutrients[macro] = None
    if nutrients['calories'] is not None and nutrients['calories'] > 950.0:
        nutrients['calories'] = None

    pct, comp_label, is_sufficient = _compute_completeness(nutrients)
    has_unscaled_serving_only = (
        (is_per_serving_only or any(item.get('per_serving') is not None for item in items_by_key.values()))
        and not normalized_from_serving
        and any(item.get('is_present') for item in items_by_key.values())
        and is_per_serving_only
    )

    serving_note = None
    if normalized_from_serving and serving_weight:
        serving_note = f"Converted from per-serving ({serving_text}) to {norm_basis}."
    elif has_unscaled_serving_only:
        serving_note = (
            'Label values were detected per serving without an explicit g/ml serving weight, '
            'so unscaled serving figures were excluded from per-100g comparisons.'
        )

    detected_list = analysis.get('detected_ingredients') or []
    recognized_names = [
        (i.get('matched_name') or i.get('display_name') or '')
        for i in detected_list
        if not i.get('is_unrecognized')
    ]
    ingredients_text = ', '.join(n for n in recognized_names if n)
    raw_lower = f"{ingredients_text} {extracted_text or ''}".lower()

    flagged_allergens = list(analysis.get('flagged_allergens') or [])
    caution_count = sum(1 for i in detected_list if (i.get('safety_rating') or i.get('safety_level')) == 'Caution')
    harmful_count = sum(1 for i in detected_list if (i.get('safety_rating') or i.get('safety_level')) in ('Harmful', 'Avoid'))

    cat_key = (category_info or {}).get('category_key') or 'packaged_meals'
    unified_meta = analysis.get('unified_metadata') or {}
    scored = {
        'name': product_name or unified_meta.get('product_name') or 'Scanned Product',
        'brand': unified_meta.get('brand') or '',
        'barcode': unified_meta.get('barcode') or '',
        'image_url': None,
        'category_key': cat_key,
        'category_name': (category_info or {}).get('display_name') or 'Food Product',
        'basis': norm_basis if is_sufficient or any(v is not None for v in nutrients.values()) else 'unavailable',
        'normalized_from_serving': normalized_from_serving,
        'serving_note': serving_note,
        'nutrients': nutrients,
        'present_nutrients': [k for k, v in nutrients.items() if v is not None],
        'completeness_pct': pct,
        'completeness_label': comp_label,
        'is_sufficient_for_scoring': is_sufficient,
        'allergens': flagged_allergens,
        'allergens_verified': bool(flagged_allergens or ingredients_text),
        'ingredients_text': ingredients_text,
        'contains_artificial_sweeteners': any(sw in raw_lower for sw in ARTIFICIAL_SWEETENERS),
        'contains_synthetic_dyes': any(d in raw_lower for d in SYNTHETIC_DYES),
        'concern_ingredients': [c for c in CONCERN_INGREDIENTS if c in raw_lower],
        'caution_count': caution_count,
        'harmful_count': harmful_count,
        'source': 'IngredientIQ Scan',
    }
    score_info = score_product_for_category(scored, cat_key)
    scored['recommendation_score'] = score_info['score']
    scored['score_note'] = score_info['note']
    return scored


def _extract_off_nutrient(nutriments: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        val = nutriments.get(key)
        if val is None or val == '':
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            continue
        if num >= 0:
            return round(num, 2)
    return None


def _clean_off_allergens(tags: list[str] | None, ingredients_text: str) -> tuple[list[str], bool]:
    allergens = []
    for tag in (tags or []):
        tag_l = str(tag).lower().strip()
        if tag_l in OFF_ALLERGEN_LABELS:
            label = OFF_ALLERGEN_LABELS[tag_l]
        else:
            cleaned = tag_l.split(':', 1)[-1].replace('-', ' ').title()
            label = cleaned if cleaned else None
        if label and label not in allergens:
            allergens.append(label)

    verified = bool(tags is not None and (len(tags) > 0 or bool(ingredients_text.strip())))
    return allergens, verified


def _extract_off_diet_flags(raw: dict) -> dict[str, str]:
    labels = {str(t).lower() for t in (raw.get('labels_tags') or [])}
    analysis_tags = {str(t).lower() for t in (raw.get('ingredients_analysis_tags') or [])}
    combined = labels | analysis_tags

    if 'en:vegan' in combined:
        vegan = 'verified'
    elif 'en:non-vegan' in combined or 'en:maybe-vegan' in combined:
        vegan = 'non-vegan' if 'en:non-vegan' in combined else 'unverified'
    else:
        vegan = 'unverified'

    if 'en:vegetarian' in combined or vegan == 'verified':
        vegetarian = 'verified'
    elif 'en:non-vegetarian' in combined:
        vegetarian = 'non-vegetarian'
    else:
        vegetarian = 'unverified'

    return {'vegan': vegan, 'vegetarian': vegetarian}


def _candidate_matches_category(raw: dict, category_key: str) -> bool:
    """Validate that a candidate product truly belongs to the scanned food category."""
    meta = CATEGORY_CATALOG.get(category_key)
    if not meta:
        return True

    raw_tags = raw.get('categories_tags') or []
    tags = {str(t).lower() for t in (raw_tags if isinstance(raw_tags, list) else [raw_tags])}
    raw_cats = raw.get('categories') or ''
    cat_str = ' '.join(str(c) for c in raw_cats) if isinstance(raw_cats, list) else str(raw_cats)
    if raw.get('compared_to_category'):
        tags.add(str(raw['compared_to_category']).lower())
        cat_str = f"{cat_str} {raw['compared_to_category']}"

    cat_text = _normalize_text(cat_str)
    name_text = _normalize_text(raw.get('product_name_en') or raw.get('product_name') or '')

    # Exclude obvious wrong-category mismatches
    for excluded in meta.get('excluded_off_tags', []):
        if excluded in tags and not any(allowed in tags for allowed in meta['off_tags']):
            return False

    if any(kw in name_text for kw in NON_FOOD_KEYWORDS):
        return False

    if any(allowed in tags for allowed in meta['off_tags']):
        return True

    # Secondary check against category keywords in category hierarchy or product name
    for kw in meta['name_keywords']:
        kw_norm = _normalize_text(kw)
        if kw_norm and (kw_norm in cat_text or re.search(rf'\b{re.escape(kw_norm)}\b', name_text)):
            return True
    return False


def _clean_brand_field(raw_brands) -> str:
    if isinstance(raw_brands, list):
        val = str(raw_brands[0]) if raw_brands else ''
    else:
        val = str(raw_brands or '').split(',')[0]
    val = re.sub(r'^[a-z]{2}:', '', val.strip(), flags=re.IGNORECASE)
    return val.replace('-', ' ').strip()


def normalize_off_product(raw: dict, category_key: str) -> dict | None:
    """Convert an Open Food Facts API record into a normalized candidate product."""
    if not isinstance(raw, dict):
        return None
    name = (raw.get('product_name_en') or raw.get('product_name') or '').strip()
    if not name:
        return None

    if not _candidate_matches_category(raw, category_key):
        return None

    nutriments = raw.get('nutriments') or {}
    if not isinstance(nutriments, dict):
        nutriments = {}

    calories = _extract_off_nutrient(nutriments, ('energy-kcal_100g', 'energy-kcal_value'))
    if calories is None:
        kj = _extract_off_nutrient(nutriments, ('energy-kj_100g',))
        if kj is not None:
            calories = round(kj / 4.184, 1)

    sugar = _extract_off_nutrient(nutriments, ('sugars_100g',))
    added_sugar = _extract_off_nutrient(nutriments, ('added-sugars_100g',))
    protein = _extract_off_nutrient(nutriments, ('proteins_100g',))
    total_fat = _extract_off_nutrient(nutriments, ('fat_100g',))
    saturated_fat = _extract_off_nutrient(nutriments, ('saturated-fat_100g',))
    fibre = _extract_off_nutrient(nutriments, ('fiber_100g', 'fibers_100g'))
    carbohydrates = _extract_off_nutrient(nutriments, ('carbohydrates_100g',))

    sodium_g = _extract_off_nutrient(nutriments, ('sodium_100g',))
    if sodium_g is not None:
        sodium_mg = round(sodium_g * 1000.0, 2)
    else:
        salt_g = _extract_off_nutrient(nutriments, ('salt_100g',))
        sodium_mg = round(salt_g * 400.0, 2) if salt_g is not None else None

    nutrients = {
        'calories': calories if calories is None or calories <= 950.0 else None,
        'sugar': sugar if sugar is None or sugar <= 100.0 else None,
        'added_sugar': added_sugar if added_sugar is None or added_sugar <= 100.0 else None,
        'protein': protein if protein is None or protein <= 100.0 else None,
        'total_fat': total_fat if total_fat is None or total_fat <= 100.0 else None,
        'saturated_fat': saturated_fat if saturated_fat is None or saturated_fat <= 100.0 else None,
        'sodium': sodium_mg if sodium_mg is None or sodium_mg <= 40000.0 else None,
        'fibre': fibre if fibre is None or fibre <= 100.0 else None,
        'carbohydrates': carbohydrates if carbohydrates is None or carbohydrates <= 100.0 else None,
    }

    pct, comp_label, is_sufficient = _compute_completeness(nutrients)
    if not is_sufficient:
        # Insufficient nutritional data cannot support honest better-product scoring
        return None

    ingredients_text = (raw.get('ingredients_text_en') or raw.get('ingredients_text') or '').strip()
    ing_lower = ingredients_text.lower()
    raw_allergen_tags = raw.get('allergens_tags')
    if raw_allergen_tags is None and isinstance(raw.get('allergens'), list):
        raw_allergen_tags = raw.get('allergens')
    allergens, allergens_verified = _clean_off_allergens(raw_allergen_tags, ingredients_text)
    diet_flags = _extract_off_diet_flags(raw)
    additives_tags = [str(a).lower() for a in (raw.get('additives_tags') or [])]
    combined_ing = f"{ing_lower} {' '.join(additives_tags)}"

    contains_sweeteners = any(sw in combined_ing for sw in ARTIFICIAL_SWEETENERS)
    contains_dyes = any(dy in combined_ing for dy in SYNTHETIC_DYES)
    concern_ings = [c for c in CONCERN_INGREDIENTS if c in combined_ing]

    cat_meta = CATEGORY_CATALOG.get(category_key, {})
    basis = 'per 100ml' if (
        cat_meta.get('basis') == 'per 100ml'
        or str(raw.get('nutrition_data_per') or '').lower() == '100ml'
    ) else 'per 100g'

    image_url = (raw.get('image_front_small_url') or raw.get('image_front_url') or raw.get('image_url') or '').strip() or None
    if image_url and not image_url.startswith(('http://', 'https://')):
        image_url = None

    brand = _clean_brand_field(raw.get('brands'))
    barcode = str(raw.get('code') or '').strip()
    off_url = f"https://world.openfoodfacts.org/product/{barcode}" if barcode else None

    candidate = {
        'id': barcode or _normalize_text(f"{brand}-{name}").replace(' ', '-')[:40],
        'barcode': barcode,
        'name': name,
        'brand': brand or 'Brand not specified',
        'category_key': category_key,
        'category_name': cat_meta.get('display_name', 'Food Product'),
        'image_url': image_url,
        'basis': basis,
        'nutrients': nutrients,
        'present_nutrients': [k for k, v in nutrients.items() if v is not None],
        'completeness_pct': pct,
        'completeness_label': comp_label,
        'is_sufficient_for_scoring': is_sufficient,
        'ingredients_text': ingredients_text,
        'ingredients_available': bool(ingredients_text),
        'allergens': allergens,
        'allergens_verified': allergens_verified,
        'diet_flags': diet_flags,
        'additive_count': len(additives_tags),
        'contains_artificial_sweeteners': contains_sweeteners,
        'contains_synthetic_dyes': contains_dyes,
        'concern_ingredients': concern_ings,
        'nutriscore_grade': (raw.get('nutriscore_grade') or '').upper() or None,
        'source': raw.get('_source_name') or 'Open Food Facts',
        'source_url': raw.get('_source_url') or off_url,
    }
    score_info = score_product_for_category(candidate, category_key)
    candidate['recommendation_score'] = score_info['score']
    candidate['score_note'] = score_info['note']
    return candidate


def _metric_subscore(value: float, direction: str, ideal: float, poor: float) -> float:
    if direction == 'lower':
        if value <= ideal:
            return 100.0
        if value >= poor:
            return 0.0
        return 100.0 * (poor - value) / (poor - ideal)
    else:
        if value >= ideal:
            return 100.0
        if value <= poor:
            return 0.0
        return 100.0 * (value - poor) / (ideal - poor)


def score_product_for_category(product: dict, category_key: str) -> dict:
    """Compute an explainable category-weighted nutritional quality score (0-100)."""
    if not product.get('is_sufficient_for_scoring'):
        return {
            'score': None,
            'note': 'Insufficient nutritional data per 100g/100ml to compute a reliable score.',
        }

    rule = CATEGORY_SCORING_RULES.get(category_key, DEFAULT_SCORING_RULE)
    weights = rule['weights']
    bounds = rule['bounds']
    nutrients = product.get('nutrients') or {}

    weighted_sum = 0.0
    total_weight = 0.0
    for metric, weight in weights.items():
        val = nutrients.get(metric)
        if val is None or metric not in bounds:
            continue
        direction, ideal, poor = bounds[metric]
        sub = _metric_subscore(float(val), direction, ideal, poor)
        weighted_sum += sub * weight
        total_weight += weight

    if total_weight <= 0:
        return {'score': None, 'note': 'Too few matching nutrients to score.'}

    base_score = weighted_sum / total_weight
    penalties = 0.0
    notes = []

    if product.get('contains_artificial_sweeteners'):
        penalties += float(rule.get('sweetener_penalty', 10))
        notes.append('Contains artificial sweetener')
    if product.get('contains_synthetic_dyes'):
        penalties += 8.0
        notes.append('Contains synthetic food dyes')
    if product.get('concern_ingredients'):
        penalties += min(12.0, 4.0 * len(product['concern_ingredients']))
        notes.append(f"Contains {', '.join(product['concern_ingredients'][:2])}")

    final_score = max(5, min(98, int(round(base_score - penalties))))
    note = '; '.join(notes) if notes else f"Scored across {len(product.get('present_nutrients', []))} per-100g/ml metrics."
    return {'score': final_score, 'note': note}


def _is_same_product(scanned_name: str, candidate: dict, scanned_barcode: str = '') -> bool:
    cand_barcode = (candidate.get('barcode') or '').strip()
    if scanned_barcode and cand_barcode and scanned_barcode.strip() == cand_barcode:
        return True

    s_norm = _normalize_text(scanned_name)
    c_norm = _normalize_text(candidate.get('name'))
    if not s_norm or not c_norm:
        return False
    if s_norm == c_norm:
        return True

    brand_norm = _normalize_text(candidate.get('brand') or '')
    c_full = _normalize_text(f"{brand_norm} {c_norm}")
    if fuzz.token_set_ratio(s_norm, c_norm) >= 92 or fuzz.token_set_ratio(s_norm, c_full) >= 94:
        return True
    return False


def _deduplicate_candidates(candidates: list[dict]) -> list[dict]:
    """Keep highest-completeness entry when duplicates share a barcode or brand+name."""
    ordered = sorted(
        candidates,
        key=lambda c: (c.get('completeness_pct', 0), 1 if c.get('image_url') else 0, 1 if c.get('ingredients_available') else 0),
        reverse=True,
    )
    seen_barcodes = set()
    seen_signatures = set()
    unique = []

    for item in ordered:
        barcode = (item.get('barcode') or '').strip()
        if barcode and barcode in seen_barcodes:
            continue
        brand_sig = _normalize_text(item.get('brand') or '')
        name_sig = _normalize_text(item.get('name') or '')
        sig = f"{brand_sig}:{name_sig}"

        # Also collapse nearly identical names within the same brand
        if sig in seen_signatures:
            continue
        is_near_dup = False
        for existing in unique:
            ex_brand = _normalize_text(existing.get('brand') or '')
            ex_name = _normalize_text(existing.get('name') or '')
            if brand_sig == ex_brand and fuzz.token_sort_ratio(name_sig, ex_name) >= 90:
                is_near_dup = True
                break
        if is_near_dup:
            continue

        if barcode:
            seen_barcodes.add(barcode)
        seen_signatures.add(sig)
        unique.append(item)
    return unique


def _has_allergen_conflict(candidate: dict, user_allergies: list[str]) -> tuple[bool, list[str]]:
    if not user_allergies:
        return False, []
    cand_allergens_l = ' '.join(candidate.get('allergens') or []).lower()
    ing_l = (candidate.get('ingredients_text') or '').lower()

    # If user specified allergies and candidate has neither allergen tags nor ingredients, exclude conservatively
    if not candidate.get('allergens_verified') and not ing_l:
        return True, ['Unverified allergen data']

    matched = []
    for allergy in user_allergies:
        a_l = allergy.strip().lower()
        if not a_l:
            continue
        terms = ALLERGEN_SYNONYMS.get(a_l, (a_l,))
        if any(t in cand_allergens_l or re.search(rf'\b{re.escape(t)}\b', ing_l) for t in terms):
            matched.append(allergy)
    return len(matched) > 0, matched


def _passes_diet_filter(candidate: dict, diet: str | None) -> bool:
    if not diet or diet.lower() in ('all', 'none', 'no preference', ''):
        return True
    d_l = diet.strip().lower()
    flags = candidate.get('diet_flags') or {}
    if d_l == 'vegan':
        return flags.get('vegan') == 'verified'
    if d_l == 'vegetarian':
        return flags.get('vegetarian') == 'verified'
    return True


def _format_nutrient_val(metric: str, val: float | None) -> str:
    if val is None:
        return 'N/A'
    if metric == 'calories':
        return f"{int(round(val))} kcal" if float(val).is_integer() else f"{val:.1f} kcal"
    if metric == 'sodium':
        return f"{int(round(val))} mg" if float(val) >= 10 else f"{val:.1f} mg"
    return f"{val:.1f} g"


def compute_nutrient_comparisons(scanned: dict, alt: dict) -> list[dict]:
    """Compare overlapping per-100g/100ml nutrients between scanned product and alternative."""
    s_nut = scanned.get('nutrients') or {}
    a_nut = alt.get('nutrients') or {}

    metric_specs = [
        ('sugar', 'Sugar', 'lower', 0.5),
        ('added_sugar', 'Added Sugar', 'lower', 0.5),
        ('sodium', 'Sodium', 'lower', 15.0),
        ('saturated_fat', 'Saturated Fat', 'lower', 0.3),
        ('total_fat', 'Total Fat', 'lower', 0.5),
        ('calories', 'Calories', 'lower', 10.0),
        ('protein', 'Protein', 'higher', 0.5),
        ('fibre', 'Fibre', 'higher', 0.4),
    ]

    comparisons = []
    for key, label, ideal_dir, min_delta in metric_specs:
        s_val = s_nut.get(key)
        a_val = a_nut.get(key)
        if s_val is None or a_val is None:
            continue

        diff = round(float(a_val) - float(s_val), 2)
        if abs(diff) < min_delta:
            status = 'neutral'
            diff_text = 'Similar'
        elif ideal_dir == 'lower':
            if diff < 0:
                status = 'better'
                pct = int(round((abs(diff) / float(s_val)) * 100)) if float(s_val) > 0 else 0
                delta_str = _format_nutrient_val(key, abs(diff))
                diff_text = f"-{delta_str} ({pct}% less)" if pct >= 5 else f"-{delta_str} lower"
            else:
                status = 'worse'
                diff_text = f"+{_format_nutrient_val(key, diff)} higher"
        else:
            if diff > 0:
                status = 'better'
                pct = int(round((diff / float(s_val)) * 100)) if float(s_val) > 0 else 0
                delta_str = _format_nutrient_val(key, diff)
                diff_text = f"+{delta_str} ({pct}% more)" if pct >= 5 else f"+{delta_str} more"
            else:
                status = 'worse'
                diff_text = f"-{_format_nutrient_val(key, abs(diff))} lower"

        comparisons.append({
            'key': key,
            'label': label,
            'scanned_raw': s_val,
            'alternative_raw': a_val,
            'scanned_display': _format_nutrient_val(key, s_val),
            'alternative_display': _format_nutrient_val(key, a_val),
            'diff_raw': diff,
            'diff_display': diff_text,
            'status': status,  # 'better' | 'neutral' | 'worse'
        })
    return comparisons


def _evaluate_improvement(scanned: dict, alt: dict, category_key: str) -> dict:
    """Determine if candidate is genuinely better than the scanned product and why."""
    comparisons = compute_nutrient_comparisons(scanned, alt)
    comp_by_key = {c['key']: c for c in comparisons}

    better_items = [c for c in comparisons if c['status'] == 'better']
    worse_items = [c for c in comparisons if c['status'] == 'worse']

    s_score = scanned.get('recommendation_score')
    a_score = alt.get('recommendation_score')
    score_delta = (a_score - s_score) if (s_score is not None and a_score is not None) else None

    reasons = []
    warnings = []

    if alt.get('contains_artificial_sweeteners'):
        if category_key in ('soft_drinks', 'fruit_juices'):
            warnings.append(
                'Lower sugar relies on artificial sweeteners; helpful for reducing sugar load, though unsweetened options remain preferable for frequent intake.'
            )
        else:
            warnings.append('Contains artificial sweeteners; review label if avoiding intense sweeteners.')

    for comp in better_items:
        if comp['key'] in ('sugar', 'added_sugar', 'sodium', 'saturated_fat', 'protein', 'fibre', 'calories'):
            reasons.append(
                f"{comp['label']}: {comp['alternative_display']} vs {comp['scanned_display']} ({comp['diff_display']})"
            )

    # When scanned product has sparse nutrition, explain absolute category strengths honestly
    if not comparisons and a_score is not None and a_score >= 60:
        a_nut = alt.get('nutrients') or {}
        if a_nut.get('sugar') is not None and a_nut['sugar'] <= 10.0:
            reasons.append(f"Low sugar at {_format_nutrient_val('sugar', a_nut['sugar'])} per 100g/ml")
        if a_nut.get('sodium') is not None and a_nut['sodium'] <= 250.0:
            reasons.append(f"Moderate/low sodium at {_format_nutrient_val('sodium', a_nut['sodium'])}")
        if a_nut.get('fibre') is not None and a_nut['fibre'] >= 4.0:
            reasons.append(f"Good fibre content ({_format_nutrient_val('fibre', a_nut['fibre'])})")
        if a_nut.get('protein') is not None and a_nut['protein'] >= 8.0:
            reasons.append(f"Notable protein ({_format_nutrient_val('protein', a_nut['protein'])})")

    if not alt.get('ingredients_available'):
        warnings.append('Full ingredient list not available from source; nutrition comparison shown only.')

    # Decide if candidate qualifies as a strictly better alternative or a good comparable choice
    if scanned.get('is_sufficient_for_scoring') and score_delta is not None:
        genuinely_better = (score_delta >= 4) or (len(better_items) >= 2 and score_delta >= 0)
    else:
        genuinely_better = (a_score or 0) >= 60

    comparable_choice = (a_score or 0) >= 60
    if not genuinely_better and comparable_choice and not reasons:
        reasons.append(
            f"Comparable {alt.get('category_name', 'category')} option ({a_score}/100) for variety or different ingredient preferences."
        )

    # Extra guard for drinks: an artificially sweetened drink with higher score solely due to 0g sugar
    # shouldn't claim unqualified health superiority if an unsweetened clean alternative isn't compared cleanly
    improvement_rank = (a_score or 0) + (score_delta or 0) * 0.6 + len(better_items) * 3 - len(worse_items) * 2
    if alt.get('contains_artificial_sweeteners'):
        improvement_rank -= 12

    return {
        'genuinely_better': genuinely_better,
        'comparable_choice': comparable_choice,
        'comparisons': comparisons,
        'comp_by_key': comp_by_key,
        'reasons': reasons[:4],
        'warnings': warnings,
        'score_delta': score_delta,
        'improvement_rank': round(improvement_rank, 2),
    }


def _convert_usda_food_to_candidate(food: dict, category_key: str) -> dict | None:
    """Convert a USDA FoodData Central food search record into a normalized OFF-compatible dict."""
    if not isinstance(food, dict):
        return None
    desc = (food.get('description') or '').strip()
    if not desc:
        return None

    nutrients_raw = food.get('foodNutrients') or []
    nutriments = {}
    for nut in nutrients_raw:
        n_name = (nut.get('nutrientName') or '').lower()
        val = nut.get('value')
        unit = (nut.get('unitName') or '').upper()
        if val is None:
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            continue
        if num < 0:
            continue

        if 'energy' in n_name and unit == 'KCAL':
            nutriments['energy-kcal_100g'] = num
        elif 'total sugars' in n_name or n_name.startswith('sugars, total'):
            nutriments['sugars_100g'] = num
        elif 'added sugars' in n_name:
            nutriments['added-sugars_100g'] = num
        elif n_name == 'protein':
            nutriments['proteins_100g'] = num
        elif 'total lipid' in n_name:
            nutriments['fat_100g'] = num
        elif 'fatty acids, total saturated' in n_name:
            nutriments['saturated-fat_100g'] = num
        elif 'fiber, total dietary' in n_name:
            nutriments['fiber_100g'] = num
        elif 'sodium' in n_name:
            nutriments['sodium_100g'] = (num / 1000.0) if unit == 'MG' else num
        elif 'carbohydrate, by difference' in n_name:
            nutriments['carbohydrates_100g'] = num

    if not nutriments:
        return None

    fdc_id = str(food.get('fdcId') or '').strip()
    brand = (food.get('brandName') or food.get('brandOwner') or '').strip()
    cat_meta = CATEGORY_CATALOG.get(category_key, {})
    return {
        'code': f"usda-{fdc_id}" if fdc_id else '',
        'product_name': desc.title(),
        'brands': brand or 'USDA Catalog',
        'categories': f"{food.get('foodCategory') or ''} {cat_meta.get('display_name', '')}".strip(),
        'categories_tags': list(cat_meta.get('off_tags', [])),
        'nutriments': nutriments,
        'ingredients_text': (food.get('ingredients') or '').strip(),
        'allergens_tags': [],
        'labels_tags': [],
        'ingredients_analysis_tags': [],
        'additives_tags': [],
        'image_front_small_url': None,
        '_source_name': 'USDA FoodData Central',
        '_source_url': f"https://fdc.nal.usda.gov/fdc-app.html#/food-details/{fdc_id}/nutrients" if fdc_id else None,
    }


class OpenFoodFactsClient:
    """Multi-strategy HTTP + dual-cached client for searching real products across Open Food Facts and USDA FDC."""

    def __init__(self, timeout: float = DEFAULT_TIMEOUT_SECONDS, retries: int = 1):
        self.timeout = timeout
        self.retries = retries
        self._last_request_ts = 0.0

    def _build_cache_key(self, category_key: str, extra_query: str = '') -> str:
        return f"off_v2:{category_key}:{_normalize_text(extra_query)}"[:150]

    def get_cached(self, cache_key: str, allow_expired: bool = False) -> list[dict] | None:
        now_ts = time.time()
        mem_entry = _MEMORY_CACHE.get(cache_key)
        if mem_entry and (allow_expired or (now_ts - mem_entry[0]) < MEMORY_CACHE_TTL_SECONDS):
            return mem_entry[1]

        try:
            from app.models.ingredient import ProductSearchCache
            now_dt = datetime.now(timezone.utc)
            row = ProductSearchCache.query.filter_by(cache_key=cache_key).first()
            if row and row.products:
                exp = row.expires_at
                if exp and exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if allow_expired or (exp and exp > now_dt):
                    products = row.products
                    _MEMORY_CACHE[cache_key] = (now_ts, products)
                    return products
        except Exception:
            pass
        return None

    def set_cached(self, cache_key: str, category_key: str, products: list[dict]) -> None:
        if not products:
            return
        _MEMORY_CACHE[cache_key] = (time.time(), products)
        try:
            from app import db
            from app.models.ingredient import ProductSearchCache
            now_dt = datetime.now(timezone.utc)
            expires = now_dt + timedelta(hours=DB_CACHE_TTL_HOURS)
            row = ProductSearchCache.query.filter_by(cache_key=cache_key).first()
            if row is None:
                row = ProductSearchCache(
                    cache_key=cache_key,
                    category_slug=category_key,
                    fetched_at=now_dt,
                    expires_at=expires,
                )
                db.session.add(row)
            else:
                row.fetched_at = now_dt
                row.expires_at = expires
            row.products = products
            db.session.commit()
        except Exception:
            try:
                from app import db
                db.session.rollback()
            except Exception:
                pass

    def _rate_limit(self):
        elapsed = time.time() - self._last_request_ts
        if elapsed < 0.2:
            time.sleep(0.2 - elapsed)
        self._last_request_ts = time.time()

    def _http_get_json(self, url: str, timeout: float | None = None, retries: int | None = None) -> dict:
        max_retries = self.retries if retries is None else retries
        eff_timeout = self.timeout if timeout is None else timeout
        last_exc = None
        for attempt in range(max_retries + 1):
            self._rate_limit()
            req = urllib.request.Request(
                url,
                headers={
                    'User-Agent': OFF_USER_AGENT,
                    'Accept': 'application/json',
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                    payload = resp.read().decode('utf-8', errors='replace')
                    parsed = json.loads(payload)
                    if not isinstance(parsed, dict):
                        raise ValueError('Invalid non-object JSON response from product API')
                    return parsed
            except (TimeoutError, urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError, ValueError, OSError) as exc:
                last_exc = exc
                logger.warning('Product API request attempt %d failed (%s): %s', attempt + 1, url[:80], exc)
                # Do not waste retries on explicit HTTP 503 rate-limit/maintenance; switch to fallback immediately
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (400, 403, 404, 429, 503):
                    break
                if attempt < max_retries:
                    time.sleep(0.3)
        raise RuntimeError(f"Product API unavailable: {last_exc}")

    def _hydrate_product_v2(self, hit: dict) -> dict | None:
        code = str(hit.get('code') or '').strip()
        if not code:
            return None
        fields = (
            'code,product_name,product_name_en,brands,categories,categories_tags,'
            'nutriments,ingredients_text,ingredients_text_en,allergens_tags,'
            'labels_tags,ingredients_analysis_tags,additives_tags,'
            'image_front_url,image_front_small_url,serving_size,nutrition_data_per,nutriscore_grade'
        )
        url = f"{OFF_PRODUCT_V2_URL.format(code=urllib.parse.quote(code))}?fields={fields}"
        try:
            data = self._http_get_json(url, timeout=4.0, retries=0)
            prod = data.get('product')
            if isinstance(prod, dict) and prod.get('nutriments'):
                if not prod.get('image_front_small_url') and hit.get('image_front_small_url'):
                    prod['image_front_small_url'] = hit['image_front_small_url']
                return prod
        except RuntimeError:
            pass
        return None

    def _search_search_alicious(self, query: str, category_key: str, page_size: int = 16) -> list[dict]:
        params = urllib.parse.urlencode({'q': query, 'page_size': page_size})
        data = self._http_get_json(f"{OFF_SEARCH_ALICIOUS_URL}?{params}", timeout=5.0, retries=0)
        hits = data.get('hits') or []
        if not isinstance(hits, list) or not hits:
            return []

        # Hydrate top hits with barcode in parallel via /api/v2/product/{code}.json to retrieve full nutriments
        to_hydrate = [h for h in hits if h.get('code')][:12]
        hydrated = []
        if to_hydrate:
            with ThreadPoolExecutor(max_workers=5) as pool:
                futures = [pool.submit(self._hydrate_product_v2, h) for h in to_hydrate]
                for fut in as_completed(futures):
                    try:
                        res = fut.result()
                        if res:
                            hydrated.append(res)
                    except Exception:
                        pass
        return hydrated

    def _search_usda_fdc(self, query: str, category_key: str, page_size: int = 12) -> list[dict]:
        api_key = os.environ.get('USDA_FDC_API_KEY', 'DEMO_KEY')
        params = urllib.parse.urlencode({
            'query': query,
            'pageSize': page_size,
            'api_key': api_key,
        })
        data = self._http_get_json(f"{USDA_FDC_SEARCH_URL}?{params}", timeout=5.5, retries=0)
        foods = data.get('foods') or []
        if not isinstance(foods, list):
            return []
        converted = []
        for f in foods:
            cand = _convert_usda_food_to_candidate(f, category_key)
            if cand:
                converted.append(cand)
        return converted

    def search_category_products(
        self,
        category_key: str,
        product_name: str = '',
        refresh: bool = False,
        cache_only: bool = False,
        page_size: int = 24,
    ) -> tuple[list[dict], str | None]:
        """Search real products using multi-strategy fallbacks (OFF v2 -> Search-a-licious -> USDA FDC -> Stale Cache)."""
        meta = CATEGORY_CATALOG.get(category_key)
        if not meta:
            return [], 'Unsupported or unknown food category.'

        cache_key = self._build_cache_key(category_key)
        if not refresh:
            cached = self.get_cached(cache_key)
            if cached is not None:
                return cached, None

        if cache_only:
            return [], None

        all_products = []
        errors = []
        fields = (
            'code,product_name,product_name_en,brands,categories,categories_tags,'
            'nutriments,ingredients_text,ingredients_text_en,allergens_tags,'
            'labels_tags,ingredients_analysis_tags,additives_tags,'
            'image_front_url,image_front_small_url,serving_size,nutrition_data_per,nutriscore_grade'
        )
        primary_tag = meta['off_tags'][0]
        params = urllib.parse.urlencode({
            'categories_tags_en': primary_tag.replace('en:', ''),
            'page_size': page_size,
            'sort_by': 'unique_scans_n',
            'fields': fields,
        })

        # Strategy 1: Open Food Facts v2 category search (fast fail on 503)
        try:
            data = self._http_get_json(f"{OFF_SEARCH_URL}?{params}", timeout=3.5, retries=0)
            products = data.get('products') or []
            if isinstance(products, list):
                all_products.extend(products)
        except RuntimeError as exc:
            errors.append(str(exc))

        # Strategy 2: Open Food Facts Search-a-licious + parallel Product v2 nutrition hydration
        if len(all_products) < 6:
            search_queries = list(meta.get('off_search_terms') or [meta['display_name']])
            clean_pname = _normalize_text(product_name)
            if clean_pname and len(clean_pname) >= 4 and clean_pname not in search_queries[0].lower():
                search_queries.append(f"{meta['display_name']} {clean_pname.split()[0]}")
            for q in search_queries[:2]:
                try:
                    hits_hydrated = self._search_search_alicious(q, category_key, page_size=14)
                    all_products.extend(hits_hydrated)
                    if len(all_products) >= 8:
                        break
                except RuntimeError as exc:
                    errors.append(str(exc))

        # Strategy 3: USDA FoodData Central fallback when OFF endpoints return too few nutrition-complete items
        if len(all_products) < 4:
            usda_query = (meta.get('off_search_terms') or [meta['display_name']])[0]
            try:
                usda_items = self._search_usda_fdc(usda_query, category_key, page_size=12)
                all_products.extend(usda_items)
            except RuntimeError as exc:
                errors.append(str(exc))

        if all_products:
            self.set_cached(cache_key, category_key, all_products)
            return all_products, None

        # Strategy 4: Stale cache fallback before reporting outage
        stale = self.get_cached(cache_key, allow_expired=True)
        if stale:
            return stale, None

        combined_err = ' | '.join(errors)
        if 'timed out' in combined_err.lower() or 'timeout' in combined_err.lower():
            return [], 'Product database search timed out. Please click Try Again in a moment.'
        return [], 'Open Food Facts product search is temporarily unreachable. Please try again in a moment.'


def generate_better_alternatives(
    product_name: str,
    analysis_result: dict | None = None,
    extracted_text: str | None = None,
    user_allergies: list[str] | None = None,
    user_diet: str | None = None,
    category_override: str | None = None,
    filter_options: dict | None = None,
    refresh: bool = False,
    cache_only: bool = False,
    prefetched_products: list[dict] | None = None,
    scanned_barcode: str = '',
    client: OpenFoodFactsClient | None = None,
) -> dict:
    """End-to-end real-data product recommendation and comparison pipeline."""
    analysis = analysis_result or {}
    filters = filter_options or {}
    detected_list = analysis.get('detected_ingredients') or []

    category_info = classify_product_category(
        product_name=product_name,
        detected_list=detected_list,
        extracted_text=extracted_text,
        category_override=category_override,
    )
    scanned_product = normalize_scanned_product(
        product_name=product_name,
        analysis_result=analysis,
        extracted_text=extracted_text,
        category_info=category_info,
    )

    if category_info.get('is_non_food'):
        return {
            'status': 'not_applicable',
            'category': category_info,
            'scanned_product': scanned_product,
            'alternatives': [],
            'categorized_picks': {},
            'error_message': None,
            'notice': category_info['reason'],
            'total_candidates_checked': 0,
            'category_options': get_category_options(),
        }

    if not category_info.get('category_key') or (category_info.get('requires_confirmation') and not category_override):
        return {
            'status': 'needs_category_confirmation',
            'category': category_info,
            'scanned_product': scanned_product,
            'alternatives': [],
            'categorized_picks': {},
            'error_message': None,
            'notice': category_info['reason'],
            'total_candidates_checked': 0,
            'category_options': get_category_options(),
        }

    cat_key = category_info['category_key']
    api_error = None
    if prefetched_products is not None:
        raw_products = prefetched_products
    else:
        off_client = client or OpenFoodFactsClient()
        raw_products, api_error = off_client.search_category_products(
            category_key=cat_key,
            product_name=product_name,
            refresh=refresh,
            cache_only=cache_only,
        )

    if api_error and not raw_products:
        is_timeout = 'timed out' in str(api_error).lower()
        err_msg = (
            'Product search is temporarily unreachable (request timed out). Please try again in a moment.'
            if is_timeout else
            'Product search is temporarily unreachable right now. Please try again in a moment.'
        )
        return {
            'status': 'api_error',
            'category': category_info,
            'scanned_product': scanned_product,
            'alternatives': [],
            'categorized_picks': {},
            'error_message': err_msg,
            'notice': None,
            'total_candidates_checked': 0,
            'category_options': get_category_options(),
        }

    if cache_only and not raw_products:
        return {
            'status': 'deferred_fetch',
            'category': category_info,
            'scanned_product': scanned_product,
            'alternatives': [],
            'categorized_picks': {},
            'error_message': None,
            'notice': 'Loading real product alternatives in this category...',
            'total_candidates_checked': 0,
            'category_options': get_category_options(),
        }

    normalized = []
    for raw in raw_products:
        cand = normalize_off_product(raw, cat_key)
        if not cand:
            continue
        if _is_same_product(product_name, cand, scanned_barcode=scanned_barcode):
            continue
        normalized.append(cand)

    deduped = _deduplicate_candidates(normalized)

    active_allergies = list(filters.get('exclude_allergens') if filters.get('exclude_allergens') is not None else (user_allergies or []))
    active_diet = filters.get('diet') if filters.get('diet') is not None else user_diet
    focus_filter = (filters.get('focus') or '').strip().lower()  # lower_sugar, lower_sodium, higher_protein, higher_fibre

    scanned_cat_score = scanned_product.get('recommendation_score')
    scanned_safety_score = analysis.get('safety_score')
    has_conflict = bool(analysis.get('has_conflict'))
    is_scanned_healthy = (
        not has_conflict
        and (
            (scanned_cat_score is not None and scanned_cat_score >= 75)
            or (scanned_cat_score is None and scanned_safety_score is not None and float(scanned_safety_score) >= 80)
        )
    )
    recommendation_mode = 'healthy_comparison' if is_scanned_healthy else 'healthier_alternatives'
    mode_banner = (
        f"Your scanned product already has a strong profile in {category_info['display_name']}. "
        "Here are similar products and other good choices for variety or specific nutritional preferences."
        if is_scanned_healthy
        else f"Showing real {category_info['display_name'].lower()} alternatives evaluated on a standardized {scanned_product.get('basis', 'per 100g')} basis."
    )

    better_candidates = []
    similar_candidates = []
    for cand in deduped:
        has_conflict_allergy, _ = _has_allergen_conflict(cand, active_allergies)
        if has_conflict_allergy:
            continue
        if not _passes_diet_filter(cand, active_diet):
            continue

        evaluation = _evaluate_improvement(scanned_product, cand, cat_key)
        is_better = evaluation['genuinely_better']
        is_similar = evaluation['comparable_choice']
        if not is_better and not (is_scanned_healthy and is_similar) and not is_similar:
            continue

        # Optional interactive focus filters
        comp_by_key = evaluation['comp_by_key']
        cand_nut = cand['nutrients']
        if focus_filter == 'lower_sugar':
            c_sug = comp_by_key.get('sugar')
            if c_sug and c_sug['status'] != 'better':
                continue
            if not c_sug and (cand_nut.get('sugar') is None or cand_nut['sugar'] > 12.0):
                continue
        elif focus_filter == 'lower_sodium':
            c_sod = comp_by_key.get('sodium')
            if c_sod and c_sod['status'] != 'better':
                continue
            if not c_sod and (cand_nut.get('sodium') is None or cand_nut['sodium'] > 300.0):
                continue
        elif focus_filter == 'higher_protein':
            c_pro = comp_by_key.get('protein')
            if c_pro and c_pro['status'] != 'better':
                continue
            if not c_pro and (cand_nut.get('protein') is None or cand_nut['protein'] < 8.0):
                continue
        elif focus_filter == 'higher_fibre':
            c_fib = comp_by_key.get('fibre')
            if c_fib and c_fib['status'] != 'better':
                continue
            if not c_fib and (cand_nut.get('fibre') is None or cand_nut['fibre'] < 4.0):
                continue

        cand_enriched = dict(cand)
        cand_enriched.update({
            'comparisons': evaluation['comparisons'],
            'comp_by_key': comp_by_key,
            'reasons': evaluation['reasons'],
            'warnings': evaluation['warnings'],
            'score_delta': evaluation['score_delta'],
            'improvement_rank': evaluation['improvement_rank'],
            'tier': 'better' if is_better else 'similar',
            'badges': [],
        })
        if is_better:
            better_candidates.append(cand_enriched)
        elif is_similar:
            similar_candidates.append(cand_enriched)

    if is_scanned_healthy:
        qualified = better_candidates + similar_candidates
    else:
        qualified = better_candidates if better_candidates else similar_candidates

    qualified.sort(
        key=lambda c: (1 if c.get('tier') == 'better' else 0, c['improvement_rank'], c.get('recommendation_score') or 0, c.get('completeness_pct', 0)),
        reverse=True,
    )

    # Assign specific recommendation categories only where the candidate genuinely qualifies
    categorized_picks = {}
    if qualified:
        better_only = [c for c in qualified if c.get('tier') == 'better']
        if better_only:
            best = better_only[0]
            best['badges'].append('Best Overall Alternative')
            categorized_picks['best_overall'] = {
                'title': 'Best Overall Alternative',
                'product_id': best['id'],
                'product_name': best['name'],
                'highlight': best['reasons'][0] if best['reasons'] else f"Score {best['recommendation_score']}/100",
            }

        similar_pool = similar_candidates if similar_candidates else qualified
        if is_scanned_healthy or not better_only:
            sim_pick = similar_pool[0]
            label_sim = 'Similar Products' if is_scanned_healthy else 'Other Good Choices'
            if label_sim not in sim_pick['badges']:
                sim_pick['badges'].append(label_sim)
            categorized_picks['similar_products'] = {
                'title': label_sim,
                'product_id': sim_pick['id'],
                'product_name': sim_pick['name'],
                'highlight': f"Score {sim_pick['recommendation_score']}/100 · {sim_pick['brand']}",
            }
            for sim_extra in similar_pool[1:3]:
                if 'Other Good Choices' not in sim_extra['badges'] and 'Similar Products' not in sim_extra['badges']:
                    sim_extra['badges'].append('Other Good Choices')

        def _pick_metric_leader(bucket_key: str, title: str, metric: str, direction: str, threshold_abs: float):
            candidates_for_bucket = []
            for item in qualified:
                comp = item['comp_by_key'].get(metric)
                val = item['nutrients'].get(metric)
                if comp and comp['status'] == 'better':
                    candidates_for_bucket.append((abs(comp['diff_raw']), item['improvement_rank'], item, comp['diff_display']))
                elif not comp and val is not None:
                    if (direction == 'lower' and val <= threshold_abs) or (direction == 'higher' and val >= threshold_abs):
                        candidates_for_bucket.append((val if direction == 'higher' else (threshold_abs - val), item['improvement_rank'], item, _format_nutrient_val(metric, val)))
            if not candidates_for_bucket:
                return
            candidates_for_bucket.sort(key=lambda row: (row[0], row[1]), reverse=True)
            leader = candidates_for_bucket[0][2]
            highlight = candidates_for_bucket[0][3]
            if title not in leader['badges']:
                leader['badges'].append(title)
            categorized_picks[bucket_key] = {
                'title': title,
                'product_id': leader['id'],
                'product_name': leader['name'],
                'highlight': highlight,
            }

        _pick_metric_leader('lower_sugar', 'Lower Sugar Option', 'sugar', 'lower', 8.0)
        _pick_metric_leader('lower_sodium', 'Lower Sodium Option', 'sodium', 'lower', 250.0)
        _pick_metric_leader('higher_protein', 'Higher Protein Option', 'protein', 'higher', 10.0)
        _pick_metric_leader('higher_fibre', 'Higher Fibre Option', 'fibre', 'higher', 4.5)

        balanced = [
            item for item in qualified
            if item.get('completeness_pct', 0) >= 70
            and not item.get('contains_artificial_sweeteners')
            and not item.get('contains_synthetic_dyes')
        ]
        if balanced:
            bal = max(balanced, key=lambda item: (item.get('recommendation_score') or 0, item.get('completeness_pct', 0)))
            if 'Better Nutritional Balance' not in bal['badges']:
                bal['badges'].append('Better Nutritional Balance')
            categorized_picks['better_balance'] = {
                'title': 'Better Nutritional Balance',
                'product_id': bal['id'],
                'product_name': bal['name'],
                'highlight': f"{bal['recommendation_score']}/100 with {bal['completeness_label']} completeness",
            }

    if not qualified:
        cat_label = category_info['display_name'].lower()
        if not raw_products:
            notice = (
                f"No comparable {cat_label} products were returned from external food databases right now. "
                "Try refreshing or selecting a related category."
            )
        elif not deduped:
            notice = (
                f"Found {len(raw_products)} {cat_label} products, but none had sufficient nutritional data "
                "per 100g/100ml for an honest comparison."
            )
        else:
            notice = (
                f"Suitable comparable {cat_label} products could not be retrieved under your current filters right now. "
                "Try clearing diet, focus, or allergen filters."
            )
        status = 'no_alternatives'
    else:
        notice = None
        status = 'ready'

    return {
        'status': status,
        'recommendation_mode': recommendation_mode,
        'mode_banner': mode_banner,
        'is_scanned_healthy': is_scanned_healthy,
        'category': category_info,
        'scanned_product': scanned_product,
        'alternatives': qualified[:12],
        'categorized_picks': categorized_picks,
        'error_message': None,
        'notice': notice,
        'total_candidates_checked': len(deduped),
        'category_options': get_category_options(),
        'applied_filters': {
            'focus': focus_filter,
            'diet': active_diet or '',
            'exclude_allergens': active_allergies,
        },
    }


def build_comparison_matrix(scanned_product: dict, selected_alternatives: list[dict]) -> dict:
    """Build a structured side-by-side comparison matrix for the scanned product and selected alternatives."""
    products = [scanned_product] + list(selected_alternatives or [])
    basis = scanned_product.get('basis')
    if basis == 'unavailable' and selected_alternatives:
        basis = selected_alternatives[0].get('basis', 'per 100g')

    rows = []
    metric_defs = [
        ('calories', 'Calories', 'lower'),
        ('sugar', 'Sugar', 'lower'),
        ('protein', 'Protein', 'higher'),
        ('total_fat', 'Total Fat', 'lower'),
        ('saturated_fat', 'Saturated Fat', 'lower'),
        ('sodium', 'Sodium', 'lower'),
        ('fibre', 'Dietary Fibre', 'higher'),
    ]

    scanned_nut = scanned_product.get('nutrients') or {}
    for key, label, direction in metric_defs:
        cells = []
        s_val = scanned_nut.get(key)
        for idx, prod in enumerate(products):
            val = (prod.get('nutrients') or {}).get(key)
            display = _format_nutrient_val(key, val)
            indicator = 'neutral'
            delta_note = ''
            if idx == 0:
                indicator = 'baseline'
            elif val is not None and s_val is not None:
                diff = round(float(val) - float(s_val), 2)
                min_tol = 10.0 if key == 'calories' else (15.0 if key == 'sodium' else 0.4)
                if abs(diff) >= min_tol:
                    if (direction == 'lower' and diff < 0) or (direction == 'higher' and diff > 0):
                        indicator = 'better'
                    else:
                        indicator = 'worse'
                    sign = '+' if diff > 0 else '-'
                    delta_note = f"{sign}{_format_nutrient_val(key, abs(diff))}"
            cells.append({
                'display': display,
                'raw': val,
                'indicator': indicator,
                'delta': delta_note,
            })
        rows.append({'key': key, 'label': f"{label} ({basis})", 'cells': cells})

    rows.append({
        'key': 'allergens',
        'label': 'Allergens',
        'cells': [
            {
                'display': ', '.join(p.get('allergens') or []) or ('None declared' if p.get('allergens_verified') else 'Unverified'),
                'indicator': 'warning' if p.get('allergens') else 'neutral',
                'delta': '',
            }
            for p in products
        ],
    })
    rows.append({
        'key': 'ingredients',
        'label': 'Ingredients Summary',
        'cells': [
            {
                'display': (p.get('ingredients_text') or 'Not provided by source')[:180],
                'indicator': 'warning' if (p.get('contains_artificial_sweeteners') or p.get('contains_synthetic_dyes')) else 'neutral',
                'delta': '',
            }
            for p in products
        ],
    })
    rows.append({
        'key': 'score',
        'label': 'Category Health Score',
        'cells': [
            {
                'display': f"{p['recommendation_score']}/100" if p.get('recommendation_score') is not None else 'Insufficient data',
                'indicator': (
                    'baseline' if idx == 0 else (
                        'better'
                        if p.get('recommendation_score') is not None
                        and scanned_product.get('recommendation_score') is not None
                        and p['recommendation_score'] > scanned_product['recommendation_score']
                        else 'neutral'
                    )
                ),
                'delta': '',
            }
            for idx, p in enumerate(products)
        ],
    })

    return {
        'basis': basis,
        'columns': [
            {
                'id': p.get('id', 'scanned' if idx == 0 else f'alt-{idx}'),
                'name': p.get('name', 'Product'),
                'brand': p.get('brand', ''),
                'image_url': p.get('image_url'),
                'is_scanned': idx == 0,
                'source': p.get('source', ''),
            }
            for idx, p in enumerate(products)
        ],
        'rows': rows,
    }
