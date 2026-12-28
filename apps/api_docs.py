"""Shared helpers for drf-spectacular annotations.

Every operation gets a summary, a tag and an explicit access description.
A postprocessing hook adds standard error responses (400/401/403/404) with the
shared ErrorResponse component so no endpoint is documented without its errors.
"""
from drf_spectacular.utils import extend_schema

ERROR_REF = {"$ref": "#/components/schemas/ErrorResponse"}


def doc(summary, access=None, tag=None, description="", **kwargs):
    text = description
    if access:
        text = (text + "\n\n" if text else "") + f"**Access:** {access}"
    kwargs.setdefault("summary", summary)
    if tag:
        kwargs.setdefault("tags", [tag])
    if text:
        kwargs.setdefault("description", text)
    return extend_schema(**kwargs)


def _example_from_schema(schema, components=None, depth=0):
    """Build a small example value from an OpenAPI schema."""
    if not isinstance(schema, dict) or depth > 5:
        return None
    if "$ref" in schema and components:
        name = schema["$ref"].split("/")[-1]
        schema = (components.get("schemas") or {}).get(name, {})
    if "allOf" in schema and schema["allOf"]:
        merged = {}
        for part in schema["allOf"]:
            val = _example_from_schema(part, components, depth + 1)
            if isinstance(val, dict):
                merged.update(val)
        return merged
    if "anyOf" in schema or "oneOf" in schema:
        options = schema.get("anyOf") or schema.get("oneOf") or []
        for option in options:
            if option.get("type") != "null":
                return _example_from_schema(option, components, depth + 1)
        return None
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]
    t = schema.get("type")
    if t == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        out = {}
        for key, val in list(props.items())[:25]:
            example = _example_from_schema(val, components, depth + 1)
            if example is not None:
                out[key] = example
        return out
    if t == "array":
        item = _example_from_schema(schema.get("items", {}), components, depth + 1)
        return [item] if item is not None else []
    if "example" in schema:
        return schema["example"]
    if t == "integer":
        return 1
    if t == "number":
        return 0
    if t == "boolean":
        return True
    if t == "string":
        fmt = schema.get("format")
        if fmt == "date-time":
            return "2026-01-01T00:00:00Z"
        if fmt == "date":
            return "2026-01-01"
        if fmt == "email":
            return "user@example.com"
        if fmt == "uri":
            return "https://example.com"
        return "string"
    return None


def add_error_responses(result, generator, request, public):
    components_root = result.setdefault("components", {})
    components = components_root.setdefault("schemas", {})
    components.setdefault(
        "ErrorResponse",
        {
            "type": "object",
            "properties": {"detail": {"type": "string"}},
            "description": "Standard error message. Validation errors may also return field error lists.",
        },
    )
    error_content = {"application/json": {"schema": ERROR_REF}}
    for path, item in (result.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        has_path_param = "{" in path
        for method, op in item.items():
            if method not in ("get", "post", "put", "patch", "delete") or not isinstance(op, dict):
                continue
            responses = op.setdefault("responses", {})
            secured = bool(op.get("security"))
            if secured:
                responses.setdefault(
                    "401",
                    {"description": "Missing, invalid or expired access token", "content": error_content},
                )
                responses.setdefault(
                    "403",
                    {"description": "Permission denied, blocked account or forbidden object", "content": error_content},
                )
            if method in ("post", "put", "patch"):
                responses.setdefault("400", {"description": "Validation error", "content": error_content})
            if has_path_param and method in ("get", "put", "patch", "delete"):
                responses.setdefault("404", {"description": "Object not found", "content": error_content})
            if method == "delete" and "204" in responses and not any(
                k.startswith("2") and k != "204" for k in responses
            ):
                responses.setdefault("400", {"description": "Operation not allowed", "content": error_content})
            # Add a generated request example when the endpoint has a JSON body and no example yet.
            rb_content = ((op.get("requestBody") or {}).get("content") or {})
            json_body = rb_content.get("application/json")
            if isinstance(json_body, dict) and "example" not in json_body and "examples" not in json_body:
                example = _example_from_schema(json_body.get("schema"), components_root)
                if example is not None:
                    json_body["example"] = example
            # Add a generated success example when the 2xx response has a JSON schema and no example.
            for code in ("201", "200"):
                resp = responses.get(code)
                if not isinstance(resp, dict):
                    continue
                for ctype, cdata in (resp.get("content") or {}).items():
                    if ctype != "application/json" or not isinstance(cdata, dict):
                        continue
                    if "example" in cdata or "examples" in cdata:
                        continue
                    schema = cdata.get("schema") or {}
                    if schema.get("format") == "binary":
                        continue
                    example = _example_from_schema(schema, components_root)
                    if example is not None:
                        cdata["example"] = example
                break
    return result
