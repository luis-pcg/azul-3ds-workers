"""Réplica del bug de sesión 3DS de pyazul en modo multi-worker.

Reproduce exactamente el mecanismo de payment_azul_webservices:

- Un caché a nivel de módulo (= uno por proceso worker) guarda la instancia
  del servicio de pyazul, igual que ``payment_azul_webservices/utils.py``
  guarda el cliente PyAzul en ``_client_cache``.
- ``/azul_repro/start`` simula la respuesta de ``secure_sale``: pyazul siembra
  la sesión 3DS en ``SecureService.session_store`` (dict en memoria) y el
  navegador recibe el ``secure_id``.
- ``/azul_repro/challenge`` simula el callback del ACS con el CRes: llama al
  ``SecureService.process_challenge`` REAL de pyazul. Si la petición cae en un
  worker distinto al que inició, la sesión no existe y pyazul lanza
  ``AzulError: No session data found for session_id`` — el mismo error de
  producción. La red nunca se toca: el error ocurre antes del request HTTP.
"""

import asyncio
import json
import logging
import os
import uuid

from pyazul.core.exceptions import AzulError
from pyazul.services.secure import SecureService

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)

# Igual que payment_azul_webservices.utils._client_cache: estado a nivel de
# módulo, privado de cada proceso worker.
_service_cache = {}


class _StubSettings:
    """Solo se usa settings.MERCHANT_ID dentro de SecureService."""

    MERCHANT_ID = "39038540035"


class _StubAzulClient:
    """Sustituye la red. Solo se alcanza si la sesión SÍ se encontró."""

    async def _async_request(self, data, operation="", is_secure=False):
        return {
            "ResponseMessage": "APROBADA",
            "IsoCode": "00",
            "AzulOrderId": data.get("AzulOrderId"),
            "_note": "stub: respuesta simulada, la red nunca se toca",
        }


def _get_service():
    """Mismo patrón que utils.get_pyazul_client: caché por proceso."""
    key = "provider_1"
    if key not in _service_cache:
        _logger.info(
            "[azul_repro] PID %s: creando SecureService nuevo (session_store vacío)",
            os.getpid(),
        )
        _service_cache[key] = SecureService(
            client=_StubAzulClient(), settings=_StubSettings()
        )
    return _service_cache[key]


def run_async(coro):
    """Copia exacta de payment_azul_webservices/utils.py:run_async."""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


def _json_response(payload):
    return request.make_response(
        json.dumps(payload), headers=[("Content-Type", "application/json")]
    )


class AzulMwReproController(http.Controller):
    @http.route(
        "/azul_repro/start", type="http", auth="public", csrf=False, methods=["GET"]
    )
    def start(self, **kwargs):
        """Simula el inicio del pago 3DS (secure_sale) en el worker que atiende."""
        service = _get_service()
        secure_id = str(uuid.uuid4())
        # Mismo seed que hace pyazul en _process_secure_transaction tras
        # recibir la respuesta de Azul (services/secure.py:_create_session_data).
        service._store_session_data(
            secure_id,
            {
                "azul_order_id": "999999999",
                "amount": "100000",
                "itbis": "18000",
                "order_number": "REPRO-001",
                "term_url": "https://example.com/payment/azul_webservices/3ds_return",
                "status": "processing",
            },
        )
        _logger.info(
            "[azul_repro] PID %s: sesión 3DS creada secure_id=%s",
            os.getpid(),
            secure_id,
        )
        return _json_response(
            {
                "pid": os.getpid(),
                "secure_id": secure_id,
                "sessions_in_this_worker": len(service.session_store),
            }
        )

    @http.route(
        "/azul_repro/challenge", type="http", auth="public", csrf=False, methods=["GET"]
    )
    def challenge(self, secure_id=None, **kwargs):
        """Simula el callback del ACS con el CRes (3ds_return)."""
        service = _get_service()
        result = {
            "pid": os.getpid(),
            "secure_id": secure_id,
            "sessions_in_this_worker": len(service.session_store),
        }
        try:
            response = run_async(
                service.process_challenge(
                    session_id=secure_id, challenge_response="FAKE_CRES"
                )
            )
            result.update({"reproduced": False, "azul_response": response})
            _logger.info(
                "[azul_repro] PID %s: challenge OK (mismo worker que inició)",
                os.getpid(),
            )
        except AzulError as e:
            result.update({"reproduced": True, "error": str(e)})
            _logger.error(
                "[azul_repro] PID %s: BUG REPRODUCIDO: %s", os.getpid(), str(e)
            )
        return _json_response(result)
