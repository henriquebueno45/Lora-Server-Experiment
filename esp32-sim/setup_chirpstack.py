"""Automatic ChirpStack v4 provisioning via gRPC API.

Executed automatically when the esp32-sim container starts.
Can also be invoked manually to enqueue a Class A downlink from the CLI:
  docker compose exec esp32-sim python /app/setup_chirpstack.py --downlink 01
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import grpc
from chirpstack_api import api, common

DEFAULT_SERVER = os.getenv("CHIRPSTACK_SERVER", "chirpstack:8080")
DEFAULT_GW_EUI = os.getenv("GW_EUI", "0102030405060708")
DEFAULT_DEV_EUI = os.getenv("DEV_EUI", "1122334455667788")
DEFAULT_APP_KEY = os.getenv("APP_KEY", "00112233445566778899aabbccddeeff")
CODEC_PATH = Path("/app/codec/payload_codec.js")


def login_with_retry(channel: grpc.Channel, email: str, password: str, retries: int = 20):
    """Authenticate against ChirpStack v4 with retries while the service starts up."""
    internal = api.InternalServiceStub(channel)
    req = api.LoginRequest(email=email, password=password)
    for attempt in range(1, retries + 1):
        try:
            resp = internal.Login(req)
            return [("authorization", f"Bearer {resp.jwt}")]
        except grpc.RpcError as exc:
            if attempt == retries:
                raise RuntimeError(f"Failed to connect to ChirpStack: {exc.details()}") from exc
            print(f"[SETUP] Waiting for ChirpStack to respond ({attempt}/{retries})...")
            time.sleep(2)
    raise RuntimeError("Unexpected login failure.")


def get_default_tenant_id(channel: grpc.Channel, auth) -> str:
    """Return the default ChirpStack Tenant ID."""
    tenants = api.TenantServiceStub(channel).List(api.ListTenantsRequest(limit=10), metadata=auth)
    if not tenants.result:
        raise RuntimeError("No Tenant found in ChirpStack.")
    return tenants.result[0].id


def ensure_device_profile(channel: grpc.Channel, auth, tenant_id: str) -> str:
    """Create or reuse the AU915 OTAA Class A Device Profile with the JS Payload Codec."""
    stub = api.DeviceProfileServiceStub(channel)
    codec_script = CODEC_PATH.read_text(encoding="utf-8")
    name = "AU915_OTAA_ClassA"

    existing = stub.List(
        api.ListDeviceProfilesRequest(tenant_id=tenant_id, limit=50, search=name),
        metadata=auth,
    )
    for item in existing.result:
        if item.name == name:
            dp_resp = stub.Get(api.GetDeviceProfileRequest(id=item.id), metadata=auth)
            dp_existing = dp_resp.device_profile
            if dp_existing.payload_codec_runtime != api.CodecRuntime.JS or dp_existing.payload_codec_script != codec_script:
                dp_existing.payload_codec_runtime = api.CodecRuntime.JS
                dp_existing.payload_codec_script = codec_script
                stub.Update(api.UpdateDeviceProfileRequest(device_profile=dp_existing), metadata=auth)
                print(f"[SETUP] Device Profile updated with Payload Codec: {name}")
            else:
                print(f"[SETUP] Existing Device Profile found: {name}")
            return item.id

    req = api.CreateDeviceProfileRequest()
    dp = req.device_profile
    dp.tenant_id = tenant_id
    dp.name = name
    dp.description = "Simulated ESP32 (AU915 Sub-band 0, OTAA, Class A)"
    dp.region = common.Region.AU915
    dp.region_config_id = "au915_0"
    dp.mac_version = common.MacVersion.LORAWAN_1_0_4
    dp.reg_params_revision = common.RegParamsRevision.RP002_1_0_3
    dp.adr_algorithm_id = "default"
    dp.supports_otaa = True
    dp.supports_class_b = False
    dp.supports_class_c = False
    dp.flush_queue_on_activate = True
    dp.uplink_interval = 5
    dp.payload_codec_runtime = api.CodecRuntime.JS
    dp.payload_codec_script = codec_script

    resp = stub.Create(req, metadata=auth)
    print(f"[SETUP] Device Profile created: {name} ({resp.id})")
    return resp.id


def ensure_gateway(channel: grpc.Channel, auth, tenant_id: str, gw_eui: str) -> None:
    """Ensure the virtual gateway used by esp32-sim is registered."""
    stub = api.GatewayServiceStub(channel)
    try:
        stub.Get(api.GetGatewayRequest(gateway_id=gw_eui), metadata=auth)
        print(f"[SETUP] Existing Gateway found: {gw_eui}")
        return
    except grpc.RpcError as exc:
        if exc.code() != grpc.StatusCode.NOT_FOUND:
            raise

    req = api.CreateGatewayRequest()
    req.gateway.gateway_id = gw_eui
    req.gateway.name = "gw-virtual-01"
    req.gateway.description = "Virtual Semtech UDP gateway (:1700)"
    req.gateway.tenant_id = tenant_id
    req.gateway.stats_interval = 30
    stub.Create(req, metadata=auth)
    print(f"[SETUP] Gateway created: gw-virtual-01 ({gw_eui})")


def ensure_application(channel: grpc.Channel, auth, tenant_id: str) -> str:
    """Create or reuse the Smart_Agriculture application."""
    stub = api.ApplicationServiceStub(channel)
    name = "Smart_Agriculture"
    existing = stub.List(
        api.ListApplicationsRequest(tenant_id=tenant_id, limit=50, search=name),
        metadata=auth,
    )
    for item in existing.result:
        if item.name == name:
            print(f"[SETUP] Existing Application found: {name}")
            return item.id

    req = api.CreateApplicationRequest()
    req.application.tenant_id = tenant_id
    req.application.name = name
    req.application.description = "Simulated agricultural telemetry with ESP32 over LoRaWAN"
    resp = stub.Create(req, metadata=auth)
    print(f"[SETUP] Application created: {name} ({resp.id})")
    return resp.id


def ensure_device(
    channel: grpc.Channel,
    auth,
    app_id: str,
    dp_id: str,
    dev_eui: str,
    app_key: str,
) -> None:
    """Create or verify the esp32-sim-01 device and its OTAA root keys."""
    stub = api.DeviceServiceStub(channel)
    exists = True
    try:
        existing_dev = stub.Get(api.GetDeviceRequest(dev_eui=dev_eui), metadata=auth).device
        if existing_dev.application_id != app_id or existing_dev.device_profile_id != dp_id:
            stub.Delete(api.DeleteDeviceRequest(dev_eui=dev_eui), metadata=auth)
            exists = False
        else:
            print(f"[SETUP] Existing Device found: {existing_dev.name} ({dev_eui})")
    except grpc.RpcError as exc:
        if exc.code() != grpc.StatusCode.NOT_FOUND:
            raise
        exists = False

    if not exists:
        req = api.CreateDeviceRequest()
        req.device.dev_eui = dev_eui
        req.device.name = "esp32-sim-01"
        req.device.description = "Containerized simulated ESP32 node (4-byte binary payload)"
        req.device.application_id = app_id
        req.device.device_profile_id = dp_id
        req.device.is_disabled = False
        stub.Create(req, metadata=auth)
        print(f"[SETUP] Device created: esp32-sim-01 ({dev_eui})")

    keys = api.DeviceKeys(dev_eui=dev_eui, nwk_key=app_key, app_key=app_key)
    try:
        stub.GetKeys(api.GetDeviceKeysRequest(dev_eui=dev_eui), metadata=auth)
        stub.UpdateKeys(api.UpdateDeviceKeysRequest(device_keys=keys), metadata=auth)
        print(f"[SETUP] OTAA keys verified/updated for {dev_eui}")
    except grpc.RpcError as exc:
        if exc.code() == grpc.StatusCode.NOT_FOUND:
            stub.CreateKeys(api.CreateDeviceKeysRequest(device_keys=keys), metadata=auth)
            print(f"[SETUP] OTAA keys configured for {dev_eui}")
        else:
            raise


def enqueue_downlink(channel: grpc.Channel, auth, dev_eui: str, hex_data: str) -> None:
    """Enqueue a Class A downlink command for the device."""
    cleaned = hex_data.strip().removeprefix("0x").removeprefix("0X")
    raw = bytes.fromhex(cleaned)
    stub = api.DeviceServiceStub(channel)
    req = api.EnqueueDeviceQueueItemRequest()
    req.queue_item.dev_eui = dev_eui
    req.queue_item.f_port = 1
    req.queue_item.confirmed = False
    req.queue_item.data = raw
    resp = stub.Enqueue(req, metadata=auth)
    print(f"[DOWNLINK ENQUEUED] dev_eui={dev_eui} f_port=1 data=0x{raw.hex().upper()} id={resp.id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Automatic ChirpStack v4 Provisioning")
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--password", default="admin")
    parser.add_argument("--gw-eui", default=DEFAULT_GW_EUI)
    parser.add_argument("--dev-eui", default=DEFAULT_DEV_EUI)
    parser.add_argument("--app-key", default=DEFAULT_APP_KEY)
    parser.add_argument("--downlink", help="Enqueue hex command (e.g., 01 or 00) and exit")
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

    print("[SETUP] ChirpStack provisioned successfully! Web UI: http://localhost:8080")


if __name__ == "__main__":
    main()
