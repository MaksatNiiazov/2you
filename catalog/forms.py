from django import forms
from django.contrib.auth import get_user_model
from django.forms import BaseFormSet, formset_factory
from django.forms.widgets import FileInput

from accounts.services import users_with_permission
from catalog.models import Color, PrintPattern, Size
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
    description = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)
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
    description = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)
    owner_admin = forms.ModelChoiceField(queryset=get_user_model().objects.none(), required=False)

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        super().__init__(*args, **kwargs)
        if business:
            self.fields["owner_admin"].queryset = users_with_permission(business, "admin.access")
        else:
            self.fields["owner_admin"].queryset = get_user_model().objects.none()


class VariantForm(forms.Form):
    colors = forms.ModelMultipleChoiceField(
        queryset=Color.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"size": 4}),
    )
    print_pattern = forms.ModelChoiceField(queryset=PrintPattern.objects.none(), required=False, empty_label="Без принта")
    size = forms.ModelChoiceField(queryset=Size.objects.none(), empty_label="Выберите")
    sell_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    purchase_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        super().__init__(*args, **kwargs)
        self.fields["colors"].queryset = Color.objects.filter(business=business, is_component=True).order_by("name")
        self.fields["print_pattern"].queryset = PrintPattern.objects.filter(business=business).order_by("name")
        self.fields["size"].queryset = Size.objects.filter(business=business).order_by("sort_order", "name")


class VariantReceivingForm(VariantForm):
    qty = forms.IntegerField(min_value=0, required=False)


class VariantEditForm(forms.Form):
    variant_id = forms.IntegerField(widget=forms.HiddenInput(), required=False)
    colors = forms.ModelMultipleChoiceField(
        queryset=Color.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"size": 4}),
    )
    print_pattern = forms.ModelChoiceField(queryset=PrintPattern.objects.none(), required=False, empty_label="Без принта")
    size = forms.ModelChoiceField(queryset=Size.objects.none(), empty_label="Выберите", required=False)
    sell_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)
    purchase_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)
    barcode = forms.CharField(
        max_length=64,
        required=False,
        widget=forms.TextInput(attrs={
            "readonly": "readonly",
            "aria-readonly": "true",
            "title": "Штрихкод назначается автоматически",
            "class": "variant-barcode-input",
        }),
    )
    is_active = forms.BooleanField(required=False)

    def __init__(self, *args, **kwargs):
        business = kwargs.pop("business")
        can_edit_purchase = kwargs.pop("can_edit_purchase", False)
        super().__init__(*args, **kwargs)
        self.fields["colors"].queryset = Color.objects.filter(business=business, is_component=True).order_by("name")
        self.fields["print_pattern"].queryset = PrintPattern.objects.filter(business=business).order_by("name")
        self.fields["size"].queryset = Size.objects.filter(business=business).order_by("sort_order", "name")
        self.fields["barcode"].disabled = True
        self.fields["barcode"].widget.attrs["placeholder"] = "Назначится при сохранении"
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
        self.fields["color"].empty_label = "Выберите цвет"
        self.fields["color"].queryset = Color.objects.filter(business=business, is_component=True).order_by("name")


class BaseVariantFormSet(BaseFormSet):
    def clean(self):
        if any(self.errors):
            return
        seen = set()
        filled = 0
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            colors = form.cleaned_data.get("colors")
            print_pattern = form.cleaned_data.get("print_pattern")
            size = form.cleaned_data.get("size")
            sell_price = form.cleaned_data.get("sell_price")
            if not colors and not print_pattern and not size and sell_price is None:
                continue
            filled += 1
            if size:
                key = (tuple(sorted(color.id for color in colors)), print_pattern.id if print_pattern else None, size.id)
                if key in seen:
                    form.add_error("size", "Такой размер с этими цветами и принтом уже есть.")
                seen.add(key)
        if filled == 0:
            raise forms.ValidationError("Добавьте хотя бы один вариант.")


class BaseVariantEditFormSet(BaseFormSet):
    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        if index is None and self.initial:
            first = self.initial[0]
            prices = {"sell_price": first["sell_price"]}
            if kwargs["can_edit_purchase"]:
                prices["purchase_price"] = first["purchase_price"]
            kwargs["initial"] = prices
        return kwargs

    def clean(self):
        if any(self.errors):
            return
        seen = set()
        for form in self.forms:
            if not form.cleaned_data:
                continue
            if form.cleaned_data.get("DELETE"):
                continue
            colors = form.cleaned_data.get("colors")
            print_pattern = form.cleaned_data.get("print_pattern")
            size = form.cleaned_data.get("size")
            sell_price = form.cleaned_data.get("sell_price")
            barcode = (form.cleaned_data.get("barcode") or "").strip()
            variant_id = form.cleaned_data.get("variant_id")
            if not variant_id and not colors and not print_pattern and not size and self.initial and (
                form.add_prefix("new_row") not in self.data
            ):
                # Older open pages submit an extra blank row with inherited prices.
                first = self.initial[0]
                if sell_price == first["sell_price"] and (
                    "purchase_price" not in form.fields or form.cleaned_data.get("purchase_price") == first["purchase_price"]
                ):
                    form.cleaned_data.clear()
                    continue
            has_payload = any([colors, print_pattern, size, sell_price is not None, barcode, variant_id])
            if not has_payload:
                continue
            if not size:
                form.add_error("size", "Выберите размер.")
            if sell_price is None:
                form.add_error("sell_price", "Укажите цену продажи.")
            if not size or sell_price is None:
                continue
            key = (tuple(sorted(color.id for color in colors)), print_pattern.id if print_pattern else None, size.id)
            if key in seen:
                form.add_error("size", "Такой размер с этими цветами и принтом уже есть.")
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
        extra=0,
        can_delete=True,
    )
    initial = []
    for variant in variants or []:
        initial.append(
            {
                "variant_id": variant.id,
                "colors": [color.id for color in variant.color_components if color.name != "Не указан"],
                "print_pattern": variant.print_pattern_id,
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
