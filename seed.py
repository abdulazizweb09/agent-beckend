import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from apps.accounts.models import Permission, Role, User, UserProfile
from apps.ai_providers.models import AIProvider
from apps.subscriptions.models import Plan
from apps.system.models import SystemSetting

ROLE_DESCRIPTIONS = {
    "super_admin": "Super Admin",
    "admin": "Admin",
    "moderator": "Moderator",
    "support": "Support",
    "user": "User",
}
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
    ("chats.manage", "Archive and delete any user chat"),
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
        "projects.manage", "chats.view_all", "chats.manage", "notifications.send", "audit.view",
        "settings.manage", "api_explorer.use",
    ],
    "moderator": ["users.view", "projects.view_all", "projects.manage", "chats.view_all"],
    "support": ["users.view", "payments.review", "projects.view_all"],
    "user": [],
}

for name, desc in ROLE_DESCRIPTIONS.items():
    Role.objects.get_or_create(name=name, defaults={"description": desc, "is_system": True})

perm_objs = {}
for codename, desc in PERMISSIONS:
    p, _ = Permission.objects.get_or_create(codename=codename, defaults={"description": desc})
    perm_objs[codename] = p
for role_name, codes in ROLE_PERMISSIONS.items():
    role = Role.objects.get(name=role_name)
    role.permissions.set([perm_objs[c] for c in codes])

providers = [
    ("openai", "OpenAI", "openai", "https://api.openai.com/v1"),
    ("gemini", "Google Gemini", "gemini", ""),
    ("anthropic", "Anthropic Claude", "anthropic", "https://api.anthropic.com"),
]
for slug, name, ptype, base in providers:
    AIProvider.objects.get_or_create(
        slug=slug,
        defaults={"name": name, "provider_type": ptype, "api_base_url": base, "is_active": True},
    )

free, _ = Plan.objects.get_or_create(
    slug="free",
    defaults={
        "name": "Free", "description": "Free tier", "price": 0, "currency": "USD",
        "duration_days": 365, "project_credits": 3, "active_projects_limit": 1, "priority": 0,
        "features": ["3 project credits", "1 active project", "All AI providers"], "is_active": True, "display_order": 1,
    },
)
pro, _ = Plan.objects.get_or_create(
    slug="pro",
    defaults={
        "name": "Pro", "description": "Pro tier", "price": 29, "currency": "USD",
        "duration_days": 30, "project_credits": 30, "active_projects_limit": 3, "priority": 1,
        "features": ["30 project credits", "3 active projects", "Priority support"], "is_active": True, "display_order": 2,
    },
)
mx, _ = Plan.objects.get_or_create(
    slug="max",
    defaults={
        "name": "Max", "description": "Max tier", "price": 99, "currency": "USD",
        "duration_days": 30, "project_credits": 100, "active_projects_limit": 10, "priority": 2,
        "features": ["100 project credits", "10 active projects", "Priority support"], "is_active": True, "display_order": 3,
    },
)
for plan in Plan.objects.all():
    plan.available_providers.set(AIProvider.objects.all())

defaults = [
    ("site_name", "Multi-AI Project Builder", "Site name"),
    ("support_email", "support@example.com", "Support email"),
    ("registration_enabled", "true", "Registration enabled"),
    ("google_login_enabled", "true", "Google login enabled"),
    ("maintenance_mode", "false", "Maintenance mode"),
    ("max_task_retries", "3", "Default maximum retries per task"),
]
for k, v, d in defaults:
    SystemSetting.objects.get_or_create(key=k, defaults={"value": v, "description": d})

admin_email = os.environ.get("SEED_ADMIN_EMAIL")
admin_password = os.environ.get("SEED_ADMIN_PASSWORD")
if admin_email and admin_password and not User.objects.filter(email=admin_email).exists():
    u = User.objects.create_superuser(email=admin_email, username="admin", password=admin_password)
    role = Role.objects.get(name="super_admin")
    u.roles.add(role)
    UserProfile.objects.get_or_create(user=u)
    print(f"Created superuser {admin_email}")
elif not User.objects.filter(email__iexact="admin@example.com").exists():
    print("No admin created. Set SEED_ADMIN_EMAIL and SEED_ADMIN_PASSWORD to create one.")

print("Seed done")
