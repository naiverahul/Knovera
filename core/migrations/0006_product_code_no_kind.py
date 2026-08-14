from django.db import migrations, models
import django.db.models.deletion


def renumber_product_codes(apps, schema_editor):
    """Normalize all product codes to PRD00000001… (immutable going forward)."""
    Product = apps.get_model("core", "Product")

    for i, p in enumerate(Product.objects.all().order_by("id"), start=1):
        p.code = f"TMP{i:08d}"
        p.save(update_fields=["code"])

    for i, p in enumerate(Product.objects.all().order_by("id"), start=1):
        p.code = f"PRD{i:08d}"
        p.save(update_fields=["code"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0005_renumber_party_codes_immutable"),
    ]

    operations = [
        # Drop kind-based FK filters first (column still exists)
        migrations.AlterField(
            model_name="bomline",
            name="finished_product",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="bom_lines",
                to="core.product",
            ),
        ),
        migrations.AlterField(
            model_name="bomline",
            name="raw_material",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="used_in_boms",
                to="core.product",
            ),
        ),
        migrations.AlterField(
            model_name="entrybatch",
            name="product",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="entry_batches",
                to="core.product",
            ),
        ),
        migrations.AlterField(
            model_name="purchaseline",
            name="product",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                to="core.product",
            ),
        ),
        migrations.RemoveField(
            model_name="product",
            name="kind",
        ),
        migrations.RunPython(renumber_product_codes, noop_reverse),
        migrations.AlterField(
            model_name="product",
            name="code",
            field=models.CharField(
                help_text="Unique immutable code. Auto PRD00000001 — never changed after create.",
                max_length=16,
                unique=True,
            ),
        ),
    ]
