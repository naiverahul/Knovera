from django.db import migrations, models


def copy_category_goods_type(apps, schema_editor):
    Product = apps.get_model("core", "Product")
    for product in Product.objects.select_related("category").iterator():
        current = product.goods_type or ""
        if current:
            continue
        cat = product.category
        if cat is None or not cat.goods_type:
            continue
        product.goods_type = cat.goods_type
        product.save(update_fields=["goods_type"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0075_purchaseline_packing_material"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="goods_type",
            field=models.CharField(
                blank=True,
                choices=[
                    ("raw_material", "Raw Material"),
                    ("finished_goods", "Finished Goods"),
                ],
                db_index=True,
                default="",
                help_text="Raw Material or Finished Goods. Set on the product, not a category.",
                max_length=20,
            ),
        ),
        migrations.RunPython(copy_category_goods_type, migrations.RunPython.noop),
    ]
