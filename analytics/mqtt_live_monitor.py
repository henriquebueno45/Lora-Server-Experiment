"""Monitor MQTT em tempo real para uplinks decodificados do ChirpStack v4.

Assina o tópico padrão de integração MQTT do ChirpStack:
    application/+/device/+/event/up
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

try:
    import paho.mqtt.client as mqtt
except ImportError:
    print(
        "Erro: 'paho-mqtt' não instalado. Instale com: pip install -r analytics/requirements.txt",
        file=sys.stderr,
    )
    sys.exit(1)


def format_uplink(payload_bytes: bytes) -> str:
    """Formata o JSON de uplink do ChirpStack v4 para exibição limpa no terminal."""
    data = json.loads(payload_bytes.decode("utf-8"))
    dev_info = data.get("deviceInfo", {})
    dev_name = dev_info.get("deviceName", "unknown-device")
    dev_eui = dev_info.get("devEui", "-")

    rx_info = data.get("rxInfo", [{}])
    first_rx = rx_info[0] if rx_info else {}
    rssi = first_rx.get("rssi", "?")
    snr = first_rx.get("snr", "?")

    tx_info = data.get("txInfo", {})
    mod = tx_info.get("modulation", {}).get("lora", {})
    sf = mod.get("spreadingFactor", "?")
    bw = mod.get("bandwidth", "?")

    f_port = data.get("fPort", "?")
    f_cnt = data.get("fCnt", "?")
    decoded = data.get("object", {})
    raw_b64 = data.get("data", "")

    ts = datetime.now().strftime("%H:%M:%S")
    return (
        f"[{ts}] {dev_name} ({dev_eui}) | fCnt={f_cnt} fPort={f_port} | "
        f"SF{sf} BW={bw} | RSSI={rssi} dBm SNR={snr} dB | "
        f"raw='{raw_b64}' | decoded={json.dumps(decoded, ensure_ascii=False)}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="ChirpStack v4 Live MQTT Uplink Monitor")
    parser.add_argument("--host", default="localhost", help="Broker MQTT host (default: localhost)")
    parser.add_argument("--port", type=int, default=1884, help="Broker MQTT port (default: 1884)")
    parser.add_argument(
        "--topic",
        default="application/+/device/+/event/up",
        help="Tópico MQTT do ChirpStack",
    )
    args = parser.parse_args()

    def on_connect(client, userdata, flags, reason_code, properties=None):
        print(f"Conectado ao broker {args.host}:{args.port} (rc={reason_code})")
        client.subscribe(args.topic)
        print(f"Aguardando uplinks em '{args.topic}'... (Ctrl+C para sair)\n")

    def on_message(client, userdata, msg):
        try:
            print(format_uplink(msg.payload))
        except Exception as exc:
            print(f"[RAW {msg.topic}] Erro ao parsear JSON ({exc}): {msg.payload!r}")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_message = on_message

    client.connect(args.host, args.port, keepalive=60)
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print("\nMonitor MQTT encerrado.")


if __name__ == "__main__":
    main()
