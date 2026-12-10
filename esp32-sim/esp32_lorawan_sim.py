"""Simulador de nó ESP32 + LoRaWAN 1.0.4 OTAA + Gateway Semtech UDP em container.

Emula um microcontrolador ESP32 gerando leituras periódicas aleatórias de
temperatura, umidade e bateria, empacotando-as em 4 bytes binários, realizando
o Join OTAA real, cifrando com AES-128 e enviando para o ChirpStack Gateway
Bridge (:1700). Também recebe downlinks Classe A (RX1) e simula o estado do
LED de irrigação (GPIO 2 HIGH/LOW).
"""

from __future__ import annotations

import base64
import json
import os
import random
import signal
import socket
import struct
import sys
import time
from typing import Optional

from cryptography.hazmat.primitives import cmac
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

AU915_CHANNELS_MHZ = [915.2, 915.4, 915.6, 915.8, 916.0, 916.2, 916.4, 916.6]


def aes_ecb_encrypt(key: bytes, data: bytes) -> bytes:
    """Cifra blocos de 16 bytes com AES-128-ECB."""
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(data) + encryptor.finalize()


def aes_cmac(key: bytes, data: bytes) -> bytes:
    """Calcula AES-128-CMAC usado no MIC do protocolo LoRaWAN."""
    mac = cmac.CMAC(algorithms.AES(key))
    mac.update(data)
    return mac.finalize()


def lorawan_xor_payload(key: bytes, direction: int, dev_addr_le: bytes, fcnt: int, data: bytes) -> bytes:
    """Cifra/decifra FRMPayload segundo a especificação LoRaWAN 1.0.x."""
    out = bytearray()
    blocks = (len(data) + 15) // 16
    for i in range(1, blocks + 1):
        a_i = (
            b"\x01\x00\x00\x00\x00"
            + bytes([direction])
            + dev_addr_le
            + struct.pack("<I", fcnt)
            + b"\x00"
            + bytes([i])
        )
        s_i = aes_ecb_encrypt(key, a_i)
        chunk = data[(i - 1) * 16 : i * 16]
        out.extend(b ^ s for b, s in zip(chunk, s_i))
    return bytes(out)


def compute_data_mic(nwk_s_key: bytes, direction: int, dev_addr_le: bytes, fcnt: int, msg: bytes) -> bytes:
    """Calcula os 4 bytes de MIC de um frame Data Up/Down."""
    b0 = (
        b"\x49\x00\x00\x00\x00"
        + bytes([direction])
        + dev_addr_le
        + struct.pack("<I", fcnt)
        + b"\x00"
        + bytes([len(msg)])
    )
    return aes_cmac(nwk_s_key, b0 + msg)[:4]


class LoRaWanSession:
    """Estado de sessão OTAA LoRaWAN 1.0.4 (Classe A)."""

    def __init__(self, dev_eui_hex: str, join_eui_hex: str, app_key_hex: str) -> None:
        self.dev_eui_le = bytes.fromhex(dev_eui_hex)[::-1]
        self.join_eui_le = bytes.fromhex(join_eui_hex)[::-1]
        self.app_key = bytes.fromhex(app_key_hex)

        self.dev_nonce: int = 0
        self.dev_addr_le: Optional[bytes] = None
        self.nwk_s_key: Optional[bytes] = None
        self.app_s_key: Optional[bytes] = None
        self.fcnt_up: int = 0

    @property
    def is_joined(self) -> bool:
        return self.dev_addr_le is not None

    def build_join_request(self) -> bytes:
        self.dev_nonce = random.randint(1, 0xFFFF)
        body = b"\x00" + self.join_eui_le + self.dev_eui_le + struct.pack("<H", self.dev_nonce)
        return body + aes_cmac(self.app_key, body)[:4]

    def handle_join_accept(self, phy_payload: bytes) -> bool:
        if len(phy_payload) not in (17, 33) or (phy_payload[0] & 0xE0) != 0x20:
            return False

        decrypted = aes_ecb_encrypt(self.app_key, phy_payload[1:])
        expected_mic = aes_cmac(self.app_key, bytes([phy_payload[0]]) + decrypted[:-4])[:4]
        if decrypted[-4:] != expected_mic:
            print("[OTAA] Join-Accept com MIC inválido.", file=sys.stderr)
            return False

        app_nonce = decrypted[0:3]
        net_id = decrypted[3:6]
        self.dev_addr_le = decrypted[6:10]

        dev_nonce_le = struct.pack("<H", self.dev_nonce)
        pad = b"\x00" * 7
        self.nwk_s_key = aes_ecb_encrypt(self.app_key, b"\x01" + app_nonce + net_id + dev_nonce_le + pad)
        self.app_s_key = aes_ecb_encrypt(self.app_key, b"\x02" + app_nonce + net_id + dev_nonce_le + pad)
        self.fcnt_up = 0

        dev_addr_be = self.dev_addr_le[::-1].hex().upper()
        print(f"[OTAA] Join-Accept OK! DevAddr={dev_addr_be}")
        print(f"       NwkSKey={self.nwk_s_key.hex()[:12]}... | AppSKey={self.app_s_key.hex()[:12]}...")
        return True

    def build_data_up(self, app_payload: bytes, fport: int = 1) -> bytes:
        assert self.dev_addr_le and self.nwk_s_key and self.app_s_key
        fcnt = self.fcnt_up
        self.fcnt_up += 1

        enc_frm = lorawan_xor_payload(self.app_s_key, 0, self.dev_addr_le, fcnt, app_payload)
        msg = (
            bytes([0x40])
            + self.dev_addr_le
            + b"\x00"
            + struct.pack("<H", fcnt & 0xFFFF)
            + bytes([fport])
            + enc_frm
        )
        mic = compute_data_mic(self.nwk_s_key, 0, self.dev_addr_le, fcnt, msg)
        return msg + mic

    def parse_data_down(self, phy_payload: bytes) -> Optional[tuple[int, bytes]]:
        if not self.is_joined or len(phy_payload) < 12:
            return None
        mtype = (phy_payload[0] >> 5) & 0x07
        if mtype not in (3, 5):
            return None

        dev_addr_le = phy_payload[1:5]
        if dev_addr_le != self.dev_addr_le:
            return None

        fopts_len = phy_payload[5] & 0x0F
        fcnt_16 = struct.unpack("<H", phy_payload[6:8])[0]
        fhdr_end = 8 + fopts_len

        msg_no_mic = phy_payload[:-4]
        mic = phy_payload[-4:]
        assert self.nwk_s_key and self.app_s_key
        if mic != compute_data_mic(self.nwk_s_key, 1, dev_addr_le, fcnt_16, msg_no_mic):
            return None

        if len(msg_no_mic) <= fhdr_end:
            return (0, b"")

        fport = msg_no_mic[fhdr_end]
        enc_frm = msg_no_mic[fhdr_end + 1 :]
        key = self.nwk_s_key if fport == 0 else self.app_s_key
        return (fport, lorawan_xor_payload(key, 1, dev_addr_le, fcnt_16, enc_frm))


class SemtechUdpGateway:
    """Cliente UDP no protocolo Semtech Packet Forwarder v2."""

    def __init__(self, host: str, port: int, gw_eui_hex: str) -> None:
        self.addr = (host, port)
        self.gw_eui = bytes.fromhex(gw_eui_hex)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.2)
        self.start_monotonic = time.monotonic()
        self.last_keepalive = 0.0
        self.last_stat = 0.0

    def tmst_us(self) -> int:
        return int((time.monotonic() - self.start_monotonic) * 1_000_000) & 0xFFFFFFFF

    def send_pull_data(self) -> None:
        self.sock.sendto(b"\x02" + os.urandom(2) + b"\x02" + self.gw_eui, self.addr)
        self.last_keepalive = time.monotonic()

    def send_stat(self) -> None:
        stat = {"stat": {"time": time.strftime("%Y-%m-%d %H:%M:%S GMT", time.gmtime()), "rxnb": 0, "rxok": 0}}
        pkt = b"\x02" + os.urandom(2) + b"\x00" + self.gw_eui + json.dumps(stat).encode("utf-8")
        self.sock.sendto(pkt, self.addr)
        self.last_stat = time.monotonic()

    def maintain(self) -> None:
        now = time.monotonic()
        if now - self.last_keepalive >= 5.0:
            self.send_pull_data()
        if now - self.last_stat >= 20.0:
            self.send_stat()

    def send_rxpk(self, phy_payload: bytes, sf: int, channel_idx: int) -> int:
        tmst = self.tmst_us()
        rxpk = {
            "rxpk": [
                {
                    "tmst": tmst,
                    "chan": channel_idx,
                    "rfch": 0,
                    "freq": AU915_CHANNELS_MHZ[channel_idx % len(AU915_CHANNELS_MHZ)],
                    "stat": 1,
                    "modu": "LORA",
                    "datr": f"SF{sf}BW125",
                    "codr": "4/5",
                    "rssi": random.randint(-78, -58),
                    "lsnr": round(random.uniform(6.5, 10.5), 1),
                    "size": len(phy_payload),
                    "data": base64.b64encode(phy_payload).decode("ascii"),
                }
            ]
        }
        pkt = b"\x02" + os.urandom(2) + b"\x00" + self.gw_eui + json.dumps(rxpk).encode("utf-8")
        self.sock.sendto(pkt, self.addr)
        return tmst

    def poll_downlink(self) -> Optional[tuple[bytes, int]]:
        while True:
            try:
                data, _ = self.sock.recvfrom(4096)
            except TimeoutError:
                return None

            if len(data) < 4 or data[0] != 0x02:
                continue

            if data[3] == 0x03:  # PULL_RESP
                ack = b"\x02" + data[1:3] + b"\x05" + self.gw_eui + b'{"txpk_ack":{"error":"NONE"}}'
                self.sock.sendto(ack, self.addr)
                txpk = json.loads(data[4:].decode("utf-8")).get("txpk", {})
                return (base64.b64decode(txpk["data"]), int(txpk.get("tmst", 0)))


class VirtualEsp32Sensor:
    """Emula um ESP32 gerando leituras periódicas e controlando um LED virtual."""

    def __init__(self) -> None:
        self.temp_c = 24.50
        self.hum_pct = 65
        self.bat_pct = 98
        self.readings = 0
        self.led_on = False

    def next_payload(self) -> tuple[bytes, str]:
        self.readings += 1
        self.temp_c = round(min(34.0, max(18.0, self.temp_c + random.uniform(-0.8, 0.8))), 2)
        self.hum_pct = min(90, max(35, self.hum_pct + random.randint(-3, 3)))
        if self.readings % 10 == 0:
            self.bat_pct = self.bat_pct - 1 if self.bat_pct > 20 else 98

        payload = struct.pack(">hBB", int(round(self.temp_c * 100)), self.hum_pct, self.bat_pct)
        led_txt = "ON" if self.led_on else "OFF"
        summary = f"Temp={self.temp_c:.2f}C Hum={self.hum_pct}% Bat={self.bat_pct}% LED={led_txt}"
        return payload, summary

    def handle_downlink(self, fport: int, frm: bytes) -> None:
        if fport == 0:
            print(f"[MAC] Comando MAC LoRaWAN recebido ({len(frm)} B).")
            return

        hex_cmd = frm.hex().upper()
        if hex_cmd == "01":
            self.led_on = True
            print("[ESP32-SIM RX1] Downlink 0x01 -> IRRIGACAO LIGADA (LED GPIO2 = HIGH)")
        elif hex_cmd == "00":
            self.led_on = False
            print("[ESP32-SIM RX1] Downlink 0x00 -> IRRIGACAO DESLIGADA (LED GPIO2 = LOW)")
        else:
            print(f"[ESP32-SIM RX1] Downlink FPort={fport} Payload=0x{hex_cmd}")


def perform_otaa_join(gw: SemtechUdpGateway, session: LoRaWanSession, sf: int) -> None:
    gw.send_pull_data()
    gw.send_stat()

    for attempt in range(1, 10):
        gw.send_rxpk(session.build_join_request(), sf=sf, channel_idx=attempt % 8)
        print(f"[OTAA] Join-Request enviado (tentativa {attempt}, DevNonce={session.dev_nonce})...")

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            dl = gw.poll_downlink()
            if dl and session.handle_join_accept(dl[0]):
                return
            gw.maintain()
        time.sleep(0.5)

    raise RuntimeError("Não foi possível completar o OTAA Join com o ChirpStack.")


def main() -> None:
    gw_host = os.getenv("GW_HOST", "chirpstack-gateway-bridge")
    gw_port = int(os.getenv("GW_PORT", "1700"))
    gw_eui = os.getenv("GW_EUI", "0102030405060708")
    dev_eui = os.getenv("DEV_EUI", "1122334455667788")
    join_eui = os.getenv("JOIN_EUI", "0000000000000000")
    app_key = os.getenv("APP_KEY", "00112233445566778899aabbccddeeff")
    sf = max(7, min(12, int(os.getenv("LORAWAN_SF", "7"))))
    interval_s = float(os.getenv("SEND_INTERVAL_S", "5"))

    running = True

    def stop_handler(_sig, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)

    gw = SemtechUdpGateway(gw_host, gw_port, gw_eui)
    session = LoRaWanSession(dev_eui, join_eui, app_key)
    esp32 = VirtualEsp32Sensor()

    print(f"[ESP32-SIM] Iniciando nó virtual AU915 | SF{sf} | intervalo={interval_s}s")
    perform_otaa_join(gw, session, sf=sf)

    while running:
        payload, summary = esp32.next_payload()
        chan = session.fcnt_up % 8
        phy = session.build_data_up(payload, fport=1)
        rx_tmst = gw.send_rxpk(phy, sf=sf, channel_idx=chan)
        freq = AU915_CHANNELS_MHZ[chan]

        print(
            f"[UPLINK] FCnt={session.fcnt_up - 1} | SF{sf} @ {freq} MHz | "
            f"4B={payload.hex().upper()} (PHY={len(phy)}B) | {summary}"
        )

        # Escuta janela RX1 do ChirpStack (downlink Classe A)
        wait_until = time.monotonic() + 0.6
        while running and time.monotonic() < wait_until:
            dl = gw.poll_downlink()
            if dl:
                raw, tx_tmst = dl
                delay_s = ((tx_tmst - rx_tmst) & 0xFFFFFFFF) / 1_000_000.0
                if 0.05 < delay_s <= 6.0:
                    print(f"[CLASSE A] Downlink agendado! Aguardando janela RX1 ({delay_s:.2f}s)...")
                    time.sleep(delay_s)
                parsed = session.parse_data_down(raw)
                if parsed is not None:
                    esp32.handle_downlink(*parsed)
                break

        sleep_until = time.monotonic() + interval_s
        while running and time.monotonic() < sleep_until:
            gw.maintain()
            time.sleep(0.2)

    print("[ESP32-SIM] Encerrado.")


if __name__ == "__main__":
    main()
