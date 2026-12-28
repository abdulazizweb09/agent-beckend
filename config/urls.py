import html

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

from apps.accounts.views import CustomTokenView, TaggedTokenRefreshView


def deny_public_receipts(request, rest=""):
    """Receipts are private and are only served by /api/payments/{id}/receipt/."""
    raise Http404


def docs_index(request):
    """Small landing page on the backend root with links to the API docs and panels."""
    frontend = (settings.FRONTEND_URL or "").rstrip("/")
    admin_url = f"{frontend}/admin/" if frontend else "/admin/"
    links = [
        ("Swagger UI (interactive API docs)", "/api/docs/", "Try every endpoint with the Authorize button."),
        ("ReDoc (API reference)", "/api/redoc/", "Readable API reference generated from the same schema."),
        ("OpenAPI schema", "/api/schema/", "Raw OpenAPI 3 document (JSON/YAML)."),
        ("SaaS Admin Panel (React app)", admin_url, "Users, roles, plans, payments, providers and settings. Sign in as an admin."),
        ("Django admin", "/admin/", "Django's built-in model admin."),
        ("Health check", "/api/system/health/", "Service and database health."),
    ]
    items = "\n".join(
        f'<li><a href="{html.escape(url)}">{html.escape(label)}</a>'
        f'<span class="u">{html.escape(url)}</span>'
        f'<span class="d">{html.escape(desc)}</span></li>'
        for label, url, desc in links
    )
    body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Multi-AI Project Builder API</title>
  <style>
    body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; }}
    main {{ max-width: 760px; margin: 0 auto; padding: 48px 20px; }}
    h1 {{ font-size: 24px; margin: 0 0 6px; }}
    p {{ color: #94a3b8; margin: 0 0 24px; font-size: 14px; }}
    ul {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 12px; }}
    li {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 14px 16px; }}
    a {{ color: #7dd3fc; font-size: 15px; font-weight: 600; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .u, .d {{ display: block; font-size: 12px; margin-top: 3px; }}
    .u {{ color: #cbd5e1; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
    .d {{ color: #94a3b8; }}
  </style>
</head>
<body>
  <main>
    <h1>Multi-AI Project Builder API</h1>
    <p>Backend is running. Open one of the links below.</p>
    <ul>
{items}
    </ul>
  </main>
</body>
</html>"""
    return HttpResponse(body)


def docs_redirect(request):
    return redirect("/api/docs/", permanent=False)


def redoc_redirect(request):
    return redirect("/api/redoc/", permanent=False)


urlpatterns = [
    path("", docs_index, name="docs-index"),
    path("swagger/", docs_redirect),
    path("swagger", docs_redirect),
    path("docs/", docs_redirect),
    path("docs", docs_redirect),
    path("redoc/", redoc_redirect),
    path("redoc", redoc_redirect),
    path("api/", docs_redirect),
    path("admin/", admin.site.urls),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    path("api/auth/token/", CustomTokenView.as_view(), name="token_obtain_pair"),
    path("api/auth/token/refresh/", TaggedTokenRefreshView.as_view(), name="token_refresh"),
    path("api/accounts/", include("apps.accounts.urls")),
    path("api/ai/", include("apps.ai_providers.urls")),
    path("api/projects/", include("apps.projects.urls")),
    path("api/chat/", include("apps.chat.urls")),
    path("api/subscriptions/", include("apps.subscriptions.urls")),
    path("api/payments/", include("apps.payments.urls")),
    path("api/notifications/", include("apps.notifications.urls")),
    path("api/audit/", include("apps.audit.urls")),
    path("api/system/", include("apps.system.urls")),
    path("media/receipts/<path:rest>", deny_public_receipts),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
