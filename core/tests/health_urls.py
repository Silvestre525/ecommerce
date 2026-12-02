from django.urls import path
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.urls import urlpatterns as project_urls


class ThrottleProbe(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"status": "ok"})


class ValidationProbe(ThrottleProbe):
    def get(self, request):
        raise ValidationError({"field": "invalid"})


urlpatterns = [
    path("__test__/throttled/", ThrottleProbe.as_view()),
    path("__test__/validation/", ValidationProbe.as_view()),
    *project_urls,
]
