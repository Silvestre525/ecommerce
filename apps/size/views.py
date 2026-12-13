from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework.filters import SearchFilter
from rest_framework.generics import ListAPIView

from core.pagination import StandardResultsSetPagination

from ..utils.permissions import IsAdministrador
from .models import Size
from .serializers import SizeListSerializer


@extend_schema_view(
    get=extend_schema(
        tags=["Referencias de variantes"],
        summary="Listar talles",
        description="Solo usuarios autenticados del grupo Administrador. Orden fijo por título e ID; títulos sin normalizar.",
        responses={
            200: SizeListSerializer(many=True),
            401: OpenApiResponse(description="Autenticación requerida o inválida."),
            403: OpenApiResponse(description="Se requiere pertenecer al grupo Administrador."),
        },
    )
)
class SizeListView(ListAPIView):
    queryset = Size.objects.order_by("title", "id")
    serializer_class = SizeListSerializer
    permission_classes = [IsAdministrador]
    pagination_class = StandardResultsSetPagination
    filter_backends = [SearchFilter]
    search_fields = ["title"]
