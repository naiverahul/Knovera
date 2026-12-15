"""Tell the ERP sync listener when stock rows change here.

Each statement that changes core_stockledger sends NOTIFY orflax_sync; the
listener (manage.py sync_erp --listen) posts dispatches and returns to the ERP
within a second. With no listener it does nothing.
"""

from django.db import migrations

FUNCTION = """
CREATE OR REPLACE FUNCTION orflax_notify_sync() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('orflax_sync', TG_TABLE_NAME);
    RETURN NULL;
END $$;
"""


def add(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(FUNCTION)
    schema_editor.execute("DROP TRIGGER IF EXISTS orflax_notify_sync ON core_stockledger")
    schema_editor.execute(
        "CREATE TRIGGER orflax_notify_sync AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON core_stockledger"
        " FOR EACH STATEMENT EXECUTE FUNCTION orflax_notify_sync()"
    )


def remove(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("DROP TRIGGER IF EXISTS orflax_notify_sync ON core_stockledger")
    schema_editor.execute("DROP FUNCTION IF EXISTS orflax_notify_sync()")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0097_erp_link"),
    ]

    operations = [migrations.RunPython(add, remove)]
