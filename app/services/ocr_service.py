import os
import sys
import shutil
from pathlib import Path
from PIL import Image

# Graceful imports for OCR & image processing libraries
try:
    import cv2
    import numpy as np
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False
    np = None

try:
    import pytesseract
    PYTESSERACT_AVAILABLE = True
except ImportError:
    PYTESSERACT_AVAILABLE = False


class TesseractNotFoundError(Exception):
    """Raised when the Tesseract OCR executable cannot be found on the system."""
    pass


class TesseractConfigError(TesseractNotFoundError):
    """Raised when TESSERACT_CMD is explicitly configured with an invalid or inaccessible path."""
    pass


def find_tesseract_cmd(cmd=None):
    """Locate and validate the Tesseract OCR executable.

    Priority:
    1. Explicit cmd parameter or TESSERACT_CMD environment variable.
       If set, it is validated. If the path does not exist, raises TesseractConfigError.
    2. System PATH via shutil.which('tesseract') or shutil.which('tesseract.exe').
    3. Standard platform-specific installation directories:
       - On Windows: standard Program Files and LocalAppData paths.
       - On Linux / Render / Docker: /usr/bin, /usr/local/bin, .apt unpacked paths.

    Raises:
        TesseractConfigError: If an explicit/environment path is configured but invalid.
        TesseractNotFoundError: If Tesseract cannot be found in any of the above locations.
    """
    configured = cmd if cmd is not None else os.environ.get('TESSERACT_CMD', '')
    if configured and isinstance(configured, str):
        cleaned_cmd = configured.strip().strip('\'"')
        if cleaned_cmd:
            norm_path = os.path.normpath(cleaned_cmd)
            if os.path.isfile(norm_path):
                return norm_path
            raise TesseractConfigError(
                f"The configured Tesseract OCR path could not be found: '{cleaned_cmd}'. "
                "Please verify that the path points to a valid tesseract.exe executable, "
                "or remove TESSERACT_CMD to let the system detect it automatically."
            )

    # 2. Check system PATH
    path_match = shutil.which('tesseract') or shutil.which('tesseract.exe')
    if path_match:
        return os.path.normpath(path_match)

    # 3. Check common standard installation paths based on OS
    if os.name == 'nt' or sys.platform.startswith('win'):
        common_candidates = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
            os.path.expandvars(r"%LOCALAPPDATA%\Tesseract-OCR\tesseract.exe"),
        ]
        for candidate in common_candidates:
            if candidate and os.path.isfile(candidate):
                return os.path.normpath(candidate)
    else:
        # Standard Linux / Docker / Render paths
        linux_candidates = [
            "/usr/bin/tesseract",
            "/usr/local/bin/tesseract",
            "/opt/homebrew/bin/tesseract",
            # Render native environment unpacked directory fallbacks:
            os.path.join(os.getcwd(), ".apt", "usr", "bin", "tesseract"),
            "/opt/render/project/src/.apt/usr/bin/tesseract",
            os.path.expanduser("~/.local/bin/tesseract"),
        ]
        for candidate in linux_candidates:
            if candidate and os.path.isfile(candidate):
                return candidate

    # 4. Tesseract not found anywhere - OS-tailored diagnostic guidance
    if os.name == 'nt' or sys.platform.startswith('win'):
        raise TesseractNotFoundError(
            "Tesseract OCR is not installed or could not be located. "
            "Install Tesseract OCR for Windows, then configure TESSERACT_CMD with the "
            "full path to tesseract.exe or add its installation directory to your system PATH. "
            "Restart the application and try again."
        )
    else:
        raise TesseractNotFoundError(
            "Tesseract OCR is not installed or could not be located on this Linux system. "
            "Ensure tesseract-ocr is installed in your Dockerfile (apt-get install -y tesseract-ocr tesseract-ocr-eng) "
            "or set TESSERACT_CMD to the tesseract binary location. On Render, deploy using Docker runtime."
        )


def configure_tessdata_prefix():
    """Ensure TESSDATA_PREFIX is configured if standard directories exist and are unconfigured."""
    if os.environ.get('TESSDATA_PREFIX') and os.path.isdir(os.environ['TESSDATA_PREFIX']):
        return os.environ['TESSDATA_PREFIX']

    candidates = [
        # Linux standard paths
        "/usr/share/tesseract-ocr/5/tessdata",
        "/usr/share/tesseract-ocr/4.00/tessdata",
        "/usr/share/tessdata",
        "/usr/local/share/tessdata",
        # Local / Render .apt unpacked paths
        os.path.join(os.getcwd(), ".apt", "usr", "share", "tesseract-ocr", "5", "tessdata"),
        os.path.join(os.getcwd(), ".apt", "usr", "share", "tesseract-ocr", "4.00", "tessdata"),
        os.path.join(os.getcwd(), ".apt", "usr", "share", "tessdata"),
        "/opt/render/project/src/.apt/usr/share/tesseract-ocr/5/tessdata",
        "/opt/render/project/src/.apt/usr/share/tessdata",
        # Windows standard path
        r"C:\Program Files\Tesseract-OCR\tessdata",
    ]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            if os.path.isfile(os.path.join(candidate, 'eng.traineddata')):
                os.environ['TESSDATA_PREFIX'] = candidate
                return candidate
    return None


def get_installed_languages(cmd=None):
    """Return a list of language codes installed and available to Tesseract."""
    if not PYTESSERACT_AVAILABLE:
        return []
    try:
        resolved_path = find_tesseract_cmd(cmd)
        pytesseract.pytesseract.tesseract_cmd = resolved_path
        configure_tessdata_prefix()
        langs = pytesseract.get_languages(config='')
        return [l.strip() for l in langs if l.strip()]
    except Exception:
        pass

    try:
        import subprocess
        resolved_path = find_tesseract_cmd(cmd)
        res = subprocess.run([resolved_path, '--list-langs'], capture_output=True, text=True, timeout=5)
        lines = res.stdout.strip().splitlines()
        langs = []
        for line in lines:
            line_str = line.strip()
            if line_str and not line_str.lower().startswith('list of'):
                langs.append(line_str)
        return langs
    except Exception:
        return []


def check_ocr_health(cmd=None, required_langs=None, optional_langs=None):
    """Perform a comprehensive diagnostic check on Tesseract OCR and pytesseract.

    Verifies:
      1. Tesseract executable exists and is executable.
      2. Tesseract version can be retrieved.
      3. English language data ('eng') is available.
      4. Any additional configured required languages are available.
      5. pytesseract can successfully invoke the Tesseract executable.
      6. Evaluates optional languages (e.g. 'hin', 'osd') without failing overall health.

    Returns a dictionary of health status metrics.
    """
    if required_langs is None:
        required_langs = ['eng']
    if optional_langs is None:
        optional_langs = ['hin', 'osd']

    result = {
        'status': 'error',
        'is_available': False,
        'executable_path': None,
        'version': None,
        'installed_languages': [],
        'missing_required_languages': [],
        'available_optional_languages': [],
        'missing_optional_languages': [],
        'pytesseract_functional': False,
        'message': '',
        'error': None
    }

    if not PYTESSERACT_AVAILABLE:
        result['message'] = 'pytesseract Python package is not installed. Install with: pip install pytesseract'
        result['error'] = 'pytesseract_not_installed'
        return result

    # 1. Locate executable
    try:
        executable = find_tesseract_cmd(cmd)
        result['executable_path'] = executable
    except Exception as e:
        result['message'] = str(e)
        result['error'] = 'executable_not_found'
        return result

    # Configure pytesseract
    pytesseract.pytesseract.tesseract_cmd = executable
    configure_tessdata_prefix()

    # 2. Retrieve version
    try:
        version_str = str(pytesseract.get_tesseract_version()).strip()
        result['version'] = version_str
    except Exception as e:
        result['message'] = f"Failed to retrieve Tesseract version via pytesseract: {e}"
        result['error'] = 'version_retrieval_failed'
        return result

    # 3. Retrieve available languages
    installed_langs = get_installed_languages(executable)
    result['installed_languages'] = installed_langs

    # Check required languages (default: 'eng')
    for req in required_langs:
        if req not in installed_langs:
            result['missing_required_languages'].append(req)

    # Check optional languages (e.g. 'hin', 'osd')
    for opt in optional_langs:
        if opt in installed_langs:
            result['available_optional_languages'].append(opt)
        else:
            result['missing_optional_languages'].append(opt)

    # 4. Perform functional micro-invocation
    try:
        test_img = Image.new('RGB', (20, 20), color=(255, 255, 255))
        pytesseract.image_to_string(test_img, config='--oem 3 --psm 3')
        result['pytesseract_functional'] = True
    except Exception as e:
        result['status'] = 'error'
        result['is_available'] = False
        result['message'] = f"Tesseract execution invocation test failed: {e}"
        result['error'] = 'invocation_failed'
        return result

    # Determine overall status
    if result['missing_required_languages']:
        result['status'] = 'degraded'
        result['is_available'] = False
        result['message'] = (
            f"Tesseract is installed (v{version_str}), but required language data is missing: "
            f"{', '.join(result['missing_required_languages'])}. Available: {', '.join(installed_langs) or 'none'}."
        )
    else:
        result['status'] = 'healthy'
        result['is_available'] = True
        notes = []
        if result['available_optional_languages']:
            notes.append(f"Optional active: {', '.join(result['available_optional_languages'])}")
        if result['missing_optional_languages']:
            notes.append(f"Optional uninstalled: {', '.join(result['missing_optional_languages'])}")
        opt_note = f" ({'; '.join(notes)})" if notes else ""
        result['message'] = (
            f"Tesseract OCR v{version_str} operational at '{executable}' with languages: "
            f"{', '.join(installed_langs)}{opt_note}."
        )

    return result


def _check_tesseract(cmd=None):
    """Verify the Tesseract binary is accessible and executable.

    Configures pytesseract.pytesseract.tesseract_cmd and verifies execution.
    Raises TesseractNotFoundError or TesseractConfigError if inaccessible.
    """
    if not PYTESSERACT_AVAILABLE:
        raise TesseractNotFoundError(
            "The pytesseract Python package is not installed. "
            "Install it with: pip install pytesseract"
        )

    resolved_path = find_tesseract_cmd(cmd)
    pytesseract.pytesseract.tesseract_cmd = resolved_path
    configure_tessdata_prefix()

    try:
        pytesseract.get_tesseract_version()
        return resolved_path
    except (pytesseract.pytesseract.TesseractNotFoundError, FileNotFoundError):
        if os.name == 'nt' or sys.platform.startswith('win'):
            raise TesseractNotFoundError(
                "Tesseract OCR is not installed or could not be located. "
                "Install Tesseract OCR for Windows, then configure TESSERACT_CMD with the "
                "full path to tesseract.exe or add its installation directory to your system PATH. "
                "Restart the application and try again."
            )
        else:
            raise TesseractNotFoundError(
                "Tesseract OCR is not installed or could not be located on this Linux system. "
                "Ensure tesseract-ocr is installed in your Dockerfile (apt-get install -y tesseract-ocr tesseract-ocr-eng) "
                "or set TESSERACT_CMD to the tesseract binary location. On Render, deploy using Docker runtime."
            )
    except Exception as exc:
        raise TesseractNotFoundError(
            f"Could not initialize Tesseract OCR from '{resolved_path}': {exc}"
        )


class OCRService:
    """Process label images and extract text using OpenCV pre-processing and Tesseract OCR."""

    def __init__(self, tesseract_cmd=None):
        self.tesseract_cmd = tesseract_cmd

    @staticmethod
    def is_tesseract_available(cmd=None):
        """Return True if Tesseract is installed and accessible, False otherwise."""
        try:
            _check_tesseract(cmd)
            return True
        except (TesseractNotFoundError, TesseractConfigError):
            return False

    @staticmethod
    def get_tesseract_path(cmd=None):
        """Return the resolved tesseract executable path, or None if unavailable."""
        try:
            return find_tesseract_cmd(cmd)
        except (TesseractNotFoundError, TesseractConfigError):
            return None

    @staticmethod
    def _load_cv2_image(image_path):
        """Read image cleanly from Unicode/Windows paths using imdecode fallback."""
        img = None
        try:
            with open(str(image_path), 'rb') as f:
                img_bytes = bytearray(f.read())
            img_arr = np.asarray(img_bytes, dtype=np.uint8)
            img = cv2.imdecode(img_arr, cv2.IMREAD_COLOR)
        except Exception:
            img = cv2.imread(str(image_path))
        if img is None:
            raise FileNotFoundError(f"Image could not be read from: {image_path}")
        return img

    @staticmethod
    def _deskew_gray(gray):
        """Correct small tilt angles (-15 to +15 deg) using foreground pixel orientation."""
        try:
            inv = cv2.bitwise_not(gray)
            _, thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
            coords = np.column_stack(np.where(thresh > 0))
            if len(coords) < 200:
                return gray
            angle = cv2.minAreaRect(coords)[-1]
            if angle < -45:
                angle = -(90 + angle)
            else:
                angle = -angle
            # Only deskew realistic minor camera tilts; ignore noise/90deg box flips
            if abs(angle) < 0.8 or abs(angle) > 15.0:
                return gray
            h, w = gray.shape[:2]
            center = (w // 2, h // 2)
            mat = cv2.getRotationMatrix2D(center, angle, 1.0)
            return cv2.warpAffine(
                gray, mat, (w, h),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE
            )
        except Exception:
            return gray

    def _preprocess_variants(self, image_path):
        """Produce normalized, contrast-enhanced grayscale and binary variants for multi-pass OCR."""
        if not CV2_AVAILABLE:
            from PIL import ImageOps, ImageEnhance
            img = Image.open(image_path)
            img = ImageOps.exif_transpose(img).convert('L')
            w, h = img.size
            if max(w, h) < 1400:
                scale = min(3.0, 1600.0 / max(w, h, 1))
                img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
            enhanced = ImageEnhance.Contrast(img).enhance(1.6)
            return [('pil_enhanced', enhanced)]

        img = self._load_cv2_image(image_path)

        # Normalize resolution: upscale low-res photos, cap massive phone photos to keep OCR fast
        h, w = img.shape[:2]
        max_dim = max(h, w, 1)
        if max_dim < 1400:
            scale = max(1.5, min(3.0, 1800.0 / max_dim))
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)
        elif max_dim > 2600:
            scale = 2600.0 / max_dim
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

        # Fix coarse 90/180/270 orientation via OSD when available
        if PYTESSERACT_AVAILABLE:
            try:
                osd = pytesseract.image_to_osd(img, output_type=pytesseract.Output.DICT)
                rot = int(osd.get('rotate', 0) or 0)
                conf = float(osd.get('orientation_conf', 0) or 0)
                if conf >= 3.0 and rot in (90, 180, 270):
                    if rot == 90:
                        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
                    elif rot == 180:
                        img = cv2.rotate(img, cv2.ROTATE_180)
                    elif rot == 270:
                        img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
            except Exception:
                pass

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        # Invert early if light text on dark background (mean luminance < 110)
        if np.mean(gray) < 110:
            gray = cv2.bitwise_not(gray)

        # Deskew slight camera tilt
        gray = self._deskew_gray(gray)

        # Illumination normalization to reduce glare/shadows on shiny wrappers
        kernel_bg = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31))
        bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel_bg)
        norm_gray = cv2.divide(gray, bg, scale=255)

        # Bilateral denoise + mild CLAHE contrast boost
        denoised = cv2.bilateralFilter(norm_gray, d=7, sigmaColor=45, sigmaSpace=45)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        contrast = clahe.apply(denoised)

        # Sharpen character edges lightly
        blur = cv2.GaussianBlur(contrast, (0, 0), sigmaX=1.2)
        sharpened = cv2.addWeighted(contrast, 1.4, blur, -0.4, 0)

        # Variant 1: Adaptive Gaussian threshold (good for uneven lighting)
        adaptive = cv2.adaptiveThreshold(
            sharpened, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY, 21, 5
        )
        # Variant 2: Otsu threshold (crisp for flat scanned/clean print labels)
        _, otsu = cv2.threshold(sharpened, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)

        variants = [
            ('adaptive', adaptive),
            ('otsu', otsu),
            ('sharpened_gray', sharpened),
        ]

        # Variant 3: Tight dense-text region crop for cluttered packaging with empty borders/graphics
        try:
            inv_bin = cv2.bitwise_not(otsu)
            rect_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 7))
            dilated = cv2.dilate(inv_bin, rect_kernel, iterations=2)
            contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if contours:
                valid_boxes = [cv2.boundingRect(c) for c in contours if cv2.contourArea(c) > 900]
                if valid_boxes:
                    x1 = min(b[0] for b in valid_boxes)
                    y1 = min(b[1] for b in valid_boxes)
                    x2 = max(b[0] + b[2] for b in valid_boxes)
                    y2 = max(b[1] + b[3] for b in valid_boxes)
                    pad = 14
                    x1, y1 = max(0, x1 - pad), max(0, y1 - pad)
                    x2, y2 = min(otsu.shape[1], x2 + pad), min(otsu.shape[0], y2 + pad)
                    crop_area = (x2 - x1) * (y2 - y1)
                    full_area = otsu.shape[0] * otsu.shape[1]
                    if (x2 - x1) >= 120 and (y2 - y1) >= 50 and crop_area < (full_area * 0.78):
                        variants.append(('roi_crop', otsu[y1:y2, x1:x2]))
        except Exception:
            pass

        return variants

    def preprocess_image(self, image_path):
        """Enhance contrast, normalize lighting, deskew, and binarize for improved OCR accuracy."""
        variants = self._preprocess_variants(image_path)
        return variants[0][1]

    @staticmethod
    def _score_ocr_readability(text):
        """Score extracted OCR text by readable English/food words vs noise symbols."""
        import re
        if not text or not text.strip():
            return -1000.0

        s = text.strip()
        words = re.findall(r'[a-zA-Z]{2,}', s)
        if not words:
            return -500.0

        score = 0.0
        lower = s.lower()

        # Strong boost for authentic food packaging headers and vocabulary
        domain_terms = [
            'ingredients', 'composition', 'contains', 'may contain', 'nutrition',
            'nutritional', 'energy', 'protein', 'carbohydrate', 'carbohydrates',
            'sugar', 'sugars', 'fat', 'saturated', 'sodium', 'salt', 'fibre', 'fiber',
            'wheat', 'flour', 'milk', 'oil', 'water', 'rice', 'corn', 'oat', 'oats',
            'soy', 'peanut', 'almond', 'cashew', 'citric', 'lecithin', 'serving',
            'kcal', '100g', '100ml', 'allergen', 'preservative'
        ]
        for term in domain_terms:
            if term in lower:
                score += 18.0

        # Reward normal pronounceable words; penalize consonant-only gibberish & weird mixed scraps
        good_words = 0
        bad_words = 0
        for w in words:
            wl = w.lower()
            has_vowel = any(v in wl for v in 'aeiouy')
            has_triple = bool(re.search(r'([a-z])\1{2,}', wl))
            if len(wl) >= 3 and has_vowel and not has_triple:
                good_words += 1
            elif len(wl) <= 2 or not has_vowel or has_triple:
                bad_words += 1

        score += good_words * 3.0
        score -= bad_words * 2.5

        # Penalize noisy punctuation density
        noise_chars = len(re.findall(r'[^a-zA-Z0-9\s,.;:()%/-]', s))
        score -= noise_chars * 2.0

        # Penalize digit-inside-word OCR glitches like 'energyi29%' or 'f00d'
        mixed_glitches = len(re.findall(r'[a-zA-Z]+\d+[a-zA-Z%]+', s))
        score -= mixed_glitches * 6.0

        return score

    @staticmethod
    def detect_sections(text):
        """Parse packaging label sections cleanly: Product Info, Ingredients, Allergens, Nutrition, and Metadata."""
        import re
        sections = {
            'product_name': '',
            'brand': '',
            'ingredients': '',
            'ingredients_blocks': [],
            'contains': '',
            'may_contain': '',
            'allergens': '',
            'nutrition': '',
            'net_weight': '',
            'serving_size': '',
            'manufacturing_info': '',
            'marketing_text': '',
            'warnings': '',
            'barcode': '',
            'is_cosmetic': False
        }
        if not text:
            return sections

        lower_text = text.lower()
        if any(term in lower_text for term in ['for external use only', 'apply to skin', 'shampoo', 'lotion', 'cosmetic', 'eau de parfum']):
            sections['is_cosmetic'] = True

        # Extract all Ingredients / Composition sections cleanly up to the next non-ingredient block
        ing_pattern = re.compile(
            r'(?:ingredients\s*(?:list)?|composition|made\s+from|prepared\s+from)\s*[:\-]\s*(.+?)(?=\n\s*(?:nutrition(?:al)?\s*(?:facts|information|values?)?|allerg(?:y|en)\s*(?:advice|info|statement)|contains\s*:|may\s+contain|best\s+before|use\s+by|mfg\b|batch\s+no|net\s+wt|net\s+weight|net\s+qty|storage|keep\s+in\s+a|manufactured\s+by|marketed\s+by|customer\s+care|mrp\b|lic\.?\s*no)|$)',
            flags=re.IGNORECASE | re.DOTALL
        )
        blocks = []
        for match in ing_pattern.finditer(text):
            ing_block = match.group(1).strip()
            ing_block = re.split(
                r'\b(?:nutrition(?:al)?\s*(?:facts|information|values?)|typical\s+values\s+per|energy\s*\(?kcal|servings?\s+per\s+pack|manufactured\s+by|marketed\s+by|best\s+before|batch\s*no|net\s*(?:wt|weight|qty)|fssai\s*lic)\b',
                ing_block,
                maxsplit=1,
                flags=re.IGNORECASE
            )[0].strip(' .,:;-')
            if ing_block and ing_block not in blocks:
                blocks.append(ing_block)

        sections['ingredients_blocks'] = blocks
        if blocks:
            sections['ingredients'] = ', '.join(blocks)

        # Extract "May Contain"
        mc = re.search(r'(?:may\s+contain|traces\s+of)\s*[:\-]?\s*([^\n\.;]+)', text, flags=re.IGNORECASE)
        if mc:
            sections['may_contain'] = mc.group(1).strip()

        # Extract "Contains"
        c = re.search(r'(?<!may\s)contains?\s*[:\-]?\s*([^\n\.;]+)', text, flags=re.IGNORECASE)
        if c:
            sections['contains'] = c.group(1).strip()

        # Extract "Allergy Advice" / "Allergens"
        al = re.search(r'(?:allerg(?:y|ens?)\s*(?:advice|information|declaration)?)\s*[:\-]?\s*([^\n\.;]+)', text, flags=re.IGNORECASE)
        if al:
            sections['allergens'] = al.group(1).strip()

        # Extract full multi-line Nutrition Facts block when present
        nut = re.search(
            r'(?:nutrition(?:al)?\s*(?:facts|information|values?)|typical\s+values)\s*[:\-]?\s*(.+?)(?=\n\s*(?:ingredients\s*:|manufactured\s+by|marketed\s+by|best\s+before|allerg(?:y|en)\s+advice|storage)|$)',
            text,
            flags=re.IGNORECASE | re.DOTALL
        )
        if nut:
            sections['nutrition'] = nut.group(1).strip()

        # Extract Net Weight / Serving Size / Manufacturing / Barcode / Marketing / Brand / Product Name
        nw = re.search(r'(?:net\s*(?:wt|weight|qty|quantity|contents?))\s*[:\-]?\s*([0-9]+(?:\.[0-9]+)?\s*(?:g|gm|gms|grams|kg|ml|l|oz)\b[^\n]*)', text, flags=re.IGNORECASE)
        if nw:
            sections['net_weight'] = nw.group(1).strip(' .,:;-')

        ss = re.search(r'(?:serving\s+size|portion\s+size|serve\s+size)\s*[:\-]?\s*([^\n,;]+)', text, flags=re.IGNORECASE)
        if ss:
            sections['serving_size'] = ss.group(1).strip(' .,:;-')

        mfg = re.findall(r'(?:manufactured\s+by|mfd\.?\s*by|marketed\s+by|packed\s+by|fssai\s*lic\.?\s*no\.?)\s*[:\-]?\s*([^\n]+)', text, flags=re.IGNORECASE)
        if mfg:
            sections['manufacturing_info'] = '; '.join(m.strip() for m in mfg if m.strip())

        brand_m = re.search(r'(?:brand(?:\s+name)?)\s*[:\-]\s*([^\n,;]+)', text, flags=re.IGNORECASE)
        if brand_m:
            sections['brand'] = brand_m.group(1).strip()

        pname_m = re.search(r'(?:product(?:\s+name)?)\s*[:\-]\s*([^\n]+)', text, flags=re.IGNORECASE)
        if pname_m:
            sections['product_name'] = pname_m.group(1).strip()

        barcode_m = re.search(r'\b(890\d{10}|\d{12,13})\b', text)
        if barcode_m:
            sections['barcode'] = barcode_m.group(1)

        marketing_hits = re.findall(
            r'([^\n]*(?:100%\s+natural|no\s+added\s+(?:preservatives|sugar|colours)|trans\s*fat\s*free|rich\s+in\s+(?:fibre|fiber|protein)|source\s+of\s+vitamins?|goodness\s+of|deliciously\s+crunchy)[^\n]*)',
            text,
            flags=re.IGNORECASE
        )
        if marketing_hits:
            sections['marketing_text'] = '; '.join(dict.fromkeys(h.strip() for h in marketing_hits if h.strip()))

        # Heuristic front-of-pack title line fallback if explicit Product Name header not present
        if not sections['product_name']:
            ignore_prefixes = (
                'ingredients', 'composition', 'nutrition', 'energy', 'calories', 'protein',
                'carbohydrate', 'sugar', 'fat', 'saturated', 'sodium', 'salt', 'contains',
                'may contain', 'allerg', 'net ', 'serving ', 'manufactured', 'marketed',
                'best before', 'batch', 'fssai', 'mrp', 'warning', 'caution'
            )
            for raw_line in text.splitlines():
                cand = raw_line.strip(' .,:;-•*')
                if not cand or len(cand) < 4 or len(cand) > 70:
                    continue
                cand_l = cand.lower()
                if any(cand_l.startswith(pfx) for pfx in ignore_prefixes):
                    continue
                if re.search(r'\d+\s*(?:kcal|kj|mg|g|%)\b', cand_l):
                    continue
                if sum(c.isalpha() for c in cand) >= 4:
                    sections['product_name'] = cand
                    break

        # Extract Warnings
        warn = re.search(r'(?:warnings?|cautions?|caution)\s*[:\-]?\s*([^\n\.;]+)', text, flags=re.IGNORECASE)
        if warn:
            sections['warnings'] = warn.group(1).strip()

        return sections

    @staticmethod
    def evaluate_ocr_quality(text, sections=None):
        """Assess whether OCR-extracted text contains usable packaging text or failed/garbled text."""
        import re
        sections = sections or OCRService.detect_sections(text)
        if not text or not str(text).strip():
            return {
                'is_reliable': False,
                'status': 'empty',
                'has_ingredients_section': False,
                'has_nutrition_section': False,
                'reason': 'No text could be read from the uploaded image.'
            }

        s = str(text).strip()
        if s.startswith("No readable ingredient text could be detected"):
            return {
                'is_reliable': False,
                'status': 'unreadable',
                'has_ingredients_section': False,
                'has_nutrition_section': False,
                'reason': s
            }

        words = re.findall(r'[a-zA-Z]{2,}', s)
        good_words = [
            w for w in words
            if len(w) >= 3 and any(v in w.lower() for v in 'aeiouy') and not re.search(r'([a-z])\1{2,}', w.lower())
        ]
        # Pure garbage check: tiny fraction of well-formed words
        if len(good_words) < 2 and len(words) >= 1:
            return {
                'is_reliable': False,
                'status': 'garbled',
                'has_ingredients_section': bool(sections.get('ingredients')),
                'has_nutrition_section': bool(sections.get('nutrition')),
                'reason': 'The scanned image text looks distorted or blurry. Please upload a clearer photo of the ingredient label.'
            }

        bad_ratio = 1.0 - (len(good_words) / max(len(words), 1))
        if len(words) >= 4 and bad_ratio > 0.65 and not sections.get('ingredients'):
            return {
                'is_reliable': False,
                'status': 'low_quality',
                'has_ingredients_section': False,
                'has_nutrition_section': bool(sections.get('nutrition')),
                'reason': 'Most of the scanned label text could not be clearly recognized. Please re-scan in brighter light or crop closer to the Ingredients section.'
            }

        return {
            'is_reliable': True,
            'status': 'ok',
            'has_ingredients_section': bool(sections.get('ingredients')),
            'has_nutrition_section': bool(sections.get('nutrition')),
            'reason': ''
        }

    @staticmethod
    def check_health(cmd=None, required_langs=None, optional_langs=None):
        """Perform diagnostic OCR verification and return health report."""
        return check_ocr_health(cmd, required_langs, optional_langs)

    def extract_text(self, image_path, lang=None):
        """Extract text from an ingredient label image with multi-pass preprocessing & readability scoring.

        Args:
            image_path: Path to the image file.
            lang: Language string (e.g. 'eng', 'eng+hin'). Defaults to 'eng' or 'eng+hin'
                  if Hindi is enabled and installed.

        Raises:
            TesseractNotFoundError: when the Tesseract binary is missing.
            TesseractConfigError: when the configured Tesseract binary path is invalid.
            FileNotFoundError: when the image file cannot be read.
            RuntimeError: when OCR extraction fails unexpectedly.
        """
        if not PYTESSERACT_AVAILABLE:
            raise TesseractNotFoundError(
                "pytesseract is not installed. Install it with: pip install pytesseract"
            )

        resolved_cmd = _check_tesseract(self.tesseract_cmd)

        ocr_lang = lang
        if not ocr_lang:
            available_langs = get_installed_languages(resolved_cmd)
            hindi_enabled = os.environ.get('ENABLE_HINDI_OCR', 'false').lower() in ('1', 'true', 'yes')
            if hindi_enabled and 'hin' in available_langs:
                ocr_lang = 'eng+hin'
            else:
                ocr_lang = 'eng'

        try:
            candidates = []
            if CV2_AVAILABLE:
                variants = self._preprocess_variants(image_path)
                # Try adaptive + otsu with psm 6 (uniform label block) and psm 3 (auto page)
                passes = [
                    (variants[0][1], '--oem 3 --psm 6'),
                    (variants[0][1], '--oem 3 --psm 3'),
                ]
                if len(variants) > 1:
                    passes.append((variants[1][1], '--oem 3 --psm 6'))
                if len(variants) > 2:
                    passes.append((variants[2][1], '--oem 3 --psm 4'))

                for img_var, cfg in passes:
                    try:
                        txt = pytesseract.image_to_string(img_var, lang=ocr_lang, config=cfg)
                    except Exception:
                        txt = pytesseract.image_to_string(img_var, lang='eng', config=cfg)
                    if txt and txt.strip():
                        candidates.append((self._score_ocr_readability(txt), txt.strip()))
            else:
                from PIL import ImageOps
                img = Image.open(image_path)
                img = ImageOps.exif_transpose(img)
                try:
                    txt = pytesseract.image_to_string(img, lang=ocr_lang)
                except Exception:
                    txt = pytesseract.image_to_string(img, lang='eng')
                if txt and txt.strip():
                    candidates.append((self._score_ocr_readability(txt), txt.strip()))

            cleaned_text = ""
            if candidates:
                candidates.sort(key=lambda pair: pair[0], reverse=True)
                cleaned_text = candidates[0][1]

            import re
            letters_only = re.sub(r'[^a-zA-Z\u0900-\u097F]', '', cleaned_text)
            if not cleaned_text or len(letters_only) < 3:
                return "No readable ingredient text could be detected from the image. Please ensure the label is well-lit, clearly in focus, and flat, or paste the ingredient text directly."
            return cleaned_text

        except (TesseractNotFoundError, TesseractConfigError):
            raise
        except pytesseract.pytesseract.TesseractNotFoundError:
            if os.name == 'nt' or sys.platform.startswith('win'):
                raise TesseractNotFoundError(
                    "Tesseract OCR is not installed or could not be located. "
                    "Install Tesseract OCR for Windows, then configure TESSERACT_CMD with the "
                    "full path to tesseract.exe or add its installation directory to your system PATH. "
                    "Restart the application and try again."
                )
            else:
                raise TesseractNotFoundError(
                    "Tesseract OCR is not installed or could not be located on this Linux system. "
                    "Ensure tesseract-ocr is installed in your Dockerfile (apt-get install -y tesseract-ocr tesseract-ocr-eng) "
                    "or set TESSERACT_CMD to the tesseract binary location. On Render, deploy using Docker runtime."
                )
        except Exception as exc:
            raise RuntimeError(
                f"OCR processing failed: {exc}. "
                "Try using a higher-quality image or paste the ingredient text directly."
            )

    @staticmethod
    def _compute_file_sha256(path):
        import hashlib
        try:
            h = hashlib.sha256()
            with open(str(path), 'rb') as f:
                for chunk in iter(lambda: f.read(65536), b''):
                    h.update(chunk)
            return h.hexdigest()
        except Exception:
            return None

    @staticmethod
    def _classify_extracted_roles(sections, text):
        roles = []
        if sections.get('product_name') or sections.get('brand'):
            roles.append('Product Info')
        if sections.get('ingredients'):
            roles.append('Ingredients')
        if sections.get('nutrition') or (text and any(k in text.lower() for k in ('kcal', 'energy', 'total sugars', 'sodium', 'per 100g', 'per 100ml'))):
            roles.append('Nutrition Facts')
        if sections.get('contains') or sections.get('may_contain') or sections.get('allergens'):
            roles.append('Allergens')
        if sections.get('net_weight') or sections.get('serving_size'):
            roles.append('Weight / Serving')
        if sections.get('manufacturing_info'):
            roles.append('Manufacturing')
        return roles

    def extract_from_images(self, image_paths, lang=None):
        """Process multiple images from the same product independently without letting one failure block the rest.

        Captures per-image OCR text, readability scores, sections, roles, hashes (duplicate detection),
        and combines readable text cleanly with source traceability.
        """
        combined_lines = []
        seen_lines = set()
        seen_hashes = set()
        failed_images = []
        image_results = []
        succeeded_count = 0
        duplicate_count = 0

        for idx, path in enumerate(image_paths, start=1):
            fname = os.path.basename(str(path))
            file_hash = self._compute_file_sha256(path)
            if file_hash and file_hash in seen_hashes:
                duplicate_count += 1
                image_results.append({
                    'index': idx,
                    'filename': fname,
                    'sha256': file_hash,
                    'status': 'duplicate',
                    'readability_score': 0.0,
                    'raw_text': '',
                    'sections': {},
                    'ocr_quality': {'is_reliable': False, 'status': 'duplicate', 'reason': 'Duplicate image skipped.'},
                    'roles': ['Duplicate'],
                    'error': 'Exact duplicate of an earlier uploaded image.',
                })
                continue
            if file_hash:
                seen_hashes.add(file_hash)

            try:
                text = self.extract_text(path, lang=lang)
                if text.startswith("No readable ingredient text could be detected"):
                    failed_images.append({'index': idx, 'path': fname, 'error': text})
                    image_results.append({
                        'index': idx,
                        'filename': fname,
                        'sha256': file_hash,
                        'status': 'unreadable',
                        'readability_score': 0.0,
                        'raw_text': '',
                        'sections': self.detect_sections(''),
                        'ocr_quality': self.evaluate_ocr_quality(text),
                        'roles': [],
                        'error': text,
                    })
                    continue

                succeeded_count += 1
                read_score = round(self._score_ocr_readability(text), 2)
                img_sections = self.detect_sections(text)
                img_quality = self.evaluate_ocr_quality(text, img_sections)
                img_roles = self._classify_extracted_roles(img_sections, text)

                image_results.append({
                    'index': idx,
                    'filename': fname,
                    'sha256': file_hash,
                    'status': 'processed' if img_quality.get('is_reliable') else 'partial',
                    'readability_score': read_score,
                    'raw_text': text,
                    'sections': img_sections,
                    'ocr_quality': img_quality,
                    'roles': img_roles,
                    'error': None,
                })

                for line in text.splitlines():
                    norm = " ".join(line.split()).strip()
                    if norm and norm.lower() not in seen_lines:
                        seen_lines.add(norm.lower())
                        combined_lines.append(line.strip())
            except (TesseractNotFoundError, TesseractConfigError):
                raise
            except Exception as exc:
                err_str = str(exc)
                failed_images.append({'index': idx, 'path': fname, 'error': err_str})
                image_results.append({
                    'index': idx,
                    'filename': fname,
                    'sha256': file_hash,
                    'status': 'failed',
                    'readability_score': 0.0,
                    'raw_text': '',
                    'sections': {},
                    'ocr_quality': {'is_reliable': False, 'status': 'failed', 'reason': err_str},
                    'roles': [],
                    'error': err_str,
                })

        combined_text = "\n".join(combined_lines).strip()
        if not combined_text:
            combined_text = "No readable ingredient text could be detected from the image. Please ensure the label is well-lit, clearly in focus, and flat, or paste the ingredient text directly."

        sections = self.detect_sections(combined_text)
        quality = self.evaluate_ocr_quality(combined_text, sections)
        return {
            'combined_text': combined_text,
            'sections': sections,
            'ocr_quality': quality,
            'succeeded_count': succeeded_count,
            'duplicate_count': duplicate_count,
            'failed_images': failed_images,
            'image_results': image_results,
        }
