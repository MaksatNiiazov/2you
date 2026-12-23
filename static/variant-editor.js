(() => {
    'use strict';
    const byId = id => document.getElementById(id);
    const dialog = byId('color-picker');
    if (!dialog) return;
    const options = dialog.querySelector('.color-options');
    const search = dialog.querySelector('input');
    const apply = dialog.querySelector('[data-color-apply]');
    const clear = dialog.querySelector('[data-color-clear]');
    const none = document.createElement('p');
    none.textContent = 'Цвет не найден';
    none.setAttribute('role', 'status');
    let activeSelect;

    function updateCount() {
        const count = options.querySelectorAll('input:checked').length;
        apply.textContent = count ? 'Готово · ' + count : 'Готово';
        clear.disabled = !count;
    }
    function filterColors() {
        const query = search.value.trim().toLowerCase().replaceAll('ё', 'е');
        for (const label of options.querySelectorAll('label')) {
            label.hidden = !label.textContent.toLowerCase().replaceAll('ё', 'е').includes(query);
        }
        none.hidden = !!options.querySelector('label:not([hidden])');
    }
    function openColors(select) {
        activeSelect = select;
        search.value = '';
        options.replaceChildren();
        for (const option of select.options) {
            const label = document.createElement('label');
            const box = document.createElement('input');
            box.type = 'checkbox';
            box.value = option.value;
            box.checked = option.selected;
            box.disabled = option.disabled;
            label.append(box, option.text);
            options.append(label);
        }
        options.append(none);
        filterColors();
        updateCount();
        dialog.showModal();
        options.scrollTop = 0;
    }
    search.addEventListener('input', filterColors);
    options.addEventListener('change', updateCount);
    clear.addEventListener('click', () => {
        options.querySelectorAll('input:checked:not(:disabled)').forEach(box => { box.checked = false; });
        updateCount();
    });
    dialog.querySelector('[data-color-cancel]').addEventListener('click', () => dialog.close());
    apply.addEventListener('click', () => {
        const values = new Set([...options.querySelectorAll('input:checked')].map(box => box.value));
        for (const option of activeSelect.options) option.selected = values.has(option.value);
        activeSelect.dispatchEvent(new Event('change', {bubbles:true}));
        dialog.close();
    });

    function enhanceColors(container) {
        if (typeof dialog.showModal !== 'function') return;
        for (const select of container.querySelectorAll('select[multiple]')) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'color-trigger';
            button.id = select.id + '-trigger';
            button.disabled = select.disabled;
            button.setAttribute('aria-haspopup', 'dialog');
            const label = select.labels[0];
            if (label) label.htmlFor = button.id;
            const refresh = () => {
                const colors = [...select.selectedOptions].map(option => option.text).join(', ');
                button.textContent = colors || 'Выбрать цвета';
                button.setAttribute('aria-label', 'Цвета · ' + (colors || 'Выбрать цвета'));
            };
            button.addEventListener('click', () => openColors(select));
            select.addEventListener('change', refresh);
            select.form?.addEventListener('reset', () => queueMicrotask(refresh));
            select.hidden = true;
            select.after(button);
            refresh();
        }
    }
    enhanceColors(document);

    function addRow(prefix) {
        const count = byId('id_' + prefix + '-TOTAL_FORMS');
        const template = byId(prefix + '-empty');
        const container = byId(prefix + '-container');
        const wrapper = document.createElement('template');
        wrapper.innerHTML = template.innerHTML.replaceAll('__prefix__', count.value);
        const row = wrapper.content.firstElementChild;
        if (prefix === 'variants') {
            const source = [...container.children].find(entry => !entry.querySelector('[name$="-DELETE"]').checked);
            if (source) {
                for (const name of ['sell_price', 'purchase_price']) {
                    const selector = 'input[name$="-' + name + '"]';
                    const field = row.querySelector(selector);
                    if (field) field.value = source.querySelector(selector).value;
                }
            }
        }
        container.append(row);
        count.value = Number(count.value) + 1;
        enhanceColors(row);
        row.scrollIntoView({block: 'nearest'});
        row.querySelector('.color-trigger, select:not([hidden])')?.focus({preventScroll:true});
    }
    byId('add-variant-row')?.addEventListener('click', () => addRow('variants'));
    byId('add-color-row')?.addEventListener('click', () => addRow('colors'));

    function locateVariant() {
        const notice = byId('missing-variant');
        if (!notice) return;
        const id = location.hash.slice(1);
        const variant = /^variant-\d+$/.test(id);
        const target = variant && byId(id);
        notice.hidden = !variant || Boolean(target);
        if (!variant) return;
        const destination = target || notice;
        destination.tabIndex = -1;
        destination.focus({preventScroll: true});
        destination.scrollIntoView({block: 'start'});
    }
    window.addEventListener('hashchange', locateVariant);
    // Resolve anchors after replacing the native four-line colour selectors.
    window.addEventListener('load', () => requestAnimationFrame(() => {
        const problem = document.querySelector('.product-editor .errorlist, .modal:not(.is-hidden) .errorlist');
        if (problem) {
            problem.setAttribute('role', 'alert');
            problem.scrollIntoView({block: 'center'});
            problem.closest('.field')?.querySelector('input,select:not([hidden]),textarea,.color-trigger')?.focus({preventScroll:true});
        } else {
            locateVariant();
        }
    }));
})();
