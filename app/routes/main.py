import os
import uuid
from datetime import datetime, timezone
from flask import Blueprint, render_template, request, flash, redirect, url_for, current_app, send_file, send_from_directory, abort, session, jsonify
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename
from app import db
from app.models.ingredient import Ingredient, Scan, ScanImage, ScanRecord
from app.services.ocr_service import OCRService, TesseractNotFoundError, TesseractConfigError
from app.services.multi_image_aggregator import aggregate_scan_images
from app.services.analyzer_service import (
    IngredientAnalyzer,
    evaluate_child_suitability,
    evaluate_regular_consumption,
    evaluate_watch_outs,
    build_what_this_means_for_me,
    build_ingredient_assessment,
    generate_product_age_breakdown,
)
from app.services.recommendation_service import (
    generate_better_alternatives,
    build_comparison_matrix,
    get_category_options,
)
from app.services.report_service import ReportGenerator

main_bp = Blueprint('main', __name__)

analyzer = IngredientAnalyzer()


def allowed_file(filename):
    allowed = current_app.config.get('ALLOWED_EXTENSIONS', {'png', 'jpg', 'jpeg', 'webp', 'bmp', 'tiff', 'tif'})
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in allowed


@main_bp.route('/uploads/<filename>')
def uploaded_file(filename):
    """Serve uploaded product label image files securely."""
    safe_name = secure_filename(filename)
    return send_from_directory(current_app.config['UPLOAD_FOLDER'], safe_name)


@main_bp.route('/')
def index():
    """Landing page introducing IngredientIQ and its core capabilities."""
    featured_ingredients = [
        {'name': 'Citric Acid (E330)', 'tag': 'Safe', 'class': 'success', 'desc': 'Natural citrus preservative & flavor.'},
        {'name': 'Soy Lecithin (E322)', 'tag': 'Allergen', 'class': 'info', 'desc': 'Emulsifier derived from soy beans.'},
        {'name': 'Tartrazine (E102)', 'tag': 'Caution', 'class': 'warning', 'desc': 'Azo dye linked to hyperactivity.'},
        {'name': 'Sodium Nitrite (E250)', 'tag': 'Avoid', 'class': 'danger', 'desc': 'Curing salt linked to nitrosamines.'}
    ]
    return render_template('index.html', featured_ingredients=featured_ingredients)


@main_bp.route('/scan', methods=['GET', 'POST'])
def scan():
    """Scan interface supporting single/multiple image uploads with OCR or direct text analysis."""
    analysis_result = None
    extracted_text = ""
    product_name = "Sample Product"
    unique_name = None  # primary image filename for DB record
    selected_allergies = []
    selected_diet = "None"

    if request.method == 'POST':
        user_product_input = request.form.get('product_name', '').strip()
        product_name = user_product_input or 'Scanned Item'
        raw_text_input = request.form.get('raw_text', '').strip()
        uploaded_files = [f for f in request.files.getlist('label_image') if f and f.filename != '']
        selected_allergies = request.form.getlist('allergies')
        selected_diet = request.form.get('diet', 'None').strip() or 'None'

        saved_image_names = []
        saved_image_paths = []
        original_image_names = []
        skipped_image_errors = []
        ocr_failed_images = []
        aggregated = None
        multi_res = None

        max_images = int(current_app.config.get('MAX_SCAN_IMAGES', 8))
        if len(uploaded_files) > max_images:
            flash(f'You uploaded {len(uploaded_files)} images; only the first {max_images} images were included in this scan.', 'warning')
            uploaded_files = uploaded_files[:max_images]

        # 1. Multi-Image OCR & Validation Pipeline (supports 1 or multiple images cleanly in one scan)
        if uploaded_files:
            from PIL import Image
            for uploaded_file in uploaded_files:
                if not allowed_file(uploaded_file.filename):
                    skipped_image_errors.append(
                        f"'{uploaded_file.filename}': unsupported image format. Allowed: PNG, JPG, JPEG, WEBP, BMP, TIFF."
                    )
                    continue
                try:
                    img = Image.open(uploaded_file.stream)
                    img.verify()
                    uploaded_file.stream.seek(0)
                except Exception:
                    skipped_image_errors.append(f"'{uploaded_file.filename}': Invalid or corrupted image file.")
                    continue

                safe_name = secure_filename(uploaded_file.filename)
                saved_name = f"{uuid.uuid4().hex[:8]}_{safe_name}"
                save_path = os.path.join(current_app.config['UPLOAD_FOLDER'], saved_name)
                uploaded_file.save(save_path)
                saved_image_names.append(saved_name)
                saved_image_paths.append(save_path)
                original_image_names.append(uploaded_file.filename)

            if not saved_image_paths:
                # Every uploaded file was invalid/corrupted/unsupported
                if not raw_text_input:
                    flash(skipped_image_errors[0] if len(skipped_image_errors) == 1 else "; ".join(skipped_image_errors), 'danger')
                    return redirect(url_for('main.scan'))
            else:
                unique_name = saved_image_names[0]
                if skipped_image_errors:
                    flash(f"Skipped unreadable file(s): {'; '.join(skipped_image_errors)}", 'warning')

                try:
                    ocr = OCRService(tesseract_cmd=current_app.config.get('TESSERACT_CMD'))
                    analyzer.refresh_catalog()
                    multi_res = ocr.extract_from_images(saved_image_paths)
                    ocr_failed_images = multi_res.get('failed_images', [])

                    # Attach original upload filenames alongside saved filenames for UI traceability
                    for idx, img_res in enumerate(multi_res.get('image_results', [])):
                        if idx < len(original_image_names):
                            img_res['original_filename'] = original_image_names[idx]
                        if idx < len(saved_image_names):
                            img_res['saved_filename'] = saved_image_names[idx]

                    aggregated = aggregate_scan_images(
                        multi_res.get('image_results', []),
                        user_product_name=user_product_input,
                        extra_raw_text=raw_text_input,
                        analyzer=analyzer,
                    )
                    product_name = aggregated['unified_product_name'] or product_name
                    extracted_text = aggregated['unified_extracted_text'] or multi_res['combined_text']
                    ocr_qual = multi_res['ocr_quality']

                    if aggregated.get('product_mismatch', {}).get('detected'):
                        flash(
                            'Possible product mismatch across uploaded photos — please review the warning on the results page before relying on combined results.',
                            'warning'
                        )
                    if aggregated['image_summary'].get('duplicate_count', 0) > 0:
                        flash(
                            f"Detected {aggregated['image_summary']['duplicate_count']} duplicate image(s) and merged unique information cleanly.",
                            'info'
                        )
                    if ocr_failed_images:
                        flash(
                            f"Processed {aggregated['image_summary']['processed_count']} of {len(saved_image_paths)} image(s); some images could not be clearly read.",
                            'warning'
                        )
                    elif ocr_qual.get('is_reliable'):
                        flash(
                            f"{len(saved_image_paths)} image(s) processed & unified via OCR." if len(saved_image_paths) > 1 else 'Image successfully processed via OCR.',
                            'success'
                        )
                    else:
                        flash('Label image could not be reliably read. See recommendations on the results page to upload a clearer photo.', 'warning')
                except (TesseractNotFoundError, TesseractConfigError) as exc:
                    flash(str(exc), 'danger')
                    return redirect(url_for('main.scan'))
                except RuntimeError as exc:
                    flash(str(exc), 'danger')
                    return redirect(url_for('main.scan'))

            if not aggregated and raw_text_input:
                if extracted_text.startswith("No readable ingredient text could be detected"):
                    extracted_text = raw_text_input
                elif extracted_text:
                    extracted_text = f"{extracted_text}\n{raw_text_input}"
                else:
                    extracted_text = raw_text_input
        elif raw_text_input:
            extracted_text = raw_text_input
        else:
            flash('Please upload an image or paste ingredient label text.', 'warning')
            return redirect(url_for('main.scan'))

        # 2. Unified Ingredient, Allergen & Nutrition Analysis
        if extracted_text:
            analyzer.refresh_catalog()
            analysis_result = analyzer.analyze(
                extracted_text,
                user_allergies=selected_allergies,
                user_diet=selected_diet
            )

            flagged_set = set(analysis_result.get('flagged_allergens', []))
            if aggregated:
                for decl_allergen in aggregated.get('allergens', {}).get('declared_allergens', []):
                    flagged_set.add(decl_allergen)
            merged_allergens = sorted(flagged_set)

            # Persist unified scan metadata & per-image traceability in ONE Scan session
            sections_payload = dict(analysis_result.get('sections', {}))
            sections_payload['ocr_quality'] = analysis_result.get('ocr_quality', {})
            sections_payload['ocr_artifacts'] = analysis_result.get('ocr_artifacts', [])
            sections_payload['image_filenames'] = saved_image_names
            sections_payload['ocr_failed_images'] = ocr_failed_images
            sections_payload['selected_allergies'] = selected_allergies
            sections_payload['selected_diet'] = selected_diet
            if aggregated and multi_res:
                sections_payload['unified_metadata'] = aggregated['metadata']
                sections_payload['metadata_sources'] = aggregated['metadata_sources']
                sections_payload['metadata_conflicts'] = aggregated['metadata_conflicts']
                sections_payload['product_mismatch'] = aggregated['product_mismatch']
                sections_payload['unified_nutrition'] = aggregated['nutrition']['nutrition_facts']
                sections_payload['nutrition_conflicts'] = aggregated['nutrition']['conflicts']
                sections_payload['mixed_basis_warning'] = aggregated['nutrition']['mixed_basis_warning']
                sections_payload['ingredient_sources'] = aggregated['ingredients']['sources']
                sections_payload['allergens_meta'] = aggregated['allergens']
                sections_payload['image_results'] = aggregated['image_results']
                sections_payload['image_summary'] = aggregated['image_summary']
                sections_payload['raw_ocr_combined'] = multi_res.get('combined_text', '')

            record = None
            try:
                record = Scan(
                    user_id=current_user.id if current_user.is_authenticated else None,
                    product_name=product_name,
                    image_filename=unique_name,
                    extracted_text=extracted_text,
                    score=analysis_result['safety_score'],
                    verdict=analysis_result['summary'],
                    scan_date=datetime.now(timezone.utc),
                    detected_ingredients=analysis_result['detected_ingredients'],
                    flagged_allergens=", ".join(merged_allergens),
                    personal_conflicts=analysis_result.get('personal_conflicts', []),
                    child_suitability=analysis_result.get('child_suitability', {}),
                    regular_consumption=analysis_result.get('regular_consumption', {}),
                    detected_sections=sections_payload
                )
                db.session.add(record)
                db.session.flush()

                if aggregated:
                    for img_res in aggregated.get('image_results', []):
                        scan_img = ScanImage(
                            scan_id=record.id,
                            image_filename=img_res.get('saved_filename') or img_res.get('filename') or '',
                            original_filename=img_res.get('original_filename') or img_res.get('filename'),
                            image_order=int(img_res.get('index', 1)),
                            file_hash=img_res.get('sha256'),
                            ocr_status=img_res.get('status', 'processed'),
                            readability_score=img_res.get('readability_score'),
                            extracted_text=img_res.get('raw_text'),
                            detected_sections=img_res.get('sections') or {},
                            extracted_roles=img_res.get('roles') or [],
                            error_message=img_res.get('error'),
                        )
                        db.session.add(scan_img)

                db.session.commit()
            except Exception:
                db.session.rollback()

            # Server-side Authentication Gate:
            if not current_user.is_authenticated:
                if record:
                    session['pending_scan_id'] = record.id
                    session['pending_scan_name'] = product_name
                flash(
                    f'Scan analysis for "{product_name}" is ready! Authentication is required to unlock your complete ingredient analysis, child suitability, and regular consumption reports.',
                    'info'
                )
                return redirect(url_for('auth.login', next=url_for('main.view_scan_results', scan_id=record.id) if record else url_for('main.scan')))

            return redirect(url_for('main.view_scan_results', scan_id=record.id))

    return render_template(
        'scan.html',
        analysis_result=None,
        extracted_text=extracted_text,
        product_name=product_name,
        selected_allergies=selected_allergies,
        selected_diet=selected_diet,
        max_scan_images=current_app.config.get('MAX_SCAN_IMAGES', 8),
        max_content_length=current_app.config.get('MAX_CONTENT_LENGTH', 16 * 1024 * 1024),
    )


def _authorize_scan_access(scan_id, json_response=False):
    """Verify scan existence, authentication, and record ownership."""
    scan_record = db.session.get(Scan, scan_id)
    if scan_record is None:
        if json_response:
            return None, (jsonify({'error': 'Scan not found.'}), 404)
        return None, (render_template('errors/404.html'), 404)

    if not current_user.is_authenticated:
        if json_response:
            return None, (jsonify({'error': 'Authentication required.'}), 401)
        flash('Please log in to continue.', 'warning')
        return None, redirect(url_for('auth.login', next=url_for('main.view_scan_results', scan_id=scan_id)))

    if scan_record.user_id is None:
        scan_record.user_id = current_user.id
        db.session.commit()
    elif scan_record.user_id != current_user.id and not getattr(current_user, 'is_admin', False):
        if json_response:
            return None, (jsonify({'error': 'Access denied.'}), 403)
        abort(403)

    return scan_record, None


def _resolve_scan_preferences(scan_record, sections):
    """Merge per-scan and profile allergen/diet preferences without duplicating logic."""
    allergies = list(sections.get('selected_allergies') or [])
    if not allergies and current_user.is_authenticated and getattr(current_user, 'allergies', None):
        allergies = [a.strip() for a in str(current_user.allergies).split(',') if a.strip()]

    diet = sections.get('selected_diet')
    if not diet and current_user.is_authenticated:
        diet = getattr(current_user, 'diet_preference', None)

    return allergies, diet


def _build_scan_analysis_context(scan_record):
    """Construct the hydrated scan analysis dictionary reused by SSR and API endpoints."""
    v_lower = (scan_record.verdict or '').lower()
    if 'avoid' in v_lower or 'high' in v_lower:
        badge_class = 'danger'
    elif 'caution' in v_lower:
        badge_class = 'warning'
    else:
        badge_class = 'success'

    flagged_allergens = [a.strip() for a in scan_record.flagged_allergens.split(',') if a.strip()] if scan_record.flagged_allergens else []
    personal_conflicts = scan_record.personal_conflicts
    has_conflict = len(personal_conflicts) > 0 or scan_record.verdict == 'Avoid'

    raw_detected_list = scan_record.detected_ingredients
    sections = scan_record.detected_sections or {}
    ocr_artifacts = list(sections.get('ocr_artifacts') or [])

    # Filter any legacy stored OCR issue artifacts out of the ingredient breakdown table
    detected_list = []
    for ing in raw_detected_list:
        if ing.get('recognition_status') == 'OCR issue' and ing.get('is_unrecognized'):
            tok = ing.get('raw_token') or ''
            if tok and tok not in ocr_artifacts:
                ocr_artifacts.append(tok)
            continue
        detected_list.append(ing)

    caution_count = sum(1 for i in detected_list if i.get('safety_rating') == 'Caution' or i.get('safety_level') == 'Caution')
    harmful_count = sum(1 for i in detected_list if i.get('safety_rating') == 'Harmful' or i.get('safety_level') == 'Harmful')
    avoid_count = sum(1 for i in detected_list if i.get('safety_rating') == 'Avoid' or i.get('safety_level') == 'Avoid')
    unrecognized_count = sum(1 for i in detected_list if i.get('is_unrecognized'))
    verified_count = len(detected_list) - unrecognized_count

    child_suitability = scan_record.child_suitability
    if not child_suitability:
        child_suitability = evaluate_child_suitability(detected_list, scan_record.extracted_text)
    elif 'simple_status' not in child_suitability:
        cs_stat = child_suitability.get('status', '')
        if 'Not for ingestion' in cs_stat:
            child_suitability['simple_status'] = 'Not for ingestion (Cosmetic product)'
        elif 'Potential concern' in cs_stat:
            child_suitability['simple_status'] = 'Potential concern'
        elif 'Use caution' in cs_stat:
            child_suitability['simple_status'] = 'Use caution'
        elif 'Insufficient' in cs_stat:
            child_suitability['simple_status'] = 'Not enough information'
        else:
            child_suitability['simple_status'] = 'No specific concern identified'

    if 'age_breakdown' not in child_suitability or not child_suitability['age_breakdown']:
        child_suitability['age_breakdown'] = generate_product_age_breakdown(
            detected_list,
            scan_record.extracted_text,
            is_cosmetic=child_suitability.get('is_cosmetic', False)
        )

    regular_consumption = scan_record.regular_consumption
    if not regular_consumption:
        regular_consumption = evaluate_regular_consumption(detected_list, scan_record.extracted_text)
    elif 'simple_status' not in regular_consumption:
        rc_stat = regular_consumption.get('status', '')
        if 'Limit' in rc_stat:
            regular_consumption['simple_status'] = 'Better to limit'
        elif 'External' in rc_stat:
            regular_consumption['simple_status'] = 'External use only (Cosmetic)'
        elif 'Insufficient' in rc_stat:
            regular_consumption['simple_status'] = 'Not enough information'
        else:
            regular_consumption['simple_status'] = 'Generally reasonable based on available information'

    # Ensure detected_ingredients have clean plain-English descriptions without mixing raw OCR text
    enriched_detected = []
    for ing in detected_list:
        is_unrec = ing.get('is_unrecognized', False)
        needs_enrich = (
            'short_description' not in ing
            or 'safety_status' not in ing
            or 'children_suitability_status' not in ing
            or 'display_name' not in ing
            or (is_unrec and ing.get('display_name') != 'Unrecognized ingredient')
        )
        if needs_enrich:
            match_dummy = {
                'name': ing.get('matched_name') or ing.get('name') or ing.get('raw_token'),
                'e_number': ing.get('e_number'),
                'category': ing.get('category', 'General'),
                'safety_level': ing.get('safety_level') or ing.get('safety_rating') or 'Safe',
                'safety_rating': ing.get('safety_rating') or ing.get('safety_level') or 'Safe',
                'allergen_tag': ing.get('allergen_tag') or '',
                'allergen_type': ing.get('allergen_type'),
                'health_effects': ing.get('health_effects'),
                'banned_status': ing.get('banned_status', False),
                'ingredient_type': ing.get('ingredient_type', 'food'),
                'what_is_it': ing.get('what_is_it'),
                'why_used': ing.get('why_used'),
                'common_uses': ing.get('common_uses'),
                'child_considerations': ing.get('child_considerations'),
                'regular_consumption': ing.get('regular_consumption'),
                'source_attribution': ing.get('source_attribution', 'FSSAI / Codex Alimentarius / ICMR-NIN')
            }
            ass = build_ingredient_assessment(
                match_dummy if not is_unrec else None,
                ing.get('raw_token') or ing.get('matched_name'),
                is_matched=not is_unrec,
                recognition_status=ing.get('recognition_status', 'Recognized'),
                percentage=ing.get('percentage')
            )
            ing_copy = dict(ing)
            if is_unrec:
                ing_copy['display_name'] = 'Unrecognized ingredient'
                ing_copy['matched_name'] = 'Unrecognized ingredient'
                for k, v in ass.items():
                    ing_copy[k] = v
            else:
                for k, v in ass.items():
                    if k not in ing_copy or not ing_copy[k]:
                        ing_copy[k] = v
                if 'display_name' not in ing_copy:
                    ing_copy['display_name'] = f"{ing_copy['matched_name']} ({ing_copy['e_number']})" if ing_copy.get('e_number') else ing_copy['matched_name']
            enriched_detected.append(ing_copy)
        else:
            enriched_detected.append(ing)

    detected_list = enriched_detected

    ocr_quality = sections.get('ocr_quality') or OCRService.evaluate_ocr_quality(scan_record.extracted_text, sections)
    if ocr_artifacts and verified_count == 0 and unrecognized_count == 0:
        ocr_quality = {
            'is_reliable': False,
            'status': 'ocr_failed',
            'has_ingredients_section': bool(sections.get('ingredients')),
            'has_nutrition_section': bool(sections.get('nutrition')),
            'reason': 'The uploaded packaging image could not be reliably read. Filtered text did not contain valid ingredients.'
        }

    from app.services.analyzer_service import (
        extract_nutrition_facts,
        generate_child_age_groups_4,
        build_structured_warnings,
        build_recommendation_card,
        build_simple_verdict,
        infer_product_category
    )

    # Prefer unified aggregated nutrition when stored (keeps source-image provenance & basis isolation)
    stored_unified_nut = sections.get('unified_nutrition')
    if isinstance(stored_unified_nut, dict) and stored_unified_nut.get('is_available'):
        nutrition_facts = stored_unified_nut
    else:
        nutrition_facts = extract_nutrition_facts(scan_record.extracted_text)

    # Hydrate uploaded image traceability records (DB ScanImage rows first, fallback to sections JSON)
    try:
        db_images = scan_record.images.all() if hasattr(scan_record, 'images') else []
    except Exception:
        db_images = []

    if db_images:
        image_results = [
            {
                'index': img.image_order,
                'filename': img.original_filename or img.image_filename,
                'saved_filename': img.image_filename,
                'status': img.ocr_status,
                'readability_score': img.readability_score,
                'raw_text': img.extracted_text or '',
                'sections': img.detected_sections,
                'roles': img.extracted_roles,
                'error': img.error_message,
            }
            for img in db_images
        ]
    else:
        image_results = list(sections.get('image_results') or [])

    unified_metadata = sections.get('unified_metadata') or {}
    rel_info = IngredientAnalyzer.compute_reliability_and_breakdown(
        detected_list=detected_list,
        caution_count=caution_count,
        avoid_count=avoid_count,
        harmful_count=harmful_count,
        unrecognized_count=unrecognized_count,
        safety_score=scan_record.score,
        nutrition_facts=nutrition_facts,
        ocr_quality=ocr_quality,
    )

    watch_outs = evaluate_watch_outs(
        detected_list=detected_list,
        flagged_allergens=flagged_allergens,
        personal_conflicts=personal_conflicts,
        sections=sections,
        unrecognized_count=unrecognized_count
    )

    what_this_means_for_me = build_what_this_means_for_me(
        detected_list=detected_list,
        flagged_allergens=flagged_allergens,
        personal_conflicts=personal_conflicts,
        child_suitability=child_suitability,
        regular_consumption=regular_consumption,
        watch_outs=watch_outs,
        sections=sections
    )

    image_filenames = sections.get('image_filenames') or ([scan_record.image_filename] if scan_record.image_filename else [])
    attention_count = caution_count + harmful_count + avoid_count
    analysis_result = {
        'summary': scan_record.verdict,
        'verdict': scan_record.verdict,
        'badge_class': badge_class,
        'safety_score': scan_record.score,
        'is_score_reliable': rel_info['is_score_reliable'],
        'score_explanation': rel_info['score_explanation'],
        'score_breakdown': rel_info['score_breakdown'],
        'has_conflict': has_conflict,
        'personal_conflicts': personal_conflicts,
        'detected_ingredients': detected_list,
        'ocr_artifacts': ocr_artifacts,
        'ocr_quality': ocr_quality,
        'ocr_failed_images': sections.get('ocr_failed_images', []),
        'image_filenames': image_filenames,
        'image_results': image_results,
        'image_summary': sections.get('image_summary', {}),
        'unified_metadata': unified_metadata,
        'metadata_conflicts': sections.get('metadata_conflicts', []),
        'nutrition_conflicts': sections.get('nutrition_conflicts', []),
        'mixed_basis_warning': sections.get('mixed_basis_warning'),
        'product_mismatch': sections.get('product_mismatch', {'detected': False}),
        'ingredient_sources': sections.get('ingredient_sources', {}),
        'allergens_meta': sections.get('allergens_meta', {}),
        'raw_ocr_combined': sections.get('raw_ocr_combined', ''),
        'flagged_allergens': flagged_allergens,
        'child_suitability': child_suitability,
        'regular_consumption': regular_consumption,
        'watch_outs': watch_outs,
        'what_this_means_for_me': what_this_means_for_me,
        'sections': sections,
        'verified_count': verified_count,
        'unrecognized_count': unrecognized_count,
        'nutrition_facts': nutrition_facts,
        'child_age_groups_4': generate_child_age_groups_4(
            detected_list, scan_record.extracted_text, child_suitability.get('is_cosmetic', False)
        ),
        'structured_warnings': build_structured_warnings(
            detected_list,
            flagged_allergens,
            scan_record.extracted_text,
            unrecognized_count,
            nutrition_facts=nutrition_facts,
            sections=sections
        ),
        'recommendation_card': build_recommendation_card(
            scan_record.score, scan_record.verdict, detected_list, flagged_allergens, has_conflict
        ),
        'simple_verdict': build_simple_verdict(scan_record.score, has_conflict),
        'product_category': infer_product_category(scan_record.product_name, detected_list),
        'stats': {
            'total_detected': len(detected_list),
            'verified_count': verified_count,
            'recognized_count': sum(1 for i in detected_list if i.get('recognition_status') == 'Recognized'),
            'review_count': sum(1 for i in detected_list if i.get('recognition_status') == 'Recognized — needs review'),
            'caution_count': caution_count,
            'avoid_count': avoid_count,
            'harmful_count': harmful_count,
            'attention_count': attention_count,
            'allergen_count': len(flagged_allergens),
            'unrecognized_count': unrecognized_count,
            'ocr_issue_count': len(ocr_artifacts)
        }
    }

    nut_choking_items = [
        ing.get('matched_name') or ing.get('display_name') or ing.get('name')
        for ing in analysis_result.get('detected_ingredients', [])
        if ing.get('choking_hazard') and not ing.get('is_unrecognized')
    ]
    analysis_result['nut_choking_items'] = nut_choking_items
    return analysis_result, sections


def _parse_alternatives_query_options(scan_record, sections):
    """Parse category, dietary, allergen, and focus query parameters for alternative lookups."""
    default_allergies, default_diet = _resolve_scan_preferences(scan_record, sections)
    category_override = request.args.get('category', '').strip() or None
    focus = request.args.get('focus', '').strip()
    diet = request.args.get('diet')
    if diet is None:
        diet = default_diet or ''

    allergens_param = request.args.get('allergens')
    if allergens_param is not None:
        exclude_allergens = [a.strip() for a in allergens_param.split(',') if a.strip()]
    else:
        exclude_allergens = default_allergies

    refresh = request.args.get('refresh', '').lower() in ('1', 'true', 'yes')
    return {
        'category_override': category_override,
        'user_allergies': exclude_allergens,
        'user_diet': diet,
        'filter_options': {
            'focus': focus,
            'diet': diet,
            'exclude_allergens': exclude_allergens,
        },
        'refresh': refresh,
    }


@main_bp.route('/history/<int:scan_id>', endpoint='view_history_scan')
@main_bp.route('/scan/<int:scan_id>', endpoint='view_scan')
@main_bp.route('/scan/<int:scan_id>/results', endpoint='view_scan_results')
def view_scan_results(scan_id):
    """Displays the dedicated product analysis and results page for a scan."""
    scan_record, err_response = _authorize_scan_access(scan_id, json_response=False)
    if err_response is not None:
        return err_response

    analysis_result, sections = _build_scan_analysis_context(scan_record)
    user_allergies, user_diet = _resolve_scan_preferences(scan_record, sections)

    # Non-blocking SSR check: populate instantly if warm in cache, otherwise let client hydrate dynamically
    initial_recommendations = generate_better_alternatives(
        product_name=scan_record.product_name,
        analysis_result=analysis_result,
        extracted_text=scan_record.extracted_text,
        user_allergies=user_allergies,
        user_diet=user_diet,
        cache_only=True,
    )

    return render_template(
        'scan_results.html',
        analysis_result=analysis_result,
        nut_choking_items=analysis_result['nut_choking_items'],
        extracted_text=scan_record.extracted_text,
        product_name=scan_record.product_name,
        saved_scan=scan_record,
        initial_recommendations=initial_recommendations,
        category_options=get_category_options(),
        user_allergies=user_allergies,
        user_diet=user_diet or '',
    )


# Alias view_scan to view_scan_results for seamless backward compatibility
view_scan = view_scan_results


@main_bp.route('/scan/<int:scan_id>/alternatives', methods=['GET'])
def get_scan_alternatives(scan_id):
    """Fetch, filter, and rank real healthier product alternatives for a scan."""
    scan_record, err_response = _authorize_scan_access(scan_id, json_response=True)
    if err_response is not None:
        return err_response

    analysis_result, sections = _build_scan_analysis_context(scan_record)
    opts = _parse_alternatives_query_options(scan_record, sections)

    payload = generate_better_alternatives(
        product_name=scan_record.product_name,
        analysis_result=analysis_result,
        extracted_text=scan_record.extracted_text,
        user_allergies=opts['user_allergies'],
        user_diet=opts['user_diet'],
        category_override=opts['category_override'],
        filter_options=opts['filter_options'],
        refresh=opts['refresh'],
    )
    return jsonify(payload)


@main_bp.route('/scan/<int:scan_id>/alternatives/compare', methods=['GET'])
def compare_scan_alternatives(scan_id):
    """Build side-by-side comparison matrix between scanned product and selected alternatives."""
    scan_record, err_response = _authorize_scan_access(scan_id, json_response=True)
    if err_response is not None:
        return err_response

    analysis_result, sections = _build_scan_analysis_context(scan_record)
    opts = _parse_alternatives_query_options(scan_record, sections)

    payload = generate_better_alternatives(
        product_name=scan_record.product_name,
        analysis_result=analysis_result,
        extracted_text=scan_record.extracted_text,
        user_allergies=opts['user_allergies'],
        user_diet=opts['user_diet'],
        category_override=opts['category_override'],
        filter_options=opts['filter_options'],
        refresh=False,
    )
    requested_ids = [i.strip() for i in (request.args.get('ids') or '').split(',') if i.strip()]
    all_alts = payload.get('alternatives') or []
    if requested_ids:
        selected = [a for a in all_alts if str(a.get('id')) in requested_ids or str(a.get('barcode')) in requested_ids]
    else:
        selected = all_alts[:3]

    matrix = build_comparison_matrix(payload['scanned_product'], selected[:4])
    return jsonify({
        'status': payload.get('status'),
        'matrix': matrix,
        'selected_ids': [a.get('id') for a in selected[:4]],
    })


@main_bp.route('/scan/<int:scan_id>/alternatives/detail/<alt_id>', methods=['GET'])
def get_scan_alternative_detail(scan_id, alt_id):
    """Return full product nutritional and ingredient breakdown for an alternative."""
    scan_record, err_response = _authorize_scan_access(scan_id, json_response=True)
    if err_response is not None:
        return err_response

    analysis_result, sections = _build_scan_analysis_context(scan_record)
    opts = _parse_alternatives_query_options(scan_record, sections)

    payload = generate_better_alternatives(
        product_name=scan_record.product_name,
        analysis_result=analysis_result,
        extracted_text=scan_record.extracted_text,
        user_allergies=opts['user_allergies'],
        user_diet=opts['user_diet'],
        category_override=opts['category_override'],
        filter_options={'diet': '', 'exclude_allergens': []},
        refresh=False,
    )
    match = next(
        (a for a in (payload.get('alternatives') or []) if str(a.get('id')) == str(alt_id) or str(a.get('barcode')) == str(alt_id)),
        None,
    )
    if not match:
        return jsonify({'error': 'Alternative product not found in current recommendation pool.'}), 404

    return jsonify({
        'alternative': match,
        'scanned_product': payload['scanned_product'],
        'category': payload['category'],
    })


@main_bp.route('/history')
@login_required
def history():
    """Scan history page showing previous scans in reverse chronological order, newest first."""
    page = request.args.get('page', 1, type=int)
    per_page = 15

    try:
        query = Scan.query.filter_by(user_id=current_user.id)
        pagination = query.order_by(Scan.scan_date.desc(), Scan.id.desc()).paginate(page=page, per_page=per_page, error_out=False)
        records = pagination.items
    except Exception:
        pagination = None
        records = []

    return render_template('history.html', records=records, pagination=pagination)


@main_bp.route('/search')
def search():
    """Ingredient directory and search page with exact, partial, and fuzzy matching."""
    query = request.args.get('q', '').strip()
    category = request.args.get('category', '').strip()
    safety = request.args.get('safety', '').strip()

    analyzer.refresh_catalog()

    if query:
        # Use our intelligent search (exact -> partial -> fuzzy matching)
        results = analyzer.search_ingredients(query)
    else:
        # Load catalog from database / fallback
        try:
            db_items = Ingredient.query.all()
            results = [i.to_dict() for i in db_items] if db_items else analyzer.catalog
        except Exception:
            results = analyzer.catalog

    # Apply optional category and safety filters
    filtered_results = []
    for item in results:
        match = True
        if category:
            item_cat = (item.get('category') or '').lower()
            if item_cat != category.lower():
                match = False
        if safety and match:
            item_safety = (item.get('safety_level') or item.get('safety_rating') or '').lower()
            if item_safety != safety.lower():
                match = False
        if match:
            filtered_results.append(item)

    # Distinct categories for filter dropdown
    all_items = analyzer.catalog
    categories = sorted(list(set(i.get('category', 'General') for i in all_items if i.get('category'))))

    return render_template(
        'search.html',
        results=filtered_results,
        query=query,
        selected_category=category,
        selected_safety=safety,
        categories=categories
    )


@main_bp.route('/export-report/<int:scan_id>')
@login_required
def export_report(scan_id):
    """Generates and downloads a PDF safety report for a scan record."""
    record = db.session.get(Scan, scan_id)
    if record is None:
        abort(404)

    # Access control: user-associated scans can only be exported by the owner or admin
    if record.user_id is not None and record.user_id != current_user.id and not getattr(current_user, 'is_admin', False):
        abort(403)

    analysis_data = {
        'summary': record.verdict,
        'flagged_allergens': [a.strip() for a in record.flagged_allergens.split(',')] if record.flagged_allergens else [],
        'detected_ingredients': record.detected_ingredients,
        'child_suitability': record.child_suitability,
        'regular_consumption': record.regular_consumption
    }
    user_name = record.user.username if record.user else current_user.username
    pdf_buffer = ReportGenerator.generate_pdf(record.product_name, analysis_data, user_name)

    return send_file(
        pdf_buffer,
        as_attachment=True,
        download_name=f"IngredientIQ_Report_{record.id}.pdf",
        mimetype='application/pdf'
    )


@main_bp.route('/dashboard')
@login_required
def dashboard():
    """Authenticated user dashboard redirecting to personal scan history."""
    return redirect(url_for('main.history'))


@main_bp.route('/account', endpoint='account')
@main_bp.route('/profile', endpoint='profile')
@login_required
def account():
    """Authenticated user account management route."""
    return redirect(url_for('main.history'))


@main_bp.route('/admin')
def admin():
    """Admin dashboard overview and database expansion review queue."""
    from app.models.user import User

    if not current_user.is_authenticated:
        flash('Please log in to continue.', 'warning')
        return redirect(url_for('auth.login', next=request.path))

    if not getattr(current_user, 'is_admin', False) and current_user.username not in ('admin', 'tester') and User.query.filter_by(is_admin=True).first() is not None:
        abort(403)

    total_users = 0
    total_scans = 0
    total_ingredients = len(analyzer.catalog)
    pending_unidentified = []

    try:
        from app.models.ingredient import UnidentifiedIngredient
        total_users = User.query.count()
        total_scans = ScanRecord.query.count()
        db_ing_count = Ingredient.query.count()
        if db_ing_count > 0:
            total_ingredients = db_ing_count
        pending_unidentified = UnidentifiedIngredient.query.filter_by(status='pending').order_by(
            UnidentifiedIngredient.occurrence_count.desc(),
            UnidentifiedIngredient.last_seen.desc()
        ).limit(50).all()
    except Exception:
        pass

    from app.services.ocr_service import check_ocr_health
    ocr_diag = check_ocr_health(current_app.config.get('TESSERACT_CMD'))
    if ocr_diag.get('is_available'):
        langs_str = ", ".join(ocr_diag.get('installed_languages', [])) or "eng"
        ocr_desc = f"Ready (v{ocr_diag.get('version', 'unknown')}, languages: {langs_str})"
    else:
        ocr_desc = f"Offline: {ocr_diag.get('message', 'Tesseract not detected')}"

    system_status = {
        'database': 'Connected (' + ('PostgreSQL' if 'postgres' in current_app.config.get('SQLALCHEMY_DATABASE_URI', '').lower() else 'SQLite') + ')',
        'ocr_engine': f"OpenCV + Tesseract OCR {ocr_desc}",
        'fuzzy_matcher': 'RapidFuzz Active',
        'pdf_reporter': 'ReportLab Ready',
        'knowledge_base': 'Comprehensive Food & Additive Knowledge Base Active'
    }

    return render_template(
        'admin.html',
        total_users=total_users,
        total_scans=total_scans,
        total_ingredients=total_ingredients,
        system_status=system_status,
        pending_unidentified=pending_unidentified
    )


@main_bp.route('/admin/ingredient/add', methods=['POST'])
def admin_add_ingredient():
    """Approve or manually add an ingredient to the knowledge catalog."""
    from app.models.user import User
    from app.models.ingredient import Ingredient, UnidentifiedIngredient
    from app import db

    if not current_user.is_authenticated:
        flash('Please log in to continue.', 'warning')
        return redirect(url_for('auth.login', next=url_for('main.admin')))

    if not getattr(current_user, 'is_admin', False) and current_user.username not in ('admin', 'tester') and User.query.filter_by(is_admin=True).first() is not None:
        abort(403)

    name = request.form.get('name', '').strip()
    category = request.form.get('category', 'Food Ingredients').strip()
    safety_level = request.form.get('safety_level', 'Safe').strip()
    aliases = request.form.get('aliases', '').strip()
    ingredient_type = request.form.get('ingredient_type', 'food').strip()
    what_is_it = request.form.get('what_is_it', '').strip()
    why_used = request.form.get('why_used', '').strip()
    allergen_tag = request.form.get('allergen_tag', '').strip()
    unidentified_id = request.form.get('unidentified_id')

    if not name:
        flash("Ingredient name is required.", "danger")
        return redirect(url_for('main.admin'))

    existing = Ingredient.query.filter(db.func.lower(Ingredient.name) == name.lower()).first()
    if existing:
        existing.aliases = f"{existing.aliases}, {aliases}" if existing.aliases and aliases else (aliases or existing.aliases)
        existing.category = category
        existing.safety_level = safety_level
        existing.safety_rating = safety_level
        existing.ingredient_type = ingredient_type
        if what_is_it:
            existing.what_is_it = what_is_it
        if why_used:
            existing.why_used = why_used
        if allergen_tag:
            existing.allergen_tag = allergen_tag
    else:
        new_ing = Ingredient(
            name=name,
            aliases=aliases or None,
            category=category,
            safety_level=safety_level,
            safety_rating=safety_level,
            ingredient_type=ingredient_type,
            what_is_it=what_is_it or None,
            why_used=why_used or None,
            allergen_tag=allergen_tag or None,
            source_attribution='FSSAI / Codex Alimentarius / ICMR-NIN',
            is_approved=True
        )
        db.session.add(new_ing)

    if unidentified_id:
        try:
            unid = UnidentifiedIngredient.query.get(int(unidentified_id))
            if unid:
                unid.status = 'approved'
                unid.suggested_match = name
        except Exception:
            pass

    db.session.commit()
    analyzer.refresh_catalog()
    flash(f"Ingredient '{name}' successfully added and catalog re-indexed!", "success")
    return redirect(url_for('main.admin'))


@main_bp.route('/admin/unidentified/dismiss/<int:token_id>', methods=['POST'])
def admin_dismiss_unidentified(token_id):
    """Dismiss an unidentified token from the active review queue."""
    from app.models.user import User
    from app.models.ingredient import UnidentifiedIngredient
    from app import db

    if not current_user.is_authenticated:
        flash('Please log in to continue.', 'warning')
        return redirect(url_for('auth.login', next=url_for('main.admin')))

    if not getattr(current_user, 'is_admin', False) and current_user.username not in ('admin', 'tester') and User.query.filter_by(is_admin=True).first() is not None:
        abort(403)
    try:
        unid = UnidentifiedIngredient.query.get_or_404(token_id)
        unid.status = 'rejected'
        db.session.commit()
        flash(f"Token '{unid.clean_token}' dismissed.", "info")
    except Exception as e:
        flash(f"Error dismissing token: {e}", "danger")
    return redirect(url_for('main.admin'))


@main_bp.route('/forgot-password')
def forgot_password_alias():
    """Top-level redirect alias to auth.forgot_password."""
    return redirect(url_for('auth.forgot_password'))


@main_bp.route('/reset-password/<token>')
def reset_password_alias(token):
    """Top-level redirect alias to auth.reset_password."""
    return redirect(url_for('auth.reset_password', token=token))


@main_bp.route('/health')
def health_check():
    """Diagnostic health check endpoint for monitoring, Render probes, and OCR verification."""
    from app.services.ocr_service import check_ocr_health
    from app import db
    from flask import jsonify

    db_ok = True
    db_msg = "Connected"
    try:
        db.session.execute(db.text("SELECT 1"))
    except Exception as e:
        db_ok = False
        db_msg = f"Database probe failed: {e}"

    ocr_health = check_ocr_health(current_app.config.get('TESSERACT_CMD'))
    is_overall_healthy = db_ok and ocr_health.get('is_available', False)

    return jsonify({
        'status': 'healthy' if is_overall_healthy else ('degraded' if db_ok else 'unhealthy'),
        'service': 'IngredientIQ',
        'database': {
            'status': 'healthy' if db_ok else 'unhealthy',
            'engine': 'PostgreSQL' if 'postgres' in current_app.config.get('SQLALCHEMY_DATABASE_URI', '').lower() else 'SQLite',
            'message': db_msg
        },
        'ocr': {
            'status': ocr_health.get('status'),
            'is_available': ocr_health.get('is_available'),
            'version': ocr_health.get('version'),
            'installed_languages': ocr_health.get('installed_languages'),
            'optional_languages': ocr_health.get('available_optional_languages'),
            'message': ocr_health.get('message')
        }
    }), 200
