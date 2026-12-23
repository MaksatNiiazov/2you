(() => {
  const sidebar = document.querySelector('#app-sidebar');
  if (!sidebar) return;
  const mobile = matchMedia('(max-width: 700px)');
  const bar = document.createElement('nav');
  bar.className = 'quick-tabs';
  bar.setAttribute('aria-label', 'Быстрый доступ');
  const links = [...sidebar.querySelectorAll('a.nav-item')];
  for (const label of ['Склад', 'История кассы']) {
    const link = links.find(a => a.textContent.trim() === label);
    if (link) {
      const quickLink = link.cloneNode(true);
      quickLink.setAttribute('aria-label', label);
      if (label === 'История кассы') quickLink.querySelector('span')?.replaceChildren('История');
      bar.append(quickLink);
    }
  }
  document.body.append(bar);

  const account = document.querySelector('.topbar > .inline');
  const header = document.querySelector('.topbar');
  const lines = document.querySelector('.purchase-lines-card');
  const layout = document.querySelector('.purchase-detail-layout');
  const summary = layout?.querySelector('.purchase-side');
  function arrange() {
    if (account) {
      if (mobile.matches) sidebar.prepend(account);
      else header.append(account);
      account.classList.toggle('phone-account', mobile.matches);
    }
    if (summary && lines) {
      if (mobile.matches) lines.after(summary);
      else layout.append(summary);
    }
  }
  arrange();
  mobile.addEventListener('change', arrange);

  const viewport = window.visualViewport;
  const textField = element => element instanceof HTMLElement &&
    element.matches('input:not([type=checkbox],[type=radio],[type=button],[type=submit],[type=hidden]), textarea, select');
  function updateKeyboardState() {
    const keyboardVisible = Boolean(viewport && window.innerHeight - viewport.height > 120);
    document.body.classList.toggle('keyboard-open', mobile.matches && keyboardVisible && textField(document.activeElement));
  }
  document.addEventListener('focusin', updateKeyboardState);
  document.addEventListener('focusout', () => setTimeout(updateKeyboardState, 180));
  window.addEventListener('resize', updateKeyboardState);
  if (viewport) {
    viewport.addEventListener('resize', updateKeyboardState);
    viewport.addEventListener('scroll', updateKeyboardState);
  }

  function prepareTable(table) {
    if (!table?.tHead || table.dataset.mobileCardsReady || table.id === 'cart-table') return;
    if (!table.tBodies.length) return;
    if (table.querySelector('tbody input:not([type=hidden],[type=checkbox],[type=number]), tbody select, tbody textarea')) return;
    let wrap = table.closest('.table-wrap, .rbac-table-wrap');
    if (!wrap) {
      wrap = document.createElement('div');
      wrap.className = 'table-wrap phone-table-wrap';
      table.before(wrap);
      wrap.append(table);
    }
    wrap.classList.add('phone-cards');
    table.dataset.mobileCardsReady = 'true';
    const headers = [...table.tHead.rows[0].cells];
    const selectAll = table.tHead.querySelector('input[type=checkbox]:enabled');
    if (selectAll) {
      wrap.classList.add('with-selection');
      const label = document.createElement('label');
      label.htmlFor = selectAll.id;
      label.textContent = selectAll.getAttribute('aria-label') || 'Выбрать все';
      selectAll.after(label);
    }
    let group;
    for (const row of table.tBodies[0].rows) {
      if (row.matches('.product-group-row')) {
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'variant-toggle btn btn-secondary';
        const variants = [];
        group = variants;
        const title = row.querySelector('.product-group-title').textContent.trim();
        const expand = open => {
          toggle.setAttribute('aria-expanded', String(open));
          toggle.textContent = open ? 'Скрыть варианты ▴' : 'Показать варианты ▾';
          toggle.setAttribute('aria-label', toggle.textContent + ' — ' + title);
          variants.forEach(item => item.classList.toggle('folded', !open));
        };
        toggle.onclick = () => expand(toggle.getAttribute('aria-expanded') !== 'true');
        row.querySelector('.product-group-heading').append(toggle);
        expand(false);
      } else if (row.matches('.variant-detail-row') && group) {
        group.push(row);
        row.classList.add('folded');
      }
      for (const cell of row.cells) {
        if (cell.colSpan !== 1) continue;
        const head = headers[cell.cellIndex];
        cell.dataset.caption = head?.querySelector('input') ? 'Выбрать' : head?.textContent.trim() || '';
      }
    }
  }
  let fieldId = 0;
  function prepareField(field) {
    if (field.type === 'number' && !field.inputMode) {
      const step = field.getAttribute('step');
      field.inputMode = step === 'any' || Number(step) % 1 || Number(field.min) < 0 ? 'decimal' : 'numeric';
    }
    if (field.labels?.length || field.hasAttribute('aria-labelledby') || field.hasAttribute('aria-label')) return;
    const group = field.closest('.field');
    const label = group?.querySelector(':scope > label:not([for])');
    if (label && !label.children.length && label.textContent.trim() &&
        group.querySelectorAll('input:not([type=hidden]),textarea,select').length === 1) {
      if (!field.id) field.id = 'app-control-' + (++fieldId);
      label.htmlFor = field.id;
    }
  }
  const fieldSelector = 'input:not([type=hidden]),select,textarea';
  document.querySelector('.app main')?.querySelectorAll(fieldSelector).forEach(prepareField);
  document.querySelectorAll('.app table.table').forEach(prepareTable);
  const tableObserver = new MutationObserver(records => {
    records.forEach(record => record.addedNodes.forEach(node => {
      if (!(node instanceof Element)) return;
      if (node.matches(fieldSelector)) prepareField(node);
      node.querySelectorAll(fieldSelector).forEach(prepareField);
      if (node.matches('table.table')) prepareTable(node);
      node.querySelectorAll?.('table.table').forEach(prepareTable);
    }));
  });
  const main = document.querySelector('.app main');
  if (main) tableObserver.observe(main, {childList:true,subtree:true});
})();
