from django.conf import settings
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response


@extend_schema(
    tags=["Debug"],
    summary="Verificar autenticación (sólo DEBUG)",
    responses={200: dict, 404: None},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def debug_auth(request):
    if not settings.DEBUG:
        raise Http404
    return Response(
        {
            "authenticated": True,
            "user": {
                "id": request.user.pk,
                "username": request.user.username,
                "groups": list(request.user.groups.values_list("name", flat=True)),
            },
        }
    )


@extend_schema(tags=["Sistema"], summary="Información pública del sistema", responses={200: dict})
@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def system_info(request):
    return Response(
        {
            "system": "Ecommerce API",
            "status": "active",
            "authentication_supported": ["Token", "Bearer"],
        }
    )
