from django.db import models
from apps.accounts.models import User


class AIProvider(models.Model):
    OPENAI = "openai"
    GEMINI = "gemini"
    ANTHROPIC = "anthropic"
    CUSTOM = "custom"
    PROVIDER_CHOICES = [
        (OPENAI, "OpenAI"),
        (GEMINI, "Google Gemini"),
        (ANTHROPIC, "Anthropic Claude"),
        (CUSTOM, "Custom"),
    ]
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=100)
    provider_type = models.CharField(max_length=32, choices=PROVIDER_CHOICES, default=CUSTOM)
    api_base_url = models.URLField(blank=True)
    is_active = models.BooleanField(default=True)
    supports_model_listing = models.BooleanField(default=True)
    supports_usage = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_providers_provider"

    def __str__(self):
        return self.name


class AIModel(models.Model):
    provider = models.ForeignKey(AIProvider, on_delete=models.CASCADE, related_name="models")
    model_id = models.CharField(max_length=128)
    display_name = models.CharField(max_length=128)
    is_active = models.BooleanField(default=True)
    max_context_tokens = models.IntegerField(default=8192)
    supports_streaming = models.BooleanField(default=True)
    tier = models.CharField(max_length=32, blank=True)  # e.g. pro/max if officially named
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ai_providers_model"
        unique_together = ("provider", "model_id")

    def __str__(self):
        return f"{self.provider.slug}:{self.model_id}"


class UserAPIKey(models.Model):
    STATUS_CHOICES = [
        ("unchecked", "Unchecked"),
        ("valid", "Valid"),
        ("invalid", "Invalid"),
        ("error", "Error"),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_keys")
    provider = models.ForeignKey(AIProvider, on_delete=models.CASCADE, related_name="user_keys")
    label = models.CharField(max_length=100, blank=True)
    encrypted_key = models.TextField()
    key_hint = models.CharField(max_length=12, blank=True)  # last 4 chars
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="unchecked")
    selected_model = models.ForeignKey(AIModel, on_delete=models.SET_NULL, null=True, blank=True)
    available_models = models.JSONField(default=list, blank=True)
    account_tier = models.CharField(max_length=64, blank=True)  # from provider API, not guessed
    usage_info = models.JSONField(default=dict, blank=True)
    last_checked = models.DateTimeField(null=True, blank=True)
    error_info = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_providers_userapikey"

    def __str__(self):
        return f"{self.user.email} - {self.provider.slug}"
