from decimal import Decimal

from django.db import transaction
from django import forms
from django.core.exceptions import ValidationError

from accounts.services import users_with_permission
from django.db.models import Exists, OuterRef, Q
from django.db.models.deletion import ProtectedError


from audit.services import log_action
from core.exceptions import BusinessMismatchError, ConflictError, NotFoundError
from .models import (
    BarcodeSequence,
    Color,
    PrintPattern,
    PriceHistory,
    Product,
    ProductColorImage,
    ProductColorImageSet,
    ProductImage,
    ProductVariant,
    PrintPattern,
    PriceTagTemplate,
    Size,
    StorePriceTagState,
    normalize_product_search_name,
)

_UNSET = object()


def _price(value, *, nullable=False):
    if value is None and nullable:
        return None
    try:
        return forms.DecimalField(min_value=0, max_digits=12, decimal_places=2).clean(value)
    except ValidationError as exc:
        raise ConflictError("Цена должна быть конечным неотрицательным числом (до 2 знаков после запятой).") from exc


def _validate_owner(business, owner):
    if owner is not None and not users_with_permission(business, "admin.access").filter(pk=owner.pk).exists():
        raise BusinessMismatchError("Владелец должен быть администратором этого бизнеса.")


def _validate_color(product, color):
    if product.business_id != color.business_id:
        raise BusinessMismatchError("Цвет и товар принадлежат разным бизнесам.")
    if not color.is_component:
        raise ConflictError("Для варианта и изображений выбирайте отдельный цвет.")


def _validate_image(image):
    try:
        return forms.ImageField().clean(image)
    except ValidationError as exc:
        raise ConflictError("Загрузите корректное изображение.") from exc


def _lock(obj):
    # ModelForms have already overwritten the instance: use the persisted snapshot.
    return type(obj).objects.select_for_update().get(pk=obj.pk)


def _resolve_variant_colors(*, business, color=None, colors=None):
    components = list(colors) if colors is not None else ([color] if color else [])
    unique = {component.pk: component for component in components if component is not None}
    components = list(unique.values())
    if not components:
        unknown, _ = Color.objects.get_or_create(
            business=business,
            name="Не указан",
            defaults={"is_component": True},
        )
        if not unknown.is_component:
            unknown.is_component = True
            unknown.save(update_fields=["is_component"])
        components = [unknown]
    if any(component.business_id != business.id for component in components):
        raise BusinessMismatchError("Цвет и магазин принадлежат разным бизнесам.")
    if any(not component.is_component for component in components):
        raise ConflictError("Выберите отдельные цвета, а не готовое сочетание или принт.")
    return sorted(components, key=lambda component: (component.name.casefold(), component.pk))


def _variant_signature(colors, print_pattern=None):
    color_ids = ",".join(str(color.pk) for color in sorted(colors, key=lambda item: item.pk))
    return f"{color_ids}|{print_pattern.pk if print_pattern else 0}"


def _ensure_store_business_match(store, product, colors, size, print_pattern=None):
    business_id = store.business_id
    if product.business_id != business_id:
        raise BusinessMismatchError("Product and store belong to different businesses")
    if any(color.business_id != business_id for color in colors):
        raise BusinessMismatchError("Color and store belong to different businesses")
    if print_pattern and print_pattern.business_id != business_id:
        raise BusinessMismatchError("Print and store belong to different businesses")
    if size.business_id != business_id:
        raise BusinessMismatchError("Size and store belong to different businesses")


def _generate_barcode():
    seq, _ = BarcodeSequence.objects.get_or_create(
        key="default",
        defaults={"next_value": 1},
    )
    seq = BarcodeSequence.objects.select_for_update().get(pk=seq.pk)
    barcode_value = f"{seq.next_value:012d}"
    seq.next_value += 1
    seq.save(update_fields=["next_value"])
    return barcode_value


def _ean13_checksum(value):
    if not value.isdigit() or len(value) != 12:
        return None
    digits = [int(digit) for digit in value]
    total = sum(digits[::2]) + sum(digits[1::2]) * 3
    return str((10 - (total % 10)) % 10)


def expand_barcode_candidates(value):
    value = (value or "").strip()
    if not value:
        return []
    candidates = [value]
    if value.isdigit() and len(value) == 12:
        checksum = _ean13_checksum(value)
        if checksum is not None:
            full = f"{value}{checksum}"
            if full not in candidates:
                candidates.append(full)
    if value.isdigit() and len(value) == 13:
        checksum = _ean13_checksum(value[:12])
        if checksum == value[-1]:
            base = value[:12]
            if base not in candidates:
                candidates.append(base)
    return candidates


def resolve_barcode_payload(value):
    raw = (value or "").strip()
    if not raw:
        return None, "", ""
    if raw.isdigit():
        if len(raw) == 12:
            checksum = _ean13_checksum(raw)
            if checksum is not None:
                return "ean13", raw, f"{raw}{checksum}"
        if len(raw) == 13:
            checksum = _ean13_checksum(raw[:12])
            if checksum == raw[-1]:
                return "ean13", raw[:12], raw
    return "code128", raw, raw


def format_barcode_display(value):
    return resolve_barcode_payload(value)[2]


def log_price_tags_print(*, actor, store, metadata=None):
    log_action(
        actor,
        "price_tags.print",
        store,
        before=None,
        after=None,
        metadata=metadata or {},
        business=store.business,
    )


def _clean_positive_int_map(payload):
    if not isinstance(payload, dict):
        return {}
    cleaned = {}
    for key, value in payload.items():
        try:
            qty_value = int(value)
        except (TypeError, ValueError):
            continue
        if qty_value <= 0:
            continue
        cleaned[str(key)] = qty_value
    return cleaned


def _get_or_create_price_tag_state(*, store):
    state, _ = StorePriceTagState.objects.get_or_create(store=store)
    return state


def get_store_price_tag_state(*, store):
    state = _get_or_create_price_tag_state(store=store)
    selected_template = state.selected_template
    selected_template_id = None
    if selected_template and selected_template.store_id == store.id:
        selected_template_id = selected_template.id
    return {
        "settings": state.settings if isinstance(state.settings, dict) else {},
        "tags": _clean_positive_int_map(state.tags),
        "limits": _clean_positive_int_map(state.limits),
        "selected_template_id": selected_template_id,
    }


@transaction.atomic
def update_store_price_tag_state(
    *,
    store,
    settings=None,
    tags=None,
    limits=None,
    selected_template=_UNSET,
):
    state = _get_or_create_price_tag_state(store=store)
    changed_fields = []
    if settings is not None:
        state.settings = settings if isinstance(settings, dict) else {}
        changed_fields.append("settings")
    if tags is not None:
        state.tags = _clean_positive_int_map(tags)
        changed_fields.append("tags")
    if limits is not None:
        state.limits = _clean_positive_int_map(limits)
        changed_fields.append("limits")
    if selected_template is not _UNSET:
        if selected_template is not None and selected_template.store_id != store.id:
            raise ConflictError("Шаблон принадлежит другому магазину.")
        if selected_template != state.selected_template:
            state.selected_template = selected_template
            changed_fields.append("selected_template")
    if changed_fields:
        state.save(update_fields=changed_fields + ["updated_at"])
    return state


def list_store_price_tag_templates(*, store):
    return PriceTagTemplate.objects.filter(store=store).order_by("name", "id")


@transaction.atomic
def create_price_tag_template(*, store, name, settings, actor=None):
    template_name = (name or "").strip()
    if not template_name:
        raise ValueError("Введите название шаблона.")
    template = PriceTagTemplate.objects.create(
        store=store,
        name=template_name,
        settings=settings if isinstance(settings, dict) else {},
    )
    log_action(
        actor,
        "price_tags.template.create",
        template,
        after={"name": template.name},
        metadata={"store_id": store.id},
        business=store.business,
    )
    return template


@transaction.atomic
def update_price_tag_template(*, template, name=None, settings=None, actor=None):
    before = {"name": template.name, "settings": template.settings}
    changed_fields = []
    if name is not None:
        template_name = (name or "").strip()
        if not template_name:
            raise ValueError("Введите название шаблона.")
        if template_name != template.name:
            template.name = template_name
            changed_fields.append("name")
    if settings is not None:
        next_settings = settings if isinstance(settings, dict) else {}
        if next_settings != template.settings:
            template.settings = next_settings
            changed_fields.append("settings")
    if changed_fields:
        template.save(update_fields=changed_fields + ["updated_at"])
        log_action(
            actor,
            "price_tags.template.update",
            template,
            before=before,
            after={"name": template.name, "settings": template.settings},
            metadata={"store_id": template.store_id},
            business=template.store.business,
        )
    return template


@transaction.atomic
def delete_price_tag_template(*, template, actor=None):
    store = template.store
    if StorePriceTagState.objects.filter(store=store, selected_template=template).exists():
        state = StorePriceTagState.objects.select_for_update().get(store=store)
        if state.selected_template_id == template.id:
            state.selected_template = None
            state.save(update_fields=["selected_template", "updated_at"])
    log_action(
        actor,
        "price_tags.template.delete",
        template,
        before={"name": template.name},
        metadata={"store_id": store.id},
        business=store.business,
    )
    template.delete()


@transaction.atomic
def select_price_tag_template_for_store(*, store, template, actor=None):
    if template is not None and template.store_id != store.id:
        raise ConflictError("Шаблон принадлежит другому магазину.")
    state = _get_or_create_price_tag_state(store=store)
    before = {"selected_template_id": state.selected_template_id}
    if state.selected_template != template:
        state.selected_template = template
        state.save(update_fields=["selected_template", "updated_at"])
        log_action(
            actor,
            "price_tags.template.select",
            state,
            before=before,
            after={"selected_template_id": state.selected_template_id},
            metadata={"store_id": store.id},
            business=store.business,
        )
    return state


@transaction.atomic
def create_product(*, business, name, description="", owner_admin=None, actor=None):
    _validate_owner(business, owner_admin)
    product = Product.objects.create(
        business=business,
        name=name,
        description=description,
        owner_admin=owner_admin,
    )
    log_action(actor, "product.create", product, before=None, after={"name": name})
    return product


@transaction.atomic
def update_product(*, product, name=None, description=None, owner_admin=_UNSET, is_active=None, actor=None):
    product = _lock(product)
    before = {"name": product.name, "description": product.description, "owner_admin_id": product.owner_admin_id, "is_active": product.is_active}
    if name is not None:
        product.name = name
    if description is not None:
        product.description = description
    if owner_admin is not _UNSET:
        _validate_owner(product.business, owner_admin)
        product.owner_admin = owner_admin
    if is_active is not None:
        product.is_active = is_active
    product.save(update_fields=["name", "description", "owner_admin", "is_active"])
    log_action(actor, "product.update", product, before=before, after={"name": product.name, "description": product.description, "owner_admin_id": product.owner_admin_id, "is_active": product.is_active})
    return product


@transaction.atomic
def create_color(*, business, name, code="", actor=None):
    color = Color.objects.create(business=business, name=name, code=code)
    log_action(actor, "color.create", color, after={"name": name})
    return color


@transaction.atomic
def update_color(*, color, name=None, code=None, actor=None):
    color = _lock(color)
    before = {"name": color.name, "code": color.code}
    if name is not None:
        color.name = name
    if code is not None:
        color.code = code
    color.save(update_fields=["name", "code"])
    log_action(actor, "color.update", color, before=before, after={"name": color.name, "code": color.code})
    return color


@transaction.atomic
def create_print_pattern(*, business, name, actor=None):
    name = (name or "").strip()
    if not name:
        raise ConflictError("Укажите название принта.")
    pattern = PrintPattern.objects.create(business=business, name=name)
    log_action(actor, "print_pattern.create", pattern, after={"name": pattern.name}, business=business)
    return pattern


@transaction.atomic
def update_print_pattern(*, print_pattern, name=None, actor=None):
    print_pattern = _lock(print_pattern)
    before = {"name": print_pattern.name}
    if name is not None:
        name = name.strip()
        if not name:
            raise ConflictError("Укажите название принта.")
        print_pattern.name = name
    print_pattern.save(update_fields=["name"])
    log_action(
        actor,
        "print_pattern.update",
        print_pattern,
        before=before,
        after={"name": print_pattern.name},
        business=print_pattern.business,
    )
    return print_pattern


@transaction.atomic
def create_size(*, business, name, sort_order=0, actor=None):
    size = Size.objects.create(business=business, name=name, sort_order=sort_order)
    log_action(actor, "size.create", size, after={"name": name})
    return size


@transaction.atomic
def update_size(*, size, name=None, sort_order=None, actor=None):
    size = _lock(size)
    before = {"name": size.name, "sort_order": size.sort_order}
    if name is not None:
        size.name = name
    if sort_order is not None:
        size.sort_order = sort_order
    size.save(update_fields=["name", "sort_order"])
    log_action(actor, "size.update", size, before=before, after={"name": size.name, "sort_order": size.sort_order})
    return size


@transaction.atomic
def create_variant(
    *, store, product, size, sell_price, color=None, colors=None, print_pattern=None, purchase_price=None, barcode=None,
    article="", source_name="", minimum_sell_price=None, source_data=None,
    is_active=True, actor=None,
):
    components = _resolve_variant_colors(business=store.business, color=color, colors=colors)
    _ensure_store_business_match(store, product, components, size, print_pattern)
    primary_color, *additional_colors = components
    signature = _variant_signature(components, print_pattern)
    sell_price = _price(sell_price)
    purchase_price = _price(purchase_price, nullable=True)
    minimum_sell_price = _price(minimum_sell_price, nullable=True)
    if ProductVariant.objects.filter(store=store, product=product, variant_signature=signature, size=size).exists():
        raise ConflictError("Вариант с таким сочетанием цветов, принтом и размером уже существует.")

    if barcode:
        if ProductVariant.objects.filter(barcode=barcode).exists():
            raise ConflictError("Barcode already exists")
        final_barcode = barcode
    else:
        final_barcode = _generate_barcode()

    variant = ProductVariant.objects.create(
        store=store,
        product=product,
        color=primary_color,
        print_pattern=print_pattern,
        variant_signature=signature,
        size=size,
        barcode=final_barcode,
        article=(article or "").strip(),
        source_name=(source_name or "").strip(),
        minimum_sell_price=minimum_sell_price,
        source_data=source_data or {},
        sell_price=sell_price,
        purchase_price=purchase_price,
        on_hand_qty=0,
        is_active=is_active,
    )
    variant.additional_colors.set(additional_colors)

    log_action(
        actor,
        "variant.create",
        variant,
        before=None,
        after={
            "barcode": final_barcode,
            "article": variant.article,
            "color_ids": [color.pk for color in components],
            "print_pattern_id": print_pattern.pk if print_pattern else None,
        },
        business=store.business,
    )
    return variant


@transaction.atomic
def create_product_with_variants(
    *,
    store,
    name,
    description="",
    owner_admin=None,
    variants,
    product_images=None,
    color_images=None,
    actor=None,
    allow_purchase_price=False,
):
    if not variants:
        raise ConflictError("At least one variant is required")

    product = create_product(
        business=store.business,
        name=name,
        description=description,
        owner_admin=owner_admin,
        actor=actor,
    )

    for index, image in enumerate(product_images or []):
        create_product_image(
            product=product,
            image=image,
            sort_order=index,
            actor=actor,
        )

    for entry in color_images or []:
        images = entry.get("images") or []
        color = entry.get("color")
        if not images or not color:
            continue
        image_set = create_color_image_set(
            product=product,
            color=color,
            sort_order=entry.get("sort_order", 0),
            actor=actor,
        )
        for index, image in enumerate(images):
            create_color_image(
                image_set=image_set,
                image=image,
                sort_order=index,
                actor=actor,
            )

    created_variants = []
    for variant_data in variants:
        created_variants.append(
            create_variant(
                store=store,
                product=product,
                color=variant_data.get("color"),
                colors=variant_data.get("colors"),
                print_pattern=variant_data.get("print_pattern"),
                size=variant_data["size"],
                sell_price=variant_data["sell_price"],
                purchase_price=variant_data.get("purchase_price") if allow_purchase_price else None,
                actor=actor,
            )
        )

    return product, created_variants


@transaction.atomic
def update_sell_price(*, variant, new_price, actor=None):
    new_price = _price(new_price)
    variant = _lock(variant)
    old_price = variant.sell_price
    if old_price == new_price:
        return variant

    variant.sell_price = Decimal(new_price)
    variant.save(update_fields=["sell_price"])
    PriceHistory.objects.create(
        variant=variant,
        price_type=PriceHistory.PriceType.SELL,
        old_price=old_price,
        new_price=variant.sell_price,
        changed_by=actor,
    )
    log_action(
        actor,
        "variant.price.update",
        variant,
        before={"sell_price": str(old_price)},
        after={"sell_price": str(variant.sell_price)},
        business=variant.store.business,
    )
    return variant


@transaction.atomic
def update_purchase_price(*, variant, new_price, actor=None):
    new_price = _price(new_price, nullable=True)
    variant = _lock(variant)
    old_price = variant.purchase_price
    if old_price == new_price:
        return variant

    variant.purchase_price = Decimal(new_price) if new_price is not None else None
    variant.save(update_fields=["purchase_price"])
    PriceHistory.objects.create(
        variant=variant,
        price_type=PriceHistory.PriceType.PURCHASE,
        old_price=old_price or Decimal("0"),
        new_price=variant.purchase_price or Decimal("0"),
        changed_by=actor,
    )
    log_action(
        actor,
        "variant.purchase_price.update",
        variant,
        before={"purchase_price": str(old_price) if old_price is not None else None},
        after={"purchase_price": str(variant.purchase_price) if variant.purchase_price is not None else None},
        business=variant.store.business,
    )
    return variant


@transaction.atomic
def update_variant_status(*, variant, is_active, actor=None):
    variant = _lock(variant)
    before = {"is_active": variant.is_active}
    variant.is_active = is_active
    variant.save(update_fields=["is_active"])
    log_action(actor, "variant.status.update", variant, before=before, after={"is_active": is_active}, business=variant.store.business)
    return variant


@transaction.atomic
def update_variant_source_data(*, variant, source_data, actor=None):
    variant = _lock(variant)
    source_data = source_data or {}
    if variant.source_data == source_data:
        return variant
    before = {
        "inferred_family": variant.source_data.get("inferred_family"),
        "grouping_rule": variant.source_data.get("grouping_rule"),
    }
    variant.source_data = source_data
    variant.save(update_fields=["source_data"])
    log_action(
        actor,
        "variant.source_data.update",
        variant,
        before=before,
        after={
            "inferred_family": source_data.get("inferred_family"),
            "grouping_rule": source_data.get("grouping_rule"),
        },
        business=variant.store.business,
    )
    return variant


@transaction.atomic
def update_variant_details(
    *,
    variant,
    size,
    sell_price,
    color=None,
    colors=None,
    print_pattern=None,
    purchase_price=None,
    barcode=None,
    is_active=None,
    actor=None,
    allow_purchase_price=False,
):
    variant = _lock(variant)
    barcode_value = (barcode or "").strip()
    if barcode_value and barcode_value != variant.barcode:
        raise ConflictError("Штрихкод варианта нельзя изменить.")

    components = _resolve_variant_colors(business=variant.store.business, color=color, colors=colors)
    _ensure_store_business_match(variant.store, variant.product, components, size, print_pattern)
    primary_color, *additional_colors = components
    signature = _variant_signature(components, print_pattern)

    if (signature != variant.variant_signature or size != variant.size) and ProductVariant.objects.filter(
        store=variant.store,
        product=variant.product,
        variant_signature=signature,
        size=size,
    ).exclude(pk=variant.pk).exists():
        raise ConflictError("Вариант с таким сочетанием цветов, принтом и размером уже существует.")

    before = {
        "color_ids": [variant.color_id, *variant.additional_colors.values_list("id", flat=True)],
        "print_pattern_id": variant.print_pattern_id,
        "size_id": variant.size_id,
        "barcode": variant.barcode,
    }
    changed_fields = []

    if signature != variant.variant_signature:
        variant.color = primary_color
        variant.print_pattern = print_pattern
        variant.variant_signature = signature
        changed_fields.append("color")
        changed_fields.extend(["print_pattern", "variant_signature"])
        variant.additional_colors.set(additional_colors)
    if size != variant.size:
        variant.size = size
        changed_fields.append("size")
    if changed_fields:
        variant.save(update_fields=changed_fields)
        log_action(
            actor,
            "variant.update",
            variant,
            before=before,
            after={
                "color_ids": [variant.color_id, *variant.additional_colors.values_list("id", flat=True)],
                "print_pattern_id": variant.print_pattern_id,
                "size_id": variant.size_id,
                "barcode": variant.barcode,
            },
            business=variant.store.business,
        )

    variant = update_sell_price(variant=variant, new_price=sell_price, actor=actor)
    if allow_purchase_price:
        variant = update_purchase_price(variant=variant, new_price=purchase_price, actor=actor)
    if is_active is not None and is_active != variant.is_active:
        variant = update_variant_status(variant=variant, is_active=is_active, actor=actor)

    return variant


@transaction.atomic
def update_product_with_variants(
    *,
    product,
    store,
    product_data=None,
    variant_updates=None,
    variant_creates=None,
    variant_deletes=None,
    new_product_images=None,
    delete_product_image_ids=None,
    new_color_images=None,
    delete_color_image_ids=None,
    actor=None,
    allow_purchase_price=False,
    can_manage_images=False,
):
    product = _lock(product)
    if product.business_id != store.business_id:
        raise BusinessMismatchError("Товар и магазин принадлежат разным бизнесам.")
    # Check every supplied relation before changing any part of the aggregate.
    for variant in [entry["variant"] for entry in variant_updates or []] + list(variant_deletes or []):
        persisted = _lock(variant)
        if persisted.store_id != store.id or persisted.product_id != product.id:
            raise ConflictError("Вариант не принадлежит этому товару и магазину.")
    for model, ids, scope in (
        (ProductImage, delete_product_image_ids, {"product": product}),
        (ProductColorImage, delete_color_image_ids, {"image_set__product": product}),
    ):
        if ids and model.objects.filter(pk__in=set(ids), **scope).count() != len(set(ids)):
            raise ConflictError("Изображение не принадлежит этому товару.")
    if product_data:
        update_product(
            product=product,
            name=product_data.get("name"),
            description=product_data.get("description"),
            owner_admin=product_data.get("owner_admin", _UNSET),
            actor=actor,
        )

    for entry in variant_updates or []:
        if entry["variant"].store_id != store.id:
            raise ConflictError("Вариант относится к другому магазину.")
        update_variant_details(
            variant=entry["variant"],
            color=entry.get("color"),
            colors=entry.get("colors"),
            print_pattern=entry.get("print_pattern"),
            size=entry["size"],
            sell_price=entry["sell_price"],
            purchase_price=entry.get("purchase_price") if allow_purchase_price else None,
            barcode=entry["barcode"],
            is_active=entry.get("is_active"),
            actor=actor,
            allow_purchase_price=allow_purchase_price,
        )

    for entry in variant_creates or []:
        create_variant(
            store=store,
            product=product,
            color=entry.get("color"),
            colors=entry.get("colors"),
            print_pattern=entry.get("print_pattern"),
            size=entry["size"],
            sell_price=entry["sell_price"],
            purchase_price=entry.get("purchase_price") if allow_purchase_price else None,
            barcode=None,
            actor=actor,
        )

    for variant in variant_deletes or []:
        if variant.store_id != store.id:
            raise ConflictError("Вариант относится к другому магазину.")
        delete_variant(variant=variant, actor=actor)

    if not can_manage_images:
        return product

    for image_id in delete_product_image_ids or []:
        product_image = ProductImage.objects.filter(product=product, id=image_id).first()
        if product_image:
            delete_product_image(product_image=product_image, actor=actor)

    for index, image in enumerate(new_product_images or []):
        create_product_image(product=product, image=image, sort_order=index, actor=actor)

    for image_id in delete_color_image_ids or []:
        color_image = ProductColorImage.objects.filter(image_set__product=product, id=image_id).first()
        if color_image:
            delete_color_image(color_image=color_image, actor=actor)

    for entry in new_color_images or []:
        images = entry.get("images") or []
        color = entry.get("color")
        if not images or not color:
            continue
        image_set = ensure_color_image_set(
            product=product,
            color=color,
            sort_order=entry.get("sort_order", 0),
            actor=actor,
        )
        for index, image in enumerate(images):
            create_color_image(image_set=image_set, image=image, sort_order=index, actor=actor)

    return product


@transaction.atomic
def create_product_image(*, product, image, sort_order=0, actor=None):
    image = _validate_image(image)
    product_image = ProductImage.objects.create(product=product, image=image, sort_order=sort_order)
    log_action(actor, "product.image.create", product_image, after={"product_id": product.id}, business=product.business)
    return product_image


@transaction.atomic
def update_product_image(*, product_image, sort_order=None, actor=None):
    product_image = _lock(product_image)
    before = {"sort_order": product_image.sort_order}
    if sort_order is not None:
        product_image.sort_order = sort_order
    product_image.save(update_fields=["sort_order"])
    log_action(actor, "product.image.update", product_image, before=before, after={"sort_order": product_image.sort_order}, business=product_image.product.business)
    return product_image


@transaction.atomic
def delete_product_image(*, product_image, actor=None):
    product_image = _lock(product_image)
    log_action(actor, "product.image.delete", product_image, before={"id": product_image.id}, business=product_image.product.business)
    product_image.delete()


@transaction.atomic
def create_color_image_set(*, product, color, sort_order=0, actor=None):
    _validate_color(product, color)
    image_set = ProductColorImageSet.objects.create(product=product, color=color, sort_order=sort_order)
    log_action(actor, "product.color_image_set.create", image_set, after={"product_id": product.id, "color_id": color.id}, business=product.business)
    return image_set


@transaction.atomic
def ensure_color_image_set(*, product, color, sort_order=0, actor=None):
    product = _lock(product)
    _validate_color(product, color)
    image_set = ProductColorImageSet.objects.filter(product=product, color=color).first()
    if image_set:
        return image_set
    return create_color_image_set(product=product, color=color, sort_order=sort_order, actor=actor)


@transaction.atomic
def update_color_image_set(*, image_set, sort_order=None, actor=None):
    image_set = _lock(image_set)
    _validate_color(image_set.product, image_set.color)
    before = {"sort_order": image_set.sort_order}
    if sort_order is not None:
        image_set.sort_order = sort_order
    image_set.save(update_fields=["sort_order"])
    log_action(actor, "product.color_image_set.update", image_set, before=before, after={"sort_order": image_set.sort_order}, business=image_set.product.business)
    return image_set


@transaction.atomic
def delete_color_image_set(*, image_set, actor=None):
    image_set = _lock(image_set)
    log_action(actor, "product.color_image_set.delete", image_set, before={"id": image_set.id}, business=image_set.product.business)
    image_set.delete()


@transaction.atomic
def create_color_image(*, image_set, image, sort_order=0, actor=None):
    image_set = _lock(image_set)
    _validate_color(image_set.product, image_set.color)
    image = _validate_image(image)
    color_image = ProductColorImage.objects.create(image_set=image_set, image=image, sort_order=sort_order)
    log_action(actor, "product.color_image.create", color_image, after={"image_set_id": image_set.id}, business=image_set.product.business)
    return color_image


@transaction.atomic
def update_color_image(*, color_image, sort_order=None, actor=None):
    color_image = _lock(color_image)
    before = {"sort_order": color_image.sort_order}
    if sort_order is not None:
        color_image.sort_order = sort_order
    color_image.save(update_fields=["sort_order"])
    log_action(actor, "product.color_image.update", color_image, before=before, after={"sort_order": color_image.sort_order}, business=color_image.image_set.product.business)
    return color_image


@transaction.atomic
def delete_color_image(*, color_image, actor=None):
    color_image = _lock(color_image)
    log_action(actor, "product.color_image.delete", color_image, before={"id": color_image.id}, business=color_image.image_set.product.business)
    color_image.delete()


@transaction.atomic
def delete_variant(*, variant, actor=None):
    variant = _lock(variant)
    if variant.on_hand_qty != 0:
        raise ConflictError("Нельзя удалить вариант с остатком на складе.")
    try:
        log_action(actor, "variant.delete", variant, before={"id": variant.id}, business=variant.store.business)
        variant.delete()
    except ProtectedError as exc:
        raise ConflictError("Нельзя удалить вариант с операциями продаж.") from exc


@transaction.atomic
def delete_product(*, product, actor=None):
    """Delete an unused product, or archive it when accounting data must remain."""
    product = _lock(product)
    variants = list(
        ProductVariant.objects.select_for_update()
        .filter(product=product)
        .order_by("pk")
    )
    variant_ids = [variant.pk for variant in variants]
    stocked_variant_count = sum(1 for variant in variants if variant.on_hand_qty > 0)

    has_history = False
    if variant_ids:
        from audit.models import StockMovement
        from inventory.models import InventoryItem
        from pos.models import SaleItem
        from purchasing.models import IncomingShipmentLine
        from warehouse.models import TransferLine, WriteOffLine

        reference_checks = (
            StockMovement.objects.filter(variant_id__in=variant_ids),
            InventoryItem.objects.filter(variant_id__in=variant_ids),
            IncomingShipmentLine.objects.filter(variant_id__in=variant_ids),
            SaleItem.objects.filter(variant_id__in=variant_ids),
            WriteOffLine.objects.filter(variant_id__in=variant_ids),
            TransferLine.objects.filter(
                Q(variant_id__in=variant_ids) | Q(destination_variant_id__in=variant_ids)
            ),
            PriceHistory.objects.filter(variant_id__in=variant_ids),
        )
        has_history = any(reference.exists() for reference in reference_checks)

    if stocked_variant_count or has_history:
        was_active = product.is_active
        if was_active:
            product.is_active = False
            product.save(update_fields=["is_active"])
            log_action(
                actor,
                "product.archive",
                product,
                before={"name": product.name, "is_active": was_active},
                after={"name": product.name, "is_active": False},
                metadata={
                    "reason": "stock_or_history",
                    "variant_count": len(variants),
                    "stocked_variant_count": stocked_variant_count,
                    "has_history": has_history,
                },
                business=product.business,
            )
        return {
            "status": "archived",
            "already_archived": not was_active,
            "variant_count": len(variants),
        }

    try:
        # Keep deletion and its audit entries atomic even if another protected
        # relationship was added to a variant without being listed above.
        with transaction.atomic():
            for variant in variants:
                log_action(
                    actor,
                    "variant.delete",
                    variant,
                    before={"id": variant.pk, "barcode": variant.barcode},
                    business=product.business,
                )
                variant.delete()
            log_action(
                actor,
                "product.delete",
                product,
                before={
                    "name": product.name,
                    "is_active": product.is_active,
                    "variant_count": len(variants),
                },
                business=product.business,
            )
            product.delete()
    except ProtectedError:
        # A protected relation discovered during deletion means the accounting
        # history takes precedence over physical removal.
        was_active = product.is_active
        if was_active:
            product.is_active = False
            product.save(update_fields=["is_active"])
            log_action(
                actor,
                "product.archive",
                product,
                before={"name": product.name, "is_active": True},
                after={"name": product.name, "is_active": False},
                metadata={"reason": "protected_relation", "variant_count": len(variants)},
                business=product.business,
            )
        return {"status": "archived", "already_archived": not was_active, "variant_count": len(variants)}

    return {"status": "deleted", "variant_count": len(variants)}


def get_variant_by_barcode(barcode):
    candidates = expand_barcode_candidates(barcode)
    for candidate in candidates:
        try:
            return ProductVariant.objects.select_related(
                "product", "color", "print_pattern", "size", "store"
            ).prefetch_related("additional_colors").get(barcode=candidate)
        except ProductVariant.DoesNotExist:
            continue
    raise NotFoundError("Variant not found for barcode")




def prefer_stocked_variants(queryset, *, cart=None):
    """Keep sold-out sizes only for products with no available size in this store."""
    available = Q(on_hand_qty__gt=0)
    for barcode, qty in (cart or {}).items():
        available &= ~Q(barcode=barcode, on_hand_qty__lte=qty)
    siblings = ProductVariant.objects.filter(
        available, product_id=OuterRef("product_id"), store_id=OuterRef("store_id"), is_active=True,
    )
    return queryset.filter(available | ~Exists(siblings))


def variant_search_filter(query, *, prefix=""):
    """Match variant fields directly or through a relation such as StockMovement.variant."""
    # SQLite's default LIKE does not fold Cyrillic case. Product.save normalizes name_search.
    matches = Q(**{f"{prefix}product__name_search__contains": normalize_product_search_name(query)})
    for field in ("color__name", "additional_colors__name", "print_pattern__name", "size__name", "barcode"):
        matches |= Q(**{f"{prefix}{field}__icontains": query})
    return matches


def search_variants(*, store, query, limit=20, cart=None, include_empty=False, receiving=False):
    """
    Universal product lookup.
    Works for:
    - barcode scanning (exact match, case-insensitive)
    - name search (partial match, case-insensitive)
    - color / size search (partial match)

    Rules:
    - Exact barcode match has absolute priority
    - Name search returns selectable list
    - Search is store-scoped
    """

    value = (query or "").strip()
    if not value:
        return ProductVariant.objects.none()

    candidates = expand_barcode_candidates(value)
    if not candidates:
        return ProductVariant.objects.none()

    base_qs = (
        ProductVariant.objects
        .select_related("product", "color", "print_pattern", "size")
        .prefetch_related("additional_colors")
        .filter(
            store=store,
            is_active=True,
        )
    )

    for candidate in candidates:
        exact_barcode_qs = base_qs.filter(barcode__iexact=candidate)
        if exact_barcode_qs.exists():
            if include_empty or receiving:
                return exact_barcode_qs
            return prefer_stocked_variants(exact_barcode_qs, cart=cart)

    search_filter = variant_search_filter(value)
    for candidate in candidates:
        if candidate != value:
            search_filter = search_filter | Q(barcode__icontains=candidate)

    qs = (
        base_qs
        .filter(search_filter)
        .distinct()
        .order_by(
            "product__name",
            "color__name",
            "size__sort_order",
            "size__name",
        )
    )
    if not include_empty:
        qs = prefer_stocked_variants(qs, cart=cart)
    if limit:
        return qs[:limit]
    return qs


def lookup_price(*, store, user, barcode, catalog_only):
    from accounts.services import apply_product_ownership_scope

    if not barcode.strip() or len(barcode) > 64:
        return None
    variants = ProductVariant.objects.filter(
        store=store, is_active=True, product__is_active=True,
    ).select_related("product", "color", "size", "print_pattern").prefetch_related("additional_colors")
    if catalog_only:
        variants = apply_product_ownership_scope(variants, user=user, business=store.business)
    for code in expand_barcode_candidates(barcode):
        item = variants.filter(barcode=code).first()
        if item:
            break
    else:
        return None
    product_variants = variants.filter(product_id=item.product_id).order_by(
        "color__name", "print_pattern__name", "size__sort_order", "size__name",
    )
    return {
        "name": item.product.name, "color": item.color_label, "pattern": item.print_label,
        "size": item.size.name, "barcode": item.barcode, "stock": item.on_hand_qty,
        "price": str(item.sell_price), "currency": store.business.currency_code,
        "variants": [
            {
                "color": variant.color_label,
                "pattern": variant.print_label,
                "size": variant.size.name,
                "barcode": variant.barcode,
                "stock": variant.on_hand_qty,
                "price": str(variant.sell_price),
            }
            for variant in product_variants
        ],
    }


def search_price_catalog(*, store, user, query, catalog_only):
    from accounts.services import apply_product_ownership_scope

    query = (query or "").strip()
    if not query or len(query) > 100:
        return []
    variants = search_variants(store=store, query=query, limit=None).filter(product__is_active=True)
    if catalog_only:
        variants = apply_product_ownership_scope(variants, user=user, business=store.business)
    grouped = {}
    for variant in variants[:100]:
        group = grouped.setdefault(variant.product_id, {"name": variant.product.name, "variants": []})
        group["variants"].append({
            "color": variant.color_label, "pattern": variant.print_label, "size": variant.size.name,
            "barcode": variant.barcode, "stock": variant.on_hand_qty, "price": str(variant.sell_price),
        })
    result = list(grouped.values())
    for group in result:
        group["variant_count"] = len(group["variants"])
    return result[:12]
