from rest_framework.authentication import BaseAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError


class ActiveUserJWTAuthentication(JWTAuthentication):
    """JWT auth that rejects blocked users."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if getattr(user, "is_blocked", False):
            raise InvalidToken("User account is blocked.")
        return user
