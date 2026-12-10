"""Real-time MQTT monitor for decoded ChirpStack v4 uplinks.

Subscribes to ChirpStack's default MQTT integration topic:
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
        "Error: 'paho-mqtt' is not installed. Install dependencies with: pip install -r analytics/requirements.txt",
        file=sys.stderr,
    )
    sys.exit(1)


def format_uplink(payload_bytes: bytes) -> str:
    """Format a ChirpStack v4 uplink JSON payload for terminal output."""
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
    parser.add_argument("--host", default="localhost", help="MQTT broker host (default: localhost)")
    parser.add_argument("--port", type=int, default=1884, help="MQTT broker port (default: 1884)")
    parser.add_argument(
        "--topic",
        default="application/+/device/+/event/up",
        help="ChirpStack MQTT uplink topic pattern",
    )
    args = parser.parse_args()

    def on_connect(client, userdata, flags, reason_code, properties=None):
        print(f"Connected to broker {args.host}:{args.port} (rc={reason_code})")
        client.subscribe(args.topic)
        print(f"Listening for uplinks on '{args.topic}'... (Ctrl+C to quit)\n")

    def on_message(client, userdata, msg):
        try:
            print(format_uplink(msg.payload))
        except Exception as exc:
            print(f"[RAW {msg.topic}] Failed to parse JSON ({exc}): {msg.payload!r}")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_message = on_message

    client.connect(args.host, args.port, keepalive=60)
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print("\nMQTT monitor stopped.")


if __name__ == "__main__":
    main()
