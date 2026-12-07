/* رفع صور المنتجات جماعياً وربطها برقم الصنف (قراءة بالذكاء الاصطناعي + مراجعة يدوية) */
(function () {
    'use strict';

    var URLS = window.PRODUCT_IMAGES_URLS;
    var ANALYZE_CONCURRENCY = 3;
    var APPLY_CONCURRENCY = 1; // حفظ تسلسلي: يتجنب تعارض الكتابة في قاعدة البيانات
    var MAX_SIDE = 1400;
    var THUMB_SIDE = 200;
    var JPEG_QUALITY = 0.85;

    var $ = function (id) { return document.getElementById(id); };
    var items = [];          // كل صورة مرفوعة
    var groupState = {};     // productId -> { selectedItemId, approved }
    var nextId = 1;
    var renderQueued = false;
    var applying = false;

    function csrfToken() {
        var input = document.querySelector('input[name=csrfmiddlewaretoken]');
        return input ? input.value : '';
    }

    function el(tag, props, children) {
        var node = document.createElement(tag);
        Object.keys(props || {}).forEach(function (key) {
            if (key === 'text') { node.textContent = props[key]; }
            else if (key === 'class') { node.className = props[key]; }
            else if (key.indexOf('on') === 0) { node.addEventListener(key.slice(2), props[key]); }
            else { node.setAttribute(key, props[key]); }
        });
        (children || []).forEach(function (child) { if (child) { node.appendChild(child); } });
        return node;
    }

    /* ---------- تصغير الصورة في المتصفح قبل الإرسال ---------- */
    function drawScaled(bitmap, maxSide) {
        var scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
        var canvas = document.createElement('canvas');
        canvas.width = Math.round(bitmap.width * scale);
        canvas.height = Math.round(bitmap.height * scale);
        var ctx = canvas.getContext('2d');
        ctx.fillStyle = '#fff';               // الشفافية تصبح بيضاء لا سوداء
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        return new Promise(function (resolve) { canvas.toBlob(resolve, 'image/jpeg', JPEG_QUALITY); });
    }

    // يرجع { blob: الصورة المصغرة للإرسال, thumb: رابط صورة صغيرة للعرض }
    function prepare(file) {
        if (!window.createImageBitmap) { return Promise.resolve({ blob: file, thumb: URL.createObjectURL(file) }); }
        return createImageBitmap(file).then(function (bitmap) {
            return Promise.all([drawScaled(bitmap, MAX_SIDE), drawScaled(bitmap, THUMB_SIDE)]).then(function (blobs) {
                if (bitmap.close) { bitmap.close(); }
                return {
                    blob: blobs[0] || file,
                    thumb: blobs[1] ? URL.createObjectURL(blobs[1]) : URL.createObjectURL(file)
                };
            });
        }).catch(function () { return { blob: file, thumb: URL.createObjectURL(file) }; });
    }

    function thumbImage(item, alt) {
        return item.thumb ? el('img', { src: item.thumb, alt: alt }) : el('div', { class: 'pi-ph', 'aria-hidden': 'true' });
    }

    function failureMessage(result) {
        if (result.status === 403 || result.status === 429) {
            return 'تجاوزت الحد المسموح من الطلبات، انتظر قليلاً ثم أعد المحاولة';
        }
        return result.body.error || ('خطأ ' + result.status);
    }

    function post(url, form) {
        return fetch(url, {
            method: 'POST',
            body: form,
            credentials: 'same-origin',
            headers: { 'X-CSRFToken': csrfToken(), 'X-Requested-With': 'XMLHttpRequest' }
        }).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (body) {
                return { ok: response.ok, status: response.status, body: body };
            });
        });
    }

    /* ---------- تحليل الصور ---------- */
    function analyze(item) {
        item.status = 'reading';
        item.error = '';
        scheduleRender();
        return prepare(item.file).then(function (prepared) {
            item.blob = prepared.blob;
            if (!item.thumb) { item.thumb = prepared.thumb; }
            var form = new FormData();
            form.append('image', prepared.blob, 'image.jpg');
            return post(URLS.analyze, form);
        }).then(function (result) {
            if (result.ok) {
                item.number = result.body.number || '';
                item.confidence = result.body.confidence || 0;
                item.product = result.body.product || null;
                item.status = 'done';
            } else {
                item.status = 'error';
                item.error = failureMessage(result);
            }
        }).catch(function () {
            item.status = 'error';
            item.error = 'تعذر الاتصال بالخادم';
        }).then(function () { scheduleRender(); });
    }

    function runPool(list, worker, concurrency) {
        var index = 0;
        function next() {
            if (index >= list.length) { return Promise.resolve(); }
            var current = list[index++];
            return worker(current).then(next);
        }
        var runners = [];
        for (var i = 0; i < Math.min(concurrency, list.length); i++) { runners.push(next()); }
        return Promise.all(runners);
    }

    function addFiles(fileList) {
        var added = Array.prototype.filter.call(fileList, function (file) {
            return /^image\//.test(file.type) || /\.(jpe?g|png|webp)$/i.test(file.name);
        }).map(function (file) {
            return {
                id: nextId++, file: file, blob: null, thumb: null, manualText: null, manualError: '',
                number: '', confidence: 0, product: null, status: 'pending', error: ''
            };
        });
        if (!added.length) { return; }
        items = items.concat(added);
        $('pi-progress').hidden = false;
        $('pi-summary').hidden = true;
        scheduleRender();
        runPool(added, analyze, ANALYZE_CONCURRENCY);
    }

    /* ---------- التجميع حسب المنتج ---------- */
    function buildGroups() {
        var groups = {};
        items.forEach(function (item) {
            if (item.status !== 'done' || !item.product) { return; }
            var id = item.product.id;
            if (!groups[id]) { groups[id] = { product: item.product, items: [] }; }
            groups[id].items.push(item);
        });
        Object.keys(groups).forEach(function (id) {
            var group = groups[id];
            group.items.sort(function (a, b) { return b.confidence - a.confidence; });
            var state = groupState[id];
            if (!state) {
                state = groupState[id] = {
                    selectedItemId: group.items[0].id,
                    approved: !group.product.has_image,
                    appliedItemId: null,
                    error: ''
                };
            } else if (!group.items.some(function (i) { return i.id === state.selectedItemId; })) {
                state.selectedItemId = group.items[0].id;   // نحافظ على بقية الحالة (الموافقة/الحفظ)
            }
            state.applied = state.appliedItemId !== null && state.appliedItemId === state.selectedItemId;
            // بعد حفظ صورة لهذا المنتج تصبح أي صورة جديدة «استبدالاً»
            group.product = Object.assign({}, group.product, {
                has_image: group.product.has_image || state.appliedItemId !== null
            });
            group.state = state;
        });
        return groups;
    }

    /* ---------- العرض ---------- */
    function scheduleRender() {
        if (renderQueued) { return; }
        renderQueued = true;
        requestAnimationFrame(function () { renderQueued = false; render(); });
    }

    function render() {
        // نحفظ موضع المؤشر في حقل الكتابة اليدوي لأن إعادة الرسم تستبدل العناصر
        var active = document.activeElement;
        var focusId = active && /^man-/.test(active.id || '') ? active.id : null;
        var selStart = focusId ? active.selectionStart : null;
        renderAll();
        if (focusId) {
            var again = document.getElementById(focusId);
            if (again) { again.focus(); try { again.setSelectionRange(selStart, selStart); } catch (e) { /* ignore */ } }
        }
    }

    function renderAll() {
        var groups = buildGroups();
        var groupList = Object.keys(groups).map(function (id) { return groups[id]; });
        var unmatched = items.filter(function (i) {
            return i.status === 'error' || (i.status === 'done' && !i.product);
        });

        var finished = items.filter(function (i) { return i.status === 'done' || i.status === 'error'; }).length;
        var percent = items.length ? Math.round(finished * 100 / items.length) : 0;
        $('pi-bar-fill').style.width = percent + '%';
        $('pi-status').textContent = finished < items.length
            ? 'جارٍ قراءة الصور: ' + finished + ' من ' + items.length
            : 'اكتملت القراءة: ' + items.length + ' صورة — ' + groupList.length + ' منتج مطابق، ' + unmatched.length + ' تحتاج مراجعة';

        var matchedBox = $('pi-matched');
        matchedBox.replaceChildren.apply(matchedBox, groupList.map(renderGroup));
        $('pi-matched-sec').hidden = !groupList.length;
        $('pi-matched-count').textContent = groupList.length;

        var unmatchedBox = $('pi-unmatched');
        unmatchedBox.replaceChildren.apply(unmatchedBox, unmatched.map(renderUnmatched));
        $('pi-unmatched-sec').hidden = !unmatched.length;
        $('pi-unmatched-count').textContent = unmatched.length;

        var approvedCount = groupList.filter(function (g) { return g.state.approved && !g.state.applied; }).length;
        $('pi-actions').hidden = !groupList.length;
        $('pi-apply').disabled = applying || approvedCount === 0 || finished < items.length;
        $('pi-apply-info').textContent = approvedCount + ' منتج جاهز للحفظ';
    }

    function renderGroup(group) {
        var state = group.state;
        var product = group.product;
        var thumbs = group.items.map(function (item) {
            var radio = el('input', { type: 'radio', name: 'pick-' + product.id, 'aria-label': 'اختيار هذه الصورة' });
            radio.checked = item.id === state.selectedItemId;
            radio.addEventListener('change', function () {
                state.selectedItemId = item.id;
                state.approved = true;
                state.error = '';
                scheduleRender();
            });
            return el('label', { class: 'pi-thumb' }, [
                radio,
                thumbImage(item, 'صورة المنتج ' + product.product_number),
                el('small', { text: Math.round(item.confidence * 100) + '%' })
            ]);
        });

        var card = el('div', { class: 'pi-card' + (state.applied ? ' is-done' : (state.approved ? '' : ' is-skipped')) }, [
            el('div', { class: 'pi-head' }, [
                el('span', { class: 'pi-num', text: product.product_number }),
                el('span', { class: 'pi-name', text: product.name })
            ]),
            el('div', { class: 'pi-thumbs' }, thumbs)
        ]);

        if (product.has_image && !state.applied) {
            var current = product.current_image
                ? el('img', { src: product.current_image, alt: 'الصورة الحالية' }) : null;
            card.appendChild(el('div', { class: 'pi-current' }, [current, el('span', { text: 'للمنتج صورة حالية' })]));
        }

        if (state.applied) {
            card.appendChild(el('div', { class: 'pi-opt', text: '✔ تم الحفظ' }));
        } else {
            var checkbox = el('input', { type: 'checkbox', id: 'ap-' + product.id });
            checkbox.checked = state.approved;
            checkbox.addEventListener('change', function () { state.approved = checkbox.checked; scheduleRender(); });
            var label = product.has_image ? 'استبدال الصورة الحالية' : 'حفظ هذه الصورة';
            card.appendChild(el('label', { class: 'pi-opt', for: 'ap-' + product.id }, [checkbox, el('span', { text: label })]));
        }
        if (state.error) { card.appendChild(el('div', { class: 'pi-err', text: state.error })); }
        return card;
    }

    function renderUnmatched(item) {
        var message;
        if (item.status === 'error') { message = item.error; }
        else if (item.number) { message = 'الرقم المقروء «' + item.number + '» غير موجود في المنتجات'; }
        else { message = 'لم يُقرأ رقم الصنف من الصورة'; }

        var input = el('input', {
            type: 'text', id: 'man-' + item.id, placeholder: 'اكتب رقم الصنف', 'aria-label': 'رقم الصنف'
        });
        input.value = item.manualText !== null ? item.manualText : item.number;
        input.addEventListener('input', function () { item.manualText = input.value; });
        var error = el('div', { class: 'pi-err', text: item.manualError || message });
        var search = el('button', { type: 'button', class: 'pi-btn', text: 'ربط' });
        search.addEventListener('click', function () { manualLink(item, input.value, error); });
        input.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') { manualLink(item, input.value, error); }
        });

        var children = [
            el('div', { class: 'pi-thumbs' }, [el('div', { class: 'pi-thumb' }, [thumbImage(item, 'صورة غير مربوطة')])]),
            error,
            el('div', { class: 'pi-manual' }, [input, search])
        ];
        if (item.status === 'error') {
            children.push(el('button', {
                type: 'button', class: 'pi-btn is-secondary', text: 'إعادة المحاولة', style: 'margin-top:8px',
                onclick: function () { analyze(item); }
            }));
        }
        return el('div', { class: 'pi-card' }, children);
    }

    function manualLink(item, number, errorBox) {
        var value = number.trim();
        var fail = function (text) { item.manualError = text; errorBox.textContent = text; };
        if (!value) { fail('اكتب رقم الصنف أولاً'); return; }
        fetch(URLS.lookup + '?number=' + encodeURIComponent(value), { credentials: 'same-origin' })
            .then(function (response) {
                if (!response.ok) { throw new Error('http ' + response.status); }
                return response.json();
            })
            .then(function (body) {
                if (!body.product) { fail('لا يوجد منتج بهذا الرقم'); return; }
                item.product = body.product;
                item.number = body.product.product_number;
                item.confidence = 1;
                item.status = 'done';
                item.manualError = '';
                scheduleRender();
            })
            .catch(function () { fail('تعذر البحث الآن، حاول لاحقاً'); });
    }

    /* ---------- الاعتماد والحفظ ---------- */
    function applyApproved() {
        var groups = buildGroups();
        var jobs = Object.keys(groups).map(function (id) { return groups[id]; })
            .filter(function (g) { return g.state.approved && !g.state.applied; });
        if (!jobs.length) { return; }
        $('pi-summary').hidden = true;

        applying = true;
        var saved = 0, failed = 0;
        scheduleRender();

        runPool(jobs, function (group) {
            var item = group.items.filter(function (i) { return i.id === group.state.selectedItemId; })[0];
            var form = new FormData();
            form.append('product_id', group.product.id);
            form.append('image', item.blob || item.file, 'image.jpg');
            if (group.product.has_image) { form.append('replace', '1'); }
            group.state.error = '';
            return post(URLS.apply, form).then(function (result) {
                if (result.ok) { group.state.appliedItemId = item.id; saved++; }
                else { group.state.error = failureMessage(result); failed++; }
            }).catch(function () {
                group.state.error = 'تعذر الاتصال بالخادم'; failed++;
            }).then(scheduleRender);
        }, APPLY_CONCURRENCY).then(function () {
            applying = false;
            var summary = $('pi-summary');
            summary.hidden = false;
            summary.textContent = 'تم حفظ ' + saved + ' صورة' + (failed ? ' — فشل ' + failed + ' (راجع البطاقات المعلّمة)' : '') + '.';
            scheduleRender();
        });
    }

    /* ---------- الأحداث ---------- */
    var drop = $('pi-drop');
    drop.addEventListener('click', function () { $('pi-files').click(); });
    drop.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); $('pi-files').click(); }
    });
    ['dragenter', 'dragover'].forEach(function (name) {
        drop.addEventListener(name, function (event) { event.preventDefault(); drop.classList.add('is-over'); });
    });
    ['dragleave', 'drop'].forEach(function (name) {
        drop.addEventListener(name, function (event) { event.preventDefault(); drop.classList.remove('is-over'); });
    });
    drop.addEventListener('drop', function (event) { addFiles(event.dataTransfer.files); });
    $('pi-pick-files').addEventListener('click', function () { $('pi-files').click(); });
    $('pi-pick-folder').addEventListener('click', function () { $('pi-folder').click(); });
    ['pi-files', 'pi-folder'].forEach(function (id) {
        $(id).addEventListener('change', function (event) { addFiles(event.target.files); event.target.value = ''; });
    });
    $('pi-apply').addEventListener('click', applyApproved);
})();
