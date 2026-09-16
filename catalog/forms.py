from django import forms
from django.contrib.auth import get_user_model
from django.forms import BaseFormSet, formset_factory
from django.forms.widgets import FileInput

from accounts.services import users_with_permission
from catalog.models import Color, Size
from core.models import Store


class MultiImageInput(FileInput):
    allow_multiple_selected = True


class MultiImageField(forms.ImageField):
    widget = MultiImageInput

    def clean(self, data, initial=None):
        if not data:
            return [] if not self.required else [super().clean(None, initial)]
        files = data if isinstance(data, (list, tuple)) else [data]
        return [super(MultiImageField, self).clean(item, initial) for item in files]


class ProductCreateForm(forms.Form):
    store = forms.ModelChoiceField(queryset=Store.objects.none())
    name = forms.CharField(max_length=255)
    description = forms.CharField(widget=forms.Textarea, required=False)
    owner_admin = forms.ModelChoiceField(queryset=get_user_model().objects.none(), required=False)
    product_images = MultiImageField(
        required=False,
        widget=MultiImageInput(attrs={"multiple": True}),
    )

    def __init__(self, *args, **kwargs):
        stores = kwargs.pop("stores")
        store = kwargs.pop("store", None)
        fixed_store = kwargs.pop("fixed_store", False)
        super().__init__(*args, **kwargs)
        self.fields["store"].queryset = stores
        if store:
            self.fields["store"].initial = store
        if fixed_store:
            self.fields["store"].widget = forms.HiddenInput()
        business = store.business if store else None
        if business:
            self.fields["owner_admin"].queryset = users_with_permission(business, "admin.access")
        else:
            self.fields["owner_admin"].queryset = get_user_model().objects.none()


class ProductEditForm(forms.Form):
    name = forms.CharField(max_length=255)
    description = forms.CharField(widget=forms.Textarea, required=False)
    owner_admin = forms.ModelChoiceField(queryset=get_user_model().objects.none(), required=False)

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        super().__init__(*args, **kwargs)
        if business:
            self.fields["owner_admin"].queryset = users_with_permission(business, "admin.access")
        else:
            self.fields["owner_admin"].queryset = get_user_model().objects.none()


class VariantForm(forms.Form):
    color = forms.ModelChoiceField(queryset=Color.objects.none())
    size = forms.ModelChoiceField(queryset=Size.objects.none())
    sell_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    purchase_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        super().__init__(*args, **kwargs)
        self.fields["color"].queryset = Color.objects.filter(business=business)
        self.fields["size"].queryset = Size.objects.filter(business=business).order_by("sort_order", "name")


class VariantReceivingForm(VariantForm):
    qty = forms.IntegerField(min_value=0, required=False)


class VariantEditForm(forms.Form):
    variant_id = forms.IntegerField(widget=forms.HiddenInput(), required=False)
    color = forms.ModelChoiceField(queryset=Color.objects.none(), required=False)
    size = forms.ModelChoiceField(queryset=Size.objects.none(), required=False)
    sell_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)
    purchase_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)
    barcode = forms.CharField(max_length=64, required=False)
    is_active = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        can_edit_purchase = kwargs.pop("can_edit_purchase", False)
        super().__init__(*args, **kwargs)
        self.fields["color"].queryset = Color.objects.filter(business=business)
        self.fields["size"].queryset = Size.objects.filter(business=business).order_by("sort_order", "name")
        if not can_edit_purchase:
            self.fields.pop("purchase_price")

    def clean(self):
        cleaned = super().clean()
        variant_id = cleaned.get("variant_id")
        barcode = (cleaned.get("barcode") or "").strip()
        if variant_id and not barcode:
            self.add_error("barcode", "Штрихкод обязателен для существующего варианта.")
        return cleaned


class ColorImageForm(forms.Form):
    color = forms.ModelChoiceField(queryset=Color.objects.none())
    images = MultiImageField(
        required=False,
        widget=MultiImageInput(attrs={"multiple": True}),
    )

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        super().__init__(*args, **kwargs)
        self.fields["color"].queryset = Color.objects.filter(business=business)


class BaseVariantFormSet(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        seen = set()
        filled = 0
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            color = form.cleaned_data.get("color")
            size = form.cleaned_data.get("size")
            sell_price = form.cleaned_data.get("sell_price")
            if not color and not size and sell_price is None:
                continue
            filled += 1
            if color and size:
                key = (color.id, size.id)
                if key in seen:
                    raise forms.ValidationError("Дублирующиеся варианты недопустимы.")
                seen.add(key)
        if filled == 0:
            raise forms.ValidationError("Добавьте хотя бы один вариант.")


class BaseVariantEditFormSet(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        seen = set()
        for form in self.forms:
            if not form.cleaned_data:
                continue
            if form.cleaned_data.get("DELETE"):
                continue
            color = form.cleaned_data.get("color")
            size = form.cleaned_data.get("size")
            sell_price = form.cleaned_data.get("sell_price")
            barcode = (form.cleaned_data.get("barcode") or "").strip()
            variant_id = form.cleaned_data.get("variant_id")
            has_payload = any([color, size, sell_price is not None, barcode, variant_id])
            if not has_payload:
                continue
            if not color or not size:
                raise forms.ValidationError("Укажите цвет и размер для всех вариантов.")
            if sell_price is None:
                raise forms.ValidationError("Укажите цену продажи для всех вариантов.")
            key = (color.id, size.id)
            if key in seen:
                raise forms.ValidationError("Дублирующиеся варианты недопустимы.")
            seen.add(key)


def build_variant_formset(*, data=None, prefix="variants", business, with_qty=False):
    form_class = VariantReceivingForm if with_qty else VariantForm
    formset_class = formset_factory(
        form_class,
        formset=BaseVariantFormSet,
        extra=1,
        can_delete=True,
    )
    return formset_class(data=data, prefix=prefix, form_kwargs={"business": business})


def build_variant_edit_formset(*, data=None, prefix="variants", business, variants=None, can_edit_purchase=False):
    formset_class = formset_factory(
        VariantEditForm,
        formset=BaseVariantEditFormSet,
        extra=1,
        can_delete=True,
    )
    initial = []
    for variant in variants or []:
        initial.append(
            {
                "variant_id": variant.id,
                "color": variant.color_id,
                "size": variant.size_id,
                "sell_price": variant.sell_price,
                "purchase_price": variant.purchase_price,
                "barcode": variant.barcode,
                "is_active": variant.is_active,
            }
        )
    return formset_class(
        data=data,
        prefix=prefix,
        initial=initial,
        form_kwargs={"business": business, "can_edit_purchase": can_edit_purchase},
    )


def build_color_image_formset(*, data=None, files=None, prefix="colors", business):
    formset_class = formset_factory(ColorImageForm, extra=1, can_delete=True)
    return formset_class(data=data, files=files, prefix=prefix, form_kwargs={"business": business})
