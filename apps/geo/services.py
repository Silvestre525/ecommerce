from .models import Country, Province, City

def location_id(value, parameter):
    if not value:
        raise ValueError(f"Parámetro '{parameter}' es requerido")
    try:
        identifier = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Parámetro '{parameter}' debe ser un entero positivo")
    if identifier <= 0:
        raise ValueError(f"Parámetro '{parameter}' debe ser un entero positivo")
    return identifier


class GeoService:
    """
    Servicio para manejar la lógica de negocio de Geografía
    """
    @staticmethod
    def get_public_countries():
        return Country.objects.values("id", "name").order_by("name", "pk")

    @staticmethod
    def get_provinces_by_country(country_id):
        country_id = location_id(country_id, "country_id")
        try:
            country = Country.objects.get(id=country_id)
            provinces = Province.objects.filter(country=country).values("id", "name").order_by("name", "pk")
            return country, provinces
        except Country.DoesNotExist:
            raise KeyError("País no encontrado")

    @staticmethod
    def get_cities_by_province(province_id):
        province_id = location_id(province_id, "province_id")
        try:
            province = Province.objects.select_related("country").get(id=province_id)
            cities = City.objects.filter(province=province).values("id", "name").order_by("name", "pk")
            return province, cities
        except Province.DoesNotExist:
            raise KeyError("Provincia no encontrada")

    @staticmethod
    def get_cities_by_country(country_id):
        country_id = location_id(country_id, "country_id")
        try:
            country = Country.objects.get(id=country_id)
            cities = City.objects.filter(province__country=country).values("id", "name", "province__name").order_by("name", "pk")
            return country, cities
        except Country.DoesNotExist:
            raise KeyError("País no encontrado")
