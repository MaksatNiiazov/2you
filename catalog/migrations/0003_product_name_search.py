import unicodedata

from django.db import migrations, models


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def populate_search_names(apps, schema_editor):
    Product = apps.get_model("catalog", "Product")
    batch = []
    for product in Product.objects.only("pk", "name").iterator(chunk_size=1000):
        product.name_search = normalize(product.name)
        batch.append(product)
        if len(batch) == 1000:
            Product.objects.bulk_update(batch, ["name_search"], batch_size=1000)
            batch = []
    if batch:
        Product.objects.bulk_update(batch, ["name_search"], batch_size=1000)


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_alter_productvariant_on_hand_qty_and_more")]

    operations = [
        migrations.AddField(
            model_name="product",
            name="name_search",
            field=models.CharField(blank=True, db_index=True, default="", editable=False, max_length=255),
        ),
        migrations.RunPython(populate_search_names, migrations.RunPython.noop),
    ]
