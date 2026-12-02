"""Internal gateway contract, not a claim about the unverified AFIP SDK API."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class VoucherRequest:
    issuer_cuit: str
    environment: str
    point_of_sale: int
    voucher_type: int
    number: int
    document_type: int
    document_number: str
    total: Decimal
    currency: str
    concept: int = 1  # Goods (clothing), not services; fiscal review is still required.


@dataclass(frozen=True)
class AuthorizedVoucher:
    issuer_cuit: str
    environment: str
    point_of_sale: int
    voucher_type: int
    number: int
    document_type: int
    document_number: str
    total: Decimal
    currency: str
    cae: str
    cae_expiration: date


class DefinitiveRejection(Exception):
    """Only when the provider explicitly guarantees no voucher was authorized."""


class BillingGateway(Protocol):
    def check_ready(self) -> None: ...

    def get_last_voucher(self, point_of_sale: int, voucher_type: int) -> int: ...

    def issue(self, request: VoucherRequest) -> AuthorizedVoucher: ...

    def get_voucher_info(
        self, point_of_sale: int, voucher_type: int, number: int
    ) -> AuthorizedVoucher: ...


class AfipGateway:
    """Fail closed until the installed SDK and fiscal mapping are verified."""

    def check_ready(self):
        raise NotImplementedError(
            "Integración AFIP no verificada: implementar y auditar el adaptador "
            "y la recuperación getVoucherInfo antes de habilitar emisiones."
        )

    def get_last_voucher(self, point_of_sale, voucher_type):
        self.check_ready()

    def issue(self, request):
        self.check_ready()
        # Deliberately unreachable until check_ready and the mapping are implemented.
        # No SDK import during Django/Celery startup or with billing disabled.
        from afip.models import Afip  # noqa: F401

        raise NotImplementedError("Falta verificar el contrato de emisión del SDK AFIP")

    def get_voucher_info(self, point_of_sale, voucher_type, number):
        raise NotImplementedError("Falta verificar getVoucherInfo del SDK AFIP")
