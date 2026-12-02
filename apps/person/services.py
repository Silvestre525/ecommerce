from django.contrib.auth import authenticate, get_user_model
from django.db import transaction
from rest_framework.authtoken.models import Token

from apps.utils.token_policy import auth_token_expired, get_auth_token_ttl

from .models import EmailVerification, Person
from .serializers import PersonSerializer

class AuthService:
    """
    Servicio para el manejo de la autenticación
    """
    
    @staticmethod
    def authenticate_user(username, password):
        user = authenticate(username=username, password=password)
        if user is None or not user.is_active:
            raise ValueError("Invalid username or password.")
            
        with transaction.atomic():
            current = get_user_model().objects.select_for_update().filter(pk=user.pk).first()
            # A reset can finish after authenticate() but before token issuance.
            if current is None or not current.is_active or current.password != user.password:
                raise ValueError("Invalid username or password.")
            ttl = get_auth_token_ttl()
            token = Token.objects.filter(user=current).first()
            if token is not None and auth_token_expired(token, ttl=ttl):
                Token.objects.filter(user=current, pk=token.pk, created=token.created).delete()
            token, _ = Token.objects.get_or_create(user=current)
            return current, token
        
    @staticmethod
    def register_user(serializer):
        user = serializer.save()
        token = Token.objects.get(user=user)
        return user, token

class PersonService:
    """
    Servicio para el manejo del perfil
    """
    
    @staticmethod
    def get_profile_data(user):
        try:
            persona = user.person
            persona_data = PersonSerializer(persona).data
        except Person.DoesNotExist:
            persona_data = None
            
        try:
            email_verified = user.email_verification.is_verified
        except EmailVerification.DoesNotExist:
            email_verified = False

        return {
            "email_verified": email_verified,
            "username": user.username,
            "email": user.email,
            "persona": persona_data,
            "groups": list(user.groups.values_list("name", flat=True)),
        }
