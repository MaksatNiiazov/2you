from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("pos", "0002_saleitem_unit_cost_salereceipt_idempotency_key_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="salereceipt",
            name="cash_desk",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="receipts",
                to="pos.cashdesksession",
            ),
        ),
    ]
