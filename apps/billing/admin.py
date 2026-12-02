from django.contrib import admin

from .models import FiscalSequence, Invoice


class ReadOnlyFiscalAdmin(admin.ModelAdmin):
    actions = None

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Invoice)
class InvoiceAdmin(ReadOnlyFiscalAdmin):
    list_display = ("id", "order", "status", "punto_venta", "tipo_comprobante", "numero_factura", "total", "currency")
    list_filter = ("status", "environment", "tipo_comprobante", "punto_venta")
    search_fields = ("=order__id", "=numero_factura", "document_number", "cae")


@admin.register(FiscalSequence)
class FiscalSequenceAdmin(ReadOnlyFiscalAdmin):
    list_display = ("issuer_cuit", "environment", "punto_venta", "tipo_comprobante", "last_confirmed_number", "active_invoice")
