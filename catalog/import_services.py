"""Service layer for importing a legacy flat product export."""
import csv
import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.db import transaction

from audit.services import log_action
from catalog.models import Color, PrintPattern, Product, ProductVariant, Size
from catalog.services import (
    create_color,
    create_print_pattern,
    create_product,
    create_size,
    create_variant,
    update_product,
    update_variant_status,
)
from core.exceptions import ConflictError
from inventory.services import adjust_stock


SOURCE_COLUMNS = {
    "name": "Наименование товара",
    "article": "Артикул",
    "unit": "Единица измерения",
    "barcode": "Штрих-код",
    "country": "Страна",
    "supplier": "Поставщик",
    "marked_group": "Группа маркированного товара",
    "groups": "Группы",
    "stock_222": "222",
    "stock_gs": "ГС",
    "stock_total": "ВСЕ",
    "purchase_price": "Закупочная цена",
    "minimum_sell_price": "Минимальная цена продажи",
    "sell_price": "Цена продажи",
    "note": "Примечание",
}

# Deliberately limited to common, unambiguous catalog abbreviations from the
# supplied export. Unknown words remain part of the product name.
COLOR_WORDS = {
    "чер": ("black", "Чёрный"), "черн": ("black", "Чёрный"), "черный": ("black", "Чёрный"),
    "черная": ("black", "Чёрный"), "черное": ("black", "Чёрный"), "черные": ("black", "Чёрный"),
    "чёрный": ("black", "Чёрный"), "чёрная": ("black", "Чёрный"), "чёрное": ("black", "Чёрный"),
    "чёрные": ("black", "Чёрный"), "black": ("black", "Чёрный"),
    "бел": ("white", "Белый"), "белый": ("white", "Белый"), "белая": ("white", "Белый"),
    "белое": ("white", "Белый"), "белые": ("white", "Белый"), "white": ("white", "Белый"),
    "беж": ("beige", "Бежевый"), "бежевый": ("beige", "Бежевый"), "бежевое": ("beige", "Бежевый"),
    "nude": ("beige", "Бежевый"),
    "кор": ("brown", "Коричневый"), "корич": ("brown", "Коричневый"), "коричн": ("brown", "Коричневый"),
    "коричневый": ("brown", "Коричневый"), "коричневая": ("brown", "Коричневый"), "коричневое": ("brown", "Коричневый"),
    "шоколад": ("brown", "Шоколадный"), "шоколадный": ("brown", "Шоколадный"),
    "кофе": ("coffee", "Кофейный"), "кофейный": ("coffee", "Кофейный"),
    "светло": ("light", "Светлый"), "темно": ("dark", "Тёмный"), "тёмно": ("dark", "Тёмный"),
    "сер": ("grey", "Серый"), "серый": ("grey", "Серый"), "серая": ("grey", "Серый"),
    "серое": ("grey", "Серый"), "серые": ("grey", "Серый"), "gray": ("grey", "Серый"), "grey": ("grey", "Серый"),
    "графит": ("graphite", "Графитовый"),
    "роз": ("pink", "Розовый"), "розовый": ("pink", "Розовый"), "розовая": ("pink", "Розовый"),
    "розовое": ("pink", "Розовый"), "розовые": ("pink", "Розовый"), "пудра": ("pink", "Пудровый"),
    "фуксия": ("fuchsia", "Фуксия"), "малиновый": ("pink", "Малиновый"),
    "крас": ("red", "Красный"), "красный": ("red", "Красный"), "красная": ("red", "Красный"),
    "красное": ("red", "Красный"), "бордо": ("burgundy", "Бордовый"), "бардо": ("burgundy", "Бордовый"),
    "бордовый": ("burgundy", "Бордовый"), "винный": ("burgundy", "Винный"),
    "син": ("blue", "Синий"), "синий": ("blue", "Синий"), "синяя": ("blue", "Синий"), "синее": ("blue", "Синий"),
    "гол": ("lightblue", "Голубой"), "голуб": ("lightblue", "Голубой"), "голубой": ("lightblue", "Голубой"),
    "голубая": ("lightblue", "Голубой"), "голубое": ("lightblue", "Голубой"),
    "джинс": ("denim", "Джинсовый"), "джинса": ("denim", "Джинсовый"), "деним": ("denim", "Джинсовый"),
    "зел": ("green", "Зелёный"), "зеленый": ("green", "Зелёный"), "зеленая": ("green", "Зелёный"),
    "зеленое": ("green", "Зелёный"), "хаки": ("khaki", "Хаки"), "олив": ("olive", "Оливковый"),
    "оливковый": ("olive", "Оливковый"), "фисташка": ("pistachio", "Фисташковый"), "мята": ("mint", "Мятный"),
    "жел": ("yellow", "Жёлтый"), "желтый": ("yellow", "Жёлтый"), "желтая": ("yellow", "Жёлтый"), "желтое": ("yellow", "Жёлтый"),
    "зол": ("gold", "Золотой"), "золотой": ("gold", "Золотой"), "голд": ("gold", "Золотой"),
    "серебро": ("silver", "Серебристый"), "серебристый": ("silver", "Серебристый"),
    "айвори": ("ivory", "Айвори"), "ivory": ("ivory", "Айвори"), "мол": ("milk", "Молочный"),
    "молочный": ("milk", "Молочный"), "молочная": ("milk", "Молочный"), "экрю": ("ecru", "Экрю"),
    "персик": ("peach", "Персиковый"), "персиковый": ("peach", "Персиковый"),
    "оранж": ("orange", "Оранжевый"), "оранжевый": ("orange", "Оранжевый"),
    "леопард": ("leopard", "Леопардовый принт"), "леопардовый": ("leopard", "Леопардовый принт"), "лео": ("leopard", "Леопардовый принт"),
    "горох": ("polka", "Горох"), "горощек": ("polka", "Горох"),
    "цветок": ("floral", "Цветочный принт"), "цветы": ("floral", "Цветочный принт"),
    "цветочек": ("floral", "Цветочный принт"), "цветочки": ("floral", "Цветочный принт"),
    "полоска": ("stripe", "Полоска"), "полоску": ("stripe", "Полоска"), "полоски": ("stripe", "Полоска"),
    "клетка": ("check", "Клетка"), "змея": ("snake", "Змеиный принт"),
    "змеиный": ("snake", "Змеиный принт"),
}

SIZE_ALIASES = {
    "c": "S", "s": "S", "хс": "XS", "xs": "XS",
    "м": "M", "m": "M", "л": "L", "l": "L", "хл": "XL", "xl": "XL",
    "xxs": "XXS", "ххс": "XXS", "xxl": "XXL", "ххл": "XXL",
    "xxxl": "3XL", "хххл": "3XL", "3xl": "3XL", "4xl": "4XL",
    "универсал": "Универсальный", "универсальный": "Универсальный",
    "one": "Универсальный", "size": "Универсальный",
}
PRINT_KEYS = {"polka", "stripe", "check", "floral", "leopard", "snake"}

TOKEN_RE = re.compile(r"\d{2,4}(?:[-/]\d{2,4})?|[\w]+", re.UNICODE)
PARENS_RE = re.compile(r"\([^)]*(?:создан по образцу|образцу)[^)]*\)", re.IGNORECASE)
COUNTRY_WORDS = {"турция", "турции", "турецкий", "турецкая", "турецкое"}
NON_PRODUCT_WORDS = {"скидка"}
NO_COLOR = "Не указан"
NO_SIZE = "Без размера"
GENERIC_FAMILY_WORDS = {
    "платье", "платья", "платьице", "двойка", "тройка", "комплект", "костюм",
    "брюки", "джинсы", "джинса", "шорты", "юбка", "юбки", "топ", "майка", "майки",
    "кофта", "кофты", "блузка", "блуза", "рубашка", "футболка", "футболки", "боди",
    "корсет", "сарафан", "пиджак", "жакет", "свитер", "кардиган", "лосины", "сумка",
    "босоножки", "туфли", "сандалии", "накидка", "шуба", "шубка", "перчатки", "ремень",
    "мини", "макси", "база", "классика", "классик", "лен", "трикотаж", "турция",
}


def _norm(value):
    return " ".join((value or "").casefold().replace("ё", "е").split())


def _token_size(token, preceding="", *, terminal=False, jeans_context=False, near_end=False):
    value = token.casefold().replace("ё", "е")
    if value in {"с", "c"}:
        return "S" if terminal else None
    if value == "у":
        return "Универсальный" if terminal else None
    if value in SIZE_ALIASES:
        return SIZE_ALIASES[value]
    has_size_prefix = bool(re.match(r"^(?:р|разм)", value))
    value = re.sub(r"^(?:р|разм)", "", value)
    if re.fullmatch(r"(?:2[5-9]|3[0-9])", value):
        return value if has_size_prefix or preceding in {"р", "размер", "разм"} or (jeans_context and near_end) else None
    if re.fullmatch(r"(?:4[0-9]|5[0-9]|60)(?:[-/](?:4[0-9]|5[0-9]|60))?", value):
        return value
    return None


def parse_legacy_name(raw_name):
    """Return a stable family title and normalized color/size attributes."""
    cleaned = PARENS_RE.sub(" ", (raw_name or "").replace("\\", " ").replace("+", " "))
    cleaned = re.sub(r"^\s*77(?=\s|[A-Za-zА-Яа-я])", " ", cleaned, count=1, flags=re.IGNORECASE)
    tokens = TOKEN_RE.findall(cleaned)
    tokens = [token for token in tokens if token]
    sizes = []
    colors = []
    prints = []
    keep = []
    last_meaningful = max((idx for idx, token in enumerate(tokens) if token.casefold() not in COUNTRY_WORDS), default=-1)
    jeans_context = any(token.casefold() in {"джинсы", "джинса", "лосины"} for token in tokens)
    for idx, token in enumerate(tokens):
        lower = token.casefold().replace("ё", "е")
        previous = tokens[idx - 1].casefold() if idx else ""
        near_end = last_meaningful - idx <= 2
        size = _token_size(token, previous, terminal=(idx == last_meaningful), jeans_context=jeans_context, near_end=near_end)
        if size:
            sizes.append(size)
            continue
        if lower in {"р", "разм", "размер"} and idx + 1 < len(tokens) and _token_size(tokens[idx + 1], lower, jeans_context=jeans_context, near_end=near_end):
            continue
        color = COLOR_WORDS.get(lower)
        if color:
            # A standalone light/dark modifier is consumed with a following base shade.
            if color[0] in {"light", "dark"}:
                continue
            (prints if color[0] in PRINT_KEYS else colors).append(color)
            continue
        if lower in COUNTRY_WORDS or lower in NON_PRODUCT_WORDS:
            continue
        keep.append(token)

    # Common light/dark brown wording is a single color option.
    normalized_tokens = [token.casefold().replace("ё", "е") for token in tokens]
    if "светло" in normalized_tokens and any(token in {"кор", "корич", "коричневый", "коричневая"} for token in normalized_tokens):
        colors = [(key, label) for key, label in colors if key != "brown"]
        colors.append(("lightbrown", "Светло-коричневый"))
    if ("темно" in normalized_tokens or "тёмно" in normalized_tokens) and any(token in {"кор", "корич", "коричневый", "коричневая"} for token in normalized_tokens):
        colors = [(key, label) for key, label in colors if key != "brown"]
        colors.append(("darkbrown", "Тёмно-коричневый"))

    if jeans_context and any(size.isdigit() and 25 <= int(size) <= 39 for size in sizes):
        # A few legacy jeans titles append a stray S after the numeric waist size.
        sizes = [size for size in sizes if size.isdigit()]

    # Preserve color order and keep print attributes separate.
    distinct_colors = []
    for key, label in colors:
        if key not in {item[0] for item in distinct_colors}:
            distinct_colors.append((key, label))
    color_order = {"black": 0, "white": 1, "beige": 2, "ivory": 3, "milk": 4, "brown": 5,
                   "lightbrown": 5, "darkbrown": 5, "coffee": 6, "grey": 7, "graphite": 8,
                   "pink": 9, "fuchsia": 10, "red": 11, "burgundy": 12, "blue": 13,
                   "lightblue": 14, "denim": 15, "green": 16, "olive": 17, "khaki": 18,
                   "yellow": 19, "gold": 20, "silver": 21, "peach": 22, "orange": 23,
                   "pistachio": 24, "mint": 25, "ecru": 26}
    distinct_colors.sort(key=lambda item: color_order.get(item[0], 50))
    distinct_prints = []
    for key, label in prints:
        if key not in {item[0] for item in distinct_prints}:
            distinct_prints.append((key, label))
    print_order = {"polka": 0, "stripe": 1, "check": 2, "floral": 3, "leopard": 4, "snake": 5}
    distinct_prints.sort(key=lambda item: print_order.get(item[0], 50))

    # The legacy prefix 77 is a source marker, not a product name.
    while keep and keep[0] == "77":
        keep.pop(0)
    family = " ".join(keep).strip(" -_/.,")
    family = re.sub(r"\s+", " ", family)
    if not family:
        country_words = [token for token in tokens if token.casefold() in COUNTRY_WORDS]
        family = " ".join(country_words) or (raw_name or "Товар").strip() or "Товар"
    family_name = family[:255]
    family_key = _norm(family)

    if len(sizes) > 1:
        size_value = "/".join(dict.fromkeys(sizes))
    else:
        size_value = sizes[0] if sizes else NO_SIZE
    color_components = [item[1] for item in distinct_colors]
    color_value = " + ".join(color_components) if color_components else NO_COLOR
    print_value = " / ".join(item[1] for item in distinct_prints)
    return {
        "family_name": family_name[:1].upper() + family_name[1:],
        "family_key": family_key,
        "color": color_value[:50],
        "colors": color_components,
        "print": print_value[:80],
        "size": size_value[:50],
        "has_color": bool(distinct_colors),
        "has_print": bool(distinct_prints),
        "has_size": bool(sizes),
    }


def _appearance_key(parsed):
    return (
        tuple(_norm(name) for name in parsed.get("colors", [])),
        _norm(parsed.get("print", "")),
    )


def _variant_key(parsed):
    return (_appearance_key(parsed), _norm(parsed["size"]))


def _decimal(value, *, default=None):
    text = (value or "").strip().replace("\u00a0", "").replace(" ", "")
    if not text:
        return default
    text = text.replace(",", ".")
    try:
        number = Decimal(text)
    except InvalidOperation:
        return default
    if not number.is_finite() or number < 0:
        return default
    return number.quantize(Decimal("0.01"))


def _signed_decimal(value, *, default=None):
    text = (value or "").strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not text:
        return default
    try:
        number = Decimal(text)
    except InvalidOperation:
        return default
    return number.quantize(Decimal("0.01")) if number.is_finite() else default


def _quantity(value):
    amount = _signed_decimal(value, default=Decimal("0"))
    if amount is None:
        return 0
    return int(amount)


def _read_rows(csv_path):
    path = Path(csv_path)
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames:
            raise ValueError("CSV file has no header row")
        field_lookup = {name.strip().lstrip("\ufeff"): name for name in reader.fieldnames if name}
        missing = [name for name in SOURCE_COLUMNS.values() if name not in field_lookup]
        if missing:
            raise ValueError(f"CSV is missing required columns: {', '.join(missing)}")
        records = []
        seen_exact = set()
        duplicate_rows = 0
        source_rows = 0
        positive_rows = 0
        no_stock_rows = 0
        negative_rows = 0
        for csv_row_number, raw in enumerate(reader, start=2):
            source = {key: (raw.get(field_lookup[column]) or "").strip() for key, column in SOURCE_COLUMNS.items()}
            if source["name"].casefold() == SOURCE_COLUMNS["name"].casefold():
                continue  # repeated embedded headers occur once in this export
            if not source["name"]:
                continue
            source_rows += 1
            total_stock = _signed_decimal(source["stock_total"], default=Decimal("0")) or Decimal("0")
            if total_stock > 0:
                positive_rows += 1
            else:
                no_stock_rows += 1
                if total_stock < 0:
                    negative_rows += 1
            signature = tuple(source[key] for key in SOURCE_COLUMNS)
            if signature in seen_exact:
                duplicate_rows += 1
                continue
            seen_exact.add(signature)
            # Only merchandise with a positive overall balance is brought into
            # the current store. Per-location source values are retained below.
            if total_stock <= 0:
                continue
            parsed = parse_legacy_name(source["name"])
            records.append({
                "row_number": csv_row_number,
                "source": source,
                "parsed": parsed,
                "article_key": source["article"].strip(),
                "barcode": source["barcode"].strip(),
            })
    return records, duplicate_rows, source_rows, positive_rows, no_stock_rows, negative_rows


class _UnionFind:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _group_records(records):
    uf = _UnionFind(len(records))
    by_base = defaultdict(list)
    by_article = defaultdict(list)
    generic_bases = defaultdict(list)
    for index, record in enumerate(records):
        key = record["parsed"]["family_key"]
        if any(token not in GENERIC_FAMILY_WORDS for token in key.split()):
            by_base[key].append(index)
        else:
            generic_bases[key].append(index)
        if record["article_key"]:
            by_article[record["article_key"]].append(index)
    for indices in by_base.values():
        for index in indices[1:]:
            uf.union(indices[0], index)
    repeated_articles = 0
    for indices in by_article.values():
        if len(indices) > 1:
            repeated_articles += 1
            for index in indices[1:]:
                uf.union(indices[0], index)

    # A generic title such as "Пиджак" is too broad to merge by itself. For
    # those rows, join article families only when the same color appears in
    # different sizes and the combined family has no duplicate color/size.
    for indices in generic_bases.values():
        roots = list(dict.fromkeys(uf.find(index) for index in indices))
        for first_pos, first_root in enumerate(roots):
            for second_root in roots[first_pos + 1:]:
                first_rows = [records[i] for i in indices if uf.find(i) == uf.find(first_root)]
                second_rows = [records[i] for i in indices if uf.find(i) == uf.find(second_root)]
                first_pairs = {(_appearance_key(r["parsed"]), r["parsed"]["size"]) for r in first_rows}
                second_pairs = {(_appearance_key(r["parsed"]), r["parsed"]["size"]) for r in second_rows}
                if first_pairs.intersection(second_pairs):
                    continue
                first_colors = defaultdict(set)
                second_colors = defaultdict(set)
                for color, size in first_pairs:
                    first_colors[color].add(size)
                for color, size in second_pairs:
                    second_colors[color].add(size)
                shared_color_size_variation = any(
                    first_colors[color] and second_colors[color]
                    and any(size_a != size_b for size_a in first_colors[color] for size_b in second_colors[color])
                    for color in first_colors.keys() & second_colors.keys()
                )
                if shared_color_size_variation:
                    uf.union(first_root, second_root)

    components = defaultdict(list)
    for index, record in enumerate(records):
        components[uf.find(index)].append(record)

    product_rows = []
    variant_collisions = 0
    split_rows = 0
    for component_id, component in enumerate(components.values()):
        display_counts = Counter(row["parsed"]["family_name"] for row in component)
        family_name = sorted(display_counts, key=lambda name: (-display_counts[name], len(name), name.casefold()))[0]
        seen_variants = set()
        for record in sorted(component, key=lambda row: row["row_number"]):
            variant_key = _variant_key(record["parsed"])
            if variant_key in seen_variants:
                variant_collisions += 1
                split_rows += 1
                suffix = record["article_key"] or record["barcode"] or str(record["row_number"])
                split_name = f"{family_name} · источник {suffix}"[:255]
                product_rows.append({"name": split_name, "records": [record], "collision_split": True})
                continue
            seen_variants.add(variant_key)
            existing = next((item for item in product_rows if item.get("_component") == component_id), None)
            if existing is None:
                existing = {"name": family_name, "records": [], "collision_split": False, "_component": component_id}
                product_rows.append(existing)
            existing["records"].append(record)
    for item in product_rows:
        item.pop("_component", None)
    name_counts = Counter(item["name"] for item in product_rows)
    for item in product_rows:
        if name_counts[item["name"]] <= 1:
            continue
        articles = sorted({row["article_key"] for row in item["records"] if row["article_key"]})
        suffix = "/".join(articles[:3]) if articles else next((row["barcode"] for row in item["records"] if row["barcode"]), "без артикула")
        item["name"] = f"{item['name']} · арт. {suffix}"[:255]
    return product_rows, repeated_articles, variant_collisions, split_rows


@dataclass
class LegacyImportPreview:
    source_hash: str
    source_row_count: int
    positive_stock_rows: int
    row_count: int
    family_count: int
    repeated_article_count: int
    exact_duplicates: int
    zero_or_negative_rows_skipped: int
    negative_stock_rows_skipped: int
    collision_count: int
    collision_splits: int
    missing_barcode: int
    duplicate_barcode_rows: int
    missing_sell_price: int
    positive_stock_total: int
    colors: int
    prints: int
    sizes: int


def preview_legacy_catalog(csv_path):
    records, duplicates, source_rows, positive_rows, no_stock_rows, negative_rows = _read_rows(csv_path)
    groups, repeated_articles, collision_count, collision_splits = _group_records(records)
    barcode_counts = Counter(row["barcode"] for row in records if row["barcode"])
    unique_colors = {row["parsed"]["color"] for row in records}
    unique_prints = {row["parsed"]["print"] for row in records if row["parsed"]["print"]}
    unique_sizes = {row["parsed"]["size"] for row in records}
    missing_sell = sum(_decimal(row["source"]["sell_price"]) is None for row in records)
    positive_total = sum(max(0, _quantity(row["source"]["stock_total"])) for row in records)
    source_bytes = Path(csv_path).read_bytes()
    return LegacyImportPreview(
        source_hash=hashlib.sha256(source_bytes).hexdigest(), source_row_count=source_rows,
        positive_stock_rows=positive_rows,
        row_count=len(records), family_count=len(groups), repeated_article_count=repeated_articles,
        exact_duplicates=duplicates, zero_or_negative_rows_skipped=no_stock_rows,
        negative_stock_rows_skipped=negative_rows,
        collision_count=collision_count, collision_splits=collision_splits,
        missing_barcode=sum(not row["barcode"] for row in records),
        duplicate_barcode_rows=sum(count - 1 for count in barcode_counts.values() if count > 1),
        missing_sell_price=missing_sell, positive_stock_total=positive_total,
        colors=len(unique_colors), prints=len(unique_prints), sizes=len(unique_sizes),
    )


def write_legacy_review_csv(csv_path, output_path):
    records, *_ = _read_rows(csv_path)
    groups, _, _, _ = _group_records(records)
    with Path(output_path).open("w", encoding="utf-8-sig", newline="") as stream:
        fields = ["source_row", "product", "article", "colors", "print", "size", "barcode", "stock_222", "stock_gs", "stock_total", "collision_split"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for group in groups:
            for row in group["records"]:
                source = row["source"]
                writer.writerow({
                    "source_row": row["row_number"], "product": group["name"], "article": source["article"],
                    "colors": row["parsed"]["color"], "print": row["parsed"]["print"],
                    "size": row["parsed"]["size"], "barcode": source["barcode"],
                    "stock_222": source["stock_222"], "stock_gs": source["stock_gs"],
                    "stock_total": source["stock_total"], "collision_split": group["collision_split"],
                })


@transaction.atomic
def import_legacy_catalog(*, csv_path, store, actor, replace_existing=False):
    preview = preview_legacy_catalog(csv_path)
    if ProductVariant.objects.filter(source_data__legacy_source_hash=preview.source_hash).exists():
        raise ConflictError("This source file has already been imported.")
    if replace_existing:
        variants = list(ProductVariant.objects.filter(store=store).select_related("product", "color", "size"))
        if variants:
            for product in Product.objects.filter(business=store.business, is_active=True):
                update_product(product=product, is_active=False, actor=actor)
            for variant in variants:
                if variant.on_hand_qty:
                    adjust_stock(
                        variant=variant, store=store, warehouse=store.warehouse,
                        new_qty=0, actor=actor, reason="Скрытие демонстрационного каталога перед импортом",
                    )
                if variant.is_active:
                    update_variant_status(variant=variant, is_active=False, actor=actor)

    records, *_ = _read_rows(csv_path)
    groups, _, _, _ = _group_records(records)
    colors = {item.name: item for item in Color.objects.filter(business=store.business, is_component=True)}
    prints = {item.name: item for item in PrintPattern.objects.filter(business=store.business)}
    sizes = {item.name: item for item in Size.objects.filter(business=store.business)}
    existing_barcodes = set(ProductVariant.objects.values_list("barcode", flat=True))
    imported_barcodes = set()
    created_products = 0
    created_variants = 0
    generated_barcodes = 0
    missing_prices = 0
    clamped_stock_rows = 0
    stock_total = 0

    for group in groups:
        product = create_product(business=store.business, name=group["name"], actor=actor)
        created_products += 1
        repeated_article_in_group = any(
            count > 1 for count in Counter(row["article_key"] for row in group["records"] if row["article_key"]).values()
        )
        grouping_rule = (
            "split_duplicate_variant" if group["collision_split"] else
            "source_article" if repeated_article_in_group else
            "normalized_title" if len(group["records"]) > 1 else "standalone"
        )
        for record in group["records"]:
            source = record["source"]
            parsed = record["parsed"]
            color_names = parsed["colors"] or [NO_COLOR]
            print_name, size_name = parsed["print"], parsed["size"]
            for color_name in color_names:
                if color_name not in colors:
                    colors[color_name] = create_color(business=store.business, name=color_name, actor=actor)
            if print_name and print_name not in prints:
                prints[print_name] = create_print_pattern(business=store.business, name=print_name, actor=actor)
            if size_name not in sizes:
                sizes[size_name] = create_size(business=store.business, name=size_name, actor=actor)

            source_barcode = source["barcode"]
            usable_barcode = source_barcode if source_barcode and source_barcode not in existing_barcodes and source_barcode not in imported_barcodes else None
            if not usable_barcode:
                generated_barcodes += 1
            sell_price = _decimal(source["sell_price"])
            active = sell_price is not None
            if sell_price is None:
                missing_prices += 1
                sell_price = Decimal("0")
            purchase_price = _decimal(source["purchase_price"])
            min_price = _decimal(source["minimum_sell_price"])
            stock_value = _signed_decimal(source["stock_total"], default=Decimal("0")) or Decimal("0")
            quantity = max(0, int(stock_value))
            if stock_value < 0:
                clamped_stock_rows += 1
            stock_total += quantity
            source_data = {
                "legacy_source_hash": preview.source_hash,
                "legacy_source_file": Path(csv_path).name,
                "legacy_source_row": record["row_number"],
                "original_barcode": source_barcode,
                "original_article": source["article"],
                "original_title": source["name"],
                "inferred_family": group["name"],
                "inferred_color": parsed["color"],
                "inferred_colors": color_names,
                "inferred_print": print_name,
                "inferred_size": size_name,
                "grouping_rule": grouping_rule,
                "collision_split": group["collision_split"],
                "source_unit": source["unit"],
                "country": source["country"],
                "supplier": source["supplier"],
                "marked_group": source["marked_group"],
                "groups": source["groups"],
                "stock_222": source["stock_222"],
                "stock_gs": source["stock_gs"],
                "stock_total": source["stock_total"],
                "minimum_sell_price": source["minimum_sell_price"],
                "purchase_price": source["purchase_price"],
                "sell_price": source["sell_price"],
                "note": source["note"],
                "import_warnings": [],
            }
            if stock_value < 0:
                source_data["import_warnings"].append("Отрицательный остаток ограничен нулём в новой базе.")
            if not source_barcode:
                source_data["import_warnings"].append("В исходной строке отсутствовал штрих-код; создан новый.")
            elif not usable_barcode:
                source_data["import_warnings"].append("Исходный штрих-код повторялся; создан новый, исходный сохранён в метаданных.")
            if sell_price == 0 and not active:
                source_data["import_warnings"].append("Не указана цена продажи; вариант импортирован неактивным.")

            variant = create_variant(
                store=store, product=product,
                color=colors[color_names[0]],
                colors=[colors[name] for name in color_names],
                print_pattern=prints.get(print_name) if print_name else None,
                size=sizes[size_name],
                sell_price=sell_price, purchase_price=purchase_price, barcode=usable_barcode,
                article=source["article"][:64], source_name=source["name"][:255],
                minimum_sell_price=min_price, source_data=source_data, is_active=active, actor=actor,
            )
            imported_barcodes.add(variant.barcode)
            if quantity:
                adjust_stock(
                    variant=variant, store=store, warehouse=store.warehouse,
                    new_qty=quantity, actor=actor, reason="Начальный остаток из выгрузки старой системы",
                )
            created_variants += 1

    log_action(
        actor, "catalog.legacy_import", store,
        after={
            "source_hash": preview.source_hash,
            "source_file": Path(csv_path).name,
            "products": created_products,
            "variants": created_variants,
            "stock_total": stock_total,
            "print_patterns": len(prints),
        },
        metadata={"replace_existing": replace_existing, "preview": preview.__dict__},
        business=store.business,
    )
    return {
        "products": created_products,
        "variants": created_variants,
        "colors": len(colors),
        "prints": len(prints),
        "sizes": len(sizes),
        "generated_barcodes": generated_barcodes,
        "missing_sell_prices": missing_prices,
        "negative_stock_rows_clamped": clamped_stock_rows,
        "stock_total": stock_total,
        "source_hash": preview.source_hash,
    }
