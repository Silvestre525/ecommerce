from django.contrib import admin

from .models import DetailOrder, NotificationOutbox, Order, OrderEvent, Payment


class ImmutableCommercialAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(ImmutableCommercialAdmin):
    list_display = ("id", "total", "currency", "status", "creation_date", "person", "legacy_incomplete")
    list_filter = ("status", "legacy_incomplete", "creation_date")
    list_select_related = ("person",)
    search_fields = ("=id", "person__name", "person__last_name")


admin.site.register(DetailOrder, ImmutableCommercialAdmin)
admin.site.register(OrderEvent, ImmutableCommercialAdmin)
admin.site.register(Payment, ImmutableCommercialAdmin)
admin.site.register(NotificationOutbox, ImmutableCommercialAdmin)
