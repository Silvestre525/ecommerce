from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.authtoken.models import Token

from .models import Person

User = get_user_model()
username_field = User._meta.get_field(User.USERNAME_FIELD)


class UserLoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=username_field.max_length)
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class PersonSerializer(serializers.ModelSerializer):
    class Meta:
        model = Person
        fields = ["name", "last_name", "dni", "city"]


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=User._meta.get_field("email").max_length)


class EmailTokenConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField(max_length=128)
    token = serializers.CharField(max_length=256, write_only=True)


class PasswordResetConfirmSerializer(EmailTokenConfirmSerializer):
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=4096)


class UserRegistrationSerializer(serializers.Serializer):
    username = serializers.CharField(
        max_length=username_field.max_length, validators=username_field.validators
    )
    email = serializers.EmailField(max_length=User._meta.get_field("email").max_length)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    persona = PersonSerializer()

    def validate_username(self, value):
        value = User.normalize_username(value)
        try:
            username_field.clean(value, None)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError("Ese usuario ya existe")
        return value

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("No se puede utilizar este correo para registrar la cuenta.")
        return value

    def validate(self, attrs):
        candidate = User(username=attrs["username"], email=attrs["email"])
        try:
            password_validation.validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages})
        return attrs

    def create(self, validated_data):
        person_data = validated_data.pop("persona")
        try:
            with transaction.atomic():
                group, _ = Group.objects.get_or_create(name="Visitante")
                # Serialize registrations even when no matching email row exists yet.
                Group.objects.select_for_update().get(pk=group.pk)
                if User.objects.filter(email__iexact=validated_data["email"]).exists():
                    raise serializers.ValidationError(
                        {"email": "No se puede utilizar este correo para registrar la cuenta."}
                    )
                user = User.objects.create_user(**validated_data)
                user.groups.add(group)
                Person.objects.create(user=user, **person_data)
                Token.objects.create(user=user)
        except IntegrityError:
            # Catch outside the atomic block so the connection is usable afterwards.
            raise serializers.ValidationError(
                {"detail": "No se pudo registrar la cuenta. Comprueba los datos."}
            )
        return user
