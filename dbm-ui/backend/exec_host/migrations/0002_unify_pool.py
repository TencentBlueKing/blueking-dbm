import django.db.models.deletion
from django.db import migrations, models


def _table_exists(schema_editor, table):
    return table in schema_editor.connection.introspection.table_names()


def copy_legacy_pool(apps, schema_editor):
    if not _table_exists(schema_editor, "db_proxy_exechost"):
        return
    ExecHost = apps.get_model("exec_host", "ExecHost")
    ExecHostLease = apps.get_model("exec_host", "ExecHostLease")
    ExecHostRegionGroup = apps.get_model("exec_host", "ExecHostRegionGroup")
    LegacyHost = apps.get_model("db_proxy", "ExecHost")
    LegacyLease = apps.get_model("db_proxy", "ExecHostLease")
    LegacyGroup = apps.get_model("db_proxy", "ExecHostRegionGroup")

    id_map = {}
    for old in LegacyHost.objects.all():
        host = None
        if old.bk_host_id:
            host = ExecHost.objects.filter(bk_host_id=old.bk_host_id).first()
        if not host:
            host = ExecHost.objects.filter(ip=old.ip, bk_cloud_id=old.bk_cloud_id).exclude(status="destroyed").first()
        defaults = {
            "bk_host_id": old.bk_host_id,
            "bk_cloud_id": old.bk_cloud_id,
            "ip": old.ip,
            "region": old.region or "",
            "bk_sub_zone": old.bk_sub_zone or "",
            "bk_sub_zone_id": old.bk_sub_zone_id or 0,
            "status": old.status or "running",
            "max_slots": old.max_slots or 4,
            "used_slots": old.used_slots or 0,
            "remark": old.remark or "",
            "creator": old.creator or "system",
            "updater": old.updater or "system",
        }
        if host:
            for field, value in defaults.items():
                setattr(host, field, value)
            if not host.name:
                host.name = old.ip
            host.save()
        else:
            host = ExecHost.objects.create(name=old.ip, **defaults)
        id_map[old.id] = host.id

    for old in LegacyGroup.objects.all():
        ExecHostRegionGroup.objects.update_or_create(
            name=old.name,
            defaults={
                "regions": old.regions or [],
                "is_enabled": old.is_enabled,
                "creator": old.creator or "system",
                "updater": old.updater or "system",
            },
        )

    for old in LegacyLease.objects.all():
        new_host_id = id_map.get(old.exec_host_id)
        if not new_host_id:
            continue
        ExecHostLease.objects.update_or_create(
            root_id=old.root_id,
            cluster_id=old.cluster_id,
            defaults={
                "exec_host_id": new_host_id,
                "ticket_id": old.ticket_id,
                "scene": old.scene or "",
                "status": old.status,
                "released_at": old.released_at,
                "creator": old.creator or "system",
                "updater": old.updater or "system",
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ("exec_host", "0001_initial"),
        ("db_proxy", "0004_exechost_pool"),
    ]

    operations = [
        migrations.AddField(
            model_name="exechost",
            name="bk_host_id",
            field=models.BigIntegerField(blank=True, null=True, unique=True, verbose_name="主机 ID"),
        ),
        migrations.AddField(
            model_name="exechost",
            name="region",
            field=models.CharField(db_index=True, default="", max_length=64, verbose_name="地域"),
        ),
        migrations.AddField(
            model_name="exechost",
            name="bk_sub_zone",
            field=models.CharField(blank=True, default="", max_length=64, verbose_name="园区"),
        ),
        migrations.AddField(
            model_name="exechost",
            name="bk_sub_zone_id",
            field=models.IntegerField(default=0, verbose_name="园区 ID"),
        ),
        migrations.AddField(
            model_name="exechost",
            name="max_slots",
            field=models.PositiveIntegerField(default=4, verbose_name="最大并发槽位"),
        ),
        migrations.AddField(
            model_name="exechost",
            name="used_slots",
            field=models.PositiveIntegerField(default=0, verbose_name="已占用槽位"),
        ),
        migrations.AddField(
            model_name="exechost",
            name="remark",
            field=models.CharField(blank=True, default="", max_length=255, verbose_name="备注"),
        ),
        migrations.AlterField(
            model_name="exechost",
            name="bk_cloud_id",
            field=models.IntegerField(db_index=True, default=0, verbose_name="云区域ID"),
        ),
        migrations.AlterField(
            model_name="exechost",
            name="name",
            field=models.CharField(default="", max_length=64, verbose_name="名称"),
        ),
        migrations.AlterField(
            model_name="exechost",
            name="status",
            field=models.CharField(
                choices=[
                    ("deploying", "deploying"),
                    ("running", "running"),
                    ("unavailable", "unavailable"),
                    ("destroying", "destroying"),
                    ("destroyed", "destroyed"),
                ],
                default="running",
                max_length=32,
                verbose_name="状态",
            ),
        ),
        migrations.CreateModel(
            name="ExecHostRegionGroup",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("creator", models.CharField(max_length=64, verbose_name="创建人")),
                ("create_at", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("updater", models.CharField(max_length=64, verbose_name="修改人")),
                ("update_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                ("name", models.CharField(max_length=64, unique=True, verbose_name="分组名称")),
                ("regions", models.JSONField(default=list, verbose_name="地域列表")),
                ("is_enabled", models.BooleanField(default=True, verbose_name="是否启用")),
            ],
            options={
                "verbose_name": "执行机共享地域组",
                "verbose_name_plural": "执行机共享地域组",
            },
        ),
        migrations.CreateModel(
            name="ExecHostLease",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("creator", models.CharField(max_length=64, verbose_name="创建人")),
                ("create_at", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("updater", models.CharField(max_length=64, verbose_name="修改人")),
                ("update_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                ("root_id", models.CharField(db_index=True, max_length=64, verbose_name="流程 root_id")),
                ("ticket_id", models.BigIntegerField(blank=True, db_index=True, null=True, verbose_name="单据 ID")),
                ("scene", models.CharField(default="", max_length=64, verbose_name="使用场景")),
                ("cluster_id", models.BigIntegerField(default=0, verbose_name="目标集群 ID")),
                (
                    "status",
                    models.CharField(
                        choices=[("acquired", "acquired"), ("released", "released")],
                        default="acquired",
                        max_length=32,
                        verbose_name="状态",
                    ),
                ),
                ("released_at", models.DateTimeField(blank=True, null=True, verbose_name="释放时间")),
                (
                    "exec_host",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="leases",
                        to="exec_host.exechost",
                    ),
                ),
            ],
            options={
                "verbose_name": "执行机槽位租约",
                "verbose_name_plural": "执行机槽位租约",
                "unique_together": {("root_id", "cluster_id")},
            },
        ),
        migrations.RunPython(copy_legacy_pool, migrations.RunPython.noop),
    ]
