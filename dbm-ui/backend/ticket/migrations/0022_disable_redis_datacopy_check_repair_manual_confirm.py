from django.db import migrations


def disable_manual_confirm(apps, schema_editor):
    model = apps.get_model("ticket", "TicketFlowsConfig")
    db = schema_editor.connection.alias
    configs = model.objects.using(db).filter(ticket_type="REDIS_DATACOPY_CHECK_REPAIR")
    for config in configs.select_for_update().only("id", "configs").iterator(chunk_size=200):
        if config.configs.get("need_manual_confirm") is False:
            continue
        config.configs = {**config.configs, "need_manual_confirm": False}
        config.save(using=db, update_fields=["configs"])


class Migration(migrations.Migration):
    dependencies = [("ticket", "0021_fix_preset_ticket_flow_configs")]

    # Keep the corrected setting on rollback because the original values may differ.
    operations = [
        migrations.RunPython(disable_manual_confirm, migrations.RunPython.noop, atomic=True),
    ]
