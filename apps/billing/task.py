"""Compatibility import; Celery discovers the canonical tasks module."""
from .tasks import procesar_factura_afip

__all__ = ["procesar_factura_afip"]
