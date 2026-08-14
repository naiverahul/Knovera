from django.db import migrations, models
import django.db.models.deletion


def convert_codes_and_types(apps, schema_editor):
    """Existing products become Standard with SPRO######## codes."""
    Product = apps.get_model("core", "Product")

    for i, p in enumerate(Product.objects.all().order_by("id"), start=1):
        p.code = f"TMP{i:08d}"
        p.save(update_fields=["code"])

    for i, p in enumerate(Product.objects.all().order_by("id"), start=1):
        p.product_type = "standard"
        p.party_id = None
        p.code = f"SPRO{i:08d}"
        p.save(update_fields=["code", "product_type", "party_id"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0006_product_code_no_kind"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="product_type",
            field=models.CharField(
                choices=[("standard", "Standard"), ("customised", "Customised")],
                default="standard",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="product",
            name="party",
            field=models.ForeignKey(
                blank=True,
                help_text="Required for customised products — link to customer or supplier.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="custom_products",
                to="core.party",
            ),
        ),
        migrations.AlterField(
            model_name="product",
            name="name",
            field=models.CharField(max_length=120),
        ),
        migrations.RunPython(convert_codes_and_types, noop_reverse),
        migrations.AlterField(
            model_name="product",
            name="code",
            field=models.CharField(
                help_text="Unique immutable code. Auto SPRO00000001 / CPRO00000001 — never changed after create.",
                max_length=16,
                unique=True,
            ),
        ),
        migrations.AlterModelOptions(
            name="product",
            options={"ordering": ["product_type", "name"]},
        ),
    ]
