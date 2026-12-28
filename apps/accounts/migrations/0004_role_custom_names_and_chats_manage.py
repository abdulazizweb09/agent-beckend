from django.db import migrations, models


def add_chats_manage(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    perm, _ = Permission.objects.get_or_create(
        codename="chats.manage",
        defaults={"description": "Archive and delete any user chat"},
    )
    for role_name in ("super_admin", "admin"):
        role = Role.objects.filter(name=role_name).first()
        if role:
            role.permissions.add(perm)


def remove_chats_manage(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Permission.objects.filter(codename="chats.manage").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_seed_roles"),
    ]

    operations = [
        migrations.AlterField(
            model_name="role",
            name="name",
            field=models.CharField(max_length=50, unique=True),
        ),
        migrations.RunPython(add_chats_manage, remove_chats_manage),
    ]
