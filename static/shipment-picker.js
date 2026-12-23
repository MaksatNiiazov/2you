(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const form = byId('shipment-add-form');
    if (!form) return;
    const input = byId('shipment-barcode-input');
    const results = byId('shipment-lookup-results');
    const error = byId('shipment-lookup-error');
    const selected = byId('shipment-selected');
    const variants = byId('shipment-variants');
    const productId = byId('shipment-product-id');
    const barcode = byId('shipment-chosen-barcode');
    const fields = byId('shipment-quantity');
    const qty = byId('shipment-qty-input');
    const price = byId('shipment-price-input');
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
        product = chosen = null;
        productId.value = barcode.value = '';
        selected.hidden = fields.hidden = true;
        variants.replaceChildren();
        qty.value = '1';
        if (price) price.value = '';
        report();
    }

    function selectVariant(item, button, moveFocus) {
        chosen = item;
        barcode.value = item.barcode;
        for (const option of variants.children) option.setAttribute('aria-pressed', String(option === button));
        const existing = item.incoming_qty > 0;
        qty.value = existing ? item.incoming_qty : 1;
        if (price) price.value = item.purchase_price;
        byId('shipment-add-button').textContent = existing ? 'Обновить позицию' : 'Добавить в поставку';
        byId('shipment-selection-hint').textContent = describe(item) +
            (existing ? ' · Укажите новое общее количество для этой позиции.' : '');
        report();
        fields.hidden = false;
        if (moveFocus) {
            qty.focus();
            qty.select();
        }
    }

    function openProduct(item, scannedCode = '') {
        resetChoice();
        product = item;
        productId.value = scannedCode ? '' : product.id;
        results.hidden = true;
        selected.hidden = false;
        byId('selected-product').textContent = product.name;
        for (const variant of product.variants) {
            const meta = ['ШК ' + variant.barcode_display];
            if (canViewPrices && variant.purchase_price) meta.push('Закупка ' + variant.purchase_price);
            const button = choice(describe(variant), meta.join(' · '), 'На складе ' + variant.stock);
            button.setAttribute('aria-pressed', 'false');
            if (variant.incoming_qty) {
                button.lastChild.append(text('small', 'В поставке ' + variant.incoming_qty, 'receipt-added'));
            }
            button.addEventListener('click', () => {
                productId.value = product.id;
                selectVariant(variant, button, true);
            });
            variants.append(button);
            if (variant.barcode === scannedCode) selectVariant(variant, button, false);
        }
        if (!product.variants.length) variants.append(text('p', 'В этом магазине пока нет вариантов.', 'help-text'));
        variants.scrollTop = 0;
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
        if (!productId.value) input.value = '';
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
        if (chosen) form.requestSubmit();
        else if (product) (variants.querySelector('button') || byId('open-create-variant-modal'))?.focus();
    }

    input.addEventListener('keydown', event => {
        if (event.isComposing) return;
        if (event.key === 'Enter') {
            event.preventDefault();
            submitSearch();
        } else if (event.key === 'ArrowDown') {
            event.preventDefault();
            (product ? variants : results).querySelector('button')?.focus();
        }
    });
    form.addEventListener('submit', event => {
        if (!chosen || submitting) {
            event.preventDefault();
            if (!submitting) submitSearch();
            return;
        }
        submitting = true;
    });
    window.addEventListener('pageshow', () => { submitting = false; });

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
    newProduct?.addEventListener('click', () => openModal(productModal));
    newVariant?.addEventListener('click', () => {
        if (!product) return;
        byId('create-variant-form').reset();
        byId('create-variant-product').value = product.id;
        byId('create-variant-name').textContent = product.name;
        byId('create-variant-query').value = productId.value ? input.value : product.name;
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
