# API Documentation

Base URL (dev): `http://localhost:8001/api`

Interactive documentation (generated from the live schema with drf-spectacular, no duplicate system):

- OpenAPI schema: `/api/schema/`
- Swagger UI: `/api/docs/` — click **Authorize**, paste the JWT access token into `jwtAuth (http, Bearer)`, then use **Try it out** on any endpoint.
- ReDoc: `/api/redoc/`
- Aliases: `/swagger/` and `/docs/` redirect to `/api/docs/`; `/redoc/` redirects to `/api/redoc/`; the backend root `/` is a small index page with links to all docs and panels.
- Offline assets: Swagger UI and ReDoc JS/CSS are vendored in `backend/static/vendor/` (served from `/static/vendor/...`), so the docs load without any CDN. In Vite dev the `/static` path is proxied to the backend.
- Admin API Explorer (in-app): Admin Panel → API Explorer — endpoint inventory with method, path, permissions, parameters, request/response schemas, examples, WebSocket event docs and a **Try it out** tester.

Current schema: **89 paths, 139 operations**, `python manage.py spectacular --file schema.yml --validate` reports **0 warnings, 0 errors**. Every operation has a summary, description, tag, access notes and request/success examples; 400/401/403/404 `ErrorResponse` responses are added by the `apps.api_docs.add_error_responses` hook.

## Authentication

JWT via `Authorization: Bearer <access>`. Access lifetime 30 min, refresh 7 days, rotation + blacklist enabled. The schema declares `jwtAuth` (Bearer); login/register/public endpoints have `security: []`.

| Method | Path | Notes |
|---|---|---|
| POST | `/api/accounts/register/` | email, username, password, password2; assigns Free plan if configured; 403 when registration is disabled |
| POST | `/api/accounts/login/` | email + password → access, refresh |
| POST | `/api/auth/token/` | same token pair endpoint |
| POST | `/api/auth/token/refresh/` | rotate refresh token (`tagged` as Authentication) |
| POST | `/api/accounts/logout/` | blacklist refresh token |
| GET/PUT/PATCH | `/api/accounts/profile/` | current user + profile |
| POST | `/api/accounts/change-password/` | old_password, new_password, new_password2 |
| POST | `/api/accounts/verify-email/` | token |
| POST | `/api/accounts/verify-email/resend/` | authenticated |
| POST | `/api/accounts/forgot-password/` | always same generic response |
| POST | `/api/accounts/reset-password/` | token, password |
| POST | `/api/accounts/google/` | Google ID token credential |
| GET | `/api/accounts/google/config/` | public client id / enabled flag |

Email/reset tokens are only included in responses when `DEBUG=True` and `EXPOSE_AUTH_TOKENS=True`.

## Accounts admin (RBAC)

Permission constants (17 codes): `users.view`, `users.manage`, `roles.view`, `roles.manage`, `plans.manage`, `subscriptions.manage`, `payments.review`, `providers.manage`, `models.manage`, `projects.view_all`, `projects.manage`, `chats.view_all`, `chats.manage`, `notifications.send`, `audit.view`, `settings.manage`, `api_explorer.use`.

System roles: `super_admin` (all), `admin`, `moderator`, `support`, `user`. Custom roles can be created with any unique name (normalized to lowercase underscores). `super_admin` is a superuser-equivalent role; protected accounts and system roles cannot be deleted by non-super admins. Escalation (granting permissions/roles you do not hold) is rejected.

| Method | Path | Permission |
|---|---|---|
| GET | `/api/accounts/users/` | `users.view`; search email/username/name; filters `is_blocked`, `is_active`, `is_email_verified`, `roles__name`; ordering; pagination |
| POST | `/api/accounts/users/` | `users.manage`; body: `email`, `username`, `password`, `first_name?`, `last_name?`, `roles?` (names), `is_active?`, `is_email_verified?`; password hashed with Django's hasher; audited |
| GET | `/api/accounts/users/{id}/` | `users.view` |
| PATCH/PUT | `/api/accounts/users/{id}/` | `users.manage`; optional `password` reset; protected super admins guarded; audited |
| DELETE | `/api/accounts/users/{id}/` | `users.manage`; cannot delete self, last super admin or protected super admin |
| POST | `/api/accounts/users/{id}/block/` | `users.manage`; cannot block self/protected super admin |
| POST | `/api/accounts/users/{id}/unblock/` | `users.manage` |
| POST | `/api/accounts/users/{id}/change_role/` | `roles.manage`; body `{role: "<name>"}`; prevents self-escalation and removing last super admin; audited |
| POST | `/api/accounts/users/{id}/grant_plan/` | `subscriptions.manage`; grants a plan |
| GET | `/api/accounts/users/{id}/overview/` | `users.view`; returns user, subscriptions (history), projects, payments and API key metadata (`label`, provider, last 4, status, selected model — never secrets) |
| GET | `/api/accounts/users/stats/` | `users.view` |
| GET | `/api/accounts/roles/` | `roles.view`; search; includes `permission_codes`, `is_system`, `user_count`, assigned `users` |
| POST | `/api/accounts/roles/` | `roles.manage`; body `{name, description?, permissions?: [codename]}`; audited |
| GET | `/api/accounts/roles/{id}/` | `roles.view` |
| PATCH/PUT | `/api/accounts/roles/{id}/` | `roles.manage`; rename/edit custom roles and replace permissions; system role names locked; cannot grant permissions you do not hold; audited |
| DELETE | `/api/accounts/roles/{id}/` | `roles.manage`; custom roles only; refuses roles still assigned to users or holding super_admin |
| GET | `/api/accounts/permissions/` | `roles.view` |

## AI providers, models & keys

| Method | Path | Notes |
|---|---|---|
| GET | `/api/ai/providers/` | authenticated; filter `is_active`, `provider_type`; search; includes `models_count`, `keys_count` |
| POST/PATCH/DELETE | `/api/ai/providers/{id}/` | `providers.manage`; validates slug, provider type, URL(s), custom base URL required; duplicate slug rejected; delete audited |
| GET | `/api/ai/models/` | authenticated; filter `provider`, `is_active`; search; includes provider name/slug |
| POST/PATCH/DELETE | `/api/ai/models/{id}/` | `models.manage`; validates provider relationship, unique `(provider, model_id)`, positive `max_context_tokens`; delete audited |
| GET/POST | `/api/ai/keys/` | user's own keys; `api_key` write-only, encrypted AES-GCM; model must be allowed by active plan |
| GET/PATCH/DELETE | `/api/ai/keys/{id}/` | rotate key via PATCH `api_key`; delete audited |
| POST | `/api/ai/keys/{id}/check/` | validate key + sync models; normalized provider errors |
| POST | `/api/ai/keys/{id}/set_model/` | `model_id` accepts DB id or provider model id string; enforced against plan providers/models |

## Projects

| Method | Path | Notes |
|---|---|---|
| GET/POST | `/api/projects/` | list/create; create body: `prompt`, `title?`, `provider_key_id?`, `model_id?`, `chat_id?`; checks credits, active-project limit and plan provider/model access |
| GET/PATCH/DELETE | `/api/projects/{id}/` | owner or `projects.view_all` read; manage requires owner or `projects.manage` |
| POST | `/api/projects/{id}/pause/` | owner or `projects.manage` |
| POST | `/api/projects/{id}/resume/` | owner or `projects.manage` |
| POST | `/api/projects/{id}/cancel/` | owner or `projects.manage`; audited |
| POST | `/api/projects/{id}/retry_task/` | `{task_id}`; owner or `projects.manage` |
| POST | `/api/projects/{id}/retry_failed/` | resets failed/skipped tasks; owner or `projects.manage` |
| GET | `/api/projects/{id}/tasks/` | tasks with logs, duration, dependencies, max retries |
| GET | `/api/projects/{id}/plan/` | structured plan + task counts |
| GET | `/api/projects/{id}/memory/` | project memory |
| GET | `/api/projects/{id}/assembly/` | final review output |
| GET | `/api/projects/{id}/events/` | persisted real-time events |
| GET | `/api/projects/dashboard/` | real stats for dashboard |
| GET | `/api/projects/admin/tasks/` | `projects.view_all`; filters status/project; includes duration_seconds, dependencies, max_retries, retry_count |

Project statuses: `draft`, `planning`, `running`, `paused`, `completed`, `failed`, `cancelled`.

## Chat

| Method | Path | Notes |
|---|---|---|
| GET/POST | `/api/chat/` | list (search `q`, filter `is_archived`) / create |
| GET/DELETE | `/api/chat/{id}/` | detail with messages |
| GET | `/api/chat/{id}/messages/?page=&page_size=` | paginated history |
| POST | `/api/chat/{id}/send/` | non-streaming; `stream: true` uses SSE |
| POST | `/api/chat/{id}/stream/` | SSE deltas (`delta`, `done`, `error`) |
| POST | `/api/chat/{id}/regenerate/` | replace last assistant reply |
| POST | `/api/chat/{id}/rename/` | |
| POST | `/api/chat/{id}/archive/` | `{archived: true|false}`; other users' chats require `chats.manage`; audited |
| POST | `/api/chat/{id}/unarchive/` | owner or `chats.manage`; audited |
| DELETE | `/api/chat/{id}/remove/` | owner or `chats.manage`; projects keep running (FK SET_NULL); audited |
| POST | `/api/chat/{id}/start_project/` | create a project from chat prompt |

## Subscriptions & plans

| Method | Path | Notes |
|---|---|---|
| GET | `/api/subscriptions/plans/` | public; inactive plans only shown to `plans.manage`; filter `is_active`, search |
| POST/PATCH/DELETE | `/api/subscriptions/plans/{id}/` | `plans.manage`; validates slug, non-negative price/duration/credits/limits, currency, and that `available_models` belong to `available_providers`; delete rejected when subscriptions exist; audited |
| GET | `/api/subscriptions/` | admin with `subscriptions.manage` sees all (filters `status`, `plan`, `user`; search); others own |
| GET | `/api/subscriptions/me/` | current user's active subscription |
| POST | `/api/subscriptions/{id}/grant/` | `subscriptions.manage`; `user_id`, `plan_id`, `duration_days?` |
| POST | `/api/subscriptions/{id}/change_plan/` | `subscriptions.manage`; `{plan_id}`; resets credits and snapshot; audited |
| POST | `/api/subscriptions/{id}/extend/` | `subscriptions.manage`; `{days}` (or `duration_days`); reactivates if expired; audited |
| POST | `/api/subscriptions/{id}/revoke/` | `subscriptions.manage`; sets status `cancelled`; audited |
| GET | `/api/subscriptions/stats/` | `subscriptions.manage` |

Plan fields: `name`, `slug`, `description`, `price`, `currency`, `duration_days`, `project_credits`, `active_projects_limit`, `priority`, `display_order`, `features`, `available_providers`, `available_models`, `is_active`.

## Payments

| Method | Path | Notes |
|---|---|---|
| GET/POST | `/api/payments/` | list own (reviewers see all; filters `status`, `plan`, `user`; search); create: `plan`, `payment_method`, `transaction_ref?`, `comment?`, `receipt?` — amount/currency always taken from the plan |
| GET/PATCH/DELETE | `/api/payments/{id}/` | own pending edit; approved cannot delete |
| GET | `/api/payments/{id}/receipt/` | **protected** receipt download/preview for owner or `payments.review`; `/media/receipts/...` is blocked |
| POST | `/api/payments/{id}/cancel/` | owner |
| POST | `/api/payments/{id}/approve/` | `payments.review`; atomic lock, single approval, creates subscription once, optional `duration_days`, `admin_note`; audited |
| POST | `/api/payments/{id}/reject/` | `payments.review`; `reason`, `admin_note?`; audited |

Receipts: JPG/PNG/WEBP/GIF/PDF, max 5 MB. Response exposes `receipt_url` (protected endpoint), never a public media URL.

## Notifications, audit, system

| Method | Path | Notes |
|---|---|---|
| GET | `/api/notifications/` | own notifications; filter `is_read`, `type`; paginated |
| GET | `/api/notifications/unread_count/` | unread count |
| POST | `/api/notifications/mark_all_read/` | |
| POST | `/api/notifications/{id}/read/` | |
| POST | `/api/notifications/broadcast/` | `notifications.send`; optional `target_user_ids`; audited |
| GET | `/api/notifications/sent/` | `notifications.send`; paginated, searchable |
| GET | `/api/audit/` | `audit.view`; read-only; filters actor/action/target + date; search |
| GET/PUT | `/api/system/` | `settings.manage`; sensitive values masked as `••••••`, sending the mask preserves the stored secret; `updated_at`, `updated_by_email`, `is_sensitive` |
| POST/PATCH/DELETE | `/api/system/{id}/` | `settings.manage`; key regex/uniqueness; delete audited |
| GET | `/api/system/public/` | public site settings |
| GET | `/api/system/stats/` | permission-gated admin metrics |
| GET | `/api/system/health/` | public health check |
| GET | `/api/system/api-explorer/` | `api_explorer.use`; endpoint inventory + WebSocket docs |
| POST | `/api/system/api-explorer/test/` | `api_explorer.use`; internal-only tester; `confirm_dangerous` for DELETE |

## WebSocket

- URL: `/ws/projects/{project_id}/?token=<access_token>`
- Access: project owner or staff with project view permission.
- Server events: `connected`, `planning_started`, `planning_completed`, `task_started`, `task_retry`, `task_completed`, `task_failed`, `fix_round_started`, `project_paused`, `project_resumed`, `project_cancelled`, `project_completed`, `project_failed`.
- Every payload includes `event`, `project_id`, `event_id`.
- Client message `{"last_event_id": "<id>"}` replays missed persisted events.
- WebSocket authentication and event reference are also documented in `/api/docs/` (schema description) and in the Admin API Explorer.

## Pagination format

List endpoints return `{count, next, previous, results}`. `page_size` is accepted up to 200 (default 20).

## Example authenticated request

```bash
TOKEN=$(curl -s -X POST http://localhost:8001/api/accounts/login/ \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.com","password":"<password>"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access"])')

curl -s http://localhost:8001/api/accounts/users/ -H "Authorization: Bearer $TOKEN"
```
