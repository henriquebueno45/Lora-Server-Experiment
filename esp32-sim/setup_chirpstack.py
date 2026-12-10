"""Provisionamento automático do ChirpStack v4 via API gRPC.

Executado automaticamente na subida do container esp32-sim.
Também permite enfileirar um downlink Classe A pela linha de comando:
  docker compose exec esp32-sim python /app/setup_chirpstack.py --downlink 01
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import grpc
from chirpstack_api import api

DEFAULT_SERVER = os.getenv("CHIRPSTACK_SERVER", "chirpstack:8080")
DEFAULT_GW_EUI = os.getenv("GW_EUI", "0102030405060708")
DEFAULT_DEV_EUI = os.getenv("DEV_EUI", "1122334455667788")
DEFAULT_APP_KEY = os.getenv("APP_KEY", "00112233445566778899aabbccddeeff")
CODEC_PATH = Path("/app/codec/payload_codec.js")


def login_with_retry(channel: grpc.Channel, email: str, password: str, retries: int = 20):
    """Autentica no ChirpStack v4 com retentativas enquanto o serviço inicia."""
    internal = api.InternalServiceStub(channel)
    req = api.LoginRequest(email=email, password=password)
    for attempt in range(1, retries + 1):
        try:
            resp = internal.Login(req)
            return [("authorization", f"Bearer {resp.jwt}")]
        except grpc.RpcError as exc:
            if attempt == retries:
                raise RuntimeError(f"Falha ao conectar no ChirpStack: {exc.details()}") from exc
            print(f"[SETUP] Aguardando ChirpStack responder ({attempt}/{retries})...")
            time.sleep(2)
    raise RuntimeError("Falha inesperada no login.")


def get_default_tenant_id(channel: grpc.Channel, auth) -> str:
    """Retorna o ID do Tenant padrão do ChirpStack."""
    tenants = api.TenantServiceStub(channel).List(api.ListTenantsRequest(limit=10), metadata=auth)
    if not tenants.result:
        raise RuntimeError("Nenhum Tenant encontrado no ChirpStack.")
    return tenants.result[0].id


def ensure_device_profile(channel: grpc.Channel, auth, tenant_id: str) -> str:
    """Cria ou reutiliza o Device Profile AU915 OTAA Classe A com Payload Codec JS."""
    stub = api.DeviceProfileServiceStub(channel)
    codec_script = CODEC_PATH.read_text(encoding="utf-8")
    name = "AU915_OTAA_ClassA"

    existing = stub.List(
        api.ListDeviceProfilesRequest(tenant_id=tenant_id, limit=50, search=name),
        metadata=auth,
    )
    for item in existing.result:
        if item.name == name:
            print(f"[SETUP] Device Profile existente: {name}")
            return item.id

    req = api.CreateDeviceProfileRequest()
    dp = req.device_profile
    dp.tenant_id = tenant_id
    dp.name = name
    dp.description = "ESP32 Simulado (AU915 Sub-banda 0, OTAA, Classe A)"
    dp.region = api.Region.AU915
    dp.region_config_id = "au915_0"
    dp.mac_version = api.MacVersion.LORAWAN_1_0_4
    dp.reg_params_revision = api.RegParamsRevision.RP002_1_0_3
    dp.adr_algorithm_id = "default"
    dp.supports_otaa = True
    dp.supports_class_b = False
    dp.supports_class_c = False
    dp.flush_queue_on_activate = True
    dp.uplink_interval = 5
    dp.payload_codec_runtime = api.CodecRuntime.JS
    dp.payload_codec_script = codec_script

    resp = stub.Create(req, metadata=auth)
    print(f"[SETUP] Device Profile criado: {name} ({resp.id})")
    return resp.id


def ensure_gateway(channel: grpc.Channel, auth, tenant_id: str, gw_eui: str) -> None:
    """Garante o cadastro do gateway virtual usado pelo container esp32-sim."""
    stub = api.GatewayServiceStub(channel)
    try:
        stub.Get(api.GetGatewayRequest(gateway_id=gw_eui), metadata=auth)
        print(f"[SETUP] Gateway existente: {gw_eui}")
        return
    except grpc.RpcError as exc:
        if exc.code() != grpc.StatusCode.NOT_FOUND:
            raise

    req = api.CreateGatewayRequest()
    req.gateway.gateway_id = gw_eui
    req.gateway.name = "gw-ufsc-virtual"
    req.gateway.description = "Gateway virtual Semtech UDP (:1700)"
    req.gateway.tenant_id = tenant_id
    req.gateway.stats_interval = 30
    stub.Create(req, metadata=auth)
    print(f"[SETUP] Gateway criado: gw-ufsc-virtual ({gw_eui})")


def ensure_application(channel: grpc.Channel, auth, tenant_id: str) -> str:
    """Cria ou reutiliza a aplicação Monitoramento_Agricola."""
    stub = api.ApplicationServiceStub(channel)
    name = "Monitoramento_Agricola"
    existing = stub.List(
        api.ListApplicationsRequest(tenant_id=tenant_id, limit=50, search=name),
        metadata=auth,
    )
    for item in existing.result:
        if item.name == name:
            print(f"[SETUP] Application existente: {name}")
            return item.id

    req = api.CreateApplicationRequest()
    req.application.tenant_id = tenant_id
    req.application.name = name
    req.application.description = "Telemetria agrícola simulada com ESP32 via LoRaWAN"
    resp = stub.Create(req, metadata=auth)
    print(f"[SETUP] Application criada: {name} ({resp.id})")
    return resp.id


def ensure_device(
    channel: grpc.Channel,
    auth,
    app_id: str,
    dp_id: str,
    dev_eui: str,
    app_key: str,
) -> None:
    """Cria ou garante o dispositivo esp32-sim-01 e sua chave OTAA."""
    stub = api.DeviceServiceStub(channel)
    exists = True
    try:
        stub.Get(api.GetDeviceRequest(dev_eui=dev_eui), metadata=auth)
        print(f"[SETUP] Device existente: esp32-sim-01 ({dev_eui})")
    except grpc.RpcError as exc:
        if exc.code() != grpc.StatusCode.NOT_FOUND:
            raise
        exists = False

    if not exists:
        req = api.CreateDeviceRequest()
        req.device.dev_eui = dev_eui
        req.device.name = "esp32-sim-01"
        req.device.description = "Nó ESP32 simulado em container (4 bytes binários)"
        req.device.application_id = app_id
        req.device.device_profile_id = dp_id
        req.device.is_disabled = False
        stub.Create(req, metadata=auth)
        print(f"[SETUP] Device criado: esp32-sim-01 ({dev_eui})")

    keys_req = api.CreateDeviceKeysRequest()
    keys_req.device_keys.dev_eui = dev_eui
    keys_req.device_keys.nwk_key = app_key
    keys_req.device_keys.app_key = app_key
    try:
        stub.CreateKeys(keys_req, metadata=auth)
        print(f"[SETUP] Chaves OTAA configuradas para {dev_eui}")
    except grpc.RpcError as exc:
        if exc.code() == grpc.StatusCode.ALREADY_EXISTS:
            upd = api.UpdateDeviceKeysRequest(device_keys=keys_req.device_keys)
            stub.UpdateKeys(upd, metadata=auth)
        else:
            raise


def enqueue_downlink(channel: grpc.Channel, auth, dev_eui: str, hex_data: str) -> None:
    """Enfileira um comando downlink na fila Classe A do dispositivo."""
    raw = bytes.fromhex(hex_data)
    stub = api.DeviceServiceStub(channel)
    req = api.EnqueueDeviceQueueItemRequest()
    req.queue_item.dev_eui = dev_eui
    req.queue_item.f_port = 1
    req.queue_item.confirmed = False
    req.queue_item.data = raw
    resp = stub.Enqueue(req, metadata=auth)
    print(f"[DOWNLINK ENFILEIRADO] dev_eui={dev_eui} f_port=1 data=0x{raw.hex().upper()} id={resp.id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Provisionamento automático do ChirpStack v4")
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="admin")
    parser.add_argument("--gw-eui", default=DEFAULT_GW_EUI)
    parser.add_argument("--dev-eui", default=DEFAULT_DEV_EUI)
    parser.add_argument("--app-key", default=DEFAULT_APP_KEY)
    parser.add_argument("--downlink", help="Enfileira comando em hex (ex.: 01 ou 00) e sai")
    args = parser.parse_args()

    with grpc.insecure_channel(args.server) as channel:
        auth = login_with_retry(channel, args.user, args.password)
        if args.downlink:
            enqueue_downlink(channel, auth, args.dev_eui, args.downlink)
            return

        tenant_id = get_default_tenant_id(channel, auth)
        dp_id = ensure_device_profile(channel, auth, tenant_id)
        ensure_gateway(channel, auth, tenant_id, args.gw_eui)
        app_id = ensure_application(channel, auth, tenant_id)
        ensure_device(channel, auth, app_id, dp_id, args.dev_eui, args.app_key)

    print("[SETUP] ChirpStack provisionado com sucesso! Web UI: http://localhost:8080")


if __name__ == "__main__":
    main()
