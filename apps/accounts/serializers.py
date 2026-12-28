import re

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import Permission, Role, UserProfile

ROLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,49}$")
USERNAME_RE = re.compile(r"^[\w.@+-]{2,150}$")


def is_super_admin_user(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return bool(user.is_superuser or user.roles.filter(name=Role.SUPER_ADMIN).exists())

User = get_user_model()


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True, validators=[validate_password])
    password2 = serializers.CharField(write_only=True, required=True)

    class Meta:
        model = User
        fields = ("email", "username", "password", "password2")

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate(self, attrs):
        if attrs["password"] != attrs["password2"]:
            raise serializers.ValidationError({"password": "Passwords do not match."})
        return attrs

    def create(self, validated_data):
        validated_data.pop("password2")
        password = validated_data.pop("password")
        user = User.objects.create(**validated_data)
        user.set_password(password)
        user.save()
        UserProfile.objects.create(user=user)
        role, _ = Role.objects.get_or_create(name=Role.USER, defaults={"is_system": True})
        user.roles.add(role)
        try:
            from .services import ensure_free_subscription

            ensure_free_subscription(user)
        except Exception:
            pass
        return user


class UserSerializer(serializers.ModelSerializer):
    roles = serializers.SlugRelatedField(many=True, read_only=True, slug_field="name")
    profile = serializers.SerializerMethodField()
    is_super_admin = serializers.BooleanField(read_only=True)
    is_admin = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            "id", "email", "username", "first_name", "last_name", "avatar", "phone",
            "is_blocked", "is_email_verified", "is_active", "roles", "date_joined",
            "last_login", "profile", "is_super_admin", "is_admin", "permissions",
        )
        read_only_fields = ("email", "is_blocked", "is_email_verified", "is_active", "roles", "date_joined")

    @extend_schema_field(OpenApiTypes.OBJECT)
    def get_profile(self, obj) -> dict:
        try:
            p = obj.profile
            return {"bio": p.bio, "company": p.company, "country": p.country}
        except UserProfile.DoesNotExist:
            return {}

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_admin(self, obj) -> bool:
        if obj.is_superuser:
            return True
        return obj.roles.filter(name__in=["super_admin", "admin"]).exists()

    @extend_schema_field(list)
    def get_permissions(self, obj) -> list:
        if obj.is_superuser or obj.is_super_admin:
            return ["*"]
        return list(
            Permission.objects.filter(roles__users=obj).values_list("codename", flat=True).distinct()
        )


class AdminUserCreateSerializer(serializers.ModelSerializer):
    """Validation and creation for admin-created users."""

    password = serializers.CharField(write_only=True, required=True, validators=[validate_password])
    roles = serializers.SlugRelatedField(
        many=True, queryset=Role.objects.all(), slug_field="name", required=False
    )

    class Meta:
        model = User
        fields = (
            "email", "username", "password", "first_name", "last_name", "phone",
            "roles", "is_email_verified", "is_active",
        )

    def validate_email(self, value):
        value = (value or "").strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate_username(self, value):
        value = (value or "").strip()
        if not USERNAME_RE.match(value):
            raise serializers.ValidationError("Username must be 2-150 characters: letters, digits, @/./+/-/_ only.")
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("A user with this username already exists.")
        return value

    def validate_roles(self, roles):
        requester = getattr(self.context.get("request"), "user", None)
        names = [r.name for r in roles]
        if "super_admin" in names and not is_super_admin_user(requester):
            raise serializers.ValidationError("Only a super admin can assign the super_admin role.")
        return roles

    def create(self, validated_data):
        roles = validated_data.pop("roles", [])
        password = validated_data.pop("password")
        validated_data["email"] = validated_data["email"].lower()
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        UserProfile.objects.get_or_create(user=user)
        if roles:
            user.roles.set(roles)
        else:
            role, _ = Role.objects.get_or_create(name=Role.USER, defaults={"is_system": True})
            user.roles.add(role)
        return user


class AdminUserUpdateSerializer(serializers.ModelSerializer):
    """Admin edits for existing users. Roles are validated against privilege escalation."""

    password = serializers.CharField(
        write_only=True, required=False, allow_blank=False, validators=[validate_password]
    )
    roles = serializers.SlugRelatedField(
        many=True, queryset=Role.objects.all(), slug_field="name", required=False
    )

    class Meta:
        model = User
        fields = (
            "email", "username", "first_name", "last_name", "phone", "is_active",
            "is_email_verified", "is_blocked", "roles", "password",
        )

    def validate_email(self, value):
        value = (value or "").strip().lower()
        qs = User.objects.filter(email__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A user with this email already exists.")
        return value

    def validate_username(self, value):
        value = (value or "").strip()
        if not USERNAME_RE.match(value):
            raise serializers.ValidationError("Username must be 2-150 characters: letters, digits, @/./+/-/_ only.")
        qs = User.objects.filter(username__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A user with this username already exists.")
        return value

    def validate_roles(self, roles):
        requester = getattr(self.context.get("request"), "user", None)
        if self.instance and requester and self.instance.pk == requester.pk:
            raise serializers.ValidationError("You cannot change your own roles.")
        if not is_super_admin_user(requester):
            if "super_admin" in [r.name for r in roles] or (
                self.instance and self.instance.roles.filter(name__in=["super_admin", "admin"]).exists()
            ):
                raise serializers.ValidationError("Only a super admin can change admin roles.")
        return roles

    def update(self, instance, validated_data):
        roles = validated_data.pop("roles", None)
        password = validated_data.pop("password", None)
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        if password:
            instance.set_password(password)
        instance.save()
        if roles is not None:
            instance.roles.set(roles)
        return instance


class ProfileUpdateSerializer(serializers.ModelSerializer):
    bio = serializers.CharField(source="profile.bio", required=False, allow_blank=True)
    company = serializers.CharField(source="profile.company", required=False, allow_blank=True)
    country = serializers.CharField(source="profile.country", required=False, allow_blank=True)

    class Meta:
        model = User
        fields = ("username", "first_name", "last_name", "avatar", "phone", "bio", "company", "country")

    def update(self, instance, validated_data):
        profile_data = validated_data.pop("profile", {})
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        instance.save()
        profile, _ = UserProfile.objects.get_or_create(user=instance)
        for attr, val in profile_data.items():
            setattr(profile, attr, val)
        profile.save()
        return instance


class CustomTokenSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["email"] = user.email
        token["username"] = user.username
        token["is_super_admin"] = user.is_super_admin
        return token

    def validate(self, attrs):
        data = super().validate(attrs)
        if self.user.is_blocked:
            raise AuthenticationFailed("Your account has been blocked.")
        if not self.user.is_active:
            raise AuthenticationFailed("Your account is inactive.")
        return data


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True, validators=[validate_password])
    new_password2 = serializers.CharField(write_only=True)

    def validate(self, attrs):
        if attrs["new_password"] != attrs["new_password2"]:
            raise serializers.ValidationError({"new_password": "Passwords do not match."})
        return attrs


class VerifyEmailSerializer(serializers.Serializer):
    token = serializers.CharField()


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordSerializer(serializers.Serializer):
    token = serializers.CharField()
    password = serializers.CharField(write_only=True)


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField(required=False)


class EmptySerializer(serializers.Serializer):
    pass


class GoogleLoginSerializer(serializers.Serializer):
    credential = serializers.CharField(required=False)
    id_token = serializers.CharField(required=False)


class GoogleConfigSerializer(serializers.Serializer):
    google_client_id = serializers.CharField()
    google_enabled = serializers.BooleanField()
    expose_auth_tokens = serializers.BooleanField()


class PermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Permission
        fields = ("id", "codename", "description")


class RoleSerializer(serializers.ModelSerializer):
    permissions = serializers.SlugRelatedField(
        many=True, queryset=Permission.objects.all(), slug_field="codename", required=False
    )
    permission_codes = serializers.SerializerMethodField()
    user_count = serializers.SerializerMethodField()
    users = serializers.SerializerMethodField()

    class Meta:
        model = Role
        fields = (
            "id", "name", "description", "is_system", "permissions",
            "permission_codes", "user_count", "users",
        )
        read_only_fields = ("is_system",)

    @extend_schema_field(list)
    def get_permission_codes(self, obj) -> list:
        return list(obj.permissions.values_list("codename", flat=True))

    @extend_schema_field(OpenApiTypes.INT)
    def get_user_count(self, obj) -> int:
        return obj.users.count()

    @extend_schema_field(list)
    def get_users(self, obj) -> list:
        return [
            {"id": u.id, "email": u.email, "username": u.username}
            for u in obj.users.order_by("email")[:100]
        ]

    def validate_name(self, value):
        raw = (value or "").strip().lower().replace(" ", "_").replace("-", "_")
        if not ROLE_NAME_RE.match(raw):
            raise serializers.ValidationError(
                "Role name must start with a letter and use 2-50 lowercase letters, digits or underscores."
            )
        qs = Role.objects.filter(name__iexact=raw)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A role with this name already exists.")
        return raw

    def validate_description(self, value):
        return (value or "").strip()[:255]

    def validate(self, attrs):
        instance = self.instance
        if instance and instance.is_system and "name" in attrs and attrs["name"] != instance.name:
            raise serializers.ValidationError({"name": "System role names cannot be changed."})
        if instance and instance.name == Role.SUPER_ADMIN and "permissions" in attrs:
            raise serializers.ValidationError(
                {"permissions": "Super Admin always has every permission and cannot be edited."}
            )
        requester = getattr(self.context.get("request"), "user", None)
        if requester and not is_super_admin_user(requester):
            if instance and instance.is_system:
                raise serializers.ValidationError("Only a super admin can modify system roles.")
            new_perms = attrs.get("permissions")
            if new_perms is not None:
                own = set(
                    Permission.objects.filter(roles__users=requester).values_list("codename", flat=True)
                )
                requested = {p.codename for p in new_perms}
                if not requested.issubset(own):
                    raise serializers.ValidationError(
                        {"permissions": "You cannot grant permissions you do not hold."}
                    )
        return attrs
