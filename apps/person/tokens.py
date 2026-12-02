from django.contrib.auth.tokens import PasswordResetTokenGenerator

from .models import EmailVerification


class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    key_salt = "apps.person.tokens.EmailVerificationTokenGenerator"

    def _make_hash_value(self, user, timestamp):
        state = EmailVerification.objects.filter(user=user).values("email", "verified_at").first()
        verification_state = "" if state is None else f"{state['email']}:{state['verified_at']}"
        # Include Django's password, email and last_login binding, plus single-use state.
        return f"{super()._make_hash_value(user, timestamp)}:verify:{verification_state}"


email_verification_token_generator = EmailVerificationTokenGenerator()
