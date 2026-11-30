from rest_framework import permissions
from rest_framework.permissions import BasePermission
from rest_framework_simplejwt.tokens import AccessToken


class Is2FADone(BasePermission):
    """N'autorise que les identités ayant franchi la 2FA du propriétaire.

    Deux identités passent :
      - un JWT dont le token ne porte pas `two_fa_pending` (2FA validée) ;
      - une clé API : elle n'est créable que depuis une session JWT 2FA-validée
        (APIKeyViewSet), elle hérite donc de cette garantie.
    """

    def has_permission(self, request, view):
        if self._is_api_key(request):
            return True
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return False
        try:
            token = AccessToken(auth.split()[1])
        except Exception:
            return False
        return not token.get("two_fa_pending", False)

    @staticmethod
    def _is_api_key(request):
        from api.models import APIKey

        return isinstance(getattr(request, "auth", None), APIKey)


class IsSelfOrAdmin(permissions.BasePermission):
    def has_object_permission(self, request, view, obj):
        if request.user.is_staff:
            return True
        return obj.id == request.user.id

class IsAdmin(permissions.BasePermission):

    def has_permission(self, request, view):
        if request.user.is_authenticated:
            if request.user.role == "ADMIN":
                return True
        return False


class IsModerator(permissions.BasePermission):

    def has_permission(self, request, view):
        if request.user.is_authenticated:
            if request.user.role == "ADMIN" or request.user.role == "MODERATOR":
                return True
        return False


def is_channel_admin(channel, user):
    """Admin du salon (créateur ou promu) ou modérateur global."""
    from chat.models import ChannelMember

    if user.role in ("ADMIN", "MODERATOR"):
        return True
    return ChannelMember.objects.filter(
        channel=channel, user=user, role=ChannelMember.Role.ADMIN
    ).exists()


class IsChannelAdmin(permissions.BasePermission):
    """Réservé à l'admin du salon concerné (vérification au niveau objet)."""

    def has_object_permission(self, request, view, obj):
        return is_channel_admin(obj, request.user)
