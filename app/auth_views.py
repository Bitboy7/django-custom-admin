"""Login con 2FA + captcha de Cloudflare Turnstile en el paso de contraseña."""
from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.utils.translation import gettext_lazy as _
from two_factor.views import LoginView

from app.services import turnstile_service


class CaptchaAuthenticationForm(AuthenticationForm):
    """Revisa el captcha ANTES de autenticar: sin captcha válido no se prueba
    la contraseña ni cuenta como intento fallido en axes."""

    error_messages = {
        **AuthenticationForm.error_messages,
        "captcha": _("Confirma que no eres un robot e intenta de nuevo."),
        "captcha_unavailable": _(
            "No pudimos comprobar el captcha en este momento. Espera unos segundos e intenta de nuevo."
        ),
    }

    def clean(self):
        if self.request is not None:
            result = turnstile_service.verify_request(self.request)
            if not result.ok:
                code = "captcha_unavailable" if result.reason == "unavailable" else "captcha"
                raise forms.ValidationError(self.error_messages[code], code=code)
        return super().clean()


class CaptchaLoginView(LoginView):
    form_list = (
        (LoginView.AUTH_STEP, CaptchaAuthenticationForm),
        *[(name, form) for name, form in LoginView.form_list if name != LoginView.AUTH_STEP],
    )

    def get_prefix(self, request, *args, **kwargs):
        # Mismo prefijo que two_factor ('login_view-current_step', sesión del
        # asistente): no rompe formularios abiertos ni pruebas existentes.
        return "login_view"

    def get_context_data(self, form, **kwargs):
        context = super().get_context_data(form, **kwargs)
        context["turnstile_site_key"] = turnstile_service.site_key()
        context["captcha_error"] = next(
            (
                err.messages[0]
                for err in form.errors.as_data().get("__all__", [])
                if err.code in ("captcha", "captcha_unavailable")
            ),
            "",
        )
        return context
