"""Compatibility import; new callers should use apps.billing.services."""
from .services import emitir_factura_para_orden

__all__ = ["emitir_factura_para_orden"]
