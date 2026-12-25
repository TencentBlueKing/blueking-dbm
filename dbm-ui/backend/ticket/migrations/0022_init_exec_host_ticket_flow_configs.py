from django.db import migrations

EXEC_HOST_TICKET_TYPES = ("EXEC_HOST_APPLY", "EXEC_HOST_DESTROY")
EXEC_HOST_GROUP = "common"
PLAT_BIZ_ID = 0


def _expire_config():
    from backend.ticket.constants import TICKET_EXPIRE_DEFAULT_CONFIG

    return {str(key): value for key, value in TICKET_EXPIRE_DEFAULT_CONFIG.items()}


def init_exec_host_ticket_flow_configs(apps, schema_editor):
    TicketFlowsConfig = apps.get_model("ticket", "TicketFlowsConfig")
    expire_config = _expire_config()
    for ticket_type in EXEC_HOST_TICKET_TYPES:
        if TicketFlowsConfig.objects.filter(bk_biz_id=PLAT_BIZ_ID, ticket_type=ticket_type).exists():
            continue
        TicketFlowsConfig.objects.create(
            bk_biz_id=PLAT_BIZ_ID,
            creator="admin",
            updater="admin",
            ticket_type=ticket_type,
            group=EXEC_HOST_GROUP,
            configs={
                "need_manual_confirm": False,
                "need_itsm": False,
                "expire_config": expire_config,
            },
        )


def rollback_exec_host_ticket_flow_configs(apps, schema_editor):
    TicketFlowsConfig = apps.get_model("ticket", "TicketFlowsConfig")
    TicketFlowsConfig.objects.filter(bk_biz_id=PLAT_BIZ_ID, ticket_type__in=EXEC_HOST_TICKET_TYPES).delete()


class Migration(migrations.Migration):
    dependencies = [("ticket", "0021_fix_preset_ticket_flow_configs")]

    operations = [
        migrations.RunPython(init_exec_host_ticket_flow_configs, rollback_exec_host_ticket_flow_configs),
    ]
