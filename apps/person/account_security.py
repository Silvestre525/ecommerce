import logging
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ImproperlyConfigured, ValidationError as DjangoValidationError
from django.core.mail import get_connection, send_mail
from django.core.validators import URLValidator, validate_email
from django.db import transaction
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework.exceptions import ValidationError
from rest_framework.authtoken.models import Token

from .models import EmailVerification
from .tokens import email_verification_token_generator

logger = logging.getLogger(__name__)
User = get_user_model()
GENERIC_EMAIL_RESPONSE = "Si la cuenta cumple los requisitos, recibirás un correo con instrucciones."
INVALID_LINK = "El enlace no es válido o ha caducado."


def frontend_link(purpose, user, token):
    local = getattr(settings, "APP_ENV", None) in {"development", "test"}
    base = getattr(settings, "FRONTEND_URL", "")
    if base in (None, "") and local:
        base = "http://localhost:3000"
    if not isinstance(base, str) or not base or any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in base
    ) or any(character in base for character in ("\\", "?", "#")):
        raise ImproperlyConfigured("Invalid FRONTEND_URL")
    try:
        URLValidator(schemes=["http", "https"] if local else ["https"])(base)
        parts = urlsplit(base)
        port = parts.port
        if (
            not parts.hostname or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or (port is not None and not 0 < port < 65536)
        ):
            raise ValueError
    except (DjangoValidationError, ValueError, UnicodeError):
        raise ImproperlyConfigured("Invalid FRONTEND_URL") from None
    query = urlencode({"uid": urlsafe_base64_encode(force_bytes(user.pk)), "token": token})
    paths = {"reset": "password-reset/confirm/", "verify": "email-verification/confirm/"}
    return f"{base.rstrip('/')}/{paths[purpose]}?{query}"


def _send_account_email(user, purpose, token):
    try:
        link = frontend_link(purpose, user, token)
        backend = settings.EMAIL_BACKEND
        if backend not in {
            "django.core.mail.backends.smtp.EmailBackend",
            "django.core.mail.backends.locmem.EmailBackend",
        }:
            raise ImproperlyConfigured("Account emails require SMTP or locmem")
        if (
            backend == "django.core.mail.backends.locmem.EmailBackend"
            and getattr(settings, "APP_ENV", None) not in {"development", "test"}
        ):
            raise ImproperlyConfigured("Locmem email is restricted to development/test")
        timeout = getattr(settings, "EMAIL_TIMEOUT", 5)
        if not isinstance(timeout, (int, float)) or not 0 < timeout <= 5:
            timeout = 5
        subject = "Restablecer contraseña" if purpose == "reset" else "Verificar correo electrónico"
        body = f"{subject}:\n{link}\n\nSi no solicitaste este correo, ignóralo."
        sent = send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
            fail_silently=False,
            connection=get_connection(backend=backend, timeout=timeout),
        )
        if sent != 1:
            logger.warning("account_email_delivery_failed error_type=MailNotAccepted")
    except Exception as exc:
        # SMTP/configuration errors may contain recipient addresses or links. Never log them.
        logger.warning("account_email_delivery_failed error_type=%s", type(exc).__name__)


def _eligible(user, *, reset=False):
    if user is None or not user.is_active or not user.email:
        return False
    if reset and not user.has_usable_password():
        return False
    try:
        validate_email(user.email)
    except DjangoValidationError:
        return False
    return not User.objects.filter(email__iexact=user.email).exclude(pk=user.pk).exists()


def request_password_reset(email):
    candidates = list(User.objects.filter(email__iexact=email.strip()).order_by("pk")[:2])
    if len(candidates) == 1 and _eligible(candidates[0], reset=True):
        user = candidates[0]
        _send_account_email(user, "reset", default_token_generator.make_token(user))


def request_email_verification(user):
    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=user.pk).first()
        if not _eligible(user):
            return
        record, _ = EmailVerification.objects.get_or_create(user=user, defaults={"email": user.email})
        if record.is_verified:
            return
        if record.email != user.email:
            record.email = user.email
            record.verified_at = None
            record.save(update_fields=["email", "verified_at"])
        token = email_verification_token_generator.make_token(user)
    # No database locks are held during SMTP I/O.
    _send_account_email(user, "verify", token)


def _locked_user(uid):
    try:
        pk = force_str(urlsafe_base64_decode(uid))
        return User.objects.select_for_update().get(pk=pk)
    except (ValueError, TypeError, OverflowError, UnicodeError, DjangoValidationError, User.DoesNotExist):
        return None


def _valid_token(generator, user, token):
    try:
        return generator.check_token(user, token)
    except (ValueError, UnicodeError, OverflowError):
        return False


def confirm_password_reset(uid, token, new_password):
    with transaction.atomic():
        user = _locked_user(uid)
        if not _eligible(user, reset=True) or not _valid_token(default_token_generator, user, token):
            raise ValidationError({"detail": INVALID_LINK})
        try:
            new_password.encode("utf-8")
            password_validation.validate_password(new_password, user=user)
        except UnicodeError:
            raise ValidationError({"new_password": ["La contraseña contiene caracteres inválidos."]})
        except DjangoValidationError as exc:
            raise ValidationError({"new_password": exc.messages})
        user.set_password(new_password)
        user.save(update_fields=["password"])
        Token.objects.filter(user=user).delete()


def confirm_email_verification(uid, token):
    with transaction.atomic():
        user = _locked_user(uid)
        if not _eligible(user) or not _valid_token(email_verification_token_generator, user, token):
            raise ValidationError({"detail": INVALID_LINK})
        record, _ = EmailVerification.objects.get_or_create(user=user, defaults={"email": user.email})
        if record.is_verified:
            raise ValidationError({"detail": INVALID_LINK})
        record.email = user.email
        record.verified_at = timezone.now()
        record.save(update_fields=["email", "verified_at"])
