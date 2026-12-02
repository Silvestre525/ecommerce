from django.db import models


class OrderQuerySet(models.QuerySet):
    def for_user(self, user):
        if not user.is_authenticated:
            return self.none()
        if user.groups.filter(name="Administrador").exists():
            return self.all()
        return self.filter(person__user=user)

    def with_details(self):
        return self.select_related("person", "person__user")


class OrderManager(models.Manager.from_queryset(OrderQuerySet)):
    pass
