from django.db import migrations, models
import django.db.models.deletion


ADD_COLUMNS = """
ALTER TABLE core_packingmaterial
    ADD COLUMN IF NOT EXISTS size integer NULL;
ALTER TABLE core_productionentryline
    ADD COLUMN IF NOT EXISTS reel_qty integer NULL;
ALTER TABLE core_productionentryline
    ADD COLUMN IF NOT EXISTS packing_material_id bigint NULL;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'prodentryline_packing_material_fk'
    ) THEN
        ALTER TABLE core_productionentryline
            ADD CONSTRAINT prodentryline_packing_material_fk
            FOREIGN KEY (packing_material_id) REFERENCES core_packingmaterial(id)
            DEFERRABLE INITIALLY DEFERRED;
    END IF;
END $$;
"""

DROP_COLUMNS = """
ALTER TABLE core_productionentryline DROP CONSTRAINT IF EXISTS prodentryline_packing_material_fk;
ALTER TABLE core_productionentryline DROP COLUMN IF EXISTS packing_material_id;
ALTER TABLE core_productionentryline DROP COLUMN IF EXISTS reel_qty;
ALTER TABLE core_packingmaterial DROP COLUMN IF EXISTS size;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0086_fulfill_drawn_sale_bookings"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="packingmaterial",
                    name="size",
                    field=models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="Reel size. Blank on unsized masters such as White / Black / Charak.",
                        null=True,
                    ),
                ),
                migrations.AddField(
                    model_name="productionentryline",
                    name="packing_material",
                    field=models.ForeignKey(
                        blank=True,
                        help_text="Reel on this entry. A record only — the reel stays in the plant.",
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="production_lines",
                        to="core.packingmaterial",
                    ),
                ),
                migrations.AddField(
                    model_name="productionentryline",
                    name="reel_qty",
                    field=models.PositiveIntegerField(
                        blank=True,
                        help_text="Number of reels. Does not move the packing ledger.",
                        null=True,
                    ),
                ),
            ],
            database_operations=[
                migrations.RunSQL(ADD_COLUMNS, DROP_COLUMNS),
            ],
        ),
    ]
