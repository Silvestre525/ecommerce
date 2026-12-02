import logging

from django.db import transaction
from django.db.models import Count, Q, Sum

logger = logging.getLogger(__name__)

class ProductService:
    """
    Servicio para manejar la lógica de negocio relacionada con los Productos.
    """

    @staticmethod
    def get_stock_statistics(queryset):
        """
        Calcula las estadísticas de stock para un queryset de productos.
        """
        return queryset.aggregate(
            total_products=Count("pk"),
            total_stock=Sum("stock", default=0),
            low_stock_products=Count("pk", filter=Q(stock__lt=10)),
        )

    @staticmethod
    def toggle_status(product, user=None):
        """
        Activa o desactiva un producto y registra el cambio.
        Devuelve un mensaje de éxito.
        """
        database = product._state.db or "default"
        with transaction.atomic(using=database):
            locked = type(product).objects.using(database).select_for_update().get(pk=product.pk)
            locked._set_active(not locked.is_active)
            product.is_active = locked.is_active
            product.update_date = locked.update_date
            state = "activado" if product.is_active else "desactivado"
            message = f"Producto '{locked.name}' {state}"
            
        username = user.username if user and hasattr(user, 'username') else "Sistema"
        logger.info(f"{message} por {username}")
        
        return message

    @staticmethod
    def update_stock(product, action, quantity, user=None):
        """
        Añade o reduce el stock de un producto validando la operación.
        Lanza ValueError si la operación no es válida.
        Devuelve (message, previous_stock, current_stock).
        """
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("La cantidad debe ser un entero mayor a 0")
            
        if action == "add":
            new_stock = product.add_stock(quantity, actor=user)
            message = f"Se añadieron {quantity} unidades"
        elif action == "reduce":
            new_stock = product.reduce_stock(quantity, actor=user)
            message = f"Se redujeron {quantity} unidades"
        else:
            raise ValueError("Acción debe ser 'add' o 'reduce'")
            
        username = user.username if user and hasattr(user, 'username') else "Sistema"
        logger.info(f"Stock actualizado para {product.name}: {message} por {username}")
        
        previous_stock = new_stock - quantity if action == "add" else new_stock + quantity
        
        return message, previous_stock, new_stock
