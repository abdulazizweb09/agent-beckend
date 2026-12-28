from rest_framework import permissions


class IsAdmin(permissions.BasePermission):
    """Full admin access (super_admin or admin). Moderator/support do not pass."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or getattr(user, "is_blocked", False):
            return False
        if user.is_superuser:
            return True
        return user.roles.filter(name__in=["super_admin", "admin"]).exists()


class IsSuperAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or getattr(user, "is_blocked", False):
            return False
        return user.is_superuser or user.roles.filter(name="super_admin").exists()


class RBACPermission(permissions.BasePermission):
    """Check a permission code declared on the view.

    Views can define ``permission_map = {"action_or_METHOD": "perm.code"}``
    and/or ``required_permission = "perm.code"``. A list/tuple of codes means
    "any of these permissions".
    """

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or getattr(user, "is_blocked", False):
            return False
        if user.is_superuser or user.is_super_admin:
            return True
        codes = self.get_codes(request, view)
        if not codes:
            return False
        return any(user.has_perm_code(c) for c in codes)

    def get_codes(self, request, view):
        pmap = getattr(view, "permission_map", {}) or {}
        action = getattr(view, "action", None)
        code = pmap.get(action) if action else None
        if code is None:
            code = pmap.get(request.method.upper())
        if code is None:
            code = getattr(view, "required_permission", None)
        if code is None:
            return []
        if isinstance(code, (list, tuple)):
            return [c for c in code if c]
        return [code]


def HasPermission(codename):  # noqa: N802
    class _HasPermission(permissions.BasePermission):
        def has_permission(self, request, view):
            user = request.user
            if not user or not user.is_authenticated or getattr(user, "is_blocked", False):
                return False
            return user.has_perm_code(codename)

    return _HasPermission
