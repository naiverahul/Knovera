import django.core.validators
import django.db.models.deletion
from decimal import Decimal
from django.db import migrations, models


STANDARD_UNITS = [
    ("NOS", "Numbers", False),
    ("PCS", "Pieces", False),
    ("KG", "Kilogram", True),
    ("G", "Gram", True),
    ("MTR", "Meter", False),
    ("CM", "Centimeter", False),
    ("LTR", "Litre", False),
    ("ML", "Millilitre", False),
    ("BOX", "Box", False),
    ("SET", "Set", False),
    ("ROLL", "Roll", False),
    ("BAG", "Bag", False),
    ("PAIR", "Pair", False),
    ("DOZ", "Dozen", False),
]


def seed_units_and_map_products(apps, schema_editor):
    Unit = apps.get_model("core", "Unit")
    Product = apps.get_model("core", "Product")

    for code, name, is_weight in STANDARD_UNITS:
        Unit.objects.update_or_create(
            code=code,
            defaults={
                "name": name,
                "is_weight": is_weight,
                "is_standard": True,
                "is_active": True,
            },
        )

    for p in Product.objects.all():
        code = (getattr(p, "unit_code", None) or "NOS").strip().upper() or "NOS"
        u = Unit.objects.filter(code=code).first()
        if not u:
            u = Unit.objects.create(
                code=code, name=code, is_weight=False, is_standard=False, is_active=True,
            )
        p.unit_id = u.id
        p.save(update_fields=["unit_id"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0008_product_unit_delete_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="Unit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(max_length=16, unique=True)),
                ("name", models.CharField(max_length=40)),
                (
                    "is_weight",
                    models.BooleanField(
                        default=False,
                        help_text="If true, stock movements use kg column; else units column.",
                    ),
                ),
                ("is_standard", models.BooleanField(default=False)),
                ("is_active", models.BooleanField(default=True)),
            ],
            options={"ordering": ["code"]},
        ),
        migrations.RenameField(
            model_name="product",
            old_name="unit",
            new_name="unit_code",
        ),
        migrations.AddField(
            model_name="product",
            name="unit",
            field=models.ForeignKey(
                blank=True,
                help_text="Unit of measure — used in billing, dispatch, production, BOM.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="products",
                to="core.unit",
            ),
        ),
        migrations.RenameField(
            model_name="bomline",
            old_name="qty_kg_per_unit",
            new_name="qty_per_unit",
        ),
        migrations.AlterField(
            model_name="bomline",
            name="qty_per_unit",
            field=models.DecimalField(
                decimal_places=4,
                help_text="Qty of raw material (in raw's unit) consumed to make one finished unit.",
                max_digits=12,
                validators=[django.core.validators.MinValueValidator(Decimal("0.0001"))],
            ),
        ),
        migrations.RunPython(seed_units_and_map_products, noop_reverse),
        migrations.RemoveField(
            model_name="product",
            name="unit_code",
        ),
    ]
