import hmac
from dataclasses import dataclass

from django.conf import settings
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed


@dataclass(frozen=True)
class TenantPrincipal:
    tenant_id: str

    @property
    def is_authenticated(self) -> bool:
        return True


class TenantAPIKeyAuthentication(BaseAuthentication):
    def authenticate(self, request):
        tenant_id = request.headers.get("X-Tenant-ID", "")
        supplied_key = request.headers.get("X-API-Key", "")
        expected_key = settings.GSBPM_API_KEYS.get(tenant_id)
        if not tenant_id or not supplied_key or not expected_key:
            raise AuthenticationFailed("Valid tenant credentials are required.")
        if not hmac.compare_digest(supplied_key, str(expected_key)):
            raise AuthenticationFailed("Valid tenant credentials are required.")
        return TenantPrincipal(tenant_id), None
