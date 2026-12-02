from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.utils.throttling import (
    EmailVerificationConfirmThrottle,
    EmailVerificationThrottle,
    PasswordResetAccountThrottle,
    PasswordResetConfirmThrottle,
    PasswordResetIPThrottle,
)

from .account_security import (
    GENERIC_EMAIL_RESPONSE,
    confirm_email_verification,
    confirm_password_reset,
    request_email_verification,
    request_password_reset,
)
from .serializers import (
    EmailTokenConfirmSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
)

message_response = inline_serializer(
    name="AccountSecurityMessage", fields={"detail": serializers.CharField()}
)


class PasswordResetRequestView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PasswordResetIPThrottle, PasswordResetAccountThrottle]

    @extend_schema(tags=["Autenticación"], request=PasswordResetRequestSerializer, responses={200: message_response})
    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request_password_reset(serializer.validated_data["email"])
        return Response({"detail": GENERIC_EMAIL_RESPONSE})


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PasswordResetConfirmThrottle]

    @extend_schema(tags=["Autenticación"], request=PasswordResetConfirmSerializer, responses={200: message_response})
    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        confirm_password_reset(**serializer.validated_data)
        return Response({"detail": "Contraseña actualizada."})


class EmailVerificationRequestView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [EmailVerificationThrottle]

    @extend_schema(tags=["Autenticación"], request=None, responses={200: message_response})
    def post(self, request):
        request_email_verification(request.user)
        return Response({"detail": GENERIC_EMAIL_RESPONSE})


class EmailVerificationConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [EmailVerificationConfirmThrottle]

    @extend_schema(tags=["Autenticación"], request=EmailTokenConfirmSerializer, responses={200: message_response})
    def post(self, request):
        serializer = EmailTokenConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        confirm_email_verification(**serializer.validated_data)
        return Response({"detail": "Correo verificado."})
