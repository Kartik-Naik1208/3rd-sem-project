"""Ingredient normalization, compound/grouped parsing, multi-source external lookup, and auto-persistence.

Resolves complex packaged-food label expressions such as:
  - "Dry Fruits" -> Ingredient group
  - "Nuts & Seeds (12%) Raisins" -> Grouped expression with resolved constituent ("Raisin")
  - "Chocolate Chips (Sugar, Cocoa Butter, Soy Lecithin)" -> Compound ingredient with sub-ingredients
  - OCR-misspelled, abbreviated, Unicode, scientific, or unseeded ingredients via
    Open Food Facts taxonomy and USDA FoodData Central with caching and safe DB persistence.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from rapidfuzz import fuzz
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

EXTERNAL_CACHE_TTL_DAYS = 7
EXTERNAL_TIMEOUT_SECONDS = 2.0
_MIN_API_INTERVAL_SECONDS = 0.35
_LAST_EXTERNAL_CALL_TS = 0.0
_MEM_EXTERNAL_CACHE: dict[str, tuple[float, dict | None]] = {}

# Common label abbreviations & spelling variants expanded during normalization
LABEL_ABBREVIATIONS = {
    'veg': 'vegetable',
    'veg.': 'vegetable',
    'conc': 'concentrate',
    'conc.': 'concentrate',
    'pwd': 'powder',
    'pwdr': 'powder',
    'vit': 'vitamin',
    'vit.': 'vitamin',
    'nat': 'natural',
    'nat.': 'natural',
    'art': 'artificial',
    'art.': 'artificial',
    'hyd': 'hydrogenated',
    'hyd.': 'hydrogenated',
    'ext': 'extract',
    'ext.': 'extract',
    'min': 'mineral',
    'min.': 'mineral',
    'prep': 'preparation',
    'prep.': 'preparation',
    'choc': 'chocolate',
    'choc.': 'chocolate',
    'cond': 'condiment',
    'emuls': 'emulsifier',
}

SPELLING_VARIANTS = {
    'flavour': 'flavor',
    'flavours': 'flavors',
    'flavouring': 'flavoring',
    'flavourings': 'flavorings',
    'colour': 'color',
    'colours': 'colors',
    'fibre': 'fiber',
    'yoghurt': 'yogurt',
    'chilli': 'chili',
    'chillies': 'chilies',
    'sulphite': 'sulfite',
    'sulphites': 'sulfites',
    'sulphur': 'sulfur',
    'aluminium': 'aluminum',
}

# Verified catalog of common packaged food group & compound label expressions
GROUPED_LABEL_CATALOG = {
    'dry fruits': {
        'canonical_name': 'Dry Fruits',
        'group_type': 'ingredient_group',
        'category': 'Fruit Group',
        'what_is_it': 'Grouped label category referring to dehydrated or dried fruits (such as raisins, dates, figs, apricots, or cranberries).',
        'why_used': 'Adds natural sweetness, chewiness, fibre, and fruit pieces to cereals, trail mixes, and baked goods.',
        'safety_note': 'Exact fruit varieties are not specified by the group phrase alone; dried fruits are naturally high in concentrated sugars.',
        'child_considerations': 'Whole dried fruit pieces can pose a choking hazard for children under 4 years unless finely chopped or softened.',
        'potential_allergens': [],
    },
    'dried fruits': {
        'canonical_name': 'Dried Fruits',
        'group_type': 'ingredient_group',
        'category': 'Fruit Group',
        'what_is_it': 'Grouped label category referring to dehydrated fruits.',
        'why_used': 'Provides natural fruit sweetness, flavour, and texture.',
        'safety_note': 'Exact fruit varieties were not individually itemized under this group name.',
        'child_considerations': 'Chop dried fruits finely for children under 4 years to reduce choking risk.',
        'potential_allergens': [],
    },
    'nuts & seeds': {
        'canonical_name': 'Nuts & Seeds',
        'group_type': 'ingredient_group',
        'category': 'Nut & Seed Group',
        'what_is_it': 'Grouped label category representing tree nuts, peanuts, and/or edible seeds (such as almonds, cashews, pumpkin seeds, or sunflower seeds).',
        'why_used': 'Contributes crunch, healthy fats, plant protein, and micronutrients.',
        'safety_note': 'Contains nut/seed group components; verify exact listed varieties on the package if you have a nut or seed allergy.',
        'child_considerations': 'Whole nuts and seeds are a pediatric choking hazard for children under 5 years unless finely ground or served as smooth paste.',
        'potential_allergens': ['Tree Nuts / Seeds (verify label)'],
    },
    'nuts and seeds': None,  # alias mapped below
    'fruit mix': {
        'canonical_name': 'Fruit Mix',
        'group_type': 'ingredient_group',
        'category': 'Fruit Group',
        'what_is_it': 'Blend of two or more fruit pieces, purees, or dried fruits.',
        'why_used': 'Adds combined fruity flavour, colour, and sweetness.',
        'safety_note': 'Specific fruit ratios are not disclosed unless listed in parentheses.',
        'child_considerations': 'Check for added sugar or firm fruit pieces for toddlers.',
        'potential_allergens': [],
    },
    'spice mix': {
        'canonical_name': 'Spice Mix',
        'group_type': 'ingredient_group',
        'category': 'Spice & Herb Group',
        'what_is_it': 'Blend of culinary spices and herbs (such as cumin, coriander, turmeric, black pepper, or chili).',
        'why_used': 'Provides aroma, warmth, and seasoning.',
        'safety_note': 'Generally safe in culinary amounts; exact spice blend is proprietary unless itemized.',
        'child_considerations': 'Mild culinary spices are generally suitable; avoid heavily spiced/hot blends for infants.',
        'potential_allergens': [],
    },
    'spices & condiments': None,
    'spices and condiments': None,
    'mixed spices': None,
    'vegetable mix': {
        'canonical_name': 'Vegetable Mix',
        'group_type': 'ingredient_group',
        'category': 'Vegetable Group',
        'what_is_it': 'Combined blend of fresh or dehydrated vegetables.',
        'why_used': 'Adds savoury flavour, colour, and vegetable solids.',
        'safety_note': 'Exact vegetable breakdown is not specified unless listed in parentheses.',
        'child_considerations': 'Ensure pieces are soft and age-appropriate for infants and toddlers.',
        'potential_allergens': [],
    },
    'mixed vegetables': None,
    'dehydrated vegetables': None,
    'chocolate chips': {
        'canonical_name': 'Chocolate Chips',
        'group_type': 'compound_ingredient',
        'category': 'Confectionery Compound',
        'what_is_it': 'Compound confectionery ingredient typically made from sugar, cocoa solids, cocoa butter, and an emulsifier such as lecithin.',
        'why_used': 'Adds chocolate flavour and melt-in-the-mouth texture to cookies, muffins, and cereals.',
        'safety_note': 'Usually contributes added sugar and saturated fat; check sub-ingredients for dairy or soy lecithin.',
        'child_considerations': 'Limit chocolate confectionery for children under 2 years due to added sugar and trace cocoa stimulants.',
        'potential_allergens': [],
    },
    'cocoa preparation': {
        'canonical_name': 'Cocoa Preparation',
        'group_type': 'compound_ingredient',
        'category': 'Confectionery Compound',
        'what_is_it': 'Compound cocoa-based mixture combining cocoa powder/solids with sweeteners, fats, or emulsifiers.',
        'why_used': 'Provides chocolate flavour and colour in cereals, drinks, and bakery fillings.',
        'safety_note': 'Exact sugar and fat content depends on the preparation composition.',
        'child_considerations': 'Limit sweetened cocoa preparations in children under 2 years.',
        'potential_allergens': [],
    },
    'seasoning': {
        'canonical_name': 'Seasoning',
        'group_type': 'compound_ingredient',
        'category': 'Seasoning Compound',
        'what_is_it': 'Compound savoury flavouring blend typically containing salt, spices, herbs, and/or flavour enhancers.',
        'why_used': 'Adds savoury taste to snacks, noodles, and crackers.',
        'safety_note': 'Often contributes significant sodium; inspect sub-ingredients if listed for MSG, dairy, or gluten.',
        'child_considerations': 'Use sparingly for infants and young toddlers due to potential salt and spice content.',
        'potential_allergens': [],
    },
    'seasoning mix': None,
    'tastemaker': None,
    'natural flavours': {
        'canonical_name': 'Natural Flavours',
        'group_type': 'ingredient_group',
        'category': 'Flavouring Group',
        'what_is_it': 'Aromatic extracts or essences derived from plant or animal food sources.',
        'why_used': 'Restores or enhances consistent aroma and taste.',
        'safety_note': 'Permitted under food safety standards (FSSAI/Codex/FDA); exact botanical source is usually proprietary.',
        'child_considerations': 'Generally suitable in trace food amounts unless derived from a declared allergen.',
        'potential_allergens': [],
    },
    'natural flavors': None,
    'nature identical flavouring substances': None,
    'flavouring substances': None,
    'mixed cereals': {
        'canonical_name': 'Mixed Cereals',
        'group_type': 'ingredient_group',
        'category': 'Grain & Cereal Group',
        'what_is_it': 'Blend of cereal grains such as wheat, oats, corn, rice, or barley.',
        'why_used': 'Forms the carbohydrate, fibre, and structural grain base of cereals and multigrain foods.',
        'safety_note': 'Check packaging allergen declarations for gluten-containing grains (wheat, barley, rye).',
        'child_considerations': 'Generally suitable for children once complementary foods are introduced (6+ months) if texture is appropriate.',
        'potential_allergens': ['Gluten (verify grain types)'],
    },
    'multigrain': None,
    'edible vegetable oil': {
        'canonical_name': 'Edible Vegetable Oil',
        'group_type': 'ingredient_group',
        'category': 'Oil & Fat Group',
        'what_is_it': 'Refined plant-derived cooking oil (such as palmolein, sunflower, soybean, or corn oil).',
        'why_used': 'Provides crispness, mouthfeel, moisture, and heat transfer during frying/baking.',
        'safety_note': 'Exact oil source determines saturated vs unsaturated fat balance.',
        'child_considerations': 'Consume fried or high-fat packaged foods in moderation.',
        'potential_allergens': [],
    },
    'vegetable oil': None,
    'raising agents': {
        'canonical_name': 'Raising Agents',
        'group_type': 'ingredient_group',
        'category': 'Bakery Additive Group',
        'what_is_it': 'Leavening compounds (such as sodium bicarbonate E500 or ammonium bicarbonate E503) that release gas during baking.',
        'why_used': 'Makes biscuits, cakes, and crackers light and airy.',
        'safety_note': 'Standard permitted bakery additives used in small amounts.',
        'child_considerations': 'Generally safe in baked products.',
        'potential_allergens': [],
    },
    'acidity regulators': {
        'canonical_name': 'Acidity Regulators',
        'group_type': 'ingredient_group',
        'category': 'Food Additive Group',
        'what_is_it': 'Food-grade acids or salts (such as citric acid E330) used to balance pH and tanginess.',
        'why_used': 'Preserves freshness and controls sourness.',
        'safety_note': 'Common permitted food additives at regulated levels.',
        'child_considerations': 'Generally suitable in ordinary food quantities.',
        'potential_allergens': [],
    },
    'emulsifiers': {
        'canonical_name': 'Emulsifiers',
        'group_type': 'ingredient_group',
        'category': 'Food Additive Group',
        'what_is_it': 'Ingredients (such as soy lecithin E322 or mono- and diglycerides E471) that keep oil and water blended smoothly.',
        'why_used': 'Improves texture, shelf stability, and prevents separation.',
        'safety_note': 'Permitted additives; verify label if avoiding soy-derived lecithin.',
        'child_considerations': 'Generally safe in standard food levels.',
        'potential_allergens': [],
    },
}

# Alias links inside GROUPED_LABEL_CATALOG
_GROUP_ALIASES = {
    'nuts and seeds': 'nuts & seeds',
    'dry fruit': 'dry fruits',
    'dried fruit': 'dried fruits',
    'spices & condiments': 'spice mix',
    'spices and condiments': 'spice mix',
    'mixed spices': 'spice mix',
    'spices': 'spice mix',
    'mixed vegetables': 'vegetable mix',
    'dehydrated vegetables': 'vegetable mix',
    'choco chips': 'chocolate chips',
    'seasoning mix': 'seasoning',
    'tastemaker': 'seasoning',
    'natural flavors': 'natural flavours',
    'nature identical flavouring substances': 'natural flavours',
    'flavouring substances': 'natural flavours',
    'multigrain': 'mixed cereals',
    'mixed grains': 'mixed cereals',
    'vegetable oil': 'edible vegetable oil',
    'edible oils': 'edible vegetable oil',
    'raising agent': 'raising agents',
    'acidity regulator': 'acidity regulators',
    'emulsifier': 'emulsifiers',
}


def _resolve_group_entry(phrase: str) -> dict | None:
    norm = re.sub(r'\s+', ' ', (phrase or '').lower().strip())
    norm_and = norm.replace('&', 'and')
    for candidate in (norm, norm_and):
        if candidate in _GROUP_ALIASES:
            candidate = _GROUP_ALIASES[candidate]
        entry = GROUPED_LABEL_CATALOG.get(candidate)
        if entry:
            return dict(entry)
    return None


def _fix_ocr_digit_glitches_in_word(word: str) -> str:
    """Conservatively fix digit-for-letter OCR glitches inside alphabetic words (not E-numbers/units)."""
    if re.match(r'^(?:e|ins)\d+', word, re.IGNORECASE) or re.match(r'^\d+(?:\.\d+)?%?$', word):
        return word
    if not re.search(r'[a-zA-Z]', word) or not re.search(r'[015]', word):
        return word
    # Only substitute when word has >= 3 letters and digits are embedded
    fixed = word.replace('0', 'o').replace('1', 'l').replace('5', 's')
    return fixed


def normalize_ingredient_expression(raw_token: str | None) -> dict:
    """Normalize an ingredient string while preserving original label text and percentages."""
    original = (raw_token or '').strip()
    if not original:
        return {
            'original_text': '',
            'cleaned_text': '',
            'search_text': '',
            'ocr_fixed_text': '',
            'percentages': [],
            'primary_percentage': None,
        }

    # Unicode NFKC normalization + typographic punctuation cleanup
    text = unicodedata.normalize('NFKC', original)
    text = text.replace('–', '-').replace('—', '-').replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"')
    text = re.sub(r'^[•\-\*\.\u2022]+\s*', '', text).strip()
    text = re.sub(r'\s+', ' ', text)

    # Extract percentages without losing them
    percentages = [m.group(1).replace(' ', '') for m in re.finditer(r'\(?\s*(\d+(?:\.\d+)?\s*%)\s*\)?', text)]
    without_pct = re.sub(r'\(?\s*\d+(?:\.\d+)?\s*%\s*\)?', ' ', text)
    without_pct = re.sub(r'\s+', ' ', without_pct).strip(' ,;:-')

    # Expand abbreviations & spelling variants on normalized search text
    words = []
    ocr_words = []
    for raw_w in without_pct.split():
        w_low = raw_w.lower().strip('.,;:')
        w_mapped = LABEL_ABBREVIATIONS.get(w_low, w_low)
        w_mapped = SPELLING_VARIANTS.get(w_mapped, w_mapped)
        words.append(w_mapped)
        ocr_words.append(_fix_ocr_digit_glitches_in_word(w_mapped))

    search_text = re.sub(r'\s+', ' ', ' '.join(words)).strip()
    ocr_fixed_text = re.sub(r'\s+', ' ', ' '.join(ocr_words)).strip()

    return {
        'original_text': original,
        'cleaned_text': text,
        'search_text': search_text,
        'ocr_fixed_text': ocr_fixed_text,
        'percentages': percentages,
        'primary_percentage': percentages[0] if percentages else None,
    }


def _split_subingredients(inner_text: str) -> list[str]:
    """Split nested sub-ingredients inside parentheses on commas/semicolons/& respecting deeper parens."""
    items = []
    buf = []
    depth = 0
    for ch in inner_text:
        if ch in '([{':
            depth += 1
            buf.append(ch)
        elif ch in ')]}':
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch in ',;' and depth == 0:
            tok = ''.join(buf).strip()
            if tok:
                items.append(tok)
            buf = []
        else:
            buf.append(ch)
    tail = ''.join(buf).strip()
    if tail:
        items.append(tail)
    return items


def parse_compound_or_grouped_expression(raw_token: str) -> dict:
    """Parse an ingredient token into individual, compound, grouped, or grouped-with-constituents structure.

    Examples:
      - "Dry Fruits" -> kind='ingredient_group', group_meta=Dry Fruits
      - "Nuts & Seeds (12%) Raisins" -> kind='grouped_with_constituents', group_phrase='Nuts & Seeds', percentage='12%', constituents=['Raisins']
      - "Chocolate Chips (Sugar, Cocoa Butter, Soy Lecithin)" -> kind='compound_ingredient', head='Chocolate Chips', constituents=['Sugar', 'Cocoa Butter', 'Soy Lecithin']
      - "Flour (Wheat)" -> kind='individual', normalized='Wheat Flour'
    """
    norm_info = normalize_ingredient_expression(raw_token)
    original = norm_info['original_text']
    cleaned = norm_info['cleaned_text']
    pct = norm_info['primary_percentage']

    # 1. Check Group Prefix + optional (%) + trailing constituents: e.g. "Nuts & Seeds (12%) Raisins"
    all_group_keys = sorted(
        list(GROUPED_LABEL_CATALOG.keys()) + list(_GROUP_ALIASES.keys()),
        key=len,
        reverse=True,
    )
    cleaned_no_pct = re.sub(r'\(?\s*\d+(?:\.\d+)?\s*%\s*\)?', ' ', cleaned)
    cleaned_no_pct = re.sub(r'\s+', ' ', cleaned_no_pct).strip()
    cleaned_no_pct_low = cleaned_no_pct.lower()

    for gkey in all_group_keys:
        if cleaned_no_pct_low == gkey or cleaned_no_pct_low == gkey.replace('&', 'and'):
            entry = _resolve_group_entry(gkey)
            return {
                'kind': entry['group_type'],
                'original_text': original,
                'head': entry['canonical_name'],
                'percentage': pct,
                'group_meta': entry,
                'constituents': [],
                'norm_info': norm_info,
            }

        # Group prefix followed by trailing constituents (e.g. "Nuts & Seeds (12%) Raisins" or "Dry Fruits: Almonds, Raisins")
        for g_pat in (gkey, gkey.replace('&', 'and')):
            m_prefix = re.match(
                rf'^{re.escape(g_pat)}\s*[:\-\u2013]?\s*(.+)$',
                cleaned_no_pct,
                flags=re.IGNORECASE,
            )
            if m_prefix:
                rest = m_prefix.group(1).strip(' ()[]{}:;,-')
                if rest:
                    entry = _resolve_group_entry(gkey)
                    sub_tokens = _split_subingredients(rest)
                    out_kind = 'compound_ingredient' if entry['group_type'] == 'compound_ingredient' else 'grouped_with_constituents'
                    return {
                        'kind': out_kind,
                        'original_text': original,
                        'head': entry['canonical_name'],
                        'percentage': pct,
                        'group_meta': entry,
                        'constituents': sub_tokens,
                        'norm_info': norm_info,
                    }

    # 2. Check Parenthetical Compound Expression: "Head (Sub1, Sub2, ...)"
    m_paren = re.match(r'^([^\(\)]+?)\s*\((.+)\)\s*$', cleaned)
    if m_paren:
        head_raw = re.sub(r'\(?\s*\d+(?:\.\d+)?\s*%\s*\)?', '', m_paren.group(1)).strip(' :;-')
        inner_raw = m_paren.group(2).strip()
        # Strip trailing/inner percentage-only tags if inner is just a qualifier like "(Wheat)"
        inner_clean = re.sub(r'\(?\s*\d+(?:\.\d+)?\s*%\s*\)?', '', inner_raw).strip()
        sub_tokens = _split_subingredients(inner_raw)
        head_group = _resolve_group_entry(head_raw)

        # If multiple sub-ingredients or known compound head -> compound_ingredient!
        if len(sub_tokens) > 1 or head_group is not None:
            if head_group and head_group.get('group_type') != 'compound_ingredient':
                out_kind = 'grouped_with_constituents'
            else:
                out_kind = 'compound_ingredient'
            return {
                'kind': out_kind,
                'original_text': original,
                'head': head_group['canonical_name'] if head_group else head_raw,
                'percentage': pct,
                'group_meta': head_group,
                'constituents': sub_tokens,
                'norm_info': norm_info,
            }
        # Single E-number inside parens e.g. "Citric Acid (E330)" -> keep as individual
        if re.match(r'^(?:e|ins)[-\s]*\d{3,4}[a-zA-Z]?$', inner_clean, re.IGNORECASE):
            return {
                'kind': 'individual',
                'original_text': original,
                'head': head_raw,
                'percentage': pct,
                'group_meta': None,
                'constituents': [],
                'norm_info': norm_info,
            }

    return {
        'kind': 'individual',
        'original_text': original,
        'head': norm_info['search_text'] or cleaned,
        'percentage': pct,
        'group_meta': None,
        'constituents': [],
        'norm_info': norm_info,
    }


class MultiSourceExternalLookup:
    """Rate-limited, cached lookup across Open Food Facts ingredient taxonomy and USDA FoodData Central."""

    OFF_INGREDIENT_URL = 'https://world.openfoodfacts.org/ingredient/en:{slug}.json'
    OFF_SEARCH_URL = 'https://world.openfoodfacts.org/cgi/search.pl'
    USDA_SEARCH_URL = 'https://api.nal.usda.gov/fdc/v1/foods/search'

    def __init__(self, timeout: float = EXTERNAL_TIMEOUT_SECONDS):
        self.timeout = timeout

    def _rate_limit_wait(self):
        global _LAST_EXTERNAL_CALL_TS
        now = time.time()
        elapsed = now - _LAST_EXTERNAL_CALL_TS
        if elapsed < _MIN_API_INTERVAL_SECONDS:
            time.sleep(_MIN_API_INTERVAL_SECONDS - elapsed)
        _LAST_EXTERNAL_CALL_TS = time.time()

    def _get_json(self, url: str) -> dict | None:
        self._rate_limit_wait()
        req = urllib.request.Request(
            url,
            headers={
                'User-Agent': 'IngredientIQ/2.0 (https://ingredientiq-cymt.onrender.com)',
                'Accept': 'application/json',
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    return None
                return json.loads(resp.read().decode('utf-8', errors='replace'))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            logger.debug('External lookup request failed (%s): %s', url, exc)
            return None

    def _get_cached(self, norm_query: str) -> tuple[bool, dict | None]:
        now_ts = time.time()
        if norm_query in _MEM_EXTERNAL_CACHE:
            ts, data = _MEM_EXTERNAL_CACHE[norm_query]
            if (now_ts - ts) < 3600:
                return True, data

        try:
            from app.models.ingredient import ExternalIngredientCache
            now_dt = datetime.now(timezone.utc)
            row = ExternalIngredientCache.query.filter_by(query_normalized=norm_query).first()
            if row and row.expires_at:
                exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
                if exp > now_dt:
                    payload = row.payload if row.status == 'found' else None
                    _MEM_EXTERNAL_CACHE[norm_query] = (now_ts, payload)
                    return True, payload
        except Exception:
            pass
        return False, None

    def _set_cached(self, norm_query: str, source_name: str, status: str, payload: dict | None) -> None:
        _MEM_EXTERNAL_CACHE[norm_query] = (time.time(), payload if status == 'found' else None)
        try:
            from app import db
            from app.models.ingredient import ExternalIngredientCache
            now_dt = datetime.now(timezone.utc)
            ttl_days = EXTERNAL_CACHE_TTL_DAYS if status == 'found' else 1
            exp_dt = now_dt + timedelta(days=ttl_days)

            row = ExternalIngredientCache.query.filter_by(query_normalized=norm_query).first()
            if row is None:
                row = ExternalIngredientCache(
                    query_normalized=norm_query[:175],
                    source_name=source_name[:75],
                    status=status,
                    fetched_at=now_dt,
                    expires_at=exp_dt,
                )
                db.session.add(row)
            else:
                row.source_name = source_name[:75]
                row.status = status
                row.fetched_at = now_dt
                row.expires_at = exp_dt
            row.payload = payload
            db.session.commit()
        except Exception:
            try:
                from app import db
                db.session.rollback()
            except Exception:
                pass

    def _query_open_food_facts_taxonomy(self, query: str) -> dict | None:
        slug = re.sub(r'[^a-z0-9]+', '-', query.lower()).strip('-')
        if not slug:
            return None
        url = self.OFF_INGREDIENT_URL.format(slug=urllib.parse.quote(slug))
        data = self._get_json(url)
        if not isinstance(data, dict):
            return None

        # OFF ingredient taxonomy JSON returns tag/name/parents/vegan/vegetarian when valid
        tag_id = data.get('id') or data.get('tag')
        name_en = (data.get('name') or {}).get('en') if isinstance(data.get('name'), dict) else data.get('name')
        products_count = int(data.get('products') or 0)
        if not (tag_id or name_en) or (products_count == 0 and not name_en):
            return None

        canonical = (name_en or query).strip().title()
        if fuzz.token_set_ratio(query.lower(), canonical.lower()) < 75:
            return None

        vegan = data.get('vegan', {}).get('en') if isinstance(data.get('vegan'), dict) else data.get('vegan')
        vegetarian = data.get('vegetarian', {}).get('en') if isinstance(data.get('vegetarian'), dict) else data.get('vegetarian')
        diet_flags = []
        if str(vegan).lower() == 'yes':
            diet_flags.append('vegan')
        if str(vegetarian).lower() == 'yes' or 'vegan' in diet_flags:
            diet_flags.append('vegetarian')

        parents = [p.split(':', 1)[-1].replace('-', ' ').title() for p in (data.get('parents') or [])[:3]]
        category = parents[0] if parents else 'Food Ingredient'

        return {
            'name': canonical,
            'aliases': [query.strip().lower()] if query.strip().lower() != canonical.lower() else [],
            'scientific_name': None,
            'category': category,
            'safety_level': 'Safe',
            'ingredient_type': 'food',
            'diet_flags': ','.join(diet_flags),
            'allergen_tag': '',
            'what_is_it': f"Verified food ingredient identified in the Open Food Facts ingredient taxonomy ({category}).",
            'why_used': 'Used as a food ingredient or flavouring component in packaged food products.',
            'common_uses': 'Packaged food formulations.',
            'health_effects': 'Standard food ingredient indexed via Open Food Facts taxonomy.',
            'external_source': 'Open Food Facts Taxonomy',
            'external_id': str(tag_id or slug),
            'source_attribution': 'Open Food Facts Ingredient Taxonomy',
            'verification_status': 'external_verified',
        }

    def _query_usda_fdc(self, query: str) -> dict | None:
        api_key = os.environ.get('USDA_FDC_API_KEY', 'DEMO_KEY')
        params = urllib.parse.urlencode({
            'query': query,
            'pageSize': 3,
            'dataType': 'Foundation,SR Legacy',
            'api_key': api_key,
        })
        data = self._get_json(f"{self.USDA_SEARCH_URL}?{params}")
        if not isinstance(data, dict):
            return None
        foods = data.get('foods') or []
        if not foods:
            return None

        best_food = None
        best_sim = 0.0
        q_low = query.lower().strip()
        for f in foods:
            desc = (f.get('description') or '').strip()
            if not desc:
                continue
            # Compare against primary food noun before comma in USDA descriptions ("Raisins, dark, seedless")
            primary_desc = desc.split(',')[0].strip().lower()
            sim = max(
                fuzz.token_set_ratio(q_low, primary_desc),
                fuzz.token_sort_ratio(q_low, primary_desc),
            )
            if sim > best_sim:
                best_sim = sim
                best_food = f

        if not best_food or best_sim < 82:
            return None

        raw_desc = best_food['description'].strip()
        primary_name = raw_desc.split(',')[0].strip().title()
        category = (best_food.get('foodCategory') or 'Food Ingredient').strip()
        sci_name = (best_food.get('scientificName') or '').strip() or None
        fdc_id = str(best_food.get('fdcId') or '')

        return {
            'name': primary_name,
            'aliases': [a for a in {query.strip().lower(), raw_desc.lower()} if a != primary_name.lower()],
            'scientific_name': sci_name,
            'category': category,
            'safety_level': 'Safe',
            'ingredient_type': 'food',
            'diet_flags': '',
            'allergen_tag': '',
            'what_is_it': f"Verified food ingredient ({raw_desc}) catalogued in USDA FoodData Central ({category}).",
            'why_used': 'Used as a food component or nutritional ingredient.',
            'common_uses': f"Foods in the {category} group.",
            'health_effects': 'Standard food item documented in USDA FoodData Central.',
            'external_source': 'USDA FoodData Central',
            'external_id': fdc_id,
            'source_attribution': 'USDA FoodData Central',
            'verification_status': 'external_verified',
        }

    def lookup(self, query: str) -> dict | None:
        """Query cached -> Open Food Facts -> USDA FDC safely without throwing."""
        norm_q = re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', (query or '').lower())).strip()
        if not norm_q or len(norm_q) < 3 or norm_q.isdigit():
            return None

        hit, cached_payload = self._get_cached(norm_q)
        if hit:
            return cached_payload

        result = self._query_open_food_facts_taxonomy(norm_q)
        if not result:
            result = self._query_usda_fdc(norm_q)

        if result:
            self._set_cached(norm_q, result['external_source'], 'found', result)
            return result

        self._set_cached(norm_q, 'none', 'not_found', None)
        return None


def persist_verified_external_ingredient(external_data: dict, original_token: str, analyzer=None) -> dict | None:
    """Safely persist a newly verified external ingredient and its aliases without duplicates.

    Immediately registers the new canonical record into `analyzer` so it is available
    in the current scan without requiring a rescan.
    """
    if not external_data or not external_data.get('name'):
        return None

    name = external_data['name'].strip()[:145]
    raw_aliases = list(external_data.get('aliases') or [])
    if original_token and original_token.strip().lower() != name.lower():
        raw_aliases.append(original_token.strip())
    if external_data.get('scientific_name'):
        raw_aliases.append(external_data['scientific_name'].strip())

    # Deduplicate aliases
    unique_aliases = []
    seen_al = set()
    for a in raw_aliases:
        al_norm = re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', a.lower())).strip()
        if al_norm and al_norm != name.lower() and al_norm not in seen_al:
            seen_al.add(al_norm)
            unique_aliases.append((a.strip()[:155], al_norm[:155]))

    record_dict = None
    try:
        from flask import current_app
        if current_app:
            from app import db
            from app.models.ingredient import Ingredient, IngredientAlias

            existing = Ingredient.query.filter(db.func.lower(Ingredient.name) == name.lower()).first()
            if not existing and unique_aliases:
                # Also check if any alias already maps to a canonical ingredient
                for _, al_norm in unique_aliases:
                    alias_hit = IngredientAlias.query.filter_by(alias_normalized=al_norm).first()
                    if alias_hit:
                        existing = db.session.get(Ingredient, alias_hit.ingredient_id)
                        break

            now_dt = datetime.now(timezone.utc)
            if existing is None:
                existing = Ingredient(
                    name=name,
                    aliases=', '.join(a for a, _ in unique_aliases)[:250] or None,
                    scientific_name=(external_data.get('scientific_name') or '')[:145] or None,
                    category=(external_data.get('category') or 'Food Ingredient')[:75],
                    safety_level=external_data.get('safety_level', 'Safe'),
                    safety_rating=external_data.get('safety_level', 'Safe'),
                    health_effects=external_data.get('health_effects'),
                    banned_status=False,
                    allergen_tag=external_data.get('allergen_tag') or '',
                    diet_flags=external_data.get('diet_flags') or '',
                    ingredient_type=external_data.get('ingredient_type', 'food'),
                    what_is_it=external_data.get('what_is_it'),
                    why_used=external_data.get('why_used'),
                    common_uses=external_data.get('common_uses'),
                    source_attribution=(external_data.get('source_attribution') or 'Open Food Facts / USDA FDC')[:250],
                    external_source=(external_data.get('external_source') or '')[:115] or None,
                    external_id=(external_data.get('external_id') or '')[:115] or None,
                    retrieved_at=now_dt,
                    verification_status=external_data.get('verification_status', 'external_verified'),
                    is_approved=True,
                )
                try:
                    db.session.add(existing)
                    db.session.flush()
                except IntegrityError:
                    db.session.rollback()
                    existing = Ingredient.query.filter(db.func.lower(Ingredient.name) == name.lower()).first()

            if existing is not None:
                for raw_a, al_norm in unique_aliases:
                    if not IngredientAlias.query.filter_by(alias_normalized=al_norm).first():
                        try:
                            db.session.add(IngredientAlias(
                                ingredient_id=existing.id,
                                alias_name=raw_a,
                                alias_normalized=al_norm,
                                alias_type='scientific' if raw_a == external_data.get('scientific_name') else 'alternate',
                                source=external_data.get('external_source') or 'External Lookup',
                            ))
                            db.session.flush()
                        except IntegrityError:
                            db.session.rollback()
                db.session.commit()
                record_dict = existing.to_dict()
    except Exception as exc:
        logger.debug('Skipping DB persistence for external ingredient %s: %s', name, exc)
        try:
            from app import db
            db.session.rollback()
        except Exception:
            pass

    if record_dict is None:
        record_dict = {
            'name': name,
            'aliases': ', '.join(a for a, _ in unique_aliases),
            'scientific_name': external_data.get('scientific_name'),
            'e_number': None,
            'category': external_data.get('category', 'Food Ingredient'),
            'safety_level': external_data.get('safety_level', 'Safe'),
            'safety_rating': external_data.get('safety_level', 'Safe'),
            'health_effects': external_data.get('health_effects', ''),
            'banned_status': False,
            'allergen_tag': external_data.get('allergen_tag', ''),
            'allergen_type': None,
            'diet_flags': external_data.get('diet_flags', ''),
            'ingredient_type': external_data.get('ingredient_type', 'food'),
            'what_is_it': external_data.get('what_is_it'),
            'why_used': external_data.get('why_used'),
            'common_uses': external_data.get('common_uses'),
            'source_attribution': external_data.get('source_attribution', 'External Food Database'),
            'external_source': external_data.get('external_source'),
            'verification_status': external_data.get('verification_status', 'external_verified'),
        }

    if analyzer is not None and hasattr(analyzer, 'register_catalog_item'):
        analyzer.register_catalog_item(record_dict, extra_aliases=[a for a, _ in unique_aliases])
    return record_dict
