from django.db import migrations

# 适用于平台、业务和所有子策略。固定开关写入实际值，由单据自身逻辑决定的开关置空。
FIXED_SWITCH_CORRECTIONS = {
    **{
        ticket_type: {"need_itsm": False}
        for ticket_type in (
            "CLOUD_DBHA_ADD",
            "CLOUD_DBHA_REDUCE",
            "CLOUD_DBHA_RELOAD",
            "CLOUD_DBHA_REPLACE",
            "CLOUD_DNS_ADD",
            "CLOUD_DNS_REDUCE",
            "CLOUD_DNS_RELOAD",
            "CLOUD_DNS_REPLACE",
            "CLOUD_DRS_ADD",
            "CLOUD_DRS_REDUCE",
            "CLOUD_DRS_RELOAD",
            "CLOUD_DRS_REPLACE",
            "CLOUD_NGINX_RELOAD",
            "CLOUD_NGINX_REPLACE",
            "CLOUD_REDIS_DTS_SERVER_ADD",
            "CLOUD_REDIS_DTS_SERVER_REDUCE",
            "MYSQL_DBHA_AF_TODO_REGISTER",
            "MYSQL_DBHA_AF_REPAIR_REPLICATE",
        )
    },
    **{
        ticket_type: {"need_itsm": False, "need_manual_confirm": False}
        for ticket_type in (
            "MYSQL_AUTHORIZE_RULES",
            "MYSQL_EXCEL_AUTHORIZE_RULES",
            "FAKE_TICKET",
            "TENDBCLUSTER_AUTHORIZE_RULES",
            "TENDBCLUSTER_EXCEL_AUTHORIZE_RULES",
        )
    },
    "MYSQL_CHECKSUM": {"need_itsm": True, "need_manual_confirm": None},
    "MYSQL_CHECKSUM_CRON": {"need_itsm": False, "need_manual_confirm": None},
    "MYSQL_DTS_CHECKSUM": {"need_itsm": False, "need_manual_confirm": None},
    "TENDBCLUSTER_CHECKSUM": {"need_itsm": True, "need_manual_confirm": None},
    "TENDBCLUSTER_CHECKSUM_CRON": {"need_itsm": False, "need_manual_confirm": None},
    "MYSQL_DUMP_DATA": {"need_itsm": None},
    "TENDBCLUSTER_DUMP_DATA": {"need_itsm": None},
    "MYSQL_ACCOUNT_RULE_CHANGE": {"need_itsm": None},
    "TENDBCLUSTER_ACCOUNT_RULE_CHANGE": {"need_itsm": None},
    "REDIS_CLUSTER_AUTOFIX": {"need_itsm": True},
    "REDIS_BACKUP_AUTO": {"need_itsm": False, "need_manual_confirm": True},
}

# 保留旧版迁移对不可编辑预设的修正范围。
PRESET_CONFIG_CORRECTIONS = {
    **{
        ticket_type: {"need_itsm": False, "need_manual_confirm": False}
        for ticket_type in (
            "CLOUD_SERVICE_APPLY",
            "RECYCLE_OLD_HOST",
            "SQLSERVER_AUTHORIZE_RULES",
            "SQLSERVER_EXCEL_AUTHORIZE_RULES",
        )
    },
    "RECYCLE_APPLY_HOST": {"need_itsm": False, "need_manual_confirm": True},
    # MySQL 和 TenDB Cluster 是否审批取决于导出参数，人工确认节点固定存在。
    "MYSQL_DUMP_DATA": {"need_manual_confirm": True},
    "TENDBCLUSTER_DUMP_DATA": {"need_manual_confirm": True},
    "SQLSERVER_DATA_EXPORT": {"need_itsm": True, "need_manual_confirm": True},
}


def apply_switch_corrections(configs, corrections):
    targets = configs.select_for_update().only("id", "ticket_type", "configs")
    targets = targets.filter(ticket_type__in=corrections)
    for target in targets.iterator(chunk_size=200):
        corrected = corrections[target.ticket_type]
        # 只合并需要修正的两个开关，保留超时配置和其他字段。
        if any(key not in target.configs or target.configs[key] is not value for key, value in corrected.items()):
            target.configs = {**target.configs, **corrected}
            target.save(using=configs.db, update_fields=["configs"])


def fix_preset_configs(apps, schema_editor):
    model = apps.get_model("ticket", "TicketFlowsConfig")
    configs = model.objects.using(schema_editor.connection.alias)
    apply_switch_corrections(configs.filter(editable=False), PRESET_CONFIG_CORRECTIONS)
    apply_switch_corrections(configs, FIXED_SWITCH_CORRECTIONS)


class Migration(migrations.Migration):
    dependencies = [("ticket", "0020_ticketsnapshot")]

    # 原值可能是错误的，回退 schema 时也保留已修正的配置。
    operations = [
        migrations.RunPython(fix_preset_configs, migrations.RunPython.noop, atomic=True),
    ]
