(() => {
  const dialog = document.querySelector('#scan-dialog');
  if (!dialog) return;
  const get = selector => dialog.querySelector(selector);
  const video = get('video'), status = get('[data-status]'), result = get('[data-result]');
  const start = get('[data-start]'), code = get('input');
  let target, generation = 0, timer, library;

  function loadReader() {
    if (!library) library = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = dialog.dataset.library;
      script.onload = () => resolve(window.ZXing);
      script.onerror = () => { library = null; reject(new Error('decoder')); };
      document.head.append(script);
    });
    return library;
  }
  function stop() {
    generation++;
    clearTimeout(timer);
    video.srcObject?.getTracks().forEach(track => track.stop());
    video.srcObject = null;
    video.hidden = true;
    start.hidden = false;
  }
  function line(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    result.append(node);
  }
  async function lookup(value) {
    if (!value) return;
    stop();
    const current = generation;
    if (target) {
      const field = target;
      dialog.close();
      field.value = value;
      field.dispatchEvent(new Event('input', {bubbles:true}));
      field.scrollIntoView({block:'center'});
      return;
    }
    result.replaceChildren();
    code.value = value;
    start.textContent = 'Сканировать следующий';
    status.textContent = 'Ищем товар…';
    try {
      const response = await fetch(dialog.dataset.price + '?barcode=' + encodeURIComponent(value), {cache:'no-store'});
      if (response.redirected) throw new Error('Войдите в магазин заново.');
      const data = await response.json();
      if (current !== generation) return;
      if (!response.ok) throw new Error(data.error || 'Не удалось получить цену.');
      status.textContent = '';
      line('h3', data.name);
      line('div', [data.color,data.pattern,data.size].filter(Boolean).join(' · '));
      line('strong', Number(data.price).toLocaleString('ru-RU',{maximumFractionDigits:2}) + ' ' + data.currency);
      line('div', data.stock > 0 ? 'В наличии: ' + data.stock + ' шт.' : 'Нет в наличии');
      line('small', 'Штрихкод ' + data.barcode);
      if (data.sizes.length) line('div', 'Другие размеры в наличии: ' + data.sizes.join(', '));
    } catch (error) {
      if (current === generation) status.textContent = error instanceof TypeError || error instanceof SyntaxError
        ? 'Проверьте соединение и повторите поиск.' : error.message;
    }
  }
  async function scan() {
    stop();
    const current = generation;
    code.value = '';
    result.replaceChildren();
    start.hidden = true;
    status.textContent = 'Разрешите доступ к камере или введите код вручную.';
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video:{facingMode:{ideal:'environment'},width:{ideal:1280},height:{ideal:720}},audio:false
      });
      if (current !== generation) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      video.hidden = false;
      video.srcObject = stream;
      const [z] = await Promise.all([loadReader(),video.play()]);
      if (current !== generation) return;
      const formats = ['EAN_13','EAN_8','UPC_A','CODE_128','CODE_39','ITF'].map(k => z.BarcodeFormat[k]);
      const reader = new z.BrowserMultiFormatReader(new Map([[z.DecodeHintType.POSSIBLE_FORMATS,formats]]));
      status.textContent = 'Держите штрихкод горизонтально по центру кадра.';
      let previous = '';
      function frame() {
        if (current !== generation) return;
        try {
          const value = reader.decode(video).getText();
          if (value && previous === value) return lookup(value);
          previous = value;
        } catch (e) {
          if (!(e instanceof z.NotFoundException || e instanceof z.ChecksumException || e instanceof z.FormatException)) {
            stop();
            status.textContent = 'Не удалось прочитать кадр. Повторите или введите код вручную.';
            return;
          }
        }
        timer = setTimeout(frame, 230);
      }
      frame();
    } catch (e) {
      if (current !== generation) return;
      stop();
      status.textContent = e.name === 'NotAllowedError'
        ? 'Разрешите камеру в настройках сайта или введите штрихкод.'
        : 'Сканер недоступен. Введите штрихкод вручную.';
    }
  }
  function open(field = null) {
    target = field;
    get('h2').textContent = field ? 'Сканировать товар' : 'Проверить цену';
    get('button[type=submit]').textContent = field ? 'Использовать код' : 'Проверить';
    start.textContent = 'Включить камеру';
    dialog.showModal();
    scan();
  }
  get('form').onsubmit = event => { event.preventDefault(); lookup(code.value.trim()); };
  get('[data-close]').onclick = () => dialog.close();
  start.onclick = scan;
  dialog.addEventListener('keydown', event => event.stopPropagation());
  dialog.onclose = stop;
  dialog.oncancel = stop;
  window.addEventListener('pagehide', stop);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && dialog.open && start.hidden) {
      stop();
      status.textContent = 'Камера приостановлена.';
    }
  });
  document.querySelectorAll('[data-price-scan]').forEach(button => button.onclick = () => open());
  const bar = document.querySelector('.quick-tabs');
  if (bar && dialog.dataset.price) {
    const price = document.createElement('button');
    price.type = 'button';
    price.setAttribute('aria-label','Проверить цену');
    price.innerHTML = '<svg width="22" height="21" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.7" aria-hidden="true"><path d="M3 8V3h5m8 0h5v5M3 16v5h5m8 0h5v-5M7 7v10m3-10v10m4-10v10m3-10v10"/></svg>Цена';
    price.onclick = () => open();
    bar.insertBefore(price, bar.children[2] || bar.lastElementChild);
  }
  document.querySelectorAll('#barcode-input,#shipment-barcode-input,#inventory-barcode-input').forEach(field => {
    const camera = document.createElement('button');
    camera.type = 'button';
    camera.className = 'btn btn-secondary camera-launch';
    camera.textContent = 'Сканировать камерой';
    camera.onclick = () => open(field);
    (field.closest('.purchase-search-control') || field).before(camera);
  });
})();
