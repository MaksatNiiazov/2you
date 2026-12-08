(function () {
    const SVG_NS = "http://www.w3.org/2000/svg";
    const WIDTH = 640;
    const HEIGHT = 220;
    const PADDING = { top: 14, right: 14, bottom: 12, left: 14 };

    function node(name, attributes, title) {
        const element = document.createElementNS(SVG_NS, name);
        Object.entries(attributes || {}).forEach(([key, value]) => element.setAttribute(key, value));
        if (title) {
            const tip = document.createElementNS(SVG_NS, "title");
            tip.textContent = title;
            element.appendChild(tip);
        }
        return element;
    }

    function prepare(svg, labels, description) {
        if (!svg) return false;
        svg.replaceChildren();
        svg.setAttribute("viewBox", `0 0 ${WIDTH} ${HEIGHT}`);
        svg.setAttribute("role", "img");
        svg.setAttribute("aria-label", description || "График отчёта");
        svg.setAttribute("focusable", "false");

        if (!labels.length) {
            const message = node("text", {
                x: WIDTH / 2,
                y: HEIGHT / 2,
                "text-anchor": "middle",
                class: "chart-empty-label",
            });
            message.textContent = "Нет данных за выбранный период";
            svg.appendChild(message);
            return false;
        }

        return true;
    }

    function drawGrid(svg) {
        const chartHeight = HEIGHT - PADDING.top - PADDING.bottom;
        [0, 0.5, 1].forEach((step) => {
            const y = PADDING.top + chartHeight * step;
            svg.appendChild(node("line", {
                x1: PADDING.left,
                x2: WIDTH - PADDING.right,
                y1: y,
                y2: y,
                class: "chart-grid-line",
            }));
        });
    }

    function normalize(values) {
        return values.map((value) => {
            const number = Number(value);
            return Number.isFinite(number) ? Math.max(0, number) : 0;
        });
    }

    function renderLineChart(svg, labels, values, tips) {
        const safeLabels = Array.isArray(labels) ? labels : [];
        if (!prepare(svg, safeLabels, "Выручка по периодам")) return;
        const numbers = normalize(Array.isArray(values) ? values : []);
        const max = Math.max(...numbers, 0) || 1;
        const chartWidth = WIDTH - PADDING.left - PADDING.right;
        const chartHeight = HEIGHT - PADDING.top - PADDING.bottom;
        const points = numbers.map((value, index) => ({
            x: PADDING.left + (numbers.length === 1 ? chartWidth / 2 : index * chartWidth / (numbers.length - 1)),
            y: PADDING.top + chartHeight - (value / max) * chartHeight,
        }));

        drawGrid(svg);
        if (points.length > 1) {
            const area = [
                `${PADDING.left},${HEIGHT - PADDING.bottom}`,
                ...points.map((point) => `${point.x},${point.y}`),
                `${WIDTH - PADDING.right},${HEIGHT - PADDING.bottom}`,
            ].join(" ");
            svg.appendChild(node("polygon", { points: area, class: "chart-area" }));
        }
        if (points.length > 1) {
            svg.appendChild(node("polyline", {
                points: points.map((point) => `${point.x},${point.y}`).join(" "),
                class: "chart-line",
            }));
        }
        points.forEach((point, index) => {
            svg.appendChild(node("circle", {
                cx: point.x,
                cy: point.y,
                r: points.length > 60 ? 2 : 3.5,
                class: "chart-point",
            }, (tips || [])[index] || safeLabels[index]));
        });
    }

    function renderBarChart(svg, labels, values, tips, options) {
        const safeLabels = Array.isArray(labels) ? labels : [];
        if (!prepare(svg, safeLabels, "Количество по периодам")) return;
        const numbers = normalize(Array.isArray(values) ? values : []);
        const max = Math.max(...numbers, 0) || 1;
        const chartWidth = WIDTH - PADDING.left - PADDING.right;
        const chartHeight = HEIGHT - PADDING.top - PADDING.bottom;
        const gap = Math.min(8, chartWidth / Math.max(numbers.length * 3, 1));
        const barWidth = Math.max(2, (chartWidth - gap * Math.max(numbers.length - 1, 0)) / Math.max(numbers.length, 1));
        const bestIndex = options && options.bestIndex;
        const worstIndex = options && options.worstIndex;

        drawGrid(svg);
        numbers.forEach((value, index) => {
            const height = value ? Math.max(2, (value / max) * chartHeight) : 0;
            const bar = node("rect", {
                x: PADDING.left + index * (barWidth + gap),
                y: PADDING.top + chartHeight - height,
                width: barWidth,
                height,
                rx: Math.min(5, barWidth / 2),
                class: index === bestIndex
                    ? "chart-bar chart-bar-best"
                    : index === worstIndex
                        ? "chart-bar chart-bar-worst"
                        : "chart-bar",
            }, (tips || [])[index] || `${safeLabels[index]}: ${value}`);
            svg.appendChild(bar);
        });
    }

    window.ReportCharts = { renderLineChart, renderBarChart };
})();
