from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect

from users.jwt_utils import issue_tokens


@login_required
def oauth_jwt_redirect(request):
    user = request.user

    # Même règle que les logins classiques : un compte 2FA repart avec un JWT
    # two_fa_pending, sinon l'OAuth deviendrait un contournement de la 2FA.
    tokens = issue_tokens(user, two_fa_pending=user.has_2fa())

    frontend_url = getattr(settings, "FRONTEND_URL", "https://localhost")

    redirect_url = (
        f"{frontend_url}/auth/callback?access={tokens['access']}&refresh={tokens['refresh']}"
    )

    return redirect(redirect_url)
