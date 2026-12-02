import re
import warnings

from PIL import Image, UnidentifiedImageError
from rest_framework import serializers


class StrictIntegerField(serializers.IntegerField):
    """Acepta enteros JSON o texto entero multipart, nunca bool ni decimales."""

    def to_internal_value(self, data):
        if isinstance(data, bool) or not (
            isinstance(data, int)
            or (isinstance(data, str) and re.fullmatch(r"[+-]?[0-9]+", data.strip()))
        ):
            self.fail("invalid")
        return super().to_internal_value(data)


class SafeProductImageField(serializers.ImageField):
    max_bytes = 5 * 1024 * 1024
    max_dimension = 4096
    max_pixels = 16_000_000
    allowed_formats = {"JPEG", "PNG", "GIF", "WEBP"}

    def to_internal_value(self, data):
        # Check the upload before DRF/Pillow attempts image verification.
        upload = serializers.FileField.to_internal_value(self, data)
        if upload.size > self.max_bytes:
            raise serializers.ValidationError("La imagen no puede superar 5 MiB.")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                upload.seek(0)
                image = Image.open(upload)
                width, height = image.size
                if image.format not in self.allowed_formats:
                    raise serializers.ValidationError("Formato de imagen no permitido.")
                if (
                    max(width, height) > self.max_dimension
                    or width * height > self.max_pixels
                ):
                    raise serializers.ValidationError("La imagen excede las dimensiones permitidas (4096 px, 16 MP).")
                # Animated uploads can hide unbounded decompression work in later frames.
                if getattr(image, "is_animated", False):
                    raise serializers.ValidationError("No se permiten imágenes animadas.")
                image.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError,
                Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise serializers.ValidationError("El archivo no es una imagen válida y segura.")
        finally:
            upload.seek(0)
        return super().to_internal_value(upload)
