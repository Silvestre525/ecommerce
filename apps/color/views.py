from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework.filters import SearchFilter
from rest_framework.generics import ListAPIView

from core.pagination import StandardResultsSetPagination

from ..utils.permissions import IsAdministrador
from .models import Color
from .serializers import ColorListSerializer


@extend_schema_view(
    get=extend_schema(
        tags=["Referencias de variantes"],
        summary="Listar colores",
        description="Solo usuarios autenticados del grupo Administrador. Orden fijo por título e ID.",
        responses={
            200: ColorListSerializer(many=True),
            401: OpenApiResponse(description="Autenticación requerida o inválida."),
            403: OpenApiResponse(description="Se requiere pertenecer al grupo Administrador."),
        },
    )
)
class ColorListView(ListAPIView):
    queryset = Color.objects.order_by("title", "id")
    serializer_class = ColorListSerializer
    permission_classes = [IsAdministrador]
    pagination_class = StandardResultsSetPagination
    filter_backends = [SearchFilter]
    search_fields = ["title"]
