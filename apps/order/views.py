from drf_spectacular.utils import OpenApiParameter, extend_schema
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.utils.permissions import IsAdministrador, IsAdministradorOrVisitante, IsOwnerOrAdministrador

from .models import Order
from .serializers import (
    CancellationSerializer, ManualPaymentSerializer, OrderCreateSerializer,
    OrderDetailSerializer, OrderSerializer, OrderTransitionSerializer,
)
from .services import OrderService


@extend_schema(tags=["Órdenes"])
class OrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = OrderSerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ["status"]
    ordering_fields = ["creation_date", "total"]
    ordering = ["-creation_date", "-pk"]

    def get_queryset(self):
        queryset = Order.objects.with_details().for_user(self.request.user)
        if self.action in {"retrieve", "cancel", "transition", "record_payment"}:
            queryset = queryset.prefetch_related("details", "events").select_related("payment")
        return queryset

    def get_permissions(self):
        if self.action in {"record_payment", "transition"}:
            classes = [IsAdministrador]
        elif self.action in {"retrieve", "cancel"}:
            classes = [IsOwnerOrAdministrador]
        else:
            classes = [IsAdministradorOrVisitante]
        return [permission() for permission in classes]

    def get_serializer_class(self):
        return {
            "create": OrderCreateSerializer,
            "retrieve": OrderDetailSerializer,
            "cancel": CancellationSerializer,
            "transition": OrderTransitionSerializer,
            "record_payment": ManualPaymentSerializer,
        }.get(self.action, OrderSerializer)

    @extend_schema(
        request=OrderCreateSerializer,
        responses={201: OrderDetailSerializer, 200: OrderDetailSerializer},
        parameters=[OpenApiParameter(
            "Idempotency-Key", str, OpenApiParameter.HEADER, required=True,
            description="Clave única por usuario y compra; reutilizar para reintentos del mismo contenido.",
        )],
    )
    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order, created = OrderService.create_order(
            user=request.user, idempotency_key=request.headers.get("Idempotency-Key"),
            **serializer.validated_data,
        )
        return Response(
            OrderDetailSerializer(order, context=self.get_serializer_context()).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
            headers={"Idempotency-Replayed": "false" if created else "true", "Location": f"/api/order/{order.pk}/"},
        )

    @extend_schema(responses=OrderSerializer(many=True))
    @action(detail=False, methods=["get"])
    def my_orders(self, request):
        queryset = self.filter_queryset(OrderService.get_user_orders(request.user))
        page = self.paginate_queryset(queryset)
        if page is not None:
            return self.get_paginated_response(OrderSerializer(page, many=True).data)
        return Response(OrderSerializer(queryset, many=True).data)

    @extend_schema(request=CancellationSerializer, responses=OrderDetailSerializer)
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        order = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = OrderService.cancel_order(order.pk, actor=request.user, **serializer.validated_data)
        return Response(OrderDetailSerializer(order).data)

    @extend_schema(request=OrderTransitionSerializer, responses=OrderDetailSerializer)
    @action(detail=True, methods=["post"])
    def transition(self, request, pk=None):
        order = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        order = OrderService.transition(order.pk, actor=request.user, target=data["status"], reason=data["reason"])
        return Response(OrderDetailSerializer(order).data)

    @extend_schema(request=ManualPaymentSerializer, responses=OrderDetailSerializer)
    @action(detail=True, methods=["post"])
    def record_payment(self, request, pk=None):
        order = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order = OrderService.record_manual_payment(order.pk, actor=request.user, **serializer.validated_data)
        return Response(OrderDetailSerializer(order).data)
