from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("db_proxy", "0004_exechost_pool"),
        ("exec_host", "0002_unify_pool"),
    ]

    operations = [
        migrations.DeleteModel(name="ExecHostLease"),
        migrations.DeleteModel(name="ExecHostRegionGroup"),
        migrations.DeleteModel(name="ExecHost"),
    ]
