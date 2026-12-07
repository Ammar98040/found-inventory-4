/* رفع صور المنتجات: جدول (صورة | رقم الصنف يدوياً | تحقق فوري من البيانات) ثم حفظ صورة واحدة لكل منتج */
(function () {
    'use strict';

    var URLS = window.PRODUCT_IMAGES_URLS;
    var MAX_SIDE = 1400;
    var THUMB_SIDE = 460;
    var JPEG_QUALITY = 0.85;
    var PREPARE_CONCURRENCY = 2;
    var STORE_KEY = 'pi-manual-numbers-v1';
    var PERSIST_DELAY_MS = 300;

    var $ = function (id) { return document.getElementById(id); };
    var products = {};      // رقم موحّد -> بيانات المنتج
    var rows = [];          // صف لكل صورة
    var nextId = 1;
    var filter = 'all';
    var saving = false;
    var persistTimer = null;

    /* ---------- أدوات ---------- */
    function el(tag, props, children) {
        var node = document.createElement(tag);
        Object.keys(props || {}).forEach(function (key) {
            if (key === 'text') { node.textContent = props[key]; }
            else if (key === 'class') { node.className = props[key]; }
            else { node.setAttribute(key, props[key]); }
        });
        (children || []).forEach(function (child) { if (child) { node.appendChild(child); } });
        return node;
    }

    // نفس تطبيع الخادم: أرقام غربية، بلا مسافات، أحرف كبيرة
    function normalize(raw) {
        return String(raw === null || raw === undefined ? '' : raw)
            .replace(/[٠-٩]/g, function (d) { return '٠١٢٣٤٥٦٧٨٩'.indexOf(d); })
            .replace(/[۰-۹]/g, function (d) { return '۰۱۲۳۴۵۶۷۸۹'.indexOf(d); })
            .replace(/\s+/g, '')
            .replace(/^[#:.\-]+|[#:.\-]+$/g, '')
            .toUpperCase();
    }

    function csrfToken() {
        var input = document.querySelector('input[name=csrfmiddlewaretoken]');
        return input ? input.value : '';
    }

    function post(url, form) {
        return fetch(url, {
            method: 'POST', body: form, credentials: 'same-origin',
            headers: { 'X-CSRFToken': csrfToken(), 'X-Requested-With': 'XMLHttpRequest' }
        }).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (body) {
                return { ok: response.ok, status: response.status, body: body };
            });
        });
    }

    function runPool(list, worker, concurrency) {
        var index = 0;
        function next() {
            if (index >= list.length) { return Promise.resolve(); }
            return worker(list[index++]).then(next);
        }
        var runners = [];
        for (var i = 0; i < Math.min(concurrency, list.length); i++) { runners.push(next()); }
        return Promise.all(runners);
    }

    /* ---------- حفظ الأرقام المكتوبة محلياً (تبقى إن أُعيد فتح الصفحة بنفس الملفات) ---------- */
    function fileKey(file) { return file.name + '|' + file.size; }

    function readStore() {
        try { return JSON.parse(localStorage.getItem(STORE_KEY) || '{}'); } catch (e) { return {}; }
    }

    function persistSoon() {
        clearTimeout(persistTimer);
        persistTimer = setTimeout(function () {
            var data = readStore();
            rows.forEach(function (row) {
                if (row.saved || !row.number) { delete data[fileKey(row.file)]; }
                else { data[fileKey(row.file)] = row.number; }
            });
            try { localStorage.setItem(STORE_KEY, JSON.stringify(data)); } catch (e) { /* ignore */ }
        }, PERSIST_DELAY_MS);
    }

    /* ---------- تجهيز الصور (تصغير في المتصفح) ---------- */
    function drawScaled(bitmap, maxSide) {
        var scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
        var canvas = document.createElement('canvas');
        canvas.width = Math.round(bitmap.width * scale);
        canvas.height = Math.round(bitmap.height * scale);
        var ctx = canvas.getContext('2d');
        ctx.fillStyle = '#fff';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        return new Promise(function (resolve) { canvas.toBlob(resolve, 'image/jpeg', JPEG_QUALITY); });
    }

    function prepare(row) {
        row.preparing = true;
        var fallback = function () {
            row.blob = row.file;
            row.fullUrl = row.thumbUrl = URL.createObjectURL(row.file);
        };
        var done = function () {
            row.preparing = false;
            if (row.els.thumb) { row.els.thumb.replaceWith(makeThumb(row)); }
            refresh();
        };
        if (!window.createImageBitmap) { fallback(); done(); return Promise.resolve(); }
        return createImageBitmap(row.file).then(function (bitmap) {
            return Promise.all([drawScaled(bitmap, MAX_SIDE), drawScaled(bitmap, THUMB_SIDE)]).then(function (blobs) {
                if (bitmap.close) { bitmap.close(); }
                if (!blobs[0] || !blobs[1]) { throw new Error('canvas'); }
                row.blob = blobs[0];
                row.fullUrl = URL.createObjectURL(blobs[0]);
                row.thumbUrl = URL.createObjectURL(blobs[1]);
            });
        }).catch(fallback).then(done);
    }

    /* ---------- الصفوف ---------- */
    function makeThumb(row) {
        var node = row.thumbUrl
            ? el('img', { class: 'pi-thumb', src: row.thumbUrl, alt: 'صورة رقم ' + row.index, tabindex: '0' })
            : el('div', { class: 'pi-ph', 'aria-hidden': 'true' });
        if (row.thumbUrl) {
            var open = function () { openLightbox(row.fullUrl || row.thumbUrl); };
            node.addEventListener('click', open);
            node.addEventListener('keydown', function (e) { if (e.key === 'Enter') { open(); } });
        }
        row.els.thumb = node;
        return node;
    }

    function createRow(file, index) {
        var row = {
            id: nextId++, index: index, file: file, blob: null, thumbUrl: null, fullUrl: null,
            number: readStore()[fileKey(file)] || '', replace: false, saved: false, error: '',
            preparing: false, sig: '', els: {}
        };
        var input = el('input', {
            class: 'pi-input', type: 'text', inputmode: 'text', autocomplete: 'off',
            'aria-label': 'رقم الصنف للصورة ' + index, placeholder: 'رقم الصنف'
        });
        input.value = row.number;
        input.addEventListener('input', function () { row.number = input.value; persistSoon(); refresh(); });
        input.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); focusNext(row); } });

        var message = el('div', { class: 'pi-status muted', role: 'status' });
        var checkbox = el('input', { type: 'checkbox', 'aria-label': 'استبدال الصورة الحالية' });
        checkbox.addEventListener('change', function () { row.replace = checkbox.checked; refresh(); });
        var current = el('img', { class: 'pi-current', alt: 'الصورة الحالية' });
        var replaceWrap = el('label', { class: 'pi-replace' }, [checkbox, current, el('span', { text: 'استبدال الصورة الحالية' })]);
        replaceWrap.hidden = true;

        row.els = { input: input, message: message, checkbox: checkbox, current: current, replaceWrap: replaceWrap, thumb: null };
        row.tr = el('tr', {}, [
            el('td', { class: 'pi-idx', text: String(index) }),
            el('td', {}, [makeThumb(row)]),
            el('td', {}, [input]),
            el('td', {}, [message, replaceWrap])
        ]);
        return row;
    }

    function focusNext(row) {
        var visible = rows.filter(function (r) { return !r.tr.classList.contains('is-hidden') && !r.saved; });
        var next = visible[visible.indexOf(row) + 1];
        if (next) { next.els.input.focus(); next.tr.scrollIntoView({ block: 'center' }); }
    }

    /* ---------- التقييم والعرض ---------- */
    function evaluate(row, firstByKey) {
        if (row.saved) { return { state: 'saved', text: '✔ تم حفظ الصورة', cls: 'ok' }; }
        var key = normalize(row.number);
        if (!key) { return { state: 'todo', text: 'اكتب رقم الصنف', cls: 'muted' }; }
        var product = products[key];
        if (!product) { return { state: 'bad', text: '✖ هذا الرقم غير موجود في بياناتك', cls: 'bad' }; }
        if (firstByKey[key] !== row) {
            return { state: 'dup', product: product, cls: 'warn',
                text: '⚠ مكرر: الصورة رقم ' + firstByKey[key].index + ' لها نفس المنتج، لن تُحفظ هذه' };
        }
        var label = product.product_number + ' — ' + product.name;
        if (product.has_image && !row.replace) {
            return { state: 'exists', product: product, cls: 'warn', text: '✔ مطابق: ' + label + ' — له صورة حالية (فعّل الاستبدال لحفظها)' };
        }
        return { state: 'ok', product: product, cls: 'ok', text: '✔ مطابق: ' + label };
    }

    function firstRows() {
        var first = {};
        rows.forEach(function (row) {
            var key = normalize(row.number);
            if (!row.saved && key && products[key] && !first[key]) { first[key] = row; }
        });
        return first;
    }

    function matchesFilter(state) {
        if (filter === 'todo') { return state === 'todo'; }
        if (filter === 'bad') { return state === 'bad' || state === 'dup'; }
        if (filter === 'ok') { return state === 'ok' || state === 'exists' || state === 'saved'; }
        return true;
    }

    function paintRow(row, result) {
        var text = row.error ? '✖ ' + row.error : result.text;
        var cls = row.error ? 'bad' : result.cls;
        var sig = [result.state, text, row.replace, filter, row.preparing].join('|');
        if (sig === row.sig) { return; }
        row.sig = sig;
        row.els.message.textContent = text;
        row.els.message.className = 'pi-status ' + cls;
        var showReplace = result.product && result.product.has_image && result.state !== 'dup' && !row.saved;
        row.els.replaceWrap.hidden = !showReplace;
        if (showReplace) {
            row.els.checkbox.checked = row.replace;
            if (result.product.current_image) { row.els.current.src = result.product.current_image; }
        }
        row.els.input.className = 'pi-input' + (result.state === 'bad' ? ' bad' : (result.state === 'todo' ? '' : ' ok'));
        row.els.input.disabled = row.saved;
        row.tr.classList.toggle('is-hidden', !matchesFilter(result.state));
    }

    function refresh() {
        var firstByKey = firstRows();
        var counts = { todo: 0, bad: 0, dup: 0, exists: 0, ok: 0, saved: 0 };
        rows.forEach(function (row) {
            var result = evaluate(row, firstByKey);
            counts[result.state] += 1;
            paintRow(row, result);
        });
        renderSummary(counts);
    }

    function chip(text, cls) { return el('span', { class: 'pi-chip ' + (cls || ''), text: text }); }

    function renderSummary(counts) {
        var box = $('pi-summary');
        var chips = [chip(rows.length + ' صورة')];
        chips.push(chip('✔ جاهزة للحفظ: ' + counts.ok, 'ok'));
        if (counts.saved) { chips.push(chip('تم حفظها: ' + counts.saved, 'ok')); }
        if (counts.bad) { chips.push(chip('✖ غير مطابقة: ' + counts.bad, 'bad')); }
        if (counts.todo) { chips.push(chip('بلا رقم: ' + counts.todo)); }
        if (counts.exists) { chips.push(chip('لها صورة حالية: ' + counts.exists)); }
        if (counts.dup) { chips.push(chip('مكررة: ' + counts.dup)); }
        box.replaceChildren.apply(box, chips);

        var busy = saving || rows.some(function (r) { return r.preparing; });
        $('pi-save').disabled = busy || counts.ok === 0;
        $('pi-save-info').textContent = counts.ok + ' صورة جاهزة للحفظ';
    }

    /* ---------- إضافة الصور ---------- */
    function addFiles(fileList) {
        var files = Array.prototype.filter.call(fileList, function (file) {
            return /^image\//.test(file.type) || /\.(jpe?g|png|webp)$/i.test(file.name);
        }).sort(function (a, b) { return a.name.localeCompare(b.name, undefined, { numeric: true }); });
        if (!files.length) { return; }
        var added = files.map(function (file) { return createRow(file, rows.length + 1 + files.indexOf(file)); });
        var body = $('pi-rows');
        added.forEach(function (row) { rows.push(row); body.appendChild(row.tr); });
        $('pi-board').hidden = false;
        $('pi-result').hidden = true;
        refresh();
        runPool(added, prepare, PREPARE_CONCURRENCY);
        added[0].els.input.focus();
    }

    /* ---------- الحفظ ---------- */
    function saveOne(row, product) {
        var form = new FormData();
        form.append('product_id', product.id);
        form.append('image', row.blob || row.file, 'image.jpg');
        if (product.has_image) { form.append('replace', '1'); }
        row.error = '';
        return post(URLS.apply, form).then(function (result) {
            if (result.ok) {
                row.saved = true;
                products[normalize(product.product_number)] = result.body.product || product;
                return true;
            }
            row.error = result.status === 403
                ? 'تجاوزت الحد المسموح من الطلبات، حاول لاحقاً'
                : (result.body.error || 'فشل الحفظ');
            return false;
        }).catch(function () { row.error = 'تعذر الاتصال بالخادم'; return false; });
    }

    function saveAll() {
        var firstByKey = firstRows();
        var jobs = rows.map(function (row) { return { row: row, result: evaluate(row, firstByKey) }; })
            .filter(function (job) { return job.result.state === 'ok'; });
        if (!jobs.length) { return; }
        saving = true;
        $('pi-result').hidden = true;
        var saved = 0, failed = 0;
        refresh();

        // حفظ تسلسلي: يتجنب تعارض الكتابة في قاعدة البيانات
        runPool(jobs, function (job) {
            return saveOne(job.row, job.result.product).then(function (ok) {
                if (ok) { saved++; } else { failed++; }
                persistSoon();
                refresh();
            });
        }, 1).then(function () {
            saving = false;
            var box = $('pi-result');
            box.hidden = false;
            box.textContent = 'تم حفظ ' + saved + ' صورة' + (failed ? ' — فشل ' + failed + ' (راجع الصفوف الحمراء ثم اضغط حفظ لإعادة المحاولة)' : '') + '.';
            refresh();
        });
    }

    /* ---------- تكبير الصورة ---------- */
    function openLightbox(url) {
        $('pi-lightbox-img').src = url;
        $('pi-lightbox').hidden = false;
    }
    function closeLightbox() { $('pi-lightbox').hidden = true; }

    /* ---------- تحميل أرقام المنتجات ---------- */
    function loadProducts() {
        var state = $('pi-load-state');
        fetch(URLS.numbers, { credentials: 'same-origin' }).then(function (response) {
            if (!response.ok) { throw new Error('http ' + response.status); }
            return response.json();
        }).then(function (body) {
            products = body.products || {};
            state.textContent = 'تم تحميل ' + Object.keys(products).length + ' منتج للمطابقة';
            state.className = 'pi-status ok';
            refresh();
        }).catch(function () {
            state.textContent = 'تعذر تحميل أرقام المنتجات، أعد تحميل الصفحة';
            state.className = 'pi-status bad';
        });
    }

    /* ---------- الأحداث ---------- */
    var drop = $('pi-drop');
    ['dragenter', 'dragover'].forEach(function (name) {
        drop.addEventListener(name, function (e) { e.preventDefault(); drop.classList.add('is-over'); });
    });
    ['dragleave', 'drop'].forEach(function (name) {
        drop.addEventListener(name, function (e) { e.preventDefault(); drop.classList.remove('is-over'); });
    });
    drop.addEventListener('drop', function (e) { addFiles(e.dataTransfer.files); });
    $('pi-pick-files').addEventListener('click', function () { $('pi-files').click(); });
    $('pi-pick-folder').addEventListener('click', function () { $('pi-folder').click(); });
    ['pi-files', 'pi-folder'].forEach(function (id) {
        $(id).addEventListener('change', function (e) { addFiles(e.target.files); e.target.value = ''; });
    });
    $('pi-save').addEventListener('click', saveAll);
    $('pi-lightbox').addEventListener('click', closeLightbox);
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') { closeLightbox(); } });
    Array.prototype.forEach.call(document.querySelectorAll('.pi-filter'), function (button) {
        button.addEventListener('click', function () {
            filter = button.getAttribute('data-filter');
            Array.prototype.forEach.call(document.querySelectorAll('.pi-filter'), function (b) {
                b.classList.toggle('is-active', b === button);
            });
            rows.forEach(function (row) { row.sig = ''; });
            refresh();
        });
    });

    loadProducts();
})();
