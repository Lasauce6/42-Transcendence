from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

User = get_user_model()


class EmailOrUsernameModelBackend(ModelBackend):
    """Authentification par username ou par adresse email.

    Le champ « username » des vues de login accepte indifféremment un nom
    d'utilisateur ou un email : les usernames sont limités à [a-zA-Z0-9_-] par
    le serializer d'inscription, ils ne peuvent donc jamais contenir de « @ ».
    Un identifiant contenant un « @ » est ainsi toujours un email, sans risque
    de résoudre vers le compte d'un autre utilisateur.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        if username is None or password is None:
            return None

        identifier = str(username).strip()
        if "@" not in identifier:
            return super().authenticate(request, username=identifier, password=password, **kwargs)

        # Insensible à la casse : les utilisateurs saisissent leur adresse
        # en majuscules ou minuscules selon leur clavier, il n'y a aucune raison
        # d'exiger la casse exacte de la valeur stockée en base.
        user = self._get_by_email(identifier)
        if user is None:
            # Même coût qu'un compte inexistant, pour ne pas créer d'oracle
            # sur l'existence d'un email (écho de ModelBackend, #20760).
            User().set_password(password)
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None

    def _get_by_email(self, email):
        try:
            return User._default_manager.get(email__iexact=email)
        except User.DoesNotExist:
            return None
