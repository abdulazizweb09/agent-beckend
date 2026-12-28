from drf_spectacular.generators import SchemaGenerator

HTTP_METHODS = ("get", "post", "put", "patch", "delete")

WEBSOCKET_ENDPOINTS = [
    {
        "path": "/ws/projects/{project_id}/",
        "protocol": "WebSocket",
        "auth": "JWT access token in the query string: /ws/projects/{id}/?token=<access_token>",
        "description": "Real-time project updates. Only the project owner or staff can connect.",
        "event_types": [
            {"event": "connected", "payload": {"event": "connected", "project_id": "int"}},
            {"event": "planning_started", "payload": {"event": "planning_started", "status": "planning"}},
            {"event": "planning_completed", "payload": {"event": "planning_completed", "total_tasks": "int"}},
            {"event": "task_started", "payload": {"event": "task_started", "task_id": "int", "step_id": "str", "title": "str"}},
            {"event": "task_retry", "payload": {"event": "task_retry", "task_id": "int", "step_id": "str", "retry": "int", "error": "str"}},
            {"event": "task_completed", "payload": {"event": "task_completed", "task_id": "int", "step_id": "str"}},
            {"event": "task_failed", "payload": {"event": "task_failed", "task_id": "int", "step_id": "str", "error": "str"}},
            {"event": "fix_round_started", "payload": {"event": "fix_round_started", "tasks": "int"}},
            {"event": "project_paused", "payload": {"event": "project_paused"}},
            {"event": "project_resumed", "payload": {"event": "project_resumed"}},
            {"event": "project_cancelled", "payload": {"event": "project_cancelled"}},
            {"event": "project_completed", "payload": {"event": "project_completed"}},
            {"event": "project_failed", "payload": {"event": "project_failed", "error": "str"}},
        ],
        "client_messages": [
            {"type": "recovery", "payload": {"last_event_id": "str"}, "description": "Ask the server to replay missed events."}
        ],
        "payload_format": "Every server message is JSON with event, project_id, event_id and event-specific fields.",
    }
]


def _permission_hint(method: str, path: str) -> str:
    m = method.upper()
    if path.startswith("/api/accounts/users"):
        if "change_role" in path:
            return "super_admin"
        if "grant_plan" in path:
            return "subscriptions.manage"
        if "block" in path or "unblock" in path:
            return "users.manage"
        return "users.view" if m == "GET" else "users.manage"
    if path.startswith("/api/accounts/roles"):
        return "roles.view" if m == "GET" else "super_admin"
    if path.startswith("/api/accounts/permissions"):
        return "roles.view"
    if path.startswith("/api/subscriptions/plans"):
        return "public" if m == "GET" else "plans.manage"
    if "/grant/" in path:
        return "subscriptions.manage"
    if path.startswith("/api/subscriptions"):
        return "own subscription" if m == "GET" else "subscriptions.manage"
    if "/approve/" in path or "/reject/" in path:
        return "payments.review"
    if path.startswith("/api/payments"):
        return "own payments" if m == "GET" else "authenticated"
    if path.startswith("/api/ai/providers"):
        return "authenticated" if m == "GET" else "providers.manage"
    if path.startswith("/api/ai/models"):
        return "authenticated" if m == "GET" else "models.manage"
    if path.startswith("/api/ai/keys"):
        return "owner (own keys)"
    if path.startswith("/api/projects/admin"):
        return "projects.view_all"
    if path.startswith("/api/projects"):
        return "owner (or projects.view_all)"
    if path.startswith("/api/chat"):
        return "owner (or chats.view_all for scope=all)"
    if path.startswith("/api/audit"):
        return "audit.view"
    if path.startswith("/api/notifications"):
        return "own notifications" if m == "GET" else "authenticated / notifications.send"
    if path.startswith("/api/system/api-explorer"):
        return "api_explorer.use"
    if path.startswith("/api/system"):
        return "settings.manage" if m != "GET" else "authenticated"
    return "authenticated"


def _example_from_schema(schema, components=None):
    schema = schema or {}
    if "$ref" in schema and components:
        name = schema["$ref"].split("/")[-1]
        schema = components.get("schemas", {}).get(name, {})
    t = schema.get("type")
    if t == "object":
        props = schema.get("properties", {})
        return {k: _example_from_schema(v, components) for k, v in list(props.items())[:20]}
    if t == "array":
        return [_example_from_schema(schema.get("items", {}), components)]
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]
    if t == "integer":
        return 0
    if t == "number":
        return 0
    if t == "boolean":
        return True
    if t == "string":
        return "string"
    return None


def build_endpoint_inventory(request=None) -> dict:
    generator = SchemaGenerator()
    schema = generator.get_schema(request=request, public=True)
    paths = schema.get("paths", {})
    components = schema.get("components", {})
    endpoints = []
    for path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, op in methods.items():
            if method.lower() not in HTTP_METHODS or not isinstance(op, dict):
                continue
            request_body_example = None
            rb = op.get("requestBody") or {}
            content = rb.get("content") or {}
            for ctype, cdata in content.items():
                request_body_example = _example_from_schema(cdata.get("schema"), components)
                break
            responses = []
            for code, r in (op.get("responses") or {}).items():
                resp_schema = None
                rcontent = (r or {}).get("content") or {}
                for cdata in rcontent.values():
                    resp_schema = cdata.get("schema")
                    break
                responses.append({"status": str(code), "description": (r or {}).get("description", "")})
            ok_resp = (op.get("responses") or {}).get("200") or (op.get("responses") or {}).get("201") or {}
            ok_content = ok_resp.get("content") or {}
            response_example = None
            for cdata in ok_content.values():
                response_example = _example_from_schema(cdata.get("schema"), components)
                break
            endpoints.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "name": op.get("operationId") or op.get("summary") or f"{method.upper()} {path}",
                    "summary": op.get("summary") or "",
                    "description": op.get("description") or "",
                    "module": ((op.get("tags") or ["other"])[0]),
                    "tags": op.get("tags") or [],
                    "auth_required": bool(op.get("security")),
                    "permissions": _permission_hint(method, path),
                    "parameters": op.get("parameters") or [],
                    "request_body": rb,
                    "request_example": request_body_example,
                    "responses": responses,
                    "response_example": response_example,
                    "status_codes": list((op.get("responses") or {}).keys()),
                }
            )
    endpoints.sort(key=lambda e: (e["path"], HTTP_METHODS.index(e["method"].lower())))
    return {
        "title": schema.get("info", {}).get("title", "Multi-AI Project Builder API"),
        "version": schema.get("info", {}).get("version", ""),
        "count": len(endpoints),
        "endpoints": endpoints,
        "websockets": WEBSOCKET_ENDPOINTS,
    }
