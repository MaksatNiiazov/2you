from django import template


register = template.Library()


@register.filter
def form_field(form, name):
    if not form:
        return ""
    try:
        return form[name]
    except Exception:
        return ""
