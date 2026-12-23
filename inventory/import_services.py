"""Audited direct stock synchronization from a full legacy export."""
import csv
import hashlib
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from django.db import transaction

from accounts.services import require_permission
from audit.models import AuditLog
from catalog.import_services import (
    NO_COLOR,
    SOURCE_COLUMNS,
    _decimal,
    _group_records,
    _norm,
    _quantity,
    _signed_decimal,
    parse_legacy_name,
)
from catalog.models import Color, PrintPattern, Product, ProductVariant, Size
from catalog.services import create_color, create_print_pattern, create_product, create_size, create_variant
from core.exceptions import ConflictError
from inventory.services import apply_import_stock_counts
from warehouse.services import require_stock_access


STOCK_COLUMN_LABELS = {
    "stock_total": "ВСЕ",
    "stock_222": "222",
    "stock_gs": "ГС",
}


def _read_source_rows(csv_path, *, stock_column="stock_gs"):
    if stock_column not in STOCK_COLUMN_LABELS:
        raise ValueError("Неизвестная колонка остатков.")
    path = Path(csv_path)
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames:
            raise ValueError("CSV file has no header row")
        field_lookup = {name.strip().lstrip("\ufeff"): name for name in reader.fieldnames if name}
        missing = [name for name in SOURCE_COLUMNS.values() if name not in field_lookup]
        if missing:
            raise ValueError(f"CSV is missing required columns: {', '.join(missing)}")

        records, seen_exact = [], set()
        counts = Counter()
        exact_duplicates = 0
        for raw in reader:
            row_number = reader.line_num
            source = {key: (raw.get(field_lookup[column]) or "").strip() for key, column in SOURCE_COLUMNS.items()}
            if source["name"].casefold() == SOURCE_COLUMNS["name"].casefold():
                continue
            if not source["name"]:
                continue
            counts["source_rows"] += 1
            amount = _signed_decimal(source[stock_column] or "0")
            if amount is None:
                raise ValueError(f"Строка {row_number}: неверный остаток в колонке {STOCK_COLUMN_LABELS[stock_column]}.")
            if amount > 0:
                counts["positive_rows"] += 1
            elif amount < 0:
                counts["negative_rows"] += 1
            else:
                counts["zero_rows"] += 1

            # A full snapshot already resets unmatched variants to zero. Rows
            # without stock here must not compete for a barcode or an article.
            if amount <= 0:
                continue

            signature = tuple(source[key] for key in SOURCE_COLUMNS)
            if signature in seen_exact:
                exact_duplicates += 1
                continue
            seen_exact.add(signature)
            records.append({
                "row_number": row_number,
                "source_rows": [row_number],
                "source": source,
                "parsed": parse_legacy_name(source["name"]),
                "article_key": source["article"].strip(),
                "barcode": source["barcode"].strip(),
                "amount": amount,
                "quantity": _quantity(source[stock_column]),
                "stock_column": stock_column,
            })

    return records, dict(counts), exact_duplicates, hashlib.sha256(path.read_bytes()).hexdigest()


def _attribute_key(parsed):
    colors = parsed.get("colors") or [NO_COLOR]
    return (
        tuple(sorted(_norm(color) for color in colors)),
        _norm(parsed.get("print", "")),
        _norm(parsed["size"]),
    )


def _existing_attribute_key(variant):
    colors = [variant.color.name, *(color.name for color in variant.additional_colors.all())]
    return (
        tuple(sorted(_norm(color) for color in colors)),
        _norm(variant.print_pattern.name if variant.print_pattern_id else ""),
        _norm(variant.size.name),
    )


def _family_attribute_key(family_name, attribute_key):
    return _norm(family_name), attribute_key


def _integral_nonnegative_total(records):
    """Sum physical units, clamping each negative source row to zero."""
    if any(record["amount"] != record["amount"].to_integral_value() for record in records):
        return None
    return sum(max(0, int(record["amount"])) for record in records)


def _combined_record(records, quantity):
    first = records[0]
    record = {**first, "source": dict(first["source"]), "source_rows": [item["row_number"] for item in records]}
    record["amount"] = Decimal(quantity)
    record["quantity"] = quantity
    record["selected_stock_quantity"] = str(quantity)
    record["assigned_barcode"] = record["barcode"]
    return record


def _record_identity(record):
    return (
        _family_attribute_key(record["parsed"]["family_key"], _attribute_key(record["parsed"])),
        _norm(record["article_key"]),
    )


def _article_split_product_name(base_name, record, *, include_barcode=False):
    article = record.get("article_key") or record["source"].get("article", "").strip()
    suffix = f"арт. {article}" if article else f"штрихкод {record.get('barcode') or record['row_number']}"
    if include_barcode and record.get("barcode"):
        suffix = f"{suffix} · штрихкод {record['barcode']}"
    return f"{base_name} · {suffix}"[:255]


def _find_existing_attribute_matches(record, existing_by_attributes):
    key = _family_attribute_key(record["parsed"]["family_key"], _attribute_key(record["parsed"]))
    matches = list(existing_by_attributes.get(key, []))
    article = _norm(record["article_key"])
    if article:
        # A different article can be a distinct style with the same parsed title.
        matches = [variant for variant in matches if _norm(variant.article) == article]
    return matches


def _build_reconciliation(*, csv_path, store, source_sha256="", lock_variants=False, stock_column="stock_gs"):
    records, row_counts, exact_duplicates, csv_hash = _read_source_rows(csv_path, stock_column=stock_column)
    if not row_counts.get("positive_rows"):
        raise ValueError(f"Нет положительных остатков в колонке {STOCK_COLUMN_LABELS[stock_column]}. Импорт отменён.")
    variant_query = (
        ProductVariant.objects.filter(store=store)
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .order_by("pk")
    )
    if lock_variants:
        variant_query = variant_query.select_for_update()
    variants = list(variant_query)
    current_by_barcode = {variant.barcode: variant for variant in variants}
    current_by_attributes = defaultdict(list)
    for variant in variants:
        key = _family_attribute_key(variant.product.name, _existing_attribute_key(variant))
        current_by_attributes[key].append(variant)

    source_barcodes = [record["barcode"] for record in records if record["barcode"]]
    global_barcode_owners = dict(
        ProductVariant.objects.filter(barcode__in=source_barcodes).values_list("barcode", "store_id")
    )
    rows_by_barcode = defaultdict(list)
    for record in records:
        if record["barcode"]:
            rows_by_barcode[record["barcode"]].append(record)

    # Counts start at zero so variants absent from the full report are zeroed.
    contributions = defaultdict(int)
    preserve_variant_ids = set()
    mapped_by_barcode = set()
    mapped_by_attributes = set()
    barcode_resolutions = []
    unresolved = []
    candidates = []

    for barcode, barcode_rows in rows_by_barcode.items():
        if len(barcode_rows) == 1:
            record = barcode_rows[0]
            quantity = _integral_nonnegative_total([record])
            current_variant = current_by_barcode.get(barcode)
            if quantity is None:
                unresolved.append({
                    "kind": "fractional_quantity",
                    "barcode": barcode,
                    "rows": record["source_rows"],
                    "title": record["source"]["name"],
                    "action": "Количество оставлено по прежнему остатку: в источнике дробное значение.",
                })
                if current_variant:
                    preserve_variant_ids.add(current_variant.pk)
                continue
            if current_variant:
                contributions[current_variant.pk] += quantity
                mapped_by_barcode.add(current_variant.pk)
                continue

            attribute_matches = _find_existing_attribute_matches(record, current_by_attributes)
            if len(attribute_matches) == 1:
                variant = attribute_matches[0]
                contributions[variant.pk] += quantity
                mapped_by_attributes.add(variant.pk)
                barcode_resolutions.append({
                    "source_barcode": barcode,
                    "variant_id": variant.pk,
                    "rows": record["source_rows"],
                    "method": "product_attributes_and_article",
                    "note": "Штрихкод в источнике отличается; совпали карточка, вариант и артикул.",
                })
                continue
            if len(attribute_matches) > 1:
                preserve_variant_ids.update(variant.pk for variant in attribute_matches)
                unresolved.append({
                    "kind": "ambiguous_attribute_match",
                    "barcode": barcode,
                    "rows": record["source_rows"],
                    "title": record["source"]["name"],
                    "variant_ids": [variant.pk for variant in attribute_matches],
                    "action": "Количество оставлено по прежним остаткам: найдено несколько вариантов с теми же атрибутами.",
                })
                continue
            if quantity > 0:
                record["assigned_barcode"] = barcode if barcode not in global_barcode_owners else ""
                if not record["assigned_barcode"]:
                    barcode_resolutions.append({
                        "source_barcode": barcode,
                        "rows": record["source_rows"],
                        "method": "generated_barcode",
                        "note": "Исходный штрихкод уже используется в другом магазине; создан внутренний штрихкод.",
                    })
                candidates.append(record)
            continue

        # Duplicate source barcodes are split by title, color/print/size and article.
        # Identical lines are consolidated; distinct variants remain separate.
        by_identity = defaultdict(list)
        for record in barcode_rows:
            by_identity[_record_identity(record)].append(record)
        for same_variant_rows in by_identity.values():
            quantity = _integral_nonnegative_total(same_variant_rows)
            first = same_variant_rows[0]
            if quantity is None:
                matches = _find_existing_attribute_matches(first, current_by_attributes)
                preserve_variant_ids.update(variant.pk for variant in matches)
                unresolved.append({
                    "kind": "fractional_duplicate_quantity",
                    "barcode": barcode,
                    "rows": [row["row_number"] for row in same_variant_rows],
                    "title": first["source"]["name"],
                    "action": "Строки оставлены на ручную проверку: в количестве есть дробь.",
                })
                continue

            matches = _find_existing_attribute_matches(first, current_by_attributes)
            current_owner = current_by_barcode.get(barcode)
            if len(matches) > 1 and current_owner in matches:
                matches = [current_owner]
            if len(matches) == 1:
                variant = matches[0]
                contributions[variant.pk] += quantity
                mapped_by_attributes.add(variant.pk)
                barcode_resolutions.append({
                    "source_barcode": barcode,
                    "variant_id": variant.pk,
                    "rows": [row["row_number"] for row in same_variant_rows],
                    "method": "duplicate_barcode_disambiguated_by_attributes",
                    "quantity": quantity,
                    "note": "Повторный штрихкод однозначно сопоставлен по карточке, цвету, принту, размеру и артикулу.",
                })
            elif len(matches) > 1:
                preserve_variant_ids.update(variant.pk for variant in matches)
                unresolved.append({
                    "kind": "ambiguous_duplicate_barcode",
                    "barcode": barcode,
                    "rows": [row["row_number"] for row in same_variant_rows],
                    "title": first["source"]["name"],
                    "variant_ids": [variant.pk for variant in matches],
                    "action": "Количество оставлено по прежним остаткам: несколько вариантов совпали по атрибутам.",
                })
            elif quantity > 0:
                candidates.append(_combined_record(same_variant_rows, quantity))

    blank_barcode_groups = defaultdict(list)
    for record in records:
        if not record["barcode"]:
            blank_barcode_groups[_record_identity(record)].append(record)
    for same_variant_rows in blank_barcode_groups.values():
        quantity = _integral_nonnegative_total(same_variant_rows)
        first = same_variant_rows[0]
        if quantity is None:
            matches = _find_existing_attribute_matches(first, current_by_attributes)
            preserve_variant_ids.update(variant.pk for variant in matches)
            unresolved.append({
                "kind": "fractional_blank_barcode_quantity",
                "rows": [row["row_number"] for row in same_variant_rows],
                "title": first["source"]["name"],
                "action": "Строки оставлены на ручную проверку: в количестве есть дробь.",
            })
            continue
        matches = _find_existing_attribute_matches(first, current_by_attributes)
        if len(matches) == 1:
            contributions[matches[0].pk] += quantity
            mapped_by_attributes.add(matches[0].pk)
        elif len(matches) > 1:
            preserve_variant_ids.update(variant.pk for variant in matches)
            unresolved.append({
                "kind": "ambiguous_blank_barcode_match",
                "rows": [row["row_number"] for row in same_variant_rows],
                "title": first["source"]["name"],
                "variant_ids": [variant.pk for variant in matches],
                "action": "Количество оставлено по прежним остаткам: несколько вариантов совпали по атрибутам.",
            })
        elif quantity > 0:
            candidate = _combined_record(same_variant_rows, quantity)
            candidate["assigned_barcode"] = ""
            candidates.append(candidate)

    # For an unused duplicate barcode, retain the source barcode on one positive
    # variant. Any other distinct variant sharing it gets a generated code.
    candidates_by_duplicate_barcode = defaultdict(list)
    for record in candidates:
        barcode = record["barcode"]
        if barcode and len(rows_by_barcode.get(barcode, [])) > 1:
            candidates_by_duplicate_barcode[barcode].append(record)
    for barcode, duplicate_candidates in candidates_by_duplicate_barcode.items():
        if barcode in global_barcode_owners:
            for record in duplicate_candidates:
                record["assigned_barcode"] = ""
                barcode_resolutions.append({
                    "source_barcode": barcode,
                    "rows": record["source_rows"],
                    "method": "generated_barcode",
                    "note": "Штрихкод уже назначен другому варианту; исходное значение сохранено в данных импорта.",
                })
            continue
        keep_barcode_record = min(
            duplicate_candidates,
            key=lambda record: (-record["quantity"], record["row_number"]),
        )
        for record in duplicate_candidates:
            record["assigned_barcode"] = barcode if record is keep_barcode_record else ""
            if record is not keep_barcode_record:
                barcode_resolutions.append({
                    "source_barcode": barcode,
                    "rows": record["source_rows"],
                    "method": "generated_barcode",
                    "note": "Штрихкод повторяется у другого варианта; создан внутренний штрихкод.",
                })

    # A missing source barcode is generated by the catalog service.
    for record in candidates:
        record.setdefault("assigned_barcode", record["barcode"])
        if not record["barcode"]:
            record["assigned_barcode"] = ""

    groups, _, group_collisions, collision_splits = _group_records(candidates)
    products = list(Product.objects.filter(business=store.business).order_by("pk"))
    products_by_name = defaultdict(list)
    for product in products:
        products_by_name[_norm(product.name)].append(product)
    additions = []
    for group in groups:
        product_matches = products_by_name.get(_norm(group["name"]), [])
        if len(product_matches) > 1:
            for record in group["records"]:
                unresolved.append({
                    "kind": "ambiguous_product_family",
                    "barcode": record["barcode"],
                    "rows": record["source_rows"],
                    "title": record["source"]["name"],
                    "family": group["name"],
                    "action": "Товар не создан: в каталоге несколько карточек с таким названием.",
                })
            continue
        base_product = product_matches[0] if product_matches else None
        for record in group["records"]:
            product_name = group["name"]
            product = base_product
            collision_split = group["collision_split"]
            attribute_key = _attribute_key(record["parsed"])

            if product is not None:
                attribute_matches = [
                    variant
                    for variant in current_by_attributes.get(
                        _family_attribute_key(product_name, attribute_key), []
                    )
                    if variant.product_id == product.pk
                ]
                article = _norm(record["article_key"])
                exact_matches = (
                    [variant for variant in attribute_matches if _norm(variant.article) == article]
                    if article else attribute_matches
                )
                if len(exact_matches) == 1:
                    variant = exact_matches[0]
                    contributions[variant.pk] += record["quantity"]
                    mapped_by_attributes.add(variant.pk)
                    continue
                if len(exact_matches) > 1:
                    preserve_variant_ids.update(variant.pk for variant in exact_matches)
                    unresolved.append({
                        "kind": "ambiguous_article_attribute_match",
                        "barcode": record["barcode"],
                        "rows": record["source_rows"],
                        "title": record["source"]["name"],
                        "variant_ids": [variant.pk for variant in exact_matches],
                        "action": "Количество оставлено по прежним остаткам: несколько вариантов совпали по атрибутам и артикулу.",
                    })
                    continue

                if attribute_matches:
                    # Distinct source articles can describe the same color,
                    # print, and size. Keep them in separate product cards.
                    product_name = _article_split_product_name(group["name"], record)
                    collision_split = True
                    split_matches = products_by_name.get(_norm(product_name), [])
                    if len(split_matches) > 1:
                        unresolved.append({
                            "kind": "ambiguous_article_product",
                            "barcode": record["barcode"],
                            "rows": record["source_rows"],
                            "title": record["source"]["name"],
                            "family": product_name,
                            "action": "Товар не создан: несколько карточек совпали с названием и артикулом.",
                        })
                        continue

                    product = split_matches[0] if split_matches else None
                    split_attribute_matches = current_by_attributes.get(
                        _family_attribute_key(product_name, attribute_key), []
                    )
                    split_exact_matches = (
                        [variant for variant in split_attribute_matches if _norm(variant.article) == article]
                        if article else split_attribute_matches
                    )
                    if len(split_exact_matches) == 1:
                        variant = split_exact_matches[0]
                        contributions[variant.pk] += record["quantity"]
                        mapped_by_attributes.add(variant.pk)
                        continue
                    if len(split_exact_matches) > 1:
                        preserve_variant_ids.update(variant.pk for variant in split_exact_matches)
                        unresolved.append({
                            "kind": "ambiguous_article_attribute_match",
                            "barcode": record["barcode"],
                            "rows": record["source_rows"],
                            "title": record["source"]["name"],
                            "variant_ids": [variant.pk for variant in split_exact_matches],
                            "action": "Количество оставлено по прежним остаткам: несколько вариантов совпали по атрибутам и артикулу.",
                        })
                        continue
                    if split_attribute_matches:
                        product_name = _article_split_product_name(group["name"], record, include_barcode=True)
                        collision_split = True
                        split_matches = products_by_name.get(_norm(product_name), [])
                        if len(split_matches) > 1:
                            unresolved.append({
                                "kind": "ambiguous_article_product",
                                "barcode": record["barcode"],
                                "rows": record["source_rows"],
                                "title": record["source"]["name"],
                                "family": product_name,
                                "action": "Товар не создан: несколько карточек совпали с артикулом и штрихкодом.",
                            })
                            continue
                        product = split_matches[0] if split_matches else None
                    collision_splits += 1

            additions.append({
                "record": record,
                "product_id": product.pk if product else None,
                "product_name": product_name,
                "collision_split": collision_split,
            })

    target_counts = {
        variant.pk: variant.on_hand_qty if variant.pk in preserve_variant_ids else contributions.get(variant.pk, 0)
        for variant in variants
    }
    variants_to_deactivate = sum(
        1 for variant in variants if variant.is_active and target_counts[variant.pk] == 0
    )
    source_positive_units = sum(max(0, record["quantity"]) for record in records)
    new_units = sum(item["record"]["quantity"] for item in additions)
    target_total = sum(target_counts.values()) + new_units
    if target_total != source_positive_units:
        unresolved.append({
            "kind": "total_mismatch",
            "source_positive_units": source_positive_units,
            "planned_units": target_total,
            "action": "Синхронизация остановлена: целевой итог не совпал с суммой положительных остатков источника.",
        })
    source_hash = source_sha256.strip() or csv_hash
    return {
        "source_hash": source_hash,
        "csv_hash": csv_hash,
        "source_name": Path(csv_path).name,
        "records": records,
        "row_counts": row_counts,
        "exact_duplicates": exact_duplicates,
        "variants": variants,
        "target_counts": target_counts,
        "additions": additions,
        "unresolved": unresolved,
        "barcode_resolutions": barcode_resolutions,
        "source_positive_units": source_positive_units,
        "new_units": new_units,
        "target_total": target_total,
        "current_total": sum(variant.on_hand_qty for variant in variants),
        "stock_column": stock_column,
        "variants_to_deactivate": variants_to_deactivate,
        "mapped_by_barcode": len(mapped_by_barcode),
        "mapped_by_attributes": len(mapped_by_attributes),
        "zeroed_absent_variants": sum(
            1 for variant in variants
            if variant.pk not in contributions and variant.pk not in preserve_variant_ids
        ),
        "duplicate_barcode_groups": sum(len(rows) > 1 for rows in rows_by_barcode.values()),
        "duplicate_barcode_extra_rows": sum(len(rows) - 1 for rows in rows_by_barcode.values() if len(rows) > 1),
        "new_product_families": len({_norm(item["product_name"]) for item in additions if item["product_id"] is None}),
        "generated_barcodes": sum(not item["record"].get("assigned_barcode") for item in additions),
        "group_collisions": group_collisions,
        "collision_splits": collision_splits,
    }


def preview_stock_sync(*, csv_path, store, source_sha256="", stock_column="stock_gs"):
    """Non-mutating reconciliation summary for the full report."""
    preview = _build_reconciliation(
        csv_path=csv_path,
        store=store,
        source_sha256=source_sha256,
        stock_column=stock_column,
    )
    return {
        key: value for key, value in preview.items()
        if key not in {"records", "variants", "target_counts", "additions"}
    } | {
        "existing_variants": len(preview["variants"]),
        "new_variants": len(preview["additions"]),
        "unresolved_count": len(preview["unresolved"]),
    }


@transaction.atomic
def sync_stock_from_export(
    *, csv_path, store, actor, source_sha256="", source_label="",
    stock_column="stock_gs", archive_zero_stock=False,
):
    """Create missing positive variants and immediately apply every stock count."""
    store = require_stock_access(actor, store, "inventory.session.accept")
    preview = _build_reconciliation(
        csv_path=csv_path,
        store=store,
        source_sha256=source_sha256,
        lock_variants=True,
        stock_column=stock_column,
    )
    source_hash = preview["source_hash"]
    if AuditLog.objects.filter(
        business=store.business,
        action="stock.import_sync",
        metadata__source_sha256=source_hash,
    ).exists():
        raise ConflictError("Этот файл остатков уже был синхронизирован.")
    if preview["unresolved"]:
        raise ConflictError(
            f"Остались неоднозначные строки ({len(preview['unresolved'])}); изменения не применены. "
            "Смотрите dry-run отчёт команды синхронизации."
        )

    if preview["additions"]:
        require_permission(actor, store.business, "catalog.product.create")
        require_permission(actor, store.business, "catalog.variant.manage")

    business = store.business
    products = list(Product.objects.filter(business=business))
    products_by_id = {product.pk: product for product in products}
    products_by_name = {_norm(product.name): product for product in products}
    colors = {color.name: color for color in Color.objects.filter(business=business, is_component=True)}
    prints = {pattern.name: pattern for pattern in PrintPattern.objects.filter(business=business)}
    sizes = {size.name: size for size in Size.objects.filter(business=business)}
    product_cache = {}
    count_map = dict(preview["target_counts"])
    created_product_ids = set()
    created_variants = []

    for item in preview["additions"]:
        record = item["record"]
        source = record["source"]
        parsed = record["parsed"]
        product_key = _norm(item["product_name"])
        product = product_cache.get(product_key)
        if product is None:
            product = products_by_id.get(item["product_id"]) if item["product_id"] else products_by_name.get(product_key)
            if product is None:
                product = create_product(business=business, name=item["product_name"], actor=actor)
                products_by_id[product.pk] = product
                products_by_name[product_key] = product
                created_product_ids.add(product.pk)
            product_cache[product_key] = product

        color_names = parsed["colors"] or [NO_COLOR]
        for color_name in color_names:
            if color_name not in colors:
                colors[color_name] = create_color(business=business, name=color_name, actor=actor)
        print_name, size_name = parsed["print"], parsed["size"]
        if print_name and print_name not in prints:
            prints[print_name] = create_print_pattern(business=business, name=print_name, actor=actor)
        if size_name not in sizes:
            sizes[size_name] = create_size(business=business, name=size_name, actor=actor)

        sell_price = _decimal(source["sell_price"])
        is_active = sell_price is not None
        if sell_price is None:
            sell_price = Decimal("0.00")
        source_barcode = source["barcode"]
        assigned_barcode = record.get("assigned_barcode") or None
        source_data = {
            "stock_sync_source_sha256": source_hash,
            "stock_sync_csv_sha256": preview["csv_hash"],
            "stock_sync_source_file": source_label.strip() or preview["source_name"],
            "source_rows": record["source_rows"],
            "original_barcode": source_barcode,
            "original_article": source["article"],
            "original_title": source["name"],
            "inferred_family": parsed["family_name"],
            "inferred_colors": color_names,
            "inferred_print": print_name,
            "inferred_size": size_name,
            "stock_222": source["stock_222"],
            "stock_gs": source["stock_gs"],
            "stock_total": source["stock_total"],
            "imported_stock_column": STOCK_COLUMN_LABELS[stock_column],
            "imported_stock_quantity": record["quantity"],
            "purchase_price": source["purchase_price"],
            "minimum_sell_price": source["minimum_sell_price"],
            "sell_price": source["sell_price"],
            "note": source["note"],
            "generated_barcode": not bool(assigned_barcode),
            "collision_split": item["collision_split"],
            "import_warnings": (
                ["Для исходного штрихкода создан внутренний: исходный код отсутствовал или повторялся."]
                if not assigned_barcode else []
            ) + (
                ["Карточка разделена по артикулу: совпадали цвет, принт и размер."]
                if item["collision_split"] else []
            ),
        }
        variant = create_variant(
            store=store,
            product=product,
            color=colors[color_names[0]],
            colors=[colors[name] for name in color_names],
            print_pattern=prints.get(print_name) if print_name else None,
            size=sizes[size_name],
            sell_price=sell_price,
            purchase_price=_decimal(source["purchase_price"]),
            barcode=assigned_barcode,
            article=source["article"][:64],
            source_name=source["name"][:255],
            minimum_sell_price=_decimal(source["minimum_sell_price"]),
            source_data=source_data,
            is_active=is_active,
            actor=actor,
        )
        count_map[variant.pk] = record["quantity"]
        created_variants.append(variant.pk)

    movement_result = apply_import_stock_counts(
        store=store,
        warehouse=store.warehouse,
        actor=actor,
        counted_qty_by_variant_id=count_map,
        source_sha256=source_hash,
        metadata={
            "source_file": source_label.strip() or preview["source_name"],
            "csv_sha256": preview["csv_hash"],
            "source_column": STOCK_COLUMN_LABELS[stock_column],
            "source_rows": preview["row_counts"],
            "exact_duplicate_rows_removed": preview["exact_duplicates"],
            "source_positive_units": preview["source_positive_units"],
            "created_product_ids": sorted(created_product_ids),
            "created_variant_ids": created_variants,
            "mapped_by_barcode": preview["mapped_by_barcode"],
            "mapped_by_attributes": preview["mapped_by_attributes"],
            "barcode_resolutions": preview["barcode_resolutions"],
            "negative_rows_clamped": preview["row_counts"].get("negative_rows", 0),
            "absent_catalog_variants_zeroed": preview["zeroed_absent_variants"],
        },
        deactivate_zero_stock=archive_zero_stock,
    )
    return {
        "created_products": len(created_product_ids),
        "created_variants": len(created_variants),
        "variant_count": movement_result["variant_count"],
        "before_total": movement_result["before_total"],
        "after_total": movement_result["after_total"],
        "movement_count": len(movement_result["movements"]),
        "deactivated_variants": movement_result["deactivated_variants"],
        "deactivated_products": movement_result["deactivated_products"],
        "unresolved": preview["unresolved"],
        "source_hash": source_hash,
    }
