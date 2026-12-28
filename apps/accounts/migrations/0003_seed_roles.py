from django.db import migrations

ROLE_DESCRIPTIONS = {
    "super_admin": "Super Admin",
    "admin": "Admin",
    "moderator": "Moderator",
    "support": "Support",
    "user": "User",
}
PERMISSIONS = [
    "users.view", "users.manage", "roles.view", "roles.manage", "plans.manage",
    "subscriptions.manage", "payments.review", "providers.manage", "models.manage",
    "projects.view_all", "projects.manage", "chats.view_all", "notifications.send",
    "audit.view", "settings.manage", "api_explorer.use",
]
ROLE_PERMISSIONS = {
    "super_admin": PERMISSIONS,
    "admin": [
        "users.view", "users.manage", "roles.view", "plans.manage", "subscriptions.manage",
        "payments.review", "providers.manage", "models.manage", "projects.view_all",
        "projects.manage", "chats.view_all", "notifications.send", "audit.view",
        "settings.manage", "api_explorer.use",
    ],
    "moderator": ["users.view", "projects.view_all", "projects.manage", "chats.view_all"],
    "support": ["users.view", "payments.review", "projects.view_all"],
    "user": [],
}


def seed_roles(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    for name, desc in ROLE_DESCRIPTIONS.items():
        Role.objects.get_or_create(name=name, defaults={"description": desc, "is_system": True})
    perm_map = {p.codename: p for p in Permission.objects.all()}
    for role_name, codes in ROLE_PERMISSIONS.items():
        role = Role.objects.get(name=role_name)
        role.permissions.set([perm_map[c] for c in codes if c in perm_map])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_rbac_permissions")]
    operations = [migrations.RunPython(seed_roles, noop)]
