/**
 * Food Ingredient Safety Scanner Front-end Interaction Scripts
 */

document.addEventListener('DOMContentLoaded', () => {
    // 1. Multi-Image Accumulative Drag & Drop Upload Queue
    const dropZone = document.getElementById('dropZone');
    const fileInput = document.getElementById('labelImageInput');
    const previewContainer = document.getElementById('previewContainer');
    const multiGrid = document.getElementById('multiPreviewGrid');
    const fileNameDisplay = document.getElementById('fileName');
    const fileCountBadge = document.getElementById('fileCountBadge');
    const addMoreImagesBtn = document.getElementById('addMoreImagesBtn');
    const clearImagesBtn = document.getElementById('clearImagesBtn');
    const uploadErrorAlert = document.getElementById('imageUploadErrorAlert');
    const uploadErrorText = document.getElementById('imageUploadErrorText');

    let selectedFiles = [];
    const ALLOWED_EXTS = ['jpg', 'jpeg', 'png', 'webp'];
    const ALLOWED_MIMES = ['image/jpeg', 'image/jpg', 'image/png', 'image/webp'];

    function showUploadError(msg) {
        if (!uploadErrorAlert || !uploadErrorText) return;
        if (!msg) {
            uploadErrorAlert.classList.add('d-none');
            uploadErrorAlert.classList.remove('d-flex');
            uploadErrorText.textContent = '';
            return;
        }
        uploadErrorText.textContent = msg;
        uploadErrorAlert.classList.remove('d-none');
        uploadErrorAlert.classList.add('d-flex');
    }

    function syncInputFiles() {
        if (!fileInput || typeof DataTransfer === 'undefined') return;
        const dt = new DataTransfer();
        selectedFiles.forEach((f) => dt.items.add(f));
        fileInput.files = dt.files;
    }

    function renderUploadGallery() {
        const maxImages = parseInt((dropZone && dropZone.getAttribute('data-max-images')) || '8', 10);
        const totalKb = Math.round(selectedFiles.reduce((acc, f) => acc + f.size, 0) / 1024);

        if (fileCountBadge) {
            fileCountBadge.textContent = `${selectedFiles.length} / ${maxImages} images selected`;
            fileCountBadge.classList.toggle('bg-success', selectedFiles.length > 0);
            fileCountBadge.classList.toggle('text-white', selectedFiles.length > 0);
            fileCountBadge.classList.toggle('bg-light', selectedFiles.length === 0);
            fileCountBadge.classList.toggle('text-secondary', selectedFiles.length === 0);
        }

        if (!selectedFiles.length) {
            if (previewContainer) previewContainer.classList.add('d-none');
            if (fileNameDisplay) fileNameDisplay.textContent = '';
            if (multiGrid) multiGrid.innerHTML = '';
            return;
        }

        if (previewContainer) previewContainer.classList.remove('d-none');
        if (fileNameDisplay) {
            fileNameDisplay.textContent = selectedFiles.length === 1
                ? `1 image selected: ${selectedFiles[0].name} (${totalKb} KB)`
                : `${selectedFiles.length} images selected (${totalKb} KB total)`;
        }

        if (!multiGrid) return;
        multiGrid.innerHTML = '';
        selectedFiles.forEach((file, idx) => {
            const card = document.createElement('div');
            card.className = 'upload-preview-card';

            const img = document.createElement('img');
            img.className = 'upload-preview-thumb';
            img.alt = file.name;

            const badge = document.createElement('span');
            badge.className = 'badge bg-dark bg-opacity-75 text-white fs-9 align-self-start';
            badge.textContent = `Photo ${idx + 1}`;

            const nameEl = document.createElement('div');
            nameEl.className = 'small fw-semibold text-dark text-truncate';
            nameEl.title = file.name;
            nameEl.textContent = file.name;

            const sizeEl = document.createElement('div');
            sizeEl.className = 'fs-9 text-muted';
            sizeEl.textContent = `${Math.max(1, Math.round(file.size / 1024))} KB`;

            const removeBtn = document.createElement('button');
            removeBtn.type = 'button';
            removeBtn.className = 'upload-remove-btn';
            removeBtn.setAttribute('aria-label', `Remove ${file.name}`);
            removeBtn.innerHTML = '&times;';
            removeBtn.addEventListener('click', (ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                selectedFiles.splice(idx, 1);
                syncInputFiles();
                showUploadError('');
                renderUploadGallery();
            });

            card.appendChild(img);
            card.appendChild(removeBtn);
            card.appendChild(badge);
            card.appendChild(nameEl);
            card.appendChild(sizeEl);
            multiGrid.appendChild(card);

            const reader = new FileReader();
            reader.onload = (e) => {
                img.src = e.target.result;
            };
            reader.readAsDataURL(file);
        });
    }

    function addFilesToQueue(incomingList) {
        const incoming = Array.from(incomingList && incomingList.length !== undefined ? incomingList : [incomingList]);
        if (!incoming.length) return;

        const maxImages = parseInt((dropZone && dropZone.getAttribute('data-max-images')) || '8', 10);
        const maxBytes = parseInt((dropZone && dropZone.getAttribute('data-max-bytes')) || `${16 * 1024 * 1024}`, 10);
        const errors = [];

        incoming.forEach((file) => {
            if (!file) return;
            const ext = (file.name.split('.').pop() || '').toLowerCase();
            const mime = (file.type || '').toLowerCase();
            if (!ALLOWED_EXTS.includes(ext) && !ALLOWED_MIMES.includes(mime)) {
                errors.push(`"${file.name}" is not a supported image format (allowed: JPG, JPEG, PNG, WEBP).`);
                return;
            }
            const isDup = selectedFiles.some((f) => f.name === file.name && f.size === file.size);
            if (isDup) {
                errors.push(`"${file.name}" is already selected.`);
                return;
            }
            if (selectedFiles.length >= maxImages) {
                errors.push(`Maximum of ${maxImages} images per scan reached; "${file.name}" was skipped.`);
                return;
            }
            const currentTotal = selectedFiles.reduce((acc, f) => acc + f.size, 0);
            if (currentTotal + file.size > maxBytes) {
                errors.push(`Total upload size exceeds ${Math.round(maxBytes / (1024 * 1024))} MB limit.`);
                return;
            }
            selectedFiles.push(file);
        });

        syncInputFiles();
        renderUploadGallery();
        showUploadError(errors.join(' '));
    }

    if (dropZone && fileInput) {
        dropZone.addEventListener('click', () => fileInput.click());

        ['dragenter', 'dragover'].forEach((eventName) => {
            dropZone.addEventListener(eventName, (e) => {
                e.preventDefault();
                e.stopPropagation();
                dropZone.classList.add('dragover');
            });
        });

        ['dragleave', 'drop'].forEach((eventName) => {
            dropZone.addEventListener(eventName, (e) => {
                e.preventDefault();
                e.stopPropagation();
                dropZone.classList.remove('dragover');
            });
        });

        dropZone.addEventListener('drop', (e) => {
            if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                addFilesToQueue(e.dataTransfer.files);
            }
        });

        fileInput.addEventListener('change', (e) => {
            if (e.target.files && e.target.files.length > 0) {
                addFilesToQueue(e.target.files);
            }
        });
    }

    if (addMoreImagesBtn && fileInput) {
        addMoreImagesBtn.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            fileInput.click();
        });
    }

    if (clearImagesBtn) {
        clearImagesBtn.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            selectedFiles = [];
            if (fileInput) fileInput.value = '';
            showUploadError('');
            renderUploadGallery();
        });
    }

    // 2. Prefill Sample Text for Quick Testing
    const fillSampleBtn = document.getElementById('fillSampleBtn');
    const rawTextArea = document.getElementById('raw_text');
    const productNameInput = document.getElementById('product_name');
    const validationAlert = document.getElementById('validationAlert');

    if (fillSampleBtn && rawTextArea) {
        fillSampleBtn.addEventListener('click', () => {
            rawTextArea.value = "Wheat flour, sugar, palm oil, salt, sodium benzoate (E211), tartrazine, citric acid";
            if (productNameInput && !productNameInput.value) {
                productNameInput.value = "Sample Food Product";
            }
            if (validationAlert) {
                validationAlert.classList.add('d-none');
            }
            rawTextArea.focus();
        });
    }

    // 3. Form Reset Handler
    const clearFormBtn = document.getElementById('clearFormBtn');
    if (clearFormBtn) {
        clearFormBtn.addEventListener('click', () => {
            selectedFiles = [];
            if (fileInput) fileInput.value = '';
            showUploadError('');
            renderUploadGallery();
            if (validationAlert) validationAlert.classList.add('d-none');
        });
    }

    // 4. Form Submit Loading Spinner & Duplicate Submission Prevention
    const scanForm = document.getElementById('scanForm');
    const scanSubmitBtn = document.getElementById('scanSubmitBtn');
    const submitBtnText = document.getElementById('submitBtnText');
    const submitIcon = document.getElementById('submitIcon');
    const loadingIndicator = document.getElementById('loadingIndicator');

    if (scanForm && scanSubmitBtn) {
        scanForm.addEventListener('submit', (e) => {
            syncInputFiles();
            const hasImage = (selectedFiles.length > 0) || (fileInput && fileInput.files && fileInput.files.length > 0);
            const hasText = rawTextArea && rawTextArea.value.trim().length > 0;

            if (!hasImage && !hasText) {
                e.preventDefault();
                if (validationAlert) {
                    validationAlert.classList.remove('d-none');
                    validationAlert.scrollIntoView({ behavior: 'smooth', block: 'center' });
                }
                return false;
            }

            // Hide validation alert if shown
            if (validationAlert) {
                validationAlert.classList.add('d-none');
            }

            // Immediately show the Bootstrap 5 loading spinner and message
            if (loadingIndicator) {
                loadingIndicator.classList.remove('d-none');
            }

            // Prevent duplicate clicks and update button label
            scanSubmitBtn.disabled = true;
            if (submitIcon) {
                submitIcon.className = 'spinner-border spinner-border-sm me-1';
            }
            if (submitBtnText) {
                submitBtnText.textContent = 'Scanning...';
            }

            // Programmatically submit the form since disabling the button might halt native submit in some browsers
            scanForm.submit();
            return true;
        });
    }

    // 5. Password Visibility Toggle Handlers (Login & Register Pages)
    const passwordToggleButtons = document.querySelectorAll('.password-toggle-btn');
    passwordToggleButtons.forEach((btn) => {
        btn.addEventListener('click', (e) => {
            e.preventDefault();
            const targetId = btn.getAttribute('data-target');
            let targetInput = targetId ? document.getElementById(targetId) : null;
            if (!targetInput) {
                const group = btn.closest('.input-group');
                if (group) {
                    targetInput = group.querySelector('input');
                }
            }

            if (!targetInput) return;

            const isCurrentlyPassword = targetInput.type === 'password';
            targetInput.type = isCurrentlyPassword ? 'text' : 'password';

            const icon = btn.querySelector('i');
            if (icon) {
                if (isCurrentlyPassword) {
                    icon.classList.remove('bi-eye');
                    icon.classList.add('bi-eye-slash');
                } else {
                    icon.classList.remove('bi-eye-slash');
                    icon.classList.add('bi-eye');
                }
            }

            const isConfirm = targetInput.id === 'confirm_password';
            const actionWord = isCurrentlyPassword ? 'Hide' : 'Show';
            const fieldName = isConfirm ? 'confirm password' : 'password';
            const labelText = `${actionWord} ${fieldName}`;

            btn.setAttribute('aria-label', labelText);
            btn.setAttribute('title', labelText);
            btn.setAttribute('aria-pressed', isCurrentlyPassword ? 'true' : 'false');
        });
    });

    // 6. Live Search and Filter for Ingredients Analysis (Desktop Table + Mobile Cards)
    const ingredientSearchInput = document.getElementById('ingredientSearchInput');
    const ingredientRows = document.querySelectorAll('.ingredient-entry-item, .ingredient-mobile-card');
    const ingredientCountBadge = document.getElementById('ingredientSearchCount');
    const noResultsAlert = document.getElementById('noIngredientResults');
    const filterPills = document.querySelectorAll('.ingredient-filter-pill');

    let currentFilterStatus = 'all';

    function applyIngredientFilter() {
        const query = ingredientSearchInput ? ingredientSearchInput.value.toLowerCase().trim() : '';
        let visibleCount = 0;

        ingredientRows.forEach((row) => {
            const rowText = (row.getAttribute('data-search-text') || row.textContent).toLowerCase();
            const rowStatus = (row.getAttribute('data-status-filter') || '').toLowerCase();

            const matchesQuery = !query || rowText.includes(query);
            let matchesStatus = (currentFilterStatus === 'all');
            if (!matchesStatus) {
                if (currentFilterStatus === 'no specific concern identified' || currentFilterStatus === 'safe') {
                    matchesStatus = (rowStatus === 'no specific concern identified' || rowStatus === 'safe');
                } else if (currentFilterStatus === 'caution') {
                    matchesStatus = (rowStatus === 'caution' || rowStatus === 'use caution');
                } else if (currentFilterStatus === 'potential concern' || currentFilterStatus === 'concern') {
                    matchesStatus = (rowStatus === 'potential concern' || rowStatus === 'harmful' || rowStatus === 'concern' || rowStatus === 'avoid');
                } else if (currentFilterStatus === 'insufficient information' || currentFilterStatus === 'unverified') {
                    matchesStatus = (rowStatus === 'insufficient information' || rowStatus === 'unverified' || rowStatus === 'ocr issue');
                } else {
                    matchesStatus = (rowStatus === currentFilterStatus);
                }
            }

            const detailRowId = row.getAttribute('data-detail-row');
            const detailRow = detailRowId ? document.getElementById(detailRowId) : null;

            if (matchesQuery && matchesStatus) {
                row.classList.remove('d-none');
                if (row.tagName === 'TR' || !document.querySelector('tr.ingredient-entry-item')) {
                    visibleCount++;
                }
            } else {
                row.classList.add('d-none');
                if (detailRow) {
                    detailRow.classList.add('d-none');
                    row.setAttribute('aria-expanded', 'false');
                }
            }
        });

        if (ingredientCountBadge) {
            ingredientCountBadge.textContent = visibleCount;
        }
        if (noResultsAlert) {
            if (visibleCount === 0 && ingredientRows.length > 0) {
                noResultsAlert.classList.remove('d-none');
            } else {
                noResultsAlert.classList.add('d-none');
            }
        }
    }

    if (ingredientSearchInput) {
        ingredientSearchInput.addEventListener('input', applyIngredientFilter);
    }

    filterPills.forEach((pill) => {
        pill.addEventListener('click', (e) => {
            e.preventDefault();
            filterPills.forEach((p) => {
                p.classList.remove('active', 'btn-dark');
                p.classList.add('btn-outline-secondary');
            });

            pill.classList.remove('btn-outline-secondary');
            pill.classList.add('active', 'btn-dark');

            currentFilterStatus = pill.getAttribute('data-filter') || 'all';
            applyIngredientFilter();
        });
    });

    // 7. Inline Expandable Details Toggle for Ingredient Rows & Mobile Cards
    document.querySelectorAll('.ingredient-expand-trigger').forEach((trigger) => {
        trigger.addEventListener('click', (e) => {
            e.stopPropagation();
            const targetId = trigger.getAttribute('data-detail-target');
            const detailEl = targetId ? document.getElementById(targetId) : null;
            if (!detailEl) return;

            const isHidden = detailEl.classList.contains('d-none');
            detailEl.classList.toggle('d-none');
            trigger.setAttribute('aria-expanded', isHidden ? 'true' : 'false');

            const icon = trigger.querySelector('.expand-chevron');
            if (icon) {
                icon.classList.toggle('bi-chevron-down', !isHidden);
                icon.classList.toggle('bi-chevron-up', isHidden);
            }
        });
    });

    // 8. Better Product Alternatives & Side-by-Side Comparison Controller
    const altSection = document.getElementById('betterAlternativesSection');
    if (altSection) {
        const scanId = altSection.getAttribute('data-scan-id');
        const categorySelect = document.getElementById('altCategorySelect');
        const dietSelect = document.getElementById('altDietSelect');
        const refreshBtn = document.getElementById('altRefreshBtn');
        const retryInlineBtn = document.getElementById('altRetryInlineBtn');
        const focusPills = document.querySelectorAll('.alt-focus-pill');
        const allergenChecks = document.querySelectorAll('.alt-allergen-checkbox');

        const categoryBadge = document.getElementById('altCategoryBadge');
        const categoryConfidence = document.getElementById('altCategoryConfidence');
        const categoryReason = document.getElementById('altCategoryReason');
        const servingNoteEl = document.getElementById('altServingNote');
        const servingNoteText = document.getElementById('altServingNoteText');
        const statusBanner = document.getElementById('altStatusBanner');
        const statusBannerText = document.getElementById('altStatusBannerText');
        const loadingState = document.getElementById('altLoadingState');
        const bucketStrip = document.getElementById('altCategoryBuckets');
        const altGrid = document.getElementById('alternativesGrid');
        const cmpSection = document.getElementById('comparisonSection');
        const cmpContainer = document.getElementById('comparisonTableContainer');
        const cmpCounter = document.getElementById('cmpSelectionCounter');
        const cmpBasisLabel = document.getElementById('cmpBasisLabel');
        const cmpClearBtn = document.getElementById('cmpClearBtn');

        let activeFocus = '';
        let currentPayload = null;
        let selectedCompareIds = [];

        function escapeHtml(val) {
            if (val === null || val === undefined) return '';
            return String(val)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }

        function formatVal(metric, val) {
            if (val === null || val === undefined) return 'N/A';
            if (metric === 'calories') return `${Math.round(Number(val))} kcal`;
            if (metric === 'sodium') return Number(val) >= 10 ? `${Math.round(Number(val))} mg` : `${Number(val).toFixed(1)} mg`;
            return `${Number(val).toFixed(1)} g`;
        }

        function buildQueryParams(extra) {
            const params = new URLSearchParams();
            if (categorySelect && categorySelect.value) {
                params.set('category', categorySelect.value);
            }
            if (activeFocus) {
                params.set('focus', activeFocus);
            }
            if (dietSelect) {
                params.set('diet', dietSelect.value || '');
            }
            const checkedAllergens = Array.from(allergenChecks)
                .filter((cb) => cb.checked)
                .map((cb) => cb.value);
            params.set('allergens', checkedAllergens.join(','));
            if (extra && extra.refresh) {
                params.set('refresh', '1');
            }
            return params;
        }

        function renderBuckets(categorizedPicks) {
            if (!bucketStrip) return;
            const keys = Object.keys(categorizedPicks || {});
            if (!keys.length) {
                bucketStrip.innerHTML = '';
                bucketStrip.classList.add('d-none');
                return;
            }
            bucketStrip.classList.remove('d-none');
            bucketStrip.innerHTML = keys.map((k) => {
                const pick = categorizedPicks[k];
                return `
                    <div class="alternative-bucket-pill">
                        <div class="fs-9 fw-bold text-success text-uppercase">${escapeHtml(pick.title)}</div>
                        <div class="fw-bold text-dark small text-truncate" title="${escapeHtml(pick.product_name)}">${escapeHtml(pick.product_name)}</div>
                        <div class="text-secondary fs-9 text-truncate">${escapeHtml(pick.highlight)}</div>
                    </div>
                `;
            }).join('');
        }

        function renderAlternativeCard(alt) {
            const nut = alt.nutrients || {};
            const isSelected = selectedCompareIds.includes(String(alt.id));
            const score = alt.recommendation_score;
            let scoreClass = 'score-mid';
            if (score !== null && score >= 75) scoreClass = 'score-good';
            else if (score !== null && score < 55) scoreClass = 'score-low';

            const scoreBadge = score !== null && score !== undefined
                ? `<span class="alternative-score-pill ${scoreClass}">${escapeHtml(score)}/100</span>`
                : `<span class="badge bg-light text-secondary border">Score unavailable</span>`;

            const thumbHtml = alt.image_url
                ? `<img src="${escapeHtml(alt.image_url)}" alt="${escapeHtml(alt.name)}" loading="lazy">`
                : `<i class="bi bi-box-seam text-muted fs-4"></i>`;

            const badgesHtml = (alt.badges || []).slice(0, 2).map(
                (b) => `<span class="badge bg-success bg-opacity-10 text-success border border-success border-opacity-25 fs-9">${escapeHtml(b)}</span>`
            ).join('');

            const reasonsHtml = (alt.reasons || []).slice(0, 3).map(
                (r) => `<li>${escapeHtml(r)}</li>`
            ).join('');

            const warningsHtml = (alt.warnings || []).map(
                (w) => `<div class="alert alert-warning py-1 px-2 mb-0 fs-9"><i class="bi bi-exclamation-triangle-fill me-1"></i>${escapeHtml(w)}</div>`
            ).join('');

            const allergensText = (alt.allergens && alt.allergens.length)
                ? alt.allergens.join(', ')
                : (alt.allergens_verified ? 'None declared' : 'Allergens unverified');

            const veganBadge = alt.diet_flags && alt.diet_flags.vegan === 'verified'
                ? '<span class="badge bg-success-subtle text-success fs-9">Verified Vegan</span>'
                : (alt.diet_flags && alt.diet_flags.vegetarian === 'verified'
                    ? '<span class="badge bg-info-subtle text-info fs-9">Verified Vegetarian</span>'
                    : '<span class="badge bg-light text-muted border fs-9">Diet unverified</span>');

            const scannedComparisonRows = (alt.comparisons || []).slice(0, 2).map((c) => `
                <div class="d-flex justify-content-between gap-2 fs-9 border-bottom border-secondary border-opacity-10 py-1">
                    <span class="text-secondary fw-semibold">${escapeHtml(c.label)}</span>
                    <span class="text-dark">Scanned: ${escapeHtml(c.scanned_display)} &rarr; Alt: <strong>${escapeHtml(c.alternative_display)}</strong> (${escapeHtml(c.diff_display)})</span>
                </div>
            `).join('');

            return `
                <article class="alternative-card ${isSelected ? 'is-compared' : ''}" data-alt-id="${escapeHtml(alt.id)}">
                    <div class="d-flex flex-column gap-2">
                        <div class="d-flex gap-3 align-items-start">
                            <div class="alternative-thumb">${thumbHtml}</div>
                            <div class="min-w-0 flex-grow-1">
                                <div class="d-flex flex-wrap gap-1 mb-1">${badgesHtml}</div>
                                <h6 class="fw-bold text-dark mb-0 text-truncate" title="${escapeHtml(alt.name)}">${escapeHtml(alt.name)}</h6>
                                <small class="text-secondary d-block text-truncate">${escapeHtml(alt.brand)} &middot; ${escapeHtml(alt.category_name)}</small>
                                <div class="d-flex flex-wrap align-items-center gap-1 mt-1">
                                    ${scoreBadge}
                                    ${veganBadge}
                                </div>
                            </div>
                        </div>

                        <div class="alternative-nutrients-mini">
                            <div class="alternative-nutrient-chip">
                                <div class="fs-9 text-muted">Calories</div>
                                <div class="fw-bold small text-dark">${formatVal('calories', nut.calories)}</div>
                            </div>
                            <div class="alternative-nutrient-chip">
                                <div class="fs-9 text-muted">Sugar</div>
                                <div class="fw-bold small text-dark">${formatVal('sugar', nut.sugar)}</div>
                            </div>
                            <div class="alternative-nutrient-chip">
                                <div class="fs-9 text-muted">Sodium</div>
                                <div class="fw-bold small text-dark">${formatVal('sodium', nut.sodium)}</div>
                            </div>
                            <div class="alternative-nutrient-chip">
                                <div class="fs-9 text-muted">Protein</div>
                                <div class="fw-bold small text-dark">${formatVal('protein', nut.protein)}</div>
                            </div>
                            <div class="alternative-nutrient-chip">
                                <div class="fs-9 text-muted">Sat. Fat</div>
                                <div class="fw-bold small text-dark">${formatVal('saturated_fat', nut.saturated_fat)}</div>
                            </div>
                            <div class="alternative-nutrient-chip">
                                <div class="fs-9 text-muted">Fibre</div>
                                <div class="fw-bold small text-dark">${formatVal('fibre', nut.fibre)}</div>
                            </div>
                        </div>

                        ${scannedComparisonRows ? `<div class="bg-light rounded-2 px-2 py-1">${scannedComparisonRows}</div>` : ''}

                        ${reasonsHtml ? `
                            <div class="alternative-diff-list">
                                <div class="fw-bold ${alt.tier === 'similar' ? 'text-primary' : 'text-success'} fs-9 mb-1">${alt.tier === 'similar' ? 'Comparison &amp; Highlights' : 'Why this may be a better choice'}</div>
                                <ul class="mb-0 ps-3">${reasonsHtml}</ul>
                            </div>` : ''}

                        ${warningsHtml}

                        <div class="d-flex flex-wrap justify-content-between gap-1 fs-9 text-secondary">
                            <span><strong>Allergens:</strong> ${escapeHtml(allergensText)}</span>
                            <span><strong>Data:</strong> ${escapeHtml(alt.completeness_label)} (${escapeHtml(alt.basis)})</span>
                        </div>
                    </div>

                    <div class="d-flex align-items-center justify-content-between gap-2 pt-2 border-top no-print">
                        <label class="btn btn-sm ${isSelected ? 'btn-primary' : 'btn-outline-primary'} rounded-pill mb-0 d-inline-flex align-items-center gap-1">
                            <input type="checkbox" class="form-check-input m-0 alt-compare-toggle" value="${escapeHtml(alt.id)}" ${isSelected ? 'checked' : ''}>
                            <span>${isSelected ? 'Comparing' : 'Compare'}</span>
                        </label>
                        <div class="d-flex align-items-center gap-2">
                            <small class="text-muted fs-9">${escapeHtml(alt.source)}</small>
                            <button type="button" class="btn btn-sm btn-dark rounded-pill alt-view-detail-btn" data-alt-id="${escapeHtml(alt.id)}">
                                View Details
                            </button>
                        </div>
                    </div>
                </article>
            `;
        }

        function renderComparisonMatrix(matrix) {
            if (!cmpSection || !cmpContainer) return;
            if (!matrix || !matrix.columns || matrix.columns.length < 2) {
                cmpSection.classList.add('d-none');
                cmpContainer.innerHTML = '';
                return;
            }
            cmpSection.classList.remove('d-none');
            if (cmpBasisLabel) cmpBasisLabel.textContent = matrix.basis || 'per 100g';
            if (cmpCounter) cmpCounter.textContent = `Showing Scanned Product + ${matrix.columns.length - 1} alternative(s)`;

            const headers = matrix.columns.map((col) => {
                const imgPart = col.image_url
                    ? `<img src="${escapeHtml(col.image_url)}" alt="${escapeHtml(col.name)}" style="width:36px;height:36px;object-fit:contain;" class="rounded border bg-white">`
                    : `<span class="d-inline-flex align-items-center justify-content-center rounded border bg-white text-muted" style="width:36px;height:36px;"><i class="bi bi-box-seam"></i></span>`;
                return `
                    <th>
                        <div class="d-flex align-items-center gap-2">
                            ${imgPart}
                            <div class="min-w-0">
                                <span class="badge ${col.is_scanned ? 'bg-secondary' : 'bg-success'} fs-9 mb-1">${col.is_scanned ? 'Scanned Product' : 'Alternative'}</span>
                                <div class="fw-bold text-dark small text-truncate" style="max-width: 190px;" title="${escapeHtml(col.name)}">${escapeHtml(col.name)}</div>
                                ${col.brand ? `<div class="fs-9 text-muted text-truncate">${escapeHtml(col.brand)}</div>` : ''}
                            </div>
                        </div>
                    </th>
                `;
            }).join('');

            const bodyRows = (matrix.rows || []).map((row) => {
                const cells = (row.cells || []).map((cell) => {
                    let cls = '';
                    if (cell.indicator === 'better') cls = 'cmp-cell-better';
                    else if (cell.indicator === 'worse') cls = 'cmp-cell-worse';
                    else if (cell.indicator === 'warning') cls = 'cmp-cell-warning';
                    else if (cell.indicator === 'baseline') cls = 'cmp-cell-baseline';
                    const deltaHtml = cell.delta ? `<div class="fs-9 opacity-75">${escapeHtml(cell.delta)}</div>` : '';
                    return `<td class="${cls}"><div>${escapeHtml(cell.display)}</div>${deltaHtml}</td>`;
                }).join('');
                return `<tr><th class="text-dark small bg-light">${escapeHtml(row.label)}</th>${cells}</tr>`;
            }).join('');

            cmpContainer.innerHTML = `
                <table class="comparison-table">
                    <thead>
                        <tr>
                            <th style="min-width: 170px;">Nutrient / Attribute</th>
                            ${headers}
                        </tr>
                    </thead>
                    <tbody>${bodyRows}</tbody>
                </table>
            `;
        }

        async function refreshComparisonTable() {
            if (!scanId || !currentPayload || !(currentPayload.alternatives || []).length) {
                renderComparisonMatrix(null);
                return;
            }
            if (!selectedCompareIds.length) {
                selectedCompareIds = currentPayload.alternatives.slice(0, 3).map((a) => String(a.id));
            }
            const params = buildQueryParams();
            params.set('ids', selectedCompareIds.join(','));
            try {
                const resp = await fetch(`/scan/${scanId}/alternatives/compare?${params.toString()}`);
                if (!resp.ok) return;
                const data = await resp.json();
                renderComparisonMatrix(data.matrix);
            } catch (err) {
                // Keep UI responsive if transient fetch fails
            }
        }

        function openDetailModal(altId) {
            if (!currentPayload) return;
            const alt = (currentPayload.alternatives || []).find((a) => String(a.id) === String(altId));
            const modalEl = document.getElementById('alternativeDetailModal');
            if (!alt || !modalEl || typeof bootstrap === 'undefined') return;

            const titleEl = document.getElementById('alternativeDetailModalLabel');
            const subEl = document.getElementById('altModalSubtitle');
            const bodyEl = document.getElementById('altModalBody');
            const srcLink = document.getElementById('altModalSourceLink');

            if (titleEl) titleEl.textContent = alt.name;
            if (subEl) subEl.textContent = `${alt.brand || 'Unknown brand'} · ${alt.category_name} · ${alt.basis}`;
            if (srcLink) {
                if (alt.source_url) {
                    srcLink.href = alt.source_url;
                    srcLink.classList.remove('d-none');
                } else {
                    srcLink.classList.add('d-none');
                }
            }

            const compRows = (alt.comparisons || []).map((c) => `
                <tr>
                    <td class="fw-semibold text-dark">${escapeHtml(c.label)}</td>
                    <td>${escapeHtml(c.scanned_display)}</td>
                    <td class="fw-bold">${escapeHtml(c.alternative_display)}</td>
                    <td class="${c.status === 'better' ? 'text-success fw-semibold' : (c.status === 'worse' ? 'text-danger' : 'text-secondary')}">${escapeHtml(c.diff_display)}</td>
                </tr>
            `).join('');

            const nut = alt.nutrients || {};
            const imgBlock = alt.image_url
                ? `<img src="${escapeHtml(alt.image_url)}" alt="${escapeHtml(alt.name)}" class="rounded-3 border bg-white p-1" style="width:84px;height:84px;object-fit:contain;">`
                : `<div class="rounded-3 border bg-light d-flex align-items-center justify-content-center" style="width:84px;height:84px;"><i class="bi bi-box-seam fs-3 text-muted"></i></div>`;

            bodyEl.innerHTML = `
                <div class="d-flex flex-wrap gap-3 align-items-center mb-3 p-3 bg-light rounded-3 border">
                    ${imgBlock}
                    <div class="flex-grow-1">
                        <div class="d-flex flex-wrap gap-2 mb-1">
                            <span class="badge bg-success">${alt.recommendation_score !== null ? `Score: ${escapeHtml(alt.recommendation_score)}/100` : 'Score unavailable'}</span>
                            <span class="badge bg-light text-dark border">Data completeness: ${escapeHtml(alt.completeness_label)} (${escapeHtml(alt.completeness_pct)}%)</span>
                        </div>
                        <div class="small text-secondary">${escapeHtml(alt.score_note || '')}</div>
                    </div>
                </div>
                ${compRows ? `
                    <h6 class="fw-bold text-dark mb-2">Per 100g / 100ml Comparison vs Scanned Product</h6>
                    <div class="table-responsive mb-3">
                        <table class="table table-sm table-bordered mb-0">
                            <thead class="table-light">
                                <tr><th>Nutrient</th><th>Scanned</th><th>Alternative</th><th>Difference</th></tr>
                            </thead>
                            <tbody>${compRows}</tbody>
                        </table>
                    </div>
                ` : `
                    <div class="mb-3 small text-secondary">
                        Nutrition per ${escapeHtml(alt.basis)}: Calories ${formatVal('calories', nut.calories)}, Sugar ${formatVal('sugar', nut.sugar)}, Sodium ${formatVal('sodium', nut.sodium)}, Protein ${formatVal('protein', nut.protein)}, Fibre ${formatVal('fibre', nut.fibre)}.
                    </div>
                `}
                <div class="p-3 rounded-3 border bg-light mb-3">
                    <h6 class="fw-bold text-dark small mb-1">Full Ingredient List</h6>
                    <p class="small text-secondary mb-0">${escapeHtml(alt.ingredients_text || 'Ingredient list not supplied in Open Food Facts for this record.')}</p>
                </div>
                <div class="small text-secondary">
                    <strong>Declared Allergens:</strong> ${escapeHtml((alt.allergens && alt.allergens.length) ? alt.allergens.join(', ') : (alt.allergens_verified ? 'None declared' : 'Unverified'))}<br>
                    <strong>Source:</strong> ${escapeHtml(alt.source)} ${alt.barcode ? `(Barcode: ${escapeHtml(alt.barcode)})` : ''}
                </div>
            `;

            const modal = new bootstrap.Modal(modalEl);
            modal.show();
        }

        function renderRecommendationsPayload(data) {
            currentPayload = data;
            if (loadingState) loadingState.classList.add('d-none');

            const cat = data.category || {};
            if (categoryBadge) categoryBadge.textContent = cat.display_name || 'Food Product';
            if (categoryReason) categoryReason.textContent = cat.reason || '';
            if (categoryConfidence) {
                if (cat.confidence) {
                    categoryConfidence.textContent = `${Math.round(cat.confidence * 100)}% category match`;
                    categoryConfidence.classList.remove('d-none');
                } else {
                    categoryConfidence.classList.add('d-none');
                }
            }
            if (categorySelect && cat.category_key && !categorySelect.value && cat.is_confident) {
                categorySelect.value = cat.category_key;
            }

            const scanned = data.scanned_product || {};
            const modeBannerEl = document.getElementById('altModeBanner');
            const modeBannerText = document.getElementById('altModeBannerText');
            if (modeBannerEl && modeBannerText) {
                if (data.mode_banner) {
                    modeBannerText.textContent = data.mode_banner;
                    modeBannerEl.classList.remove('d-none', 'alert-success', 'alert-light', 'border');
                    if (data.is_scanned_healthy) {
                        modeBannerEl.classList.add('alert-success');
                    } else {
                        modeBannerEl.classList.add('alert-light', 'border');
                    }
                } else {
                    modeBannerEl.classList.add('d-none');
                }
            }
            if (servingNoteEl && servingNoteText) {
                if (scanned.serving_note) {
                    servingNoteText.textContent = scanned.serving_note;
                    servingNoteEl.classList.remove('d-none');
                } else {
                    servingNoteEl.classList.add('d-none');
                }
            }

            if (statusBanner && statusBannerText) {
                const msg = data.error_message || data.notice || '';
                if (msg && data.status !== 'ready') {
                    statusBannerText.textContent = msg;
                    statusBanner.classList.remove('d-none', 'alert-danger', 'alert-warning', 'alert-light');
                    statusBanner.classList.add(data.status === 'api_error' ? 'alert-danger' : 'alert-warning');
                    if (retryInlineBtn) {
                        const showRetry = ['api_error', 'no_alternatives', 'insufficient_nutrition'].includes(data.status);
                        retryInlineBtn.classList.toggle('d-none', !showRetry);
                    }
                } else {
                    statusBanner.classList.add('d-none');
                }
            }

            renderBuckets(data.categorized_picks || {});

            const alts = data.alternatives || [];
            selectedCompareIds = alts.slice(0, 3).map((a) => String(a.id));

            if (altGrid) {
                altGrid.innerHTML = alts.map(renderAlternativeCard).join('');
                bindCardEvents();
            }
            refreshComparisonTable();
        }

        function bindCardEvents() {
            if (!altGrid) return;
            altGrid.querySelectorAll('.alt-compare-toggle').forEach((cb) => {
                cb.onchange = () => {
                    const idStr = String(cb.value);
                    if (cb.checked) {
                        if (!selectedCompareIds.includes(idStr)) {
                            if (selectedCompareIds.length >= 4) selectedCompareIds.shift();
                            selectedCompareIds.push(idStr);
                        }
                    } else {
                        selectedCompareIds = selectedCompareIds.filter((id) => id !== idStr);
                    }
                    altGrid.innerHTML = (currentPayload.alternatives || []).map(renderAlternativeCard).join('');
                    bindCardEvents();
                    refreshComparisonTable();
                };
            });
            altGrid.querySelectorAll('.alt-view-detail-btn').forEach((btn) => {
                btn.onclick = () => openDetailModal(btn.getAttribute('data-alt-id'));
            });
        }

        let activeFetchController = null;
        let fetchSequenceId = 0;
        const defaultRefreshBtnHtml = refreshBtn ? refreshBtn.innerHTML : '';

        async function fetchAlternatives(refresh = false) {
            if (!scanId) return;
            if (activeFetchController) {
                activeFetchController.abort();
            }
            activeFetchController = typeof AbortController !== 'undefined' ? new AbortController() : null;
            const seq = ++fetchSequenceId;

            if (loadingState) loadingState.classList.remove('d-none');
            if (statusBanner) statusBanner.classList.add('d-none');
            if (refreshBtn) {
                refreshBtn.disabled = true;
                refreshBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Refreshing...';
            }
            if (retryInlineBtn) retryInlineBtn.disabled = true;

            try {
                const params = buildQueryParams({ refresh });
                const fetchOpts = activeFetchController ? { signal: activeFetchController.signal } : {};
                const resp = await fetch(`/scan/${scanId}/alternatives?${params.toString()}`, fetchOpts);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const data = await resp.json();
                if (seq !== fetchSequenceId) return;
                renderRecommendationsPayload(data);
            } catch (err) {
                if (err && err.name === 'AbortError') return;
                if (seq !== fetchSequenceId) return;
                if (loadingState) loadingState.classList.add('d-none');
                if (statusBanner && statusBannerText) {
                    statusBannerText.textContent = 'Unable to load product alternatives right now. Please try again.';
                    statusBanner.classList.remove('d-none', 'alert-warning', 'alert-light');
                    statusBanner.classList.add('alert-danger');
                }
                if (retryInlineBtn) retryInlineBtn.classList.remove('d-none');
            } finally {
                if (seq === fetchSequenceId) {
                    if (loadingState) loadingState.classList.add('d-none');
                    if (refreshBtn) {
                        refreshBtn.disabled = false;
                        refreshBtn.innerHTML = defaultRefreshBtnHtml;
                    }
                    if (retryInlineBtn) retryInlineBtn.disabled = false;
                }
            }
        }

        focusPills.forEach((pill) => {
            pill.addEventListener('click', () => {
                focusPills.forEach((p) => {
                    p.classList.remove('active', 'btn-dark');
                    p.classList.add('btn-outline-secondary');
                });
                pill.classList.remove('btn-outline-secondary');
                pill.classList.add('active', 'btn-dark');
                activeFocus = pill.getAttribute('data-focus') || '';
                fetchAlternatives(false);
            });
        });

        if (categorySelect) categorySelect.addEventListener('change', () => fetchAlternatives(false));
        if (dietSelect) dietSelect.addEventListener('change', () => fetchAlternatives(false));
        allergenChecks.forEach((cb) => cb.addEventListener('change', () => fetchAlternatives(false)));
        if (refreshBtn) refreshBtn.addEventListener('click', () => fetchAlternatives(true));
        if (retryInlineBtn) retryInlineBtn.addEventListener('click', () => fetchAlternatives(true));
        if (cmpClearBtn) {
            cmpClearBtn.addEventListener('click', () => {
                if (currentPayload && (currentPayload.alternatives || []).length) {
                    selectedCompareIds = currentPayload.alternatives.slice(0, 3).map((a) => String(a.id));
                    altGrid.innerHTML = currentPayload.alternatives.map(renderAlternativeCard).join('');
                    bindCardEvents();
                    refreshComparisonTable();
                }
            });
        }

        // Hydrate immediately from cached JSON if available, or fetch asynchronously on load
        const initScript = document.getElementById('initialRecommendationsData');
        if (initScript) {
            try {
                const initData = JSON.parse(initScript.textContent || '{}');
                if (initData && initData.status === 'ready') {
                    renderRecommendationsPayload(initData);
                } else if (initData && initData.status === 'deferred_fetch') {
                    fetchAlternatives(false);
                } else if (initData && initData.status) {
                    renderRecommendationsPayload(initData);
                }
            } catch (e) {
                fetchAlternatives(false);
            }
        }
    }
});
