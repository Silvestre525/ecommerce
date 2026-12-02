from django.contrib import admin
from django.core.exceptions import PermissionDenied

from .models import Product, StockMovement


class ReadOnlyCatalogAdmin(admin.ModelAdmin):
    """Las escrituras pasan por la API y sus transacciones/auditoría, no por admin."""

    actions = None

    def get_readonly_fields(self, request, obj=None):
        return tuple(
            field.name for field in (*self.model._meta.fields, *self.model._meta.many_to_many)
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        raise PermissionDenied("El catálogo y su auditoría son de solo lectura en admin.")

    def delete_model(self, request, obj):
        raise PermissionDenied("El catálogo y su auditoría son de solo lectura en admin.")

    def delete_queryset(self, request, queryset):
        raise PermissionDenied("El catálogo y su auditoría son de solo lectura en admin.")


@admin.register(Product)
class ProductAdmin(ReadOnlyCatalogAdmin):
    list_display = ("name", "stock", "is_active", "color", "size")
    list_filter = ("is_active", "categories", "suppliers")
    search_fields = ("name",)


@admin.register(StockMovement)
class StockMovementAdmin(ReadOnlyCatalogAdmin):
    list_display = ("created_at", "product", "quantity_change", "stock_after", "reason", "order", "actor")
    list_select_related = ("product__color", "order", "actor")
