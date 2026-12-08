(function () {
    const fitProperties = [
        ['--label-padding-fit', (label) => label, 'paddingTop'],
        ['--content-gap-fit', (label) => label, 'rowGap'],
        ['--font-store-fit', (label) => label.querySelector('.price-tag-label__store'), 'fontSize'],
        ['--font-name-fit', (label) => label.querySelector('.price-tag-label__name'), 'fontSize'],
        ['--font-variant-fit', (label) => label.querySelector('.price-tag-label__variant'), 'fontSize'],
        ['--font-barcode-fit', (label) => label.querySelector('.price-tag-label__barcode-text'), 'fontSize'],
        ['--font-price-fit', (label) => label.querySelector('.price-tag-label__price'), 'fontSize'],
        ['--font-currency-fit', (label) => label.querySelector('.price-tag-label__currency'), 'fontSize'],
        ['--price-gap-fit', (label) => label.querySelector('.price-tag-label__price-line'), 'columnGap'],
    ];

    function fitLabel(label) {
        if (!label.isConnected || !label.getClientRects().length) {
            return null;
        }

        fitProperties.forEach(([property]) => label.style.removeProperty(property));
        const baseValues = fitProperties.map(([, getElement, property]) => {
            const element = getElement(label);
            return element ? parseFloat(getComputedStyle(element)[property]) || 0 : 0;
        });

        for (let scale = 1; scale >= 0.5; scale -= 0.02) {
            const roundedScale = Math.round(scale * 100) / 100;
            fitProperties.forEach(([property], index) => {
                if (baseValues[index]) {
                    label.style.setProperty(property, `${(baseValues[index] * roundedScale).toFixed(3)}px`);
                }
            });
            if (label.scrollHeight <= label.clientHeight + 1) {
                return roundedScale;
            }
        }

        fitProperties.forEach(([property], index) => {
            if (baseValues[index]) {
                label.style.setProperty(property, `${(baseValues[index] * 0.5).toFixed(3)}px`);
            }
        });
        return 0.5;
    }

    window.fitPriceTagLabels = function (root) {
        const scope = root || document;
        const labels = [];
        if (scope.matches?.('.price-tag-label')) {
            labels.push(scope);
        }
        labels.push(...scope.querySelectorAll('.price-tag-label'));

        const scales = labels.map(fitLabel).filter((scale) => scale !== null);
        const fitted = scales.filter((scale) => scale < 0.999).length;
        return {
            total: scales.length,
            fitted,
            minimumScale: scales.length ? Math.min(...scales) : 1,
        };
    };
})();
