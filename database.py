import csv
import os
from pathlib import Path
from flask import current_app
from sqlalchemy import text, inspect
from app import create_app, db
from app.models.ingredient import Ingredient

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CSV_PATH = BASE_DIR / 'data' / 'ingredients.csv'
DEFAULT_FOOD_CSV_PATH = BASE_DIR / 'data' / 'food_ingredients.csv'

REQUIRED_COLUMNS = [
    'name',
    'aliases',
    'e_number',
    'category',
    'safety_level',
    'health_effects',
    'banned_status',
    'allergen_tag',
    'diet_flags'
]

FOOD_REQUIRED_COLUMNS = [
    'name',
    'aliases',
    'e_number',
    'category',
    'safety_level',
    'health_effects',
    'banned_status',
    'allergen_tag',
    'diet_flags',
    'ingredient_type',
    'what_is_it',
    'why_used',
    'common_uses',
    'child_considerations',
    'regular_consumption',
    'source_attribution'
]

ALLOWED_SAFETY_LEVELS = {'Safe', 'Caution', 'Harmful'}


def get_app(app=None):
    """Returns an active Flask application instance."""
    if app is not None:
        return app
    if current_app:
        return current_app._get_current_object()
    return create_app()


def create_tables(app=None):
    """
    Creates all missing database tables and applies non-destructive schema migrations
    to support new Ingredient columns without deleting or recreating the database.
    """
    application = get_app(app)
    with application.app_context():
        # 1. Create any missing tables defined in models
        db.create_all()

        # 2. Check and migrate SQLite columns if ingredients table already existed
        inspector = inspect(db.engine)
        if 'ingredients' in inspector.get_table_names():
            columns = [col['name'] for col in inspector.get_columns('ingredients')]
            
            # Non-destructive migrations for new columns
            alter_statements = []
            if 'aliases' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN aliases VARCHAR(255)")
            if 'safety_level' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN safety_level VARCHAR(30) DEFAULT 'Safe'")
            if 'banned_status' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN banned_status BOOLEAN DEFAULT 0 NOT NULL")
            if 'allergen_tag' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN allergen_tag VARCHAR(255)")
            if 'diet_flags' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN diet_flags VARCHAR(255)")
            if 'notes' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN notes TEXT")
            if 'ingredient_type' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN ingredient_type VARCHAR(50) DEFAULT 'food'")
            if 'what_is_it' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN what_is_it TEXT")
            if 'why_used' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN why_used TEXT")
            if 'common_uses' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN common_uses TEXT")
            if 'child_considerations' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN child_considerations TEXT")
            if 'regular_consumption' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN regular_consumption TEXT")
            if 'source_attribution' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN source_attribution VARCHAR(255) DEFAULT 'FSSAI / Codex Alimentarius / ICMR-NIN'")
            if 'is_approved' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN is_approved BOOLEAN DEFAULT 1 NOT NULL")
            if 'scientific_name' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN scientific_name VARCHAR(150)")
            if 'external_source' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN external_source VARCHAR(120)")
            if 'external_id' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN external_id VARCHAR(120)")
            if 'retrieved_at' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN retrieved_at DATETIME")
            if 'verification_status' not in columns:
                alter_statements.append("ALTER TABLE ingredients ADD COLUMN verification_status VARCHAR(40) DEFAULT 'verified'")

            for stmt in alter_statements:
                with db.engine.connect() as conn:
                    conn.execute(text(stmt))
                    conn.commit()

        # 3. Check and migrate SQLite columns if scans table already existed
        if 'scans' in inspector.get_table_names():
            columns = [col['name'] for col in inspector.get_columns('scans')]
            alter_scans = []
            if 'score' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN score INTEGER DEFAULT 100")
            if 'verdict' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN verdict VARCHAR(50) DEFAULT 'Clean & Safe'")
            if 'scan_date' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN scan_date DATETIME")
            if 'product_name' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN product_name VARCHAR(150) DEFAULT 'Scanned Product'")
            if 'personal_conflicts_json' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN personal_conflicts_json TEXT")
            if 'child_suitability_json' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN child_suitability_json TEXT")
            if 'regular_consumption_json' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN regular_consumption_json TEXT")
            if 'sections_json' not in columns:
                alter_scans.append("ALTER TABLE scans ADD COLUMN sections_json TEXT")

            for stmt in alter_scans:
                with db.engine.connect() as conn:
                    conn.execute(text(stmt))
                    conn.commit()


def parse_boolean(val):
    """Converts boolean string representation into Python bool."""
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ('true', '1', 't', 'yes', 'y'):
        return True
    if s in ('false', '0', 'f', 'no', 'n'):
        return False
    raise ValueError(f"Invalid boolean value for banned_status: '{val}'. Expected 'True' or 'False'.")


def load_ingredients_from_csv(csv_path=None, app=None):
    """
    Reads data/ingredients.csv, validates columns & values, maps to Ingredient model,
    upserts by normalized ingredient name, commits or rolls back, and closes session.
    """
    if csv_path is None:
        target_path = DEFAULT_CSV_PATH
    else:
        target_path = Path(csv_path)
        if not target_path.is_absolute():
            target_path = BASE_DIR / target_path

    if not target_path.exists():
        raise FileNotFoundError(f"Ingredients CSV file not found at: {target_path}")

    application = get_app(app)

    with application.app_context():
        processed_count = 0
        try:
            with open(target_path, mode='r', encoding='utf-8') as f:
                reader = csv.reader(f)
                try:
                    header = next(reader)
                except StopIteration:
                    raise ValueError(f"CSV file '{target_path}' is empty.")

                cleaned_header = [col.strip().lstrip('\ufeff') for col in header]
                if cleaned_header != REQUIRED_COLUMNS:
                    raise ValueError(
                        f"CSV header mismatch in '{target_path}'.\n"
                        f"Expected: {REQUIRED_COLUMNS}\n"
                        f"Received: {cleaned_header}"
                    )

                for row_idx, row in enumerate(reader, start=2):
                    if not row or all(c.strip() == '' for c in row):
                        continue  # Skip blank lines

                    if len(row) != len(REQUIRED_COLUMNS):
                        raise ValueError(
                            f"Row {row_idx} has {len(row)} columns, expected {len(REQUIRED_COLUMNS)}."
                        )

                    row_dict = dict(zip(cleaned_header, [c.strip() for c in row]))

                    name = row_dict['name']
                    if not name:
                        raise ValueError(f"Row {row_idx} is missing a required 'name'.")

                    safety_level = row_dict['safety_level']
                    if safety_level not in ALLOWED_SAFETY_LEVELS:
                        raise ValueError(
                            f"Row {row_idx} ('{name}'): Invalid safety_level '{safety_level}'. "
                            f"Must be one of {sorted(list(ALLOWED_SAFETY_LEVELS))}."
                        )

                    banned_bool = parse_boolean(row_dict['banned_status'])
                    e_number = row_dict['e_number'] or None
                    aliases = row_dict['aliases'] or None
                    category = row_dict['category'] or 'General'
                    health_effects = row_dict['health_effects'] or None
                    allergen_tag = row_dict.get('allergen_tag') or None
                    diet_flags = row_dict.get('diet_flags') or None

                    # Query by normalized unique key
                    existing = Ingredient.query.filter(
                        db.func.lower(Ingredient.name) == name.lower()
                    ).first()

                    if existing:
                        # Update existing record
                        existing.name = name
                        existing.aliases = aliases
                        existing.e_number = e_number
                        existing.category = category
                        existing.safety_level = safety_level
                        existing.safety_rating = safety_level
                        existing.health_effects = health_effects
                        existing.banned_status = banned_bool
                        existing.allergen_tag = allergen_tag
                        existing.diet_flags = diet_flags
                        # Handle absent model fields
                        if not hasattr(existing, 'notes') or existing.notes is None:
                            existing.notes = None
                    else:
                        # Insert new record
                        new_ingredient = Ingredient(
                            name=name,
                            aliases=aliases,
                            e_number=e_number,
                            category=category,
                            safety_level=safety_level,
                            safety_rating=safety_level,
                            health_effects=health_effects,
                            banned_status=banned_bool,
                            allergen_tag=allergen_tag,
                            allergen_type=None,
                            description=None,
                            diet_flags=diet_flags,
                            notes=None
                        )
                        db.session.add(new_ingredient)

                    processed_count += 1

            # Commit transaction on success
            db.session.commit()
            return processed_count

        except Exception:
            db.session.rollback()
            raise
        finally:
            db.session.remove()


def load_food_ingredients_from_csv(csv_path=None, app=None):
    """
    Reads data/food_ingredients.csv, validates columns & values, maps to Ingredient model,
    upserts by normalized ingredient name, commits or rolls back, and closes session.
    """
    if csv_path is None:
        target_path = DEFAULT_FOOD_CSV_PATH
    else:
        target_path = Path(csv_path)
        if not target_path.is_absolute():
            target_path = BASE_DIR / target_path

    if not target_path.exists():
        return 0

    application = get_app(app)

    with application.app_context():
        processed_count = 0
        try:
            with open(target_path, mode='r', encoding='utf-8') as f:
                reader = csv.reader(f)
                try:
                    header = next(reader)
                except StopIteration:
                    return 0

                cleaned_header = [col.strip().lstrip('\ufeff') for col in header]
                for row_idx, row in enumerate(reader, start=2):
                    if not row or all(c.strip() == '' for c in row):
                        continue

                    if len(row) != len(cleaned_header):
                        continue

                    row_dict = dict(zip(cleaned_header, [c.strip() for c in row]))
                    name = row_dict.get('name')
                    if not name:
                        continue

                    safety_level = row_dict.get('safety_level', 'Safe')
                    if safety_level not in ALLOWED_SAFETY_LEVELS:
                        safety_level = 'Safe'

                    banned_bool = parse_boolean(row_dict.get('banned_status', 'False'))
                    e_number = row_dict.get('e_number') or None
                    aliases = row_dict.get('aliases') or None
                    category = row_dict.get('category') or 'Food Ingredients'
                    health_effects = row_dict.get('health_effects') or None
                    allergen_tag = row_dict.get('allergen_tag') or None
                    diet_flags = row_dict.get('diet_flags') or None
                    ingredient_type = row_dict.get('ingredient_type') or 'food'
                    what_is_it = row_dict.get('what_is_it') or None
                    why_used = row_dict.get('why_used') or None
                    common_uses = row_dict.get('common_uses') or None
                    child_considerations = row_dict.get('child_considerations') or None
                    regular_consumption = row_dict.get('regular_consumption') or None
                    source_attribution = row_dict.get('source_attribution') or 'FSSAI / Codex Alimentarius / ICMR-NIN'

                    existing = Ingredient.query.filter(
                        db.func.lower(Ingredient.name) == name.lower()
                    ).first()

                    if existing:
                        existing.name = name
                        if aliases:
                            if existing.aliases and aliases not in existing.aliases:
                                existing.aliases = f"{existing.aliases}, {aliases}"
                            else:
                                existing.aliases = aliases
                        if e_number:
                            existing.e_number = e_number
                        existing.category = category
                        existing.safety_level = safety_level
                        existing.safety_rating = safety_level
                        existing.health_effects = health_effects or existing.health_effects
                        existing.banned_status = banned_bool
                        existing.allergen_tag = allergen_tag or existing.allergen_tag
                        existing.diet_flags = diet_flags or existing.diet_flags
                        existing.ingredient_type = ingredient_type
                        existing.what_is_it = what_is_it or existing.what_is_it
                        existing.why_used = why_used or existing.why_used
                        existing.common_uses = common_uses or existing.common_uses
                        existing.child_considerations = child_considerations or existing.child_considerations
                        existing.regular_consumption = regular_consumption or existing.regular_consumption
                        existing.source_attribution = source_attribution or existing.source_attribution
                        existing.is_approved = True
                    else:
                        new_ingredient = Ingredient(
                            name=name,
                            aliases=aliases,
                            e_number=e_number,
                            category=category,
                            safety_level=safety_level,
                            safety_rating=safety_level,
                            health_effects=health_effects,
                            banned_status=banned_bool,
                            allergen_tag=allergen_tag,
                            allergen_type=None,
                            description=None,
                            diet_flags=diet_flags,
                            notes=None,
                            ingredient_type=ingredient_type,
                            what_is_it=what_is_it,
                            why_used=why_used,
                            common_uses=common_uses,
                            child_considerations=child_considerations,
                            regular_consumption=regular_consumption,
                            source_attribution=source_attribution,
                            is_approved=True
                        )
                        db.session.add(new_ingredient)

                    processed_count += 1

            db.session.commit()
            return processed_count
        except Exception:
            db.session.rollback()
            raise
        finally:
            db.session.remove()


def _seed_supplementary_staples_and_aliases(app=None):
    """Idempotently seed common packaged dried fruits, nuts, seeds, cocoa solids, and normalized IngredientAlias rows."""
    import re
    from app.models.ingredient import IngredientAlias

    application = get_app(app)

    staples = [
        {
            'name': 'Raisin',
            'aliases': 'raisins, dried grapes, sultanas, currants, kishmish, Vitis vinifera',
            'scientific_name': 'Vitis vinifera',
            'category': 'Fruit',
            'safety_level': 'Safe',
            'health_effects': 'Natural dried fruit providing dietary fibre, potassium, and concentrated natural sugars.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Sun-dried or dehydrated grapes used as a naturally sweet whole-food fruit ingredient.',
            'why_used': 'Adds natural sweetness, chewiness, and fruit texture without refined sugar.',
            'common_uses': 'Muesli, granola, trail mix, biscuits, cakes, and snack bars.',
            'child_considerations': 'Whole raisins may be a choking risk for infants/toddlers under 4 years unless finely chopped or softened.',
            'regular_consumption': 'Nutritious in moderate portions; high in natural sugars so rinse teeth after snacking.',
            'source_attribution': 'USDA FoodData Central / ICMR-NIN',
        },
        {
            'name': 'Almond',
            'aliases': 'almonds, badam, roasted almonds, almond meal, Prunus dulcis',
            'scientific_name': 'Prunus dulcis',
            'category': 'Tree Nut',
            'safety_level': 'Safe',
            'health_effects': 'Rich in vitamin E, monounsaturated fats, protein, and fibre; major tree nut allergen.',
            'allergen_tag': 'tree_nuts',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Edible tree nut kernel rich in healthy fats, protein, and micronutrients.',
            'why_used': 'Provides crunch, nutrition, and nutty richness.',
            'common_uses': 'Granola, chocolates, snack bars, baked goods, and nut milks.',
            'child_considerations': 'Whole nuts are a choking hazard for children under 5; serve finely ground or as smooth nut butter if not allergic.',
            'regular_consumption': 'Healthy daily food for non-allergic individuals in moderation.',
            'source_attribution': 'FSSAI / USDA FoodData Central / AAP',
        },
        {
            'name': 'Cashew',
            'aliases': 'cashews, cashew nut, cashew nuts, kaju, Anacardium occidentale',
            'scientific_name': 'Anacardium occidentale',
            'category': 'Tree Nut',
            'safety_level': 'Safe',
            'health_effects': 'Source of unsaturated fats, copper, magnesium, and protein; major tree nut allergen.',
            'allergen_tag': 'tree_nuts',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Creamy kidney-shaped tree nut seed.',
            'why_used': 'Adds creamy texture, crunch, and plant protein.',
            'common_uses': 'Trail mixes, biscuits, sweets, curries, and snacks.',
            'child_considerations': 'Whole cashews are a choking hazard under 5 years; use smooth paste if age-appropriate.',
            'regular_consumption': 'Wholesome in moderate portions for non-allergic people.',
            'source_attribution': 'FSSAI / USDA FoodData Central',
        },
        {
            'name': 'Walnut',
            'aliases': 'walnuts, akhrot, Juglans regia',
            'scientific_name': 'Juglans regia',
            'category': 'Tree Nut',
            'safety_level': 'Safe',
            'health_effects': 'Rich in plant omega-3 (ALA) fatty acids; major tree nut allergen.',
            'allergen_tag': 'tree_nuts',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Nutrient-dense tree nut rich in omega-3 fatty acids.',
            'why_used': 'Adds crunch and healthy fats to cereals and baked goods.',
            'common_uses': 'Cereals, brownies, breads, and snack mixes.',
            'child_considerations': 'Choking hazard if served whole to children under 5 years.',
            'regular_consumption': 'Beneficial whole food in moderate portions.',
            'source_attribution': 'USDA FoodData Central / AAP',
        },
        {
            'name': 'Pistachio',
            'aliases': 'pistachios, pista, Pistacia vera',
            'scientific_name': 'Pistacia vera',
            'category': 'Tree Nut',
            'safety_level': 'Safe',
            'health_effects': 'Contains fibre, potassium, and protein; tree nut allergen.',
            'allergen_tag': 'tree_nuts',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Green tree nut kernel commonly used in snacks and desserts.',
            'why_used': 'Provides colour, crunch, and nutty flavour.',
            'common_uses': 'Sweets, ice creams, trail mixes, and baked snacks.',
            'child_considerations': 'Whole nuts are a choking risk under 5 years.',
            'regular_consumption': 'Suitable in moderation if no tree nut allergy.',
            'source_attribution': 'USDA FoodData Central / FSSAI',
        },
        {
            'name': 'Date',
            'aliases': 'dates, date paste, date syrup, khajoor, Phoenix dactylifera',
            'scientific_name': 'Phoenix dactylifera',
            'category': 'Fruit',
            'safety_level': 'Safe',
            'health_effects': 'Concentrated natural fruit sugar with potassium and dietary fibre.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Sweet dried palm fruit.',
            'why_used': 'Acts as a natural binder and sweetener in bars and cereals.',
            'common_uses': 'Energy bars, muesli, and healthy snacks.',
            'child_considerations': 'Ensure pitted and finely chopped for young children.',
            'regular_consumption': 'Good alternative to refined sugar when eaten in moderation.',
            'source_attribution': 'ICMR-NIN / USDA FoodData Central',
        },
        {
            'name': 'Pumpkin Seed',
            'aliases': 'pumpkin seeds, pepitas, kaddu beej, Cucurbita pepo',
            'scientific_name': 'Cucurbita pepo',
            'category': 'Seed',
            'safety_level': 'Safe',
            'health_effects': 'Rich in zinc, magnesium, iron, and plant protein.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Edible green seed harvested from pumpkins.',
            'why_used': 'Adds crunch, protein, and minerals.',
            'common_uses': 'Granola, multigrain breads, trail mixes, and seed bars.',
            'child_considerations': 'Whole seeds should be finely ground for toddlers under 4 years.',
            'regular_consumption': 'Nutrient-dense seed suitable for regular diets.',
            'source_attribution': 'USDA FoodData Central',
        },
        {
            'name': 'Sunflower Seed',
            'aliases': 'sunflower seeds, surajmukhi beej, Helianthus annuus',
            'scientific_name': 'Helianthus annuus',
            'category': 'Seed',
            'safety_level': 'Safe',
            'health_effects': 'Source of vitamin E, selenium, and healthy unsaturated fats.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Edible seed of the sunflower plant.',
            'why_used': 'Provides nutty crunch and vitamin E.',
            'common_uses': 'Multigrain breads, cereals, and snack mixes.',
            'child_considerations': 'Serve ground or in butter form for toddlers under 4 years.',
            'regular_consumption': 'Wholesome in moderate amounts.',
            'source_attribution': 'USDA FoodData Central',
        },
        {
            'name': 'Flaxseed',
            'aliases': 'flaxseeds, flax seed, linseed, alsi, Linum usitatissimum',
            'scientific_name': 'Linum usitatissimum',
            'category': 'Seed',
            'safety_level': 'Safe',
            'health_effects': 'High in dietary fibre, lignans, and plant omega-3 fatty acids.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Nutrient-rich oilseed high in soluble fibre and ALA omega-3.',
            'why_used': 'Boosts fibre and binding in cereals and baked items.',
            'common_uses': 'Multigrain breads, crackers, granola, and bars.',
            'child_considerations': 'Best consumed ground for digestibility in young children.',
            'regular_consumption': 'Beneficial in small daily servings with adequate water.',
            'source_attribution': 'USDA FoodData Central / ICMR-NIN',
        },
        {
            'name': 'Chia Seed',
            'aliases': 'chia seeds, Salvia hispanica',
            'scientific_name': 'Salvia hispanica',
            'category': 'Seed',
            'safety_level': 'Safe',
            'health_effects': 'Rich in soluble fibre, calcium, and plant omega-3.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Tiny hydrophilic edible seed.',
            'why_used': 'Adds fibre, omega-3 fats, and thickening properties.',
            'common_uses': 'Granola, yogurts, crackers, and smoothies.',
            'child_considerations': 'Should be soaked or mixed into moist foods for young children.',
            'regular_consumption': 'Healthy fibre source when hydrated properly.',
            'source_attribution': 'USDA FoodData Central',
        },
        {
            'name': 'Cranberry',
            'aliases': 'cranberries, dried cranberries, sweetened dried cranberries, Vaccinium macrocarpon',
            'scientific_name': 'Vaccinium macrocarpon',
            'category': 'Fruit',
            'safety_level': 'Safe',
            'health_effects': 'Provides antioxidants; dried commercial versions often include added sugar.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Tart red berry often dried for cereals and trail mixes.',
            'why_used': 'Adds fruity tartness and colour.',
            'common_uses': 'Muesli, trail mixes, cookies, and granola.',
            'child_considerations': 'Chop finely for toddlers; check total sugar if sweetened.',
            'regular_consumption': 'Suitable in moderation.',
            'source_attribution': 'USDA FoodData Central',
        },
        {
            'name': 'Cocoa Butter',
            'aliases': 'cacao butter, theobroma oil',
            'scientific_name': 'Theobroma cacao',
            'category': 'Fat / Confectionery',
            'safety_level': 'Safe',
            'health_effects': 'Natural fat pressed from cocoa beans; contains saturated and monounsaturated fats.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Edible vegetable fat extracted from roasted cocoa beans.',
            'why_used': 'Gives chocolate its smooth melt-in-the-mouth texture.',
            'common_uses': 'Chocolate bars, chocolate chips, and confectionery coatings.',
            'child_considerations': 'Limit chocolate confectionery in children under 2 due to added sugars and trace stimulants.',
            'regular_consumption': 'Consume chocolate products in moderation.',
            'source_attribution': 'Codex Alimentarius / FSSAI',
        },
        {
            'name': 'Cocoa Solids',
            'aliases': 'cocoa mass, cocoa liquor, cocoa powder, cacao solids, chocolate liquor',
            'scientific_name': 'Theobroma cacao',
            'category': 'Confectionery',
            'safety_level': 'Safe',
            'health_effects': 'Rich in polyphenols and trace caffeine/theobromine.',
            'allergen_tag': '',
            'diet_flags': 'vegan,vegetarian',
            'ingredient_type': 'food',
            'what_is_it': 'Ground roasted cocoa bean nibs without added dairy or sugar.',
            'why_used': 'Provides authentic chocolate flavour and colour.',
            'common_uses': 'Dark chocolate, biscuits, cereals, and cocoa drinks.',
            'child_considerations': 'Avoid or limit caffeinated cocoa products for children under 2 years.',
            'regular_consumption': 'Moderate consumption is generally reasonable.',
            'source_attribution': 'Codex Alimentarius / EFSA',
        },
    ]

    with application.app_context():
      try:
        for st in staples:
            existing = Ingredient.query.filter(db.func.lower(Ingredient.name) == st['name'].lower()).first()
            if not existing:
                existing = Ingredient(
                    name=st['name'],
                    aliases=st['aliases'],
                    scientific_name=st['scientific_name'],
                    category=st['category'],
                    safety_level=st['safety_level'],
                    safety_rating=st['safety_level'],
                    health_effects=st['health_effects'],
                    banned_status=False,
                    allergen_tag=st['allergen_tag'],
                    diet_flags=st['diet_flags'],
                    ingredient_type=st['ingredient_type'],
                    what_is_it=st['what_is_it'],
                    why_used=st['why_used'],
                    common_uses=st['common_uses'],
                    child_considerations=st['child_considerations'],
                    regular_consumption=st['regular_consumption'],
                    source_attribution=st['source_attribution'],
                    verification_status='verified',
                    is_approved=True,
                )
                db.session.add(existing)
                db.session.flush()

        # Sync IngredientAlias table cleanly from all Ingredient.aliases and scientific_name
        existing_alias_norms = {
            row[0] for row in db.session.query(IngredientAlias.alias_normalized).all()
        }
        all_ings = Ingredient.query.all()
        for ing in all_ings:
            candidates = []
            if ing.aliases:
                for a in str(ing.aliases).split(','):
                    a_s = a.strip()
                    if a_s:
                        candidates.append((a_s, 'synonym'))
            if ing.scientific_name:
                candidates.append((ing.scientific_name.strip(), 'scientific'))
            if ing.e_number:
                candidates.append((ing.e_number.strip(), 'code'))

            for raw_alias, a_type in candidates:
                norm_a = re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', raw_alias.lower())).strip()
                if not norm_a or len(norm_a) < 2 or norm_a in existing_alias_norms:
                    continue
                existing_alias_norms.add(norm_a)
                db.session.add(IngredientAlias(
                    ingredient_id=ing.id,
                    alias_name=raw_alias[:155],
                    alias_normalized=norm_a[:155],
                    alias_type=a_type,
                    source=ing.source_attribution or 'IngredientIQ Catalog',
                ))
        db.session.commit()
      except Exception:
        db.session.rollback()


def load_all_ingredients(app=None):
    """
    Loads base ingredients from data/ingredients.csv and expanded food ingredients
    from data/food_ingredients.csv into the database.
    """
    c1 = load_ingredients_from_csv(app=app)
    c2 = 0
    if DEFAULT_FOOD_CSV_PATH.exists():
        c2 = load_food_ingredients_from_csv(app=app)
    _seed_supplementary_staples_and_aliases(app=app)
    return c1 + c2


def init_db(app=None, csv_path=None):
    """
    Initializes database tables, loads ingredients from CSV, queries counts,
    and prints verification message.
    """
    application = get_app(app)
    with application.app_context():
        # Step 1: Create all missing tables using create_tables()
        create_tables(application)

        # Step 2: Load or update ingredients
        if csv_path:
            processed_count = load_ingredients_from_csv(csv_path=csv_path, app=application)
        else:
            processed_count = load_all_ingredients(app=application)

        # Step 3: Query the database to count the ingredient records
        total_count = Ingredient.query.count()

        # Step 4: Print clear verification message showing CSV records and total stored
        print(
            f"Database initialization complete: Processed {processed_count} CSV records. "
            f"Total ingredients stored in database: {total_count}."
        )
        return total_count


if __name__ == '__main__':
    init_db()
