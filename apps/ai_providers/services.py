import json
import logging
from typing import Any, Dict, Iterator, List

import requests
from django.utils import timezone

from .crypto import decrypt
from .models import AIProvider, AIModel, UserAPIKey

logger = logging.getLogger(__name__)

ANTHROPIC_FALLBACK_MODELS = [
    "claude-sonnet-4-20250514",
    "claude-3-7-sonnet-20250219",
    "claude-3-5-sonnet-20241022",
    "claude-3-5-haiku-20241022",
]


class ProviderError(Exception):
    """Normalized provider error."""


def _extract_status(exc: Exception):
    for attr in ("status_code", "status"):
        v = getattr(exc, attr, None)
        if isinstance(v, int):
            return v
    resp = getattr(exc, "response", None)
    if resp is not None:
        return getattr(resp, "status_code", None)
    return None


def normalize_error(exc: Exception) -> str:
    status = _extract_status(exc)
    msg = str(exc) or exc.__class__.__name__
    if status == 401 or "401" in msg or "invalid_api_key" in msg.lower() or "authentication" in msg.lower():
        return "Invalid API key (authentication failed)."
    if status == 403 or "403" in msg:
        return "Access denied for this API key or model."
    if status == 429 or "429" in msg or "rate limit" in msg.lower() or "quota" in msg.lower():
        return "Rate limit or quota exceeded. Try again later."
    if status == 404 or "404" in msg or "not found" in msg.lower():
        return "Model or endpoint not found."
    if "timeout" in msg.lower():
        return "Provider request timed out."
    if "connection" in msg.lower():
        return "Could not connect to the provider."
    return msg[:500]


class AIProviderClient:
    """Single adapter for OpenAI-compatible, Gemini and Anthropic providers."""

    def __init__(self, provider: AIProvider, api_key: str, model: str = ""):
        self.provider = provider
        self.api_key = api_key
        self.model = model

    # ---- connection / models ----
    def test_connection(self) -> Dict[str, Any]:
        ptype = self.provider.provider_type
        try:
            if ptype in (AIProvider.OPENAI, AIProvider.CUSTOM):
                from openai import OpenAI

                if ptype == AIProvider.CUSTOM and not self.provider.api_base_url:
                    return {"ok": False, "error": "Custom provider requires api_base_url."}
                client = OpenAI(
                    api_key=self.api_key,
                    base_url=self.provider.api_base_url or None,
                    timeout=30,
                )
                models = client.models.list()
                model_ids = sorted({m.id for m in models.data})
                return {"ok": True, "models": model_ids, "account_tier": "", "usage": {}}
            if ptype == AIProvider.GEMINI:
                import google.generativeai as genai

                genai.configure(api_key=self.api_key)
                model_ids = []
                for m in genai.list_models():
                    methods = getattr(m, "supported_generation_methods", []) or []
                    if methods and "generateContent" not in methods:
                        continue
                    name = getattr(m, "name", "")
                    if name.startswith("models/"):
                        name = name[len("models/"):]
                    if name and name not in model_ids:
                        model_ids.append(name)
                return {"ok": True, "models": model_ids, "account_tier": "", "usage": {}}
            if ptype == AIProvider.ANTHROPIC:
                resp = requests.get(
                    "https://api.anthropic.com/v1/models",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                    },
                    timeout=30,
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", [])
                    model_ids = [m.get("id") for m in data if m.get("id")]
                    if model_ids:
                        return {"ok": True, "models": model_ids, "account_tier": "", "usage": {}}
                elif resp.status_code in (401, 403):
                    return {"ok": False, "error": normalize_error(Exception(f"{resp.status_code}"))}
                # Validate key with a minimal models call is not possible; fall back to known list.
                return {"ok": True, "models": list(ANTHROPIC_FALLBACK_MODELS), "account_tier": "", "usage": {}}
            return {"ok": False, "error": "Unsupported provider type."}
        except Exception as e:
            logger.exception("Provider connection test failed")
            return {"ok": False, "error": normalize_error(e)}

    # ---- chat ----
    def chat(self, messages: List[Dict[str, str]], model: str = "", max_tokens: int = 4096, temperature: float = 0.7) -> str:
        ptype = self.provider.provider_type
        model = model or self.model
        if not model:
            raise ProviderError("No model selected.")
        try:
            if ptype in (AIProvider.OPENAI, AIProvider.CUSTOM):
                from openai import OpenAI

                client = OpenAI(
                    api_key=self.api_key,
                    base_url=self.provider.api_base_url or None,
                    timeout=300,
                )
                resp = client.chat.completions.create(
                    model=model, messages=messages, max_tokens=max_tokens, temperature=temperature
                )
                return (resp.choices[0].message.content or "") if resp.choices else ""
            if ptype == AIProvider.GEMINI:
                import google.generativeai as genai

                genai.configure(api_key=self.api_key)
                system_parts = [m["content"] for m in messages if m.get("role") == "system"]
                convo = "\n\n".join(
                    f"{m.get('role', 'user').upper()}: {m['content']}"
                    for m in messages
                    if m.get("role") != "system"
                )
                prompt = ("\n\n".join(system_parts) + "\n\n" + convo).strip()
                gm = genai.GenerativeModel(model)
                resp = gm.generate_content(
                    prompt,
                    generation_config={"max_output_tokens": max_tokens, "temperature": temperature},
                )
                return getattr(resp, "text", "") or ""
            if ptype == AIProvider.ANTHROPIC:
                import anthropic

                client = anthropic.Anthropic(api_key=self.api_key, timeout=300)
                system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
                msgs = [
                    {"role": m["role"], "content": m["content"]}
                    for m in messages
                    if m.get("role") in ("user", "assistant")
                ]
                if not msgs:
                    msgs = [{"role": "user", "content": "Hello"}]
                kwargs = {"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": temperature}
                if system:
                    kwargs["system"] = system
                resp = client.messages.create(**kwargs)
                return "".join(getattr(b, "text", "") for b in resp.content)
            raise ProviderError("Unsupported provider type.")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(normalize_error(e)) from e

    # ---- streaming ----
    def stream_chat(
        self, messages: List[Dict[str, str]], model: str = "", max_tokens: int = 4096, temperature: float = 0.7
    ) -> Iterator[str]:
        ptype = self.provider.provider_type
        model = model or self.model
        if not model:
            raise ProviderError("No model selected.")
        try:
            if ptype in (AIProvider.OPENAI, AIProvider.CUSTOM):
                from openai import OpenAI

                client = OpenAI(
                    api_key=self.api_key,
                    base_url=self.provider.api_base_url or None,
                    timeout=300,
                )
                stream = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    stream=True,
                )
                for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    text = getattr(delta, "content", None)
                    if text:
                        yield text
                return
            if ptype == AIProvider.GEMINI:
                import google.generativeai as genai

                genai.configure(api_key=self.api_key)
                system_parts = [m["content"] for m in messages if m.get("role") == "system"]
                convo = "\n\n".join(
                    f"{m.get('role', 'user').upper()}: {m['content']}"
                    for m in messages
                    if m.get("role") != "system"
                )
                prompt = ("\n\n".join(system_parts) + "\n\n" + convo).strip()
                gm = genai.GenerativeModel(model)
                for chunk in gm.generate_content(
                    prompt,
                    generation_config={"max_output_tokens": max_tokens, "temperature": temperature},
                    stream=True,
                ):
                    text = getattr(chunk, "text", None)
                    if text:
                        yield text
                return
            if ptype == AIProvider.ANTHROPIC:
                import anthropic

                client = anthropic.Anthropic(api_key=self.api_key, timeout=300)
                system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
                msgs = [
                    {"role": m["role"], "content": m["content"]}
                    for m in messages
                    if m.get("role") in ("user", "assistant")
                ]
                if not msgs:
                    msgs = [{"role": "user", "content": "Hello"}]
                kwargs = {"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": temperature}
                if system:
                    kwargs["system"] = system
                with client.messages.stream(**kwargs) as stream:
                    for text in stream.text_stream:
                        if text:
                            yield text
                return
            raise ProviderError("Unsupported provider type.")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(normalize_error(e)) from e


def sync_user_key(key: UserAPIKey) -> UserAPIKey:
    try:
        raw = decrypt(key.encrypted_key)
    except Exception as e:
        key.status = "error"
        key.error_info = f"Could not decrypt API key: {e}"
        key.save()
        return key
    client = AIProviderClient(key.provider, raw, key.selected_model.model_id if key.selected_model else "")
    result = client.test_connection()
    key.last_checked = timezone.now()
    if result.get("ok"):
        key.status = "valid"
        key.error_info = ""
        models = result.get("models", []) or []
        key.available_models = models
        key.account_tier = result.get("account_tier", "") or ""
        key.usage_info = result.get("usage", {}) or {}
        for mid in models:
            if not mid:
                continue
            AIModel.objects.get_or_create(
                provider=key.provider,
                model_id=mid,
                defaults={"display_name": mid},
            )
        # Make sure selected model still exists for this provider
        if key.selected_model and key.selected_model.provider_id != key.provider_id:
            key.selected_model = None
    else:
        key.status = "invalid"
        key.error_info = result.get("error", "Unknown error")
    key.save()
    return key


def get_client_for_key(key: UserAPIKey) -> AIProviderClient:
    raw = decrypt(key.encrypted_key)
    model_id = key.selected_model.model_id if key.selected_model else ""
    return AIProviderClient(key.provider, raw, model_id)


def resolve_model_for_key(key: UserAPIKey, model_ref) -> AIModel | None:
    """Resolve by database id or provider model_id string."""
    if model_ref in (None, ""):
        return key.selected_model
    qs = AIModel.objects.filter(provider=key.provider)
    if isinstance(model_ref, int) or (isinstance(model_ref, str) and model_ref.isdigit()):
        found = qs.filter(id=int(model_ref)).first()
        if found:
            return found
    ref = str(model_ref)
    found = qs.filter(model_id=ref).first()
    if found:
        return found
    # Try to sync once, then resolve again.
    sync_user_key(key)
    found = qs.filter(model_id=ref).first()
    if found:
        return found
    if ref.isdigit():
        return qs.filter(id=int(ref)).first()
    return None


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return "*" * len(value)
    return "*" * (len(value) - 4) + value[-4:]
