from rest_framework.exceptions import ValidationError


def validate_idempotency_key(key):
    if not isinstance(key, str) or not 1 <= len(key) <= 128 or any(
        not 33 <= ord(char) <= 126 for char in key
    ):
        raise ValidationError({
            "Idempotency-Key": "Envía una clave ASCII de 1 a 128 caracteres sin espacios."
        })
