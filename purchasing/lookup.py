"""Product-first selection in one store's receiving document."""
from django.db.models import Prefetch, Q

from catalog.models import Product, ProductVariant, normalize_product_search_name
from catalog.services import expand_barcode_candidates, format_barcode_display


def receiving_products(store, *, allow_empty):
    matching = Q(variants__store=store)
    if allow_empty:
        matching |= Q(variants__isnull=True)
    return Product.objects.filter(matching, business=store.business).distinct()


def shipment_choices(*, shipment, can_view_prices, can_add_variant, query="", product_id=None):
    """Limit product names, never the sizes belonging to a matched product."""
    store = shipment.store
    products = receiving_products(store, allow_empty=can_add_variant)
    variants = ProductVariant.objects.filter(store=store)
    barcode = ""
    if product_id is not None:
        products = products.filter(pk=product_id)
    elif query:
        candidates = expand_barcode_candidates(query)
        matches = dict(variants.filter(
            barcode__in=candidates,
        ).values_list("barcode", "product_id"))
        barcode = next((code for code in candidates if code in matches), "")
        if barcode:
            products = products.filter(pk=matches[barcode])
        else:
            products = products.filter(name_search__contains=normalize_product_search_name(query))
    else:
        return {"results": [], "barcode": ""}

    # Keep archived stock out of suggestions unless scanned or already in this draft.
    in_draft = shipment.lines.values("variant_id")
    visible = Q(is_active=True, product__is_active=True) | Q(pk__in=in_draft)
    if barcode:
        visible |= Q(barcode=barcode)
    variants = variants.filter(visible)
    allowed = Q(pk__in=variants.values("product_id"))
    if can_add_variant:
        allowed |= Q(is_active=True)
    products = products.filter(allowed)
    variants = (
        variants.select_related("color", "print_pattern", "size")
        .defer("source_data")
        .prefetch_related("additional_colors")
        .order_by("color__name", "print_pattern__name", "size__sort_order", "size__name", "id")
    )
    products = list(
        products.only("name", "name_search").order_by("name_search", "id")
        .prefetch_related(Prefetch("variants", queryset=variants, to_attr="options"))[:20]
    )
    lines = {
        line.variant_id: line
        for line in shipment.lines.filter(variant__product_id__in=[p.pk for p in products])
    }
    results = []
    for product in products:
        items = []
        for variant in product.options:
            line = lines.get(variant.pk)
            price = line.purchase_price if line else variant.purchase_price
            sell_price = line.pending_sell_price if line and line.pending_sell_price is not None else variant.sell_price
            items.append({
                "id": variant.pk, "color": variant.color_label, "print": variant.print_label,
                "size": variant.size.name, "barcode": variant.barcode,
                "barcode_display": format_barcode_display(variant.barcode) or variant.barcode,
                "stock": variant.on_hand_qty, "sell_price": str(sell_price),
                "purchase_price": str(price) if can_view_prices and price is not None else "",
                "incoming_qty": line.qty if line else 0,
            })
        results.append({
            "id": product.pk, "name": product.name, "variants": items,
            "stock": sum(item["stock"] for item in items),
        })
    return {"results": results, "barcode": barcode}
