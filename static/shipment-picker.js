(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    // Printing remains available after a shipment is confirmed.
    function syncSelection() {
        const all = byId('shipment-select-all');
        if (!all) return;
        const rows = all.form.querySelectorAll('input[name="selected"]:enabled');
        const count = [...rows].filter(box => box.checked).length;
        all.disabled = !rows.length;
        all.checked = count > 0 && count === rows.length;
        all.indeterminate = count > 0 && count < rows.length;
    }
    document.addEventListener('change', event => {
        const box = event.target;
        if (box.form?.id !== 'shipment-lines-form') return;
        if (box.id === 'shipment-select-all') {
            box.form.querySelectorAll('input[name="selected"]:enabled').forEach(row => {
                row.checked = box.checked;
            });
        } else if (box.name !== 'selected') return;
        syncSelection();
    });
    syncSelection();
    window.addEventListener('pageshow', syncSelection);

    const form = byId('shipment-add-form');
    if (!form) return;
    const input = byId('shipment-barcode-input');
    const results = byId('shipment-lookup-results');
    const error = byId('shipment-lookup-error');
    const selected = byId('shipment-selected');
    const variants = byId('shipment-variants');
    let scannedRow = null;
    const canViewPrices = form.dataset.canViewPurchase === '1';
    const plural = new Intl.PluralRules('ru');
    const variantNames = {one: 'вариант', few: 'варианта', many: 'вариантов'};
    let product = null;
    let chosen = null;
    let timer;
    let pending;
    let lookup;
    let submitting = false;

    function text(tag, value, className = '') {
        const node = document.createElement(tag);
        node.textContent = value;
        node.className = className;
        return node;
    }

    function report(message = '') {
        error.textContent = message;
        error.hidden = !message;
    }

    function describe(item) {
        return [item.color !== 'Не указан' && item.color, item.print, item.size && 'Размер ' + item.size]
            .filter(Boolean).join(' · ') || 'Без параметров';
    }

    function choice(label, detail, count) {
        const button = document.createElement('button');
        button.type = 'button';
        const main = document.createElement('span');
        main.append(text('strong', label), text('small', detail));
        button.append(main, text('span', count, 'receipt-stock'));
        return button;
    }

    function resetChoice() {
        product = chosen = scannedRow = null;
        selected.hidden = true;
        variants.replaceChildren();
        report();
    }

    function setRowState(row, item) {
        const added = item.incoming_qty > 0;
        const action = row.querySelector('button');
        row.querySelector('.receipt-added').textContent = added ? 'В поставке ' + item.incoming_qty : '';
        action.textContent = added ? 'Обновить' : 'Добавить';
        action.classList.toggle('btn-secondary', added);
        action.setAttribute('aria-label', action.textContent + ' · ' + describe(item));
        action.title = added ? 'Сохранить новое общее количество и цену' : 'Добавить в поставку';
        row.elements.qty.setAttribute('aria-label', (added ? 'Всего в поставке' : 'Количество') + ' · ' + describe(item));
    }

    function createRow(item) {
        const row = byId('shipment-variant-row').content.firstElementChild.cloneNode(true);
        const controls = row.elements;
        const label = describe(item);
        row.setAttribute('aria-label', label);
        row.querySelector('strong').append(variantSummary(item));
        const meta = ['ШК ' + item.barcode_display];
        if (controls.purchase_price) {
            controls.purchase_price.value = item.purchase_price;
            controls.purchase_price.setAttribute('aria-label', 'Цена закупки · ' + label);
        } else if (canViewPrices && item.purchase_price) {
            meta.push('Закупка ' + item.purchase_price);
        }
        row.querySelector('small').textContent = meta.join(' · ');
        row.querySelector('.receipt-stock span').textContent = 'На складе ' + item.stock;
        controls.barcode.value = item.barcode;
        controls.product_id.value = product.id;
        controls.q.value = input.value;
        controls.qty.value = item.incoming_qty || 1;
        setRowState(row, item);
        row.addEventListener('focusin', () => { chosen = item; });
        row.addEventListener('input', () => row.classList.remove('is-saved'));
        row.addEventListener('submit', event => {
            event.preventDefault();
            saveLine(row, item);
        });
        return row;
    }

    function openProduct(item, scannedCode = '') {
        resetChoice();
        product = item;
        results.hidden = true;
        selected.hidden = false;
        byId('selected-product').textContent = item.name;
        for (const variant of item.variants) {
            const row = createRow(variant);
            variants.append(row);
            if (variant.barcode === scannedCode) {
                scannedRow = {row, item:variant};
                chosen = variant;
                row.classList.add('is-scanned');
            }
        }
        if (!item.variants.length) variants.append(text('p', 'В этом магазине пока нет вариантов.', 'help-text'));
        variants.scrollTop = scannedRow ? scannedRow.row.offsetTop : 0;
    }

    // Keep label selections and other unsaved line edits while refreshing totals.
    function updateDocument(page) {
        const current = document.querySelector('.purchase-lines-card');
        const next = page.querySelector('.purchase-lines-card');
        const summary = page.querySelector('.purchase-control-card');
        if (!next || !summary) throw new Error('Missing receipt');
        const selectedCodes = new Set([...current.querySelectorAll('[name=selected]:checked')].map(box => box.value));
        for (const box of next.querySelectorAll('[name=selected]')) box.checked = selectedCodes.has(box.value);
        for (const field of current.querySelectorAll('input.table-input')) {
            if (field.value === field.defaultValue) continue;
            const replacement = next.querySelector('input[form="' + field.getAttribute('form') + '"][name="' + field.name + '"]');
            if (replacement?.defaultValue === field.defaultValue) replacement.value = field.value;
        }
        current.replaceWith(next);
        syncSelection();
        document.querySelector('.purchase-control-card').replaceWith(summary);
    }

    async function saveLine(row, item, scanner = false) {
        if (submitting || !row.reportValidity()) return;
        submitting = true;
        const body = new FormData(row);
        const warning = row.querySelector('.receipt-line-error');
        const action = row.querySelector('button');
        warning.hidden = true;
        action.textContent = 'Сохраняю…';
        row.setAttribute('aria-busy', 'true');
        const locked = [...variants.querySelectorAll('button'), ...row.querySelectorAll('input[type=number]'),
            ...form.querySelectorAll('.receipt-product-heading button:enabled, .camera-launch:enabled'), input,
            ...document.querySelectorAll('.purchase-confirm-button:enabled, .shipment-row-actions button:enabled')];
        locked.forEach(control => { control.disabled = true; });
        try {
            const response = await fetch(row.action, {
                method: 'POST', body, headers: {'X-Shipment-Refresh': 'lines'},
            });
            if (!response.ok) throw new Error('Save failed');
            const page = new DOMParser().parseFromString(await response.text(), 'text/html');
            const problem = page.querySelector('.message.error');
            if (problem) {
                warning.textContent = problem.textContent.trim();
                warning.hidden = false;
                return;
            }
            const updated = JSON.parse(page.getElementById('shipment-initial-product').textContent);
            const saved = updated.variants.find(value => value.id === item.id);
            if (!saved?.incoming_qty) throw new Error('Line not found');
            updateDocument(page);
            Object.assign(item, saved);
            row.elements.qty.value = saved.incoming_qty;
            if (row.elements.purchase_price) row.elements.purchase_price.value = saved.purchase_price;
            if (scanner) {
                history.replaceState(null, '', location.pathname);
                input.value = '';
                changeQuery();
            } else {
                history.replaceState(null, '', response.url);
                row.classList.add('is-saved');
            }
        } catch (err) {
            warning.textContent = 'Не удалось проверить сохранение. Обновите страницу и проверьте список поставки.';
            warning.hidden = false;
        } finally {
            submitting = false;
            locked.forEach(control => { control.disabled = false; });
            row.removeAttribute('aria-busy');
            setRowState(row, item);
            if (scanner) input.focus();
        }
    }

    function displayMatches(data) {
        results.replaceChildren();
        if (data.barcode) {
            openProduct(data.results[0], data.barcode);
            return;
        }
        results.hidden = false;
        if (!data.results.length) {
            results.append(text('p', 'Товар не найден. Проверьте название или штрихкод.', 'help-text'));
        }
        for (const item of data.results) {
            const count = item.variants.length;
            const button = choice(item.name, count + ' ' + variantNames[plural.select(count)], 'На складе ' + item.stock);
            button.append(text('span', '›', 'receipt-chevron'));
            button.addEventListener('click', () => openProduct(item));
            results.append(button);
        }
        if (data.results.length === 20) results.append(text('p', 'Уточните название для более точного поиска.', 'help-text'));
        results.scrollTop = 0;
    }

    function search() {
        clearTimeout(timer);
        if (lookup) return lookup;
        const query = input.value.trim();
        if (!query) return Promise.resolve(null);
        const controller = new AbortController();
        pending = controller;
        lookup = fetch(input.dataset.lookupUrl + '?q=' + encodeURIComponent(query), {signal: controller.signal})
            .then(response => {
                if (!response.ok) throw new Error('Lookup failed');
                return response.json();
            })
            .then(data => {
                if (pending !== controller) return null;
                displayMatches(data);
                return data;
            })
            .catch(() => {
                if (pending === controller) {
                    lookup = null;
                    results.hidden = true;
                    report('Не удалось выполнить поиск. Нажмите Enter, чтобы повторить.');
                }
                return null;
            });
        return lookup;
    }

    function changeQuery() {
        clearTimeout(timer);
        pending?.abort();
        pending = lookup = null;
        resetChoice();
        results.hidden = !input.value.trim();
        results.replaceChildren();
        if (!results.hidden) {
            results.append(text('p', 'Ищем товар…', 'help-text'));
            timer = setTimeout(search, 180);
        }
    }

    input.addEventListener('input', changeQuery);
    byId('clear-selected-item').addEventListener('click', () => {
        if (scannedRow) input.value = '';
        changeQuery();
        input.focus();
        input.select();
    });

    async function submitSearch() {
        if (submitting) return;
        if (!product) {
            const data = await search();
            if (!data || submitting) return;
            if (!data.barcode) {
                if (data.results.length === 1) openProduct(data.results[0]);
                else results.querySelector('button')?.focus();
            }
        }
        if (scannedRow) saveLine(scannedRow.row, scannedRow.item, true);
        else if (product) (variants.querySelector('input[name=qty]') || byId('open-create-variant-modal'))?.focus();
    }

    input.addEventListener('keydown', event => {
        if (event.isComposing) return;
        if (event.key === 'Enter') {
            event.preventDefault();
            submitSearch();
        } else if (event.key === 'ArrowDown') {
            event.preventDefault();
            (product ? variants.querySelector('input[name=qty]') : results.querySelector('button'))?.focus();
        }
    });
    const variantModal = byId('shipment-create-variant-modal');
    const productModal = byId('shipment-create-product-modal');
    const newVariant = byId('open-create-variant-modal');
    const newProduct = byId('open-create-product-modal');
    function openModal(modal) {
        modal.classList.remove('is-hidden');
        modal.setAttribute('aria-hidden', 'false');
        modal.querySelector('form .color-trigger, form input:not([type=hidden]), form select:not([disabled],[hidden])')?.focus();
    }
    function closeModal(modal) {
        modal.classList.add('is-hidden');
        modal.setAttribute('aria-hidden', 'true');
        (modal === variantModal ? newVariant : newProduct)?.focus();
    }
    for (const modal of [variantModal, productModal].filter(Boolean)) {
        modal.querySelectorAll('[data-modal-close]').forEach(button =>
            button.addEventListener('click', () => closeModal(modal)));
        modal.addEventListener('keydown', event => {
            if (event.key === 'Escape') closeModal(modal);
            if (event.key !== 'Tab') return;
            const controls = [...modal.querySelectorAll('input,button,select,textarea,a[href]')]
                .filter(control => !control.disabled && control.getClientRects().length);
            const first = controls[0], last = controls.at(-1);
            if (event.shiftKey && event.target === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && event.target === last) {
                event.preventDefault();
                first.focus();
            }
        });
    }
    newProduct?.addEventListener('click', () => {
        const name = productModal.querySelector('[name="product-name"]');
        if (name && !name.value && !scannedRow) name.value = input.value.trim();
        openModal(productModal);
    });
    newVariant?.addEventListener('click', () => {
        if (!product) return;
        byId('create-variant-form').reset();
        byId('create-variant-product').value = product.id;
        byId('create-variant-name').textContent = product.name;
        byId('create-variant-query').value = scannedRow ? product.name : input.value;
        const commonPrice = field => {
            if (chosen) return chosen[field];
            const prices = new Set(product.variants.map(item => item[field]));
            return prices.size === 1 ? product.variants[0][field] : '';
        };
        byId('create-variant-sell-price').value = commonPrice('sell_price');
        const purchase = byId('create-variant-purchase-price');
        if (purchase) purchase.value = commonPrice('purchase_price');
        openModal(variantModal);
    });

    const initial = byId('shipment-initial-product');
    if (initial) {
        openProduct(JSON.parse(initial.textContent));
        if (matchMedia('(pointer: fine)').matches) input.select();
    }
})();
