from django.db import migrations

PERMISSIONS = [
    ("users.view", "View users"),
    ("users.manage", "Manage users (block, unblock, edit)"),
    ("roles.view", "View roles and permissions"),
    ("roles.manage", "Manage roles and permissions"),
    ("plans.manage", "Manage subscription plans"),
    ("subscriptions.manage", "Manage subscriptions"),
    ("payments.review", "Review payment requests"),
    ("providers.manage", "Manage AI providers"),
    ("models.manage", "Manage AI models"),
    ("projects.view_all", "View all projects"),
    ("projects.manage", "Manage all projects"),
    ("chats.view_all", "View all chats"),
    ("notifications.send", "Send notifications"),
    ("audit.view", "View audit logs"),
    ("settings.manage", "Manage system settings"),
    ("api_explorer.use", "Use API explorer and tester"),
]
ROLE_PERMISSIONS = {
    "super_admin": [p[0] for p in PERMISSIONS],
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


def seed_permissions(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    perm_objs = {}
    for codename, desc in PERMISSIONS:
        p, _ = Permission.objects.get_or_create(codename=codename, defaults={"description": desc})
        perm_objs[codename] = p
    for role_name, codes in ROLE_PERMISSIONS.items():
        role = Role.objects.filter(name=role_name).first()
        if role:
            role.permissions.set([perm_objs[c] for c in codes])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]
    operations = [migrations.RunPython(seed_permissions, noop)]
