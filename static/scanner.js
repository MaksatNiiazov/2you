(() => {
  const dialog = document.querySelector('#scan-dialog');
  if (!dialog) return;
  const get = selector => dialog.querySelector(selector);
  const video = get('video'), status = get('[data-status]'), result = get('[data-result]');
  const start = get('[data-start]'), code = get('input');
  // Keep the scanner available when a phone turns sideways.
  const mobile = window.matchMedia(
    '(max-width: 700px), (orientation: landscape) and (max-height: 700px) and (pointer: coarse) and (hover: none)'
  );
  const searchHint = 'Введите название товара, чтобы увидеть его варианты и цены.';
  let target, generation = 0, timer, searchTimer, library;

  function cameraAllowed(field) {
    return mobile.matches || field?.id === 'shipment-barcode-input' || field?.id === 'inventory-barcode-input';
  }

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
    start.hidden = !cameraAllowed(target);
  }
  function renderProducts(products) {
    result.replaceChildren();
    if (!products.length) {
      status.textContent = 'Товары не найдены.';
      return;
    }
    status.textContent = '';
    for (const product of products) {
      const card = document.createElement('section');
      card.className = 'price-product-result';
      const heading = document.createElement('header');
      const name = document.createElement('h3');
      name.textContent = product.name;
      const count = document.createElement('span');
      count.className = 'badge';
      const remainder = product.variant_count % 100;
      const lastDigit = product.variant_count % 10;
      const variantWord = remainder > 10 && remainder < 15 ? 'вариантов'
        : lastDigit === 1 ? 'вариант' : lastDigit > 1 && lastDigit < 5 ? 'варианта' : 'вариантов';
      count.textContent = `${product.variant_count} ${variantWord}`;
      heading.append(name, count);
      card.append(heading);
      for (const variant of product.variants) {
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'price-variant-result';
        const details = [variant.color, variant.pattern, variant.size].filter(Boolean).join(' · ');
        const description = document.createElement('span');
        description.textContent = details || 'Без дополнительных характеристик';
        const price = document.createElement('strong');
        price.textContent = Number(variant.price).toLocaleString('ru-RU', {maximumFractionDigits: 2}) + ' ' + dialog.dataset.currency;
        const stock = document.createElement('span');
        stock.className = variant.stock > 0 ? 'price-stock' : 'price-stock is-empty';
        stock.textContent = variant.stock > 0 ? `Остаток: ${variant.stock} шт.` : 'Нет в наличии';
        row.append(description, price, stock);
        row.addEventListener('click', () => lookup(variant.barcode));
        card.append(row);
      }
      result.append(card);
    }
  }
  function renderScannedProduct(product) {
    result.replaceChildren();
    const variants = product.variants?.length ? product.variants : [product];
    const card = document.createElement('section');
    card.className = 'price-product-result';
    const heading = document.createElement('header');
    const name = document.createElement('h3');
    name.textContent = product.name;
    const count = document.createElement('span');
    count.className = 'badge';
    const remainder = variants.length % 100;
    const lastDigit = variants.length % 10;
    const variantWord = remainder > 10 && remainder < 15 ? 'вариантов'
      : lastDigit === 1 ? 'вариант' : lastDigit > 1 && lastDigit < 5 ? 'варианта' : 'вариантов';
    count.textContent = `${variants.length} ${variantWord}`;
    heading.append(name, count);
    card.append(heading);

    const label = document.createElement('p');
    label.className = 'price-variants-label';
    label.textContent = 'Отсканированный вариант и другие варианты товара:';
    card.append(label);
    for (const variant of variants) {
      const selected = variant.barcode === product.barcode;
      const row = document.createElement(selected ? 'div' : 'button');
      if (!selected) row.type = 'button';
      row.className = 'price-variant-result' + (selected ? ' is-selected' : '');
      const details = [variant.color, variant.pattern, variant.size].filter(Boolean).join(' · ');
      const description = document.createElement('span');
      description.textContent = details || 'Без дополнительных характеристик';
      const price = document.createElement('strong');
      price.textContent = Number(variant.price).toLocaleString('ru-RU', {maximumFractionDigits:2}) + ' ' + dialog.dataset.currency;
      const stock = document.createElement('span');
      stock.className = variant.stock > 0 ? 'price-stock' : 'price-stock is-empty';
      stock.textContent = variant.stock > 0 ? `Остаток: ${variant.stock} шт.` : 'Нет в наличии';
      row.append(description, price, stock);
      if (selected) {
        const marker = document.createElement('span');
        marker.className = 'price-variant-current';
        marker.textContent = 'Отсканирован';
        row.append(marker);
      } else {
        row.addEventListener('click', () => lookup(variant.barcode));
      }
      card.append(row);
    }
    result.append(card);
  }
  async function searchProducts(value) {
    const query = value.trim();
    if (!query || target) return;
    const current = generation;
    status.textContent = 'Ищем товары и варианты…';
    try {
      const response = await fetch(dialog.dataset.price + '?q=' + encodeURIComponent(query), {cache:'no-store'});
      if (response.redirected) throw new Error('Войдите в магазин заново.');
      const data = await response.json();
      if (current !== generation || code.value.trim() !== query) return;
      if (!response.ok) throw new Error(data.error || 'Не удалось найти товар.');
      renderProducts(data.products || []);
    } catch (error) {
      if (current === generation) status.textContent = error instanceof TypeError || error instanceof SyntaxError
        ? 'Проверьте соединение и повторите поиск.' : error.message;
    }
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
      renderScannedProduct(data);
    } catch (error) {
      if (current === generation) status.textContent = error instanceof TypeError || error instanceof SyntaxError
        ? 'Проверьте соединение и повторите поиск.' : error.message;
    }
  }
  async function createFrameReader() {
    let detector = null;
    if (typeof window.BarcodeDetector === 'function') {
      try {
        const supported = await window.BarcodeDetector.getSupportedFormats();
        const formats = ['ean_13','ean_8','upc_a','code_128','code_39','itf']
          .filter(format => supported.includes(format));
        if (formats.length) detector = new window.BarcodeDetector({formats});
      } catch (_) {}
    }

    let fallback = null;
    async function getFallback() {
      if (!fallback) fallback = createZxingFrameReader(await loadReader());
      return fallback;
    }
    if (detector) {
      return async (canvas, attempt) => {
        try {
          const found = await detector.detect(canvas);
          if (found.length) return found[0].rawValue;
          return '';
        } catch (_) {
          detector = null;
          return (await getFallback())(canvas, attempt);
        }
      };
    }
    return getFallback();
  }

  function createZxingFrameReader(z) {
    const reader = new z.MultiFormatReader();
    const formats = ['EAN_13','EAN_8','UPC_A','CODE_128','CODE_39','ITF'].map(k => z.BarcodeFormat[k]);
    reader.setHints(new Map([[z.DecodeHintType.POSSIBLE_FORMATS, formats]]));
    function decode(bytes, width, height, binarizer = z.GlobalHistogramBinarizer) {
      const source = new z.RGBLuminanceSource(bytes, width, height);
      try {
        return reader.decodeWithState(new z.BinaryBitmap(new binarizer(source))).getText();
      } catch (e) {
        if (e instanceof z.NotFoundException || e instanceof z.ChecksumException || e instanceof z.FormatException) return '';
        throw e;
      } finally {
        reader.reset();
      }
    }
    return (canvas, attempt) => {
      const {data, width, height} = canvas.getContext('2d', {willReadFrequently:true})
        .getImageData(0, 0, canvas.width, canvas.height);
      // Alternate orientation without relying on device rotation or screen lock.
      const rotate = attempt % 2;
      const w = rotate ? height : width, h = rotate ? width : height;
      const pixels = new Uint8ClampedArray(w*h);
      for (let y=0, i=0; y<height; y++) {
        for (let x=0; x<width; x++, i+=4) {
          const offset = rotate ? x*w + height-1-y : y*w+x;
          pixels[offset] = (data[i]*77 + data[i+1]*150 + data[i+2]*29) >> 8;
        }
      }
      const raw = decode(pixels, w, h);
      if (raw) return raw;
      // Local binarization is more accurate on uneven lighting, so reserve it for alternating frames.
      if (attempt % 2 === 0) {
        const local = decode(pixels, w, h, z.HybridBinarizer);
        if (local) return local;
      }
      // Screen moiré and narrow bars need a slower contrast pass only occasionally.
      if (attempt % 4 !== 0) return '';
      const threshold = [112, 96, 124, 152][Math.floor(attempt/4) % 4];
      const contrasted = pixels.slice();
      for (let i=0; i<contrasted.length; i++) contrasted[i] = contrasted[i] < threshold ? 0 : 255;
      const band = Math.min(h, Math.round(w * 0.55));
      const offset = Math.floor((h-band)/2)*w;
      return decode(contrasted.subarray(offset, offset+band*w), w, band, z.HybridBinarizer);
    };
  }
  async function scan() {
    if (!cameraAllowed(target)) return;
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
      const [read] = await Promise.all([createFrameReader(),video.play()]);
      if (current !== generation) return;
      const canvas = document.createElement('canvas');
      const context = canvas.getContext('2d', {willReadFrequently:true});
      const started = performance.now();
      status.textContent = 'Телефон можно держать вертикально. Поместите весь код в рамку.';
      let attempt = 0;
      async function frame() {
        if (current !== generation) return;
        try {
          const w = video.videoWidth, h = video.videoHeight;
          if (w && h && video.readyState >= 2) {
            // Match object-fit: cover so off-screen labels cannot be selected.
            const scale = Math.min(w / video.clientWidth, h / video.clientHeight);
            const cropWidth = Math.round(video.clientWidth * scale);
            const cropHeight = Math.round(video.clientHeight * scale);
            const downscale = Math.min(1, 960 / Math.max(cropWidth, cropHeight));
            const width = Math.max(1, Math.round(cropWidth * downscale));
            const height = Math.max(1, Math.round(cropHeight * downscale));
            if (canvas.width !== width || canvas.height !== height) {
              canvas.width = width;
              canvas.height = height;
            }
            context.drawImage(video, (w-cropWidth)/2, (h-cropHeight)/2, cropWidth, cropHeight, 0, 0, width, height);
            const value = await read(canvas, attempt++);
            const now = performance.now();
            if (current !== generation) return;
            if (value) return lookup(value);
            if (now-started > 4500) {
              status.textContent = 'Попробуйте немного отдалить камеру. В рамке должен быть один штрихкод целиком.';
            }
          }
        } catch (e) {
          stop();
          status.textContent = 'Не удалось прочитать кадр. Повторите или введите код вручную.';
          return;
        }
        timer = setTimeout(frame, 100);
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
    const withCamera = cameraAllowed(field);
    if (field && !withCamera) return;
    target = field;
    get('h2').textContent = field ? 'Сканировать товар' : 'Проверить цену';
    get('label[for=scan-code]').textContent = field ? 'Название товара или штрихкод' : 'Название товара';
    code.placeholder = field ? 'Введите название или штрихкод' : 'Начните вводить название';
    get('button[type=submit]').textContent = field ? 'Использовать товар' : 'Найти товар';
    start.textContent = 'Включить камеру';
    code.value = '';
    result.replaceChildren();
    start.hidden = !withCamera;
    status.textContent = withCamera ? '' : searchHint;
    dialog.showModal();
    if (withCamera) scan();
  }
  code.addEventListener('input', () => {
    if (target) return;
    stop();
    clearTimeout(searchTimer);
    start.textContent = 'Сканировать снова';
    result.replaceChildren();
    if (!code.value.trim()) {
      status.textContent = 'Введите название товара, чтобы увидеть его варианты и остатки.';
      return;
    }
    searchTimer = setTimeout(() => searchProducts(code.value), 220);
  });
  get('form').onsubmit = event => {
    event.preventDefault();
    if (target) lookup(code.value.trim());
    else { clearTimeout(searchTimer); searchProducts(code.value); }
  };
  get('[data-close]').onclick = () => dialog.close();
  start.onclick = scan;
  dialog.addEventListener('keydown', event => event.stopPropagation());
  dialog.onclose = stop;
  dialog.oncancel = stop;
  window.addEventListener('pagehide', stop);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && dialog.open && cameraAllowed(target) && start.hidden) {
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
    const anchor = field.closest('.purchase-search-control') || field;
    function updateCameraButton() {
      if (cameraAllowed(field)) anchor.before(camera);
      else camera.remove();
    }
    updateCameraButton();
    if (field.id === 'barcode-input') mobile.addEventListener('change', updateCameraButton);
  });
  mobile.addEventListener('change', () => {
    if (!dialog.open) return;
    if (target && !cameraAllowed(target)) {
      stop();
      dialog.close();
      target.focus();
    } else if (!target) {
      if (!mobile.matches && start.hidden) {
        stop();
        status.textContent = searchHint;
      }
      start.hidden = !mobile.matches;
    }
  });
})();
