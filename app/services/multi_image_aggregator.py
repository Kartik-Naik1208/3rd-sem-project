"""Multi-image OCR aggregation, conflict detection, and unified product builder.

Combines OCR output from multiple views of the same packaged food product
(front label, back ingredients, nutrition table, allergen statements, zoom crops)
into one deduplicated, conflict-checked, source-tracked product record.
"""

from __future__ import annotations

import re
from rapidfuzz import fuzz

from app.services.analyzer_service import (
    IngredientAnalyzer,
    clean_text,
    extract_ingredient_region,
    extract_nutrition_facts,
    filter_label_noise,
    is_nutrition_or_metadata_token,
    split_ingredient_tokens,
)
from app.services.recommendation_service import classify_product_category


GENERIC_PRODUCT_NAMES = {'scanned item', 'scanned product', 'sample product', 'food product', ''}

ALLERGEN_DECLARATION_MAP = {
    'Peanuts': ('peanut', 'peanuts', 'groundnut', 'groundnuts'),
    'Milk': ('milk', 'dairy', 'lactose', 'whey', 'casein', 'butter', 'cheese', 'milk solids'),
    'Gluten': ('gluten', 'wheat', 'barley', 'rye', 'maida', 'semolina', 'spelt', 'triticale'),
    'Soy': ('soy', 'soya', 'soybean', 'soybeans', 'soy lecithin'),
    'Eggs': ('egg', 'eggs', 'albumen'),
    'Tree Nuts': ('almond', 'almonds', 'cashew', 'cashews', 'walnut', 'walnuts', 'hazelnut', 'pistachio', 'pecan', 'tree nut', 'tree nuts'),
    'Sesame': ('sesame', 'sesame seeds', 'tahini'),
    'Fish': ('fish', 'anchovy', 'salmon', 'tuna'),
    'Shellfish': ('shrimp', 'prawn', 'crab', 'lobster', 'crustacean', 'shellfish'),
    'Sulfites': ('sulfite', 'sulphite', 'metabisulfite', 'sulphur dioxide'),
}


def _photo_label(res: dict) -> str:
    idx = res.get('index', 1)
    fname = res.get('filename') or f'image_{idx}'
    return f"Photo {idx} ({fname})"


def _normalize_compare_str(val: str | None) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9\s]', ' ', (val or '').lower())).strip()


def _mark_text_duplicates(image_results: list[dict]) -> list[dict]:
    """Detect near-identical text captures across distinct image files."""
    accepted_texts: list[tuple[str, str]] = []
    updated = []

    for item in image_results:
        copy_item = dict(item)
        if copy_item.get('status') in ('duplicate', 'failed', 'unreadable'):
            updated.append(copy_item)
            continue

        norm_txt = _normalize_compare_str(copy_item.get('raw_text', ''))
        dup_of = None
        if len(norm_txt) >= 35:
            for prev_label, prev_txt in accepted_texts:
                if fuzz.ratio(norm_txt, prev_txt) >= 96:
                    dup_of = prev_label
                    break
        if dup_of:
            copy_item['status'] = 'duplicate'
            copy_item['roles'] = ['Duplicate']
            copy_item['error'] = f"Contains virtually identical text to {dup_of}."
        else:
            accepted_texts.append((_photo_label(copy_item), norm_txt))
        updated.append(copy_item)
    return updated


def detect_product_mismatch(image_results: list[dict], user_product_name: str | None = None) -> dict:
    """Detect when uploaded images clearly depict different products rather than sides of one product.

    Only flags mismatches when multiple images carry explicit conflicting product
    identities (different barcodes, incompatible explicit brands, or distinct
    product titles belonging to unrelated categories). Side/back photos containing
    only Ingredients or Nutrition tables never trigger false mismatches.
    """
    processed = [r for r in image_results if r.get('status') in ('processed', 'partial')]
    if len(processed) < 2:
        return {'detected': False, 'reason': '', 'conflicting_pairs': [], 'image_identities': []}

    identities = []
    for r in processed:
        secs = r.get('sections') or {}
        raw_txt = r.get('raw_text') or ''
        pname = (secs.get('product_name') or '').strip()
        brand = (secs.get('brand') or '').strip()
        barcode = (secs.get('barcode') or '').strip()

        cat_guess = None
        # Only infer category from product title / strong header signals for mismatch detection
        if pname or brand:
            cat_info = classify_product_category(f"{brand} {pname}", extracted_text=raw_txt[:220])
            if cat_info.get('is_confident') or cat_info.get('is_non_food'):
                cat_guess = cat_info.get('category_key') or ('non_food' if cat_info.get('is_non_food') else None)

        identities.append({
            'label': _photo_label(r),
            'product_name': pname,
            'brand': brand,
            'barcode': barcode,
            'category_key': cat_guess,
        })

    conflicts = []

    # 1. Explicit conflicting EAN/UPC barcodes across photos
    barcoded = [i for i in identities if i['barcode']]
    if len(barcoded) >= 2:
        first_bc = barcoded[0]
        for other in barcoded[1:]:
            if other['barcode'] != first_bc['barcode']:
                conflicts.append(
                    f"{first_bc['label']} shows barcode {first_bc['barcode']}, while {other['label']} shows {other['barcode']}."
                )

    # 2. Explicit conflicting Brand names
    branded = [i for i in identities if i['brand']]
    if len(branded) >= 2:
        b0 = branded[0]
        b0_norm = _normalize_compare_str(b0['brand'])
        for other in branded[1:]:
            b_norm = _normalize_compare_str(other['brand'])
            if b0_norm and b_norm and fuzz.token_set_ratio(b0_norm, b_norm) < 55:
                conflicts.append(
                    f"{b0['label']} identifies brand '{b0['brand']}', while {other['label']} identifies '{other['brand']}'."
                )

    # 3. Conflicting strong product names / incompatible food categories across front-panel images
    named = [i for i in identities if i['product_name'] and len(_normalize_compare_str(i['product_name'])) >= 5]
    if len(named) >= 2:
        n0 = named[0]
        n0_norm = _normalize_compare_str(n0['product_name'])
        for other in named[1:]:
            n_norm = _normalize_compare_str(other['product_name'])
            sim = fuzz.token_set_ratio(n0_norm, n_norm)
            if sim < 40 and n0['category_key'] and other['category_key'] and n0['category_key'] != other['category_key']:
                conflicts.append(
                    f"{n0['label']} appears to be '{n0['product_name']}' ({n0['category_key']}), "
                    f"whereas {other['label']} appears to be '{other['product_name']}' ({other['category_key']})."
                )

    detected = len(conflicts) > 0
    reason = (
        "Possible different products detected across uploaded images: " + " ".join(conflicts)
        if detected
        else ""
    )
    return {
        'detected': detected,
        'reason': reason,
        'conflicting_pairs': conflicts,
        'image_identities': identities,
    }


def merge_product_metadata(image_results: list[dict], user_product_name: str | None = None) -> dict:
    """Resolve unified product name, brand, net weight, serving size, and manufacturing details."""
    processed = sorted(
        [r for r in image_results if r.get('status') in ('processed', 'partial')],
        key=lambda r: float(r.get('readability_score') or 0.0),
        reverse=True,
    )

    resolved = {
        'product_name': '',
        'brand': '',
        'net_weight': '',
        'serving_size': '',
        'manufacturing_info': '',
        'barcode': '',
        'marketing_text': '',
    }
    sources: dict[str, list[str]] = {k: [] for k in resolved}
    observed_values: dict[str, list[tuple[str, str]]] = {k: [] for k in ('brand', 'net_weight', 'serving_size')}

    for res in processed:
        secs = res.get('sections') or {}
        label = _photo_label(res)
        for field in resolved:
            val = (secs.get(field) or '').strip()
            if not val:
                continue
            if not resolved[field]:
                resolved[field] = val
            if label not in sources[field]:
                sources[field].append(label)
            if field in observed_values:
                observed_values[field].append((val, label))

    # Explicit user-provided product name overrides generic heuristic when meaningful
    cleaned_user_name = (user_product_name or '').strip()
    if cleaned_user_name and cleaned_user_name.lower() not in GENERIC_PRODUCT_NAMES:
        resolved['product_name'] = cleaned_user_name
        sources['product_name'] = ['User Input'] + sources['product_name']
    elif not resolved['product_name']:
        resolved['product_name'] = cleaned_user_name or 'Scanned Product'

    # Detect non-trivial metadata conflicts across images (e.g. different net weights or serving sizes)
    metadata_conflicts = []
    for field, pairs in observed_values.items():
        if len(pairs) < 2:
            continue
        base_norm = _normalize_compare_str(pairs[0][0])
        divergent = [(v, lbl) for v, lbl in pairs[1:] if fuzz.token_set_ratio(base_norm, _normalize_compare_str(v)) < 75]
        if divergent:
            all_desc = ", ".join(f"{lbl}: '{v}'" for v, lbl in [pairs[0]] + divergent)
            metadata_conflicts.append({
                'field': field.replace('_', ' ').title(),
                'values': [{'value': v, 'source': lbl} for v, lbl in [pairs[0]] + divergent],
                'note': f"Conflicting {field.replace('_', ' ')} detected across images ({all_desc}).",
            })

    return {
        'metadata': resolved,
        'sources': sources,
        'conflicts': metadata_conflicts,
    }


def _extract_tokens_for_image(raw_text: str, sections: dict) -> list[str]:
    """Extract ordered ingredient candidate tokens from a single image safely."""
    if not raw_text:
        return []

    blocks = sections.get('ingredients_blocks') or []
    if blocks:
        region = ', '.join(blocks)
    else:
        # Handle continuation images that contain comma/semicolon ingredient lists without repeating "Ingredients:" header
        has_nut_only = bool(sections.get('nutrition')) and not sections.get('ingredients')
        if has_nut_only:
            return []
        region = extract_ingredient_region(raw_text)

    cleaned = clean_text(region)
    if not cleaned:
        return []

    raw_items = split_ingredient_tokens(cleaned)
    filtered = filter_label_noise(raw_items)
    tokens = []
    seen_local = set()

    for item in filtered:
        item_clean = re.sub(r'\s*\(\s*[eE]\s*\d{3,4}[a-zA-Z]?\s*\)', '', item).strip()
        trimmed = re.sub(r'[\[\]\{\}\*]', '', item_clean).strip()
        trimmed = re.sub(r'\s+', ' ', trimmed)
        if not trimmed or len(trimmed) < 2 or trimmed.isdigit():
            continue
        if is_nutrition_or_metadata_token(trimmed):
            continue
        key = trimmed.lower()
        if key not in seen_local:
            seen_local.add(key)
            tokens.append(trimmed)
    return tokens


def merge_ingredients_across_images(
    image_results: list[dict],
    extra_raw_text: str = '',
    analyzer: IngredientAnalyzer | None = None,
) -> dict:
    """Merge ingredient lists across images with overlap stitching, deduplication, and source tracking."""
    per_image_lists: list[tuple[str, list[str]]] = []

    for res in image_results:
        if res.get('status') not in ('processed', 'partial'):
            continue
        secs = res.get('sections') or {}
        toks = _extract_tokens_for_image(res.get('raw_text') or '', secs)
        if toks:
            per_image_lists.append((_photo_label(res), toks))

    if extra_raw_text and extra_raw_text.strip():
        from app.services.ocr_service import OCRService
        extra_secs = OCRService.detect_sections(extra_raw_text)
        extra_toks = _extract_tokens_for_image(extra_raw_text, extra_secs)
        if extra_toks:
            per_image_lists.append(('Submitted Text', extra_toks))

    # Ordered boundary-aware merge + global deduplication (canonical + normalized text)
    merged_tokens: list[str] = []
    token_sources: dict[str, list[str]] = {}
    seen_norm_to_index: dict[str, int] = {}
    seen_canonical_to_index: dict[str, int] = {}

    for src_label, tok_list in per_image_lists:
        # Check up to 3-token suffix-prefix overlap cleanly
        start_idx = 0
        if merged_tokens and tok_list:
            max_k = min(3, len(merged_tokens), len(tok_list))
            for k in range(max_k, 0, -1):
                tail = [t.lower() for t in merged_tokens[-k:]]
                head = [t.lower() for t in tok_list[:k]]
                if tail == head:
                    start_idx = k
                    # Record provenance on overlapping shared tokens too
                    for overlap_tok in tok_list[:k]:
                        o_key = overlap_tok.lower()
                        if o_key in seen_norm_to_index and src_label not in token_sources.get(o_key, []):
                            token_sources.setdefault(o_key, []).append(src_label)
                    break

        for tok in tok_list[start_idx:]:
            tok_l = tok.lower()
            canon_key = None
            if analyzer is not None:
                try:
                    matched, _, status = analyzer.match_ingredient_detailed(tok)
                    if matched and status != 'OCR issue':
                        canon_key = matched['name'].strip().lower()
                except Exception:
                    canon_key = None

            if tok_l in seen_norm_to_index:
                existing_key = merged_tokens[seen_norm_to_index[tok_l]].lower()
                if src_label not in token_sources.get(existing_key, []):
                    token_sources.setdefault(existing_key, []).append(src_label)
                continue
            if canon_key and canon_key in seen_canonical_to_index:
                existing_idx = seen_canonical_to_index[canon_key]
                existing_key = merged_tokens[existing_idx].lower()
                if src_label not in token_sources.get(existing_key, []):
                    token_sources.setdefault(existing_key, []).append(src_label)
                continue

            new_idx = len(merged_tokens)
            merged_tokens.append(tok)
            seen_norm_to_index[tok_l] = new_idx
            if canon_key:
                seen_canonical_to_index[canon_key] = new_idx
            token_sources[tok_l] = [src_label]

    return {
        'tokens': merged_tokens,
        'ingredient_line': ', '.join(merged_tokens),
        'sources': token_sources,
        'image_ingredient_counts': {src: len(lst) for src, lst in per_image_lists},
    }


def _normalize_metric_amount(key: str, amount: float | None, unit: str) -> tuple[float | None, str]:
    """Convert comparable nutrient units (kJ->kcal, sodium g->mg, macro mg->g) consistently."""
    if amount is None:
        return None, unit
    u = (unit or '').lower()
    val = float(amount)
    if key == 'calories' and u == 'kj':
        return round(val / 4.184, 1), 'kcal'
    if key == 'sodium' and u == 'g':
        return round(val * 1000.0, 1), 'mg'
    if key not in ('calories', 'sodium') and u == 'mg':
        return round(val / 1000.0, 2), 'g'
    return round(val, 2), u


def merge_nutrition_across_images(image_results: list[dict], extra_raw_text: str = '') -> dict:
    """Aggregate per-image nutrition tables strictly respecting nutritional basis & conflict tracking."""
    sources_extracted: list[dict] = []

    for res in image_results:
        if res.get('status') not in ('processed', 'partial'):
            continue
        raw = res.get('raw_text') or ''
        if not raw.strip():
            continue
        nf = extract_nutrition_facts(raw)
        if nf.get('is_available') and nf.get('present_count', 0) > 0:
            sources_extracted.append({
                'label': _photo_label(res),
                'readability': float(res.get('readability_score') or 0.0),
                'nf': nf,
            })

    if extra_raw_text and extra_raw_text.strip():
        nf_extra = extract_nutrition_facts(extra_raw_text)
        if nf_extra.get('is_available') and nf_extra.get('present_count', 0) > 0:
            sources_extracted.append({
                'label': 'Submitted Text',
                'readability': 999.0,
                'nf': nf_extra,
            })

    if not sources_extracted:
        return {
            'nutrition_facts': {
                'is_available': False,
                'present_count': 0,
                'basis': 'per 100g',
                'has_per_serving': False,
                'serving_size': 'Not specified',
                'unavailable_message': 'Nutrition information unavailable',
                'unavailable_reason': 'Nutrition table could not be reliably extracted from any uploaded image.',
                'items': [],
                'source_map': {},
            },
            'conflicts': [],
            'sources': {},
            'mixed_basis_warning': None,
        }

    # Group by basis and choose the primary comparable basis (prefer per 100g/100ml over per serving)
    bases_present = {s['nf'].get('basis', 'per 100g') for s in sources_extracted}
    mixed_basis_warning = None
    if 'per 100g' in bases_present:
        primary_basis = 'per 100g'
    elif 'per 100ml' in bases_present:
        primary_basis = 'per 100ml'
    else:
        primary_basis = next(iter(bases_present))

    if len(bases_present) > 1:
        mixed_basis_warning = (
            f"Different nutritional bases were detected across images ({', '.join(sorted(bases_present))}). "
            f"Aggregated values use {primary_basis} only so per-serving and per-100g numbers are never mixed."
        )

    compatible_sources = [s for s in sources_extracted if s['nf'].get('basis', 'per 100g') == primary_basis]
    compatible_sources.sort(key=lambda s: (s['nf'].get('present_count', 0), s['readability']), reverse=True)

    # Merge each nutrient key cleanly across compatible sources
    base_items_template = compatible_sources[0]['nf']['items']
    merged_items = []
    source_map: dict[str, list[str]] = {}
    nutrition_conflicts: list[dict] = []

    serving_size = next(
        (s['nf'].get('serving_size') for s in compatible_sources if s['nf'].get('serving_size') and s['nf'].get('serving_size') != 'Not specified'),
        'Not specified',
    )
    has_per_serving = any(s['nf'].get('has_per_serving') for s in compatible_sources)

    for tmpl in base_items_template:
        key = tmpl['key']
        readings = []
        for src in compatible_sources:
            match_item = next((it for it in src['nf']['items'] if it['key'] == key and it.get('is_present')), None)
            if match_item:
                norm_amt, norm_unit = _normalize_metric_amount(key, match_item.get('amount'), match_item.get('unit', ''))
                readings.append({
                    'item': match_item,
                    'norm_amount': norm_amt,
                    'norm_unit': norm_unit,
                    'source': src['label'],
                    'readability': src['readability'],
                })

        if not readings:
            merged_items.append(dict(tmpl, is_present=False, value='Not reported', amount=None, unit='', level_badge=None, source_images=[]))
            continue

        # Sort readings by highest OCR readability for best accuracy when resolving
        readings.sort(key=lambda r: r['readability'], reverse=True)
        primary_read = readings[0]
        item_copy = dict(primary_read['item'])
        item_sources = list(dict.fromkeys(r['source'] for r in readings))
        item_copy['source_images'] = item_sources
        source_map[key] = item_sources

        # Conflict check if multiple readings exist for the same nutrient on same basis
        if len(readings) >= 2 and primary_read['norm_amount'] is not None:
            p_val = primary_read['norm_amount']
            tol = max(0.5, 0.12 * abs(p_val))
            if key == 'sodium':
                tol = max(25.0, 0.12 * abs(p_val))
            elif key == 'calories':
                tol = max(15.0, 0.10 * abs(p_val))

            conflicting = [r for r in readings[1:] if r['norm_amount'] is not None and abs(r['norm_amount'] - p_val) > tol]
            if conflicting:
                all_vals = [
                    {'value': f"{r['norm_amount']} {r['norm_unit']}", 'source': r['source']}
                    for r in readings
                ]
                nutrition_conflicts.append({
                    'key': key,
                    'metric': item_copy['name'],
                    'basis': primary_basis,
                    'selected_value': f"{p_val} {primary_read['norm_unit']}",
                    'selected_source': primary_read['source'],
                    'values': all_vals,
                    'note': f"{item_copy['name']} ({primary_basis}) differs across images: " + "; ".join(f"{v['source']}={v['value']}" for v in all_vals),
                })

        merged_items.append(item_copy)

    present_count = sum(1 for it in merged_items if it.get('is_present'))
    unified_nf = {
        'is_available': present_count > 0,
        'present_count': present_count,
        'basis': primary_basis,
        'has_per_serving': has_per_serving,
        'serving_size': serving_size,
        'unavailable_message': '' if present_count > 0 else 'Nutrition information unavailable',
        'unavailable_reason': '',
        'items': merged_items,
        'source_map': source_map,
    }

    return {
        'nutrition_facts': unified_nf,
        'conflicts': nutrition_conflicts,
        'sources': source_map,
        'mixed_basis_warning': mixed_basis_warning,
    }


def merge_allergens_across_images(image_results: list[dict], extra_raw_text: str = '') -> dict:
    """Aggregate Contains, May Contain, and Allergy Advice statements across all photos."""
    contains_list = []
    may_contain_list = []
    allergy_advice_list = []
    allergen_sources: dict[str, list[str]] = {}
    has_explicit_allergen_section = False
    has_ingredients_section = False

    def _scan_text_for_allergens(text_block: str, src_label: str):
        nonlocal has_explicit_allergen_section
        lower = (text_block or '').lower()
        for allergen_name, kws in ALLERGEN_DECLARATION_MAP.items():
            if any(re.search(rf'\b{re.escape(kw)}\b', lower) for kw in kws):
                allergen_sources.setdefault(allergen_name, [])
                if src_label not in allergen_sources[allergen_name]:
                    allergen_sources[allergen_name].append(src_label)
                has_explicit_allergen_section = True

    for res in image_results:
        if res.get('status') not in ('processed', 'partial'):
            continue
        secs = res.get('sections') or {}
        label = _photo_label(res)
        if secs.get('ingredients'):
            has_ingredients_section = True
        if secs.get('contains'):
            has_explicit_allergen_section = True
            contains_list.append(secs['contains'].strip())
            _scan_text_for_allergens(secs['contains'], label)
        if secs.get('may_contain'):
            has_explicit_allergen_section = True
            may_contain_list.append(secs['may_contain'].strip())
            _scan_text_for_allergens(secs['may_contain'], label)
        if secs.get('allergens'):
            has_explicit_allergen_section = True
            allergy_advice_list.append(secs['allergens'].strip())
            _scan_text_for_allergens(secs['allergens'], label)

    if extra_raw_text and extra_raw_text.strip():
        from app.services.ocr_service import OCRService
        extra_secs = OCRService.detect_sections(extra_raw_text)
        if extra_secs.get('ingredients'):
            has_ingredients_section = True
        for field, target in (('contains', contains_list), ('may_contain', may_contain_list), ('allergens', allergy_advice_list)):
            if extra_secs.get(field):
                has_explicit_allergen_section = True
                target.append(extra_secs[field].strip())
                _scan_text_for_allergens(extra_secs[field], 'Submitted Text')

    # Deduplicate statements while preserving insertion order
    contains_unique = list(dict.fromkeys(c for c in contains_list if c))
    may_contain_unique = list(dict.fromkeys(m for m in may_contain_list if m))
    advice_unique = list(dict.fromkeys(a for a in allergy_advice_list if a))

    data_complete = has_ingredients_section and has_explicit_allergen_section
    limitation_note = ''
    if not has_ingredients_section and not has_explicit_allergen_section:
        limitation_note = 'Neither an ingredient list nor an explicit allergen declaration could be read across the uploaded images; cannot confirm allergen-free status.'
    elif not has_explicit_allergen_section:
        limitation_note = 'No explicit "Contains" or "May Contain" statement was detected; allergens listed are inferred only from recognized ingredients.'

    return {
        'contains_statements': contains_unique,
        'may_contain_statements': may_contain_unique,
        'advice_statements': advice_unique,
        'declared_allergens': sorted(allergen_sources.keys()),
        'sources': allergen_sources,
        'data_complete': data_complete,
        'limitation_note': limitation_note,
    }


def _format_unified_text_for_analysis(
    metadata_res: dict,
    ingredients_res: dict,
    nutrition_res: dict,
    allergens_res: dict,
) -> str:
    """Synthesize a clean structured text document representing the unified product label."""
    lines = []
    meta = metadata_res['metadata']

    if meta.get('product_name') and meta['product_name'].lower() not in GENERIC_PRODUCT_NAMES:
        lines.append(f"Product Name: {meta['product_name']}")
    if meta.get('brand'):
        lines.append(f"Brand: {meta['brand']}")
    if meta.get('net_weight'):
        lines.append(f"Net Weight: {meta['net_weight']}")

    if ingredients_res['ingredient_line']:
        lines.append(f"Ingredients: {ingredients_res['ingredient_line']}")

    if allergens_res['contains_statements']:
        lines.append(f"Contains: {'; '.join(allergens_res['contains_statements'])}")
    if allergens_res['may_contain_statements']:
        lines.append(f"May Contain: {'; '.join(allergens_res['may_contain_statements'])}")
    if allergens_res['advice_statements']:
        lines.append(f"Allergy Advice: {'; '.join(allergens_res['advice_statements'])}")

    nf = nutrition_res['nutrition_facts']
    if nf.get('is_available'):
        basis = nf.get('basis', 'per 100g')
        lines.append(f"Nutrition Facts ({basis}):")
        if nf.get('serving_size') and nf.get('serving_size') != 'Not specified':
            lines.append(f"Serving Size: {nf['serving_size']}")
        for item in nf.get('items', []):
            if item.get('is_present'):
                lines.append(f"{item['name']}: {item['value']}")

    return "\n".join(lines).strip()


def aggregate_scan_images(
    image_results: list[dict],
    user_product_name: str | None = None,
    extra_raw_text: str = '',
    analyzer: IngredientAnalyzer | None = None,
) -> dict:
    """Aggregate per-image OCR results into a complete unified multi-image product record."""
    deduped_results = _mark_text_duplicates(image_results or [])
    mismatch = detect_product_mismatch(deduped_results, user_product_name=user_product_name)
    metadata_res = merge_product_metadata(deduped_results, user_product_name=user_product_name)
    ingredients_res = merge_ingredients_across_images(deduped_results, extra_raw_text=extra_raw_text, analyzer=analyzer)
    nutrition_res = merge_nutrition_across_images(deduped_results, extra_raw_text=extra_raw_text)
    allergens_res = merge_allergens_across_images(deduped_results, extra_raw_text=extra_raw_text)

    unified_text = _format_unified_text_for_analysis(metadata_res, ingredients_res, nutrition_res, allergens_res)
    if not unified_text:
        # Preserve any readable raw lines if structured headers weren't explicit
        fallback_parts = [r.get('raw_text', '').strip() for r in deduped_results if r.get('status') in ('processed', 'partial') and r.get('raw_text')]
        if extra_raw_text and extra_raw_text.strip():
            fallback_parts.append(extra_raw_text.strip())
        unified_text = "\n".join(fallback_parts).strip()

    processed_count = sum(1 for r in deduped_results if r.get('status') in ('processed', 'partial'))
    duplicate_count = sum(1 for r in deduped_results if r.get('status') == 'duplicate')
    failed_count = sum(1 for r in deduped_results if r.get('status') in ('failed', 'unreadable'))

    return {
        'unified_product_name': metadata_res['metadata']['product_name'],
        'metadata': metadata_res['metadata'],
        'metadata_sources': metadata_res['sources'],
        'metadata_conflicts': metadata_res['conflicts'],
        'product_mismatch': mismatch,
        'ingredients': ingredients_res,
        'nutrition': nutrition_res,
        'allergens': allergens_res,
        'unified_extracted_text': unified_text,
        'image_results': deduped_results,
        'image_summary': {
            'total_uploaded': len(deduped_results),
            'processed_count': processed_count,
            'duplicate_count': duplicate_count,
            'failed_count': failed_count,
        },
    }
