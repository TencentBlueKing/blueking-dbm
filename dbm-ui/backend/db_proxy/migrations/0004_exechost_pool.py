# Generated manually for ExecHost pool

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("db_proxy", "0003_auto_20240621_1216"),
    ]

    operations = [
        migrations.CreateModel(
            name="ExecHost",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("creator", models.CharField(max_length=64, verbose_name="创建人")),
                ("create_at", models.DateTimeField(auto_now_add=True, verbose_name="创建时间")),
                ("updater", models.CharField(max_length=64, verbose_name="修改人")),
                ("update_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                ("bk_cloud_id", models.IntegerField(db_index=True, default=0, verbose_name="云区域 ID")),
                ("bk_host_id", models.BigIntegerField(unique=True, verbose_name="主机 ID")),
                ("ip", models.GenericIPAddressField(verbose_name="IP")),
                ("region", models.CharField(db_index=True, default="", max_length=64, verbose_name="地域")),
                ("bk_sub_zone", models.CharField(blank=True, default="", max_length=64, verbose_name="园区")),
                ("bk_sub_zone_id", models.IntegerField(default=0, verbose_name="园区 ID")),
                (
                    "status",
                    models.CharField(
                        choices=[("running", "running"), ("unavailable", "unavailable")],
                        default="running",
                        max_length=32,
                        verbose_name="状态",
                    ),
                ),
                ("max_slots", models.PositiveIntegerField(default=4, verbose_name="最大并发槽位")),
                ("used_slots", models.PositiveIntegerField(default=0, verbose_name="已占用槽位")),
                ("remark", models.CharField(blank=True, default="", max_length=255, verbose_name="备注")),
            ],
            options={
                "verbose_name": "执行机池（ExecHost）",
                "verbose_name_plural": "执行机池（ExecHost）",
                "unique_together": {("bk_cloud_id", "ip")},
            },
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
                        to="db_proxy.exechost",
                    ),
                ),
            ],
            options={
                "verbose_name": "执行机槽位租约",
                "verbose_name_plural": "执行机槽位租约",
                "unique_together": {("root_id", "cluster_id")},
            },
        ),
    ]
