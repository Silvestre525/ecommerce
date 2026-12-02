from django.urls import path

from .views import OrderViewSet

urlpatterns = [
    path("", OrderViewSet.as_view({"get": "list", "post": "create"}), name="order_list_create"),
    path("my_orders/", OrderViewSet.as_view({"get": "my_orders"}), name="order_my_orders"),
    path("<int:pk>/", OrderViewSet.as_view({"get": "retrieve"}), name="order_detail"),
    path("<int:pk>/cancel/", OrderViewSet.as_view({"post": "cancel"}), name="order_cancel"),
    path("<int:pk>/transition/", OrderViewSet.as_view({"post": "transition"}), name="order_transition"),
    path("<int:pk>/record_payment/", OrderViewSet.as_view({"post": "record_payment"}), name="order_record_payment"),
]
