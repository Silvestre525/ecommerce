import logging

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from core.idempotency import validate_idempotency_key

from ..color.models import Color
from ..size.models import Size
from ..utils.permissions import IsAdministrador, IsAdministradorOrVisitante
from .models import Product, ProductMutationReplay
from .pagination import ProductPagination
from .serializers import (
    ProductCreateUpdateSerializer,
    ProductDetailSerializer,
    ProductListSerializer,
    ProductPublicSerializer,
    ProductSerializer,
    PublicCatalogFacetsSerializer,
    StockAdjustmentSerializer,
    LowStockQuerySerializer,
)
from .services import ProductService

logger = logging.getLogger(__name__)
MUTATION_KEY_PARAMETER = OpenApiParameter(
    "Idempotency-Key", str, OpenApiParameter.HEADER,
    description="Clave opcional de 1 a 128 caracteres ASCII visibles.",
)
MUTATION_REPLAY_HEADER = OpenApiParameter(
    "Idempotency-Replayed", bool, OpenApiParameter.HEADER, response=[200],
    description="Indica si se devolvió el resultado guardado de una solicitud con clave.",
)


class ProductViewSet(viewsets.ModelViewSet):
    """
    ViewSet para gestión completa de productos con serializers optimizados.

    Permite operaciones CRUD completas con diferentes niveles de permisos:
    - Administradores: Acceso completo (crear, leer, actualizar, eliminar)
    - Visitantes: Solo lectura (listar y ver detalles)
    - Público: Acceso al catálogo básico sin autenticación
    """

    pagination_class = ProductPagination
    filter_backends = [
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    ]
    filterset_fields = ["categories", "suppliers", "color", "size", "is_active"]
    search_fields = ["name", "color__title", "size__title"]
    ordering_fields = ["name", "stock", "price", "creation_date", "update_date"]
    ordering = ["name", "pk"]

    def get_queryset(self):
        """
        Optimiza las consultas con select_related y prefetch_related
        """
        if self.action in ["public_catalog", "public_detail"]:
            return Product.objects.get_available_products().select_related("color", "size").prefetch_related("categories")
        base_queryset = Product.objects.with_details().active()

        # Para admin, mostrar todos los productos (incluso inactivos)
        if (
            self.request.user.is_authenticated
            and self.request.user.groups.filter(name="Administrador").exists()
        ):
            return Product.objects.with_details()

        return base_queryset

    def get_serializer_class(self):
        """
        Devuelve diferentes serializers según la acción
        """
        if self.action == "list":
            return ProductListSerializer
        elif self.action == "retrieve":
            return ProductDetailSerializer
        elif self.action in ["create", "update", "partial_update"]:
            return ProductCreateUpdateSerializer
        elif self.action in ["public_catalog", "public_detail"]:
            return ProductPublicSerializer
        return ProductSerializer

    def get_permissions(self):
        """
        Permisos básicos:
        - create, update, partial_update, destroy: Solo Administradores
        - list, retrieve: Administradores y Visitantes
        - public_catalog, low_stock, out_of_stock: Según configuración específica
        """
        if self.action in ["create", "update", "partial_update", "destroy"]:
            permission_classes = [IsAdministrador]
        elif self.action in ["list", "retrieve"]:
            permission_classes = [IsAdministradorOrVisitante]
        elif self.action in ["public_catalog", "public_detail", "public_facets"]:
            permission_classes = [AllowAny]
        elif self.action in ["low_stock", "out_of_stock", "toggle_status"]:
            permission_classes = [IsAdministrador]
        else:
            permission_classes = [IsAdministrador]

        return [permission() for permission in permission_classes]

    @extend_schema(
        tags=["Productos"],
        summary="Listar productos",
        description="Lista todos los productos activos con información optimizada. **Privado:** Administrador o Visitante.",
        parameters=[
            OpenApiParameter(
                name="categories",
                description="Filtrar por categoría (ID)",
                required=False,
                type=int,
            ),
            OpenApiParameter(
                name="suppliers",
                description="Filtrar por proveedor (ID)",
                required=False,
                type=int,
            ),
            OpenApiParameter(
                name="color",
                description="Filtrar por color (ID)",
                required=False,
                type=int,
            ),
            OpenApiParameter(
                name="size",
                description="Filtrar por tamaño (ID)",
                required=False,
                type=int,
            ),
            OpenApiParameter(
                name="search",
                description="Buscar por nombre, color o tamaño",
                required=False,
                type=str,
            ),
            OpenApiParameter(
                name="ordering",
                description="Ordenar por 'name', 'stock', 'creation_date'",
                required=False,
                type=str,
            ),
        ],
    )
    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)

        # Agregar estadísticas útiles
        queryset = self.filter_queryset(self.get_queryset())

        if isinstance(response.data, dict) and "results" in response.data:
            stats = ProductService.get_stock_statistics(queryset)
            response.data.update({"statistics": stats})

        return response

    @extend_schema(
        tags=["Productos"],
        summary="Ver detalle de producto",
        description="Obtiene detalles completos de un producto específico con información extendida. **Privado:** Administrador o Visitante.",
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @extend_schema(
        tags=["Productos"],
        summary="Crear nuevo producto",
        description="Crea un nuevo producto en el sistema con validaciones mejoradas. **Privado:** Solo Administradores.",
        request=ProductCreateUpdateSerializer,
        responses={
            201: ProductDetailSerializer,
            400: OpenApiResponse(description="Datos inválidos"),
            403: OpenApiResponse(description="Sin permisos - solo administradores"),
        },
    )
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        if serializer.is_valid():
            product = serializer.save()
            logger.info(f"Producto creado: {product.name} por {request.user.username}")

            # Devolver respuesta con serializer detallado
            detail_serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
            return Response(detail_serializer.data, status=status.HTTP_201_CREATED)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @extend_schema(
        tags=["Productos"],
        summary="Actualizar producto completo",
        description="Actualiza completamente un producto existente. **Privado:** Solo Administradores.",
        request=ProductCreateUpdateSerializer,
        responses={
            200: ProductDetailSerializer,
            403: OpenApiResponse(description="Sin permisos - solo administradores"),
            404: OpenApiResponse(description="Producto no encontrado"),
        },
    )
    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data)
        if serializer.is_valid():
            product = serializer.save()
            logger.info(
                f"Producto actualizado: {product.name} por {request.user.username}"
            )

            # Devolver respuesta con serializer detallado
            detail_serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
            return Response(detail_serializer.data)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @extend_schema(
        tags=["Productos"],
        summary="Actualizar producto parcialmente",
        description="Actualiza parcialmente un producto existente. **Privado:** Solo Administradores.",
        request=ProductCreateUpdateSerializer,
        responses={
            200: ProductDetailSerializer,
            403: OpenApiResponse(description="Sin permisos - solo administradores"),
            404: OpenApiResponse(description="Producto no encontrado"),
        },
    )
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        if serializer.is_valid():
            product = serializer.save()
            logger.info(
                f"Producto actualizado parcialmente: {product.name} por {request.user.username}"
            )

            # Devolver respuesta con serializer detallado
            detail_serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
            return Response(detail_serializer.data)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @extend_schema(
        tags=["Productos"],
        summary="Eliminar producto",
        description="Solo administradores. Los pedidos y los movimientos de inventario, incluso de stock inicial, protegen el producto y causan 409.",
        responses={
            204: OpenApiResponse(description="Producto eliminado exitosamente"),
            409: OpenApiResponse(description="Producto con referencias protegidas"),
            403: OpenApiResponse(description="Sin permisos - solo administradores"),
            404: OpenApiResponse(description="Producto no encontrado"),
        },
    )
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        product_name = instance.name
        try:
            self.perform_destroy(instance)
        except ProtectedError:
            return Response(
                {"detail": "El producto tiene referencias protegidas; desactívelo en lugar de eliminarlo."},
                status=status.HTTP_409_CONFLICT,
            )
        logger.warning("Producto eliminado: %s por %s", product_name, request.user.username)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        tags=["Productos"],
        summary="Catálogo público de productos",
        description="Obtiene un catálogo básico de productos disponibles con información mínima. **Público:** Sin autenticación requerida.",
        parameters=[
            OpenApiParameter("color", int, description="ID de color"),
            OpenApiParameter("size", int, description="ID de talle"),
            OpenApiParameter("categories", int, description="ID de categoría"),
            OpenApiParameter("search", str, description="Texto en nombre, color o talle"),
            OpenApiParameter("page", int),
            OpenApiParameter("page_size", int, description="Máximo 100"),
        ],
        responses={
            200: OpenApiResponse(description="Lista básica de productos públicos")
        },
    )
    @action(detail=False, methods=["get"], permission_classes=[AllowAny])
    def public_catalog(self, request):
        products = self.filter_queryset(self.get_queryset()).distinct()
        return self._product_page(products, ProductPublicSerializer, message="Catálogo público de productos")

    @extend_schema(
        tags=["Productos"],
        summary="Opciones públicas de color y talle",
        description="Opciones con al menos una variante vendible, ordenadas por título e ID.",
        responses=PublicCatalogFacetsSerializer,
    )
    @action(detail=False, methods=["get"], filter_backends=[], pagination_class=None)
    def public_facets(self, request):
        available = Product.objects.get_available_products().order_by()
        facets = {
            "colors": Color.objects.filter(pk__in=available.values("color_id")).order_by("title", "pk"),
            "sizes": Size.objects.filter(pk__in=available.values("size_id")).order_by("title", "pk"),
        }
        return Response(PublicCatalogFacetsSerializer(facets).data)

    @extend_schema(tags=["Productos"], responses=ProductPublicSerializer)
    @action(detail=True, methods=["get"], permission_classes=[AllowAny])
    def public_detail(self, request, pk=None):
        product = self.get_object()
        return Response(ProductPublicSerializer(product, context=self.get_serializer_context()).data)

    def _product_page(self, queryset, serializer_class, **metadata):
        page = self.paginate_queryset(queryset)
        serializer = serializer_class(page, many=True, context=self.get_serializer_context())
        response = self.get_paginated_response(serializer.data)
        # Preserve the existing action payload key while adding standard pagination.
        response.data.update(products=serializer.data, **metadata)
        return response

    @extend_schema(
        tags=["Productos"],
        summary="Productos con stock bajo",
        description="Lista productos con stock bajo (menos de 10 unidades). **Privado:** Solo Administradores.",
        parameters=[
            OpenApiParameter(
                name="threshold",
                description="Umbral de stock bajo (por defecto 10)",
                required=False,
                type=int,
            ),
        ],
        responses={
            200: OpenApiResponse(description="Lista de productos con stock bajo")
        },
    )
    @action(detail=False, methods=["get"])
    def low_stock(self, request):
        params = LowStockQuerySerializer(data=request.query_params)
        params.is_valid(raise_exception=True)
        threshold = params.validated_data["threshold"]
        products = self.filter_queryset(self.get_queryset().get_low_stock_products(threshold)).distinct()
        return self._product_page(
            products, ProductListSerializer, threshold=threshold,
            message=f"Productos con stock bajo (menos de {threshold} unidades)",
        )

    @extend_schema(
        tags=["Productos"],
        summary="Productos sin stock",
        description="Lista productos sin stock disponible. **Privado:** Solo Administradores.",
        responses={200: OpenApiResponse(description="Lista de productos sin stock")},
    )
    @action(detail=False, methods=["get"])
    def out_of_stock(self, request):
        products = self.filter_queryset(self.get_queryset().get_out_of_stock_products()).distinct()
        return self._product_page(products, ProductListSerializer, message="Productos sin stock")

    def _run_product_mutation(self, product, payload, mutate):
        key = self.request.headers.get("Idempotency-Key")
        if key is None:
            return mutate(product)
        validate_idempotency_key(key)
        database = product._state.db
        records = ProductMutationReplay.objects.using(database)
        with transaction.atomic(using=database):
            # Stock adjustments and activation already use this same row lock.
            locked = get_object_or_404(
                Product.objects.using(database).select_for_update(), pk=product.pk,
            )
            scope = {
                "product": locked, "actor": self.request.user,
                "action": self.action, "key": key,
            }
            previous = records.filter(**scope).first()
            if previous is not None:
                if previous.payload != payload:
                    return Response(
                        {"detail": "La clave de idempotencia ya se utilizó con otros datos."},
                        status=status.HTTP_409_CONFLICT,
                    )
                return Response(previous.response, headers={"Idempotency-Replayed": "true"})

            response = mutate(locked)
            if response.status_code == status.HTTP_200_OK:
                records.create(**scope, payload=payload, response=response.data)
                response["Idempotency-Replayed"] = "false"
            return response

    @extend_schema(
        tags=["Productos"],
        summary="Cambiar estado activo/inactivo",
        description="Activa o desactiva un producto. **Privado:** Solo Administradores.",
        request=None,
        parameters=[MUTATION_KEY_PARAMETER, MUTATION_REPLAY_HEADER],
        responses={
            200: OpenApiResponse(description="Estado cambiado exitosamente"),
            400: OpenApiResponse(description="Clave o cuerpo inválido"),
            404: OpenApiResponse(description="Producto no encontrado"),
        },
    )
    @action(detail=True, methods=["patch"])
    def toggle_status(self, request, pk=None):
        product = self.get_object()
        if "Idempotency-Key" in request.headers and request.data:
            raise ValidationError({"detail": "La alternancia con clave no admite un cuerpo con datos."})
        return self._run_product_mutation(product, {}, self._toggle_product)

    def _toggle_product(self, product):
        try:
            message = ProductService.toggle_status(product, user=self.request.user)
        except DjangoValidationError as exc:
            return Response(exc.message_dict, status=status.HTTP_400_BAD_REQUEST)

        serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
        return Response(
            {
                "message": message,
                "product": serializer.data,
            }
        )

    @extend_schema(
        tags=["Productos"],
        summary="Actualizar stock",
        description="Añade o reduce stock de un producto. **Privado:** Solo Administradores.",
        request=StockAdjustmentSerializer,
        parameters=[MUTATION_KEY_PARAMETER, MUTATION_REPLAY_HEADER],
        responses={
            200: OpenApiResponse(description="Stock actualizado exitosamente"),
            400: OpenApiResponse(description="Datos inválidos"),
            409: OpenApiResponse(description="Clave utilizada con otros datos"),
            404: OpenApiResponse(description="Producto no encontrado"),
        },
    )
    @action(detail=True, methods=["patch"])
    def update_stock(self, request, pk=None):
        product = self.get_object()

        adjustment = StockAdjustmentSerializer(data=request.data)
        adjustment.is_valid(raise_exception=True)
        payload = dict(adjustment.validated_data)
        return self._run_product_mutation(
            product, payload, lambda locked: self._adjust_product_stock(locked, **payload),
        )

    def _adjust_product_stock(self, product, action, quantity):
        try:
            message, prev_stock, cur_stock = ProductService.update_stock(
                product, action, quantity, user=self.request.user
            )

            serializer = ProductDetailSerializer(product, context=self.get_serializer_context())
            return Response(
                {
                    "message": message,
                    "previous_stock": prev_stock,
                    "current_stock": cur_stock,
                    "product": serializer.data,
                }
            )

        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
