# Practical LoRaWAN 1.0.4 Lab (Simulated ESP32 + ChirpStack v4)

A self-contained **Docker Compose** lab simulating an **ESP32 LoRaWAN Class A end-node** (`esp32-sim`) communicating over **LoRaWAN 1.0.4 OTAA** and the **Semtech UDP Packet Forwarder v2** protocol with an auto-provisioned **ChirpStack v4** network server, plus Python tooling for live MQTT inspection and **Semtech AN1200.22** Time-on-Air / battery / latency analysis.

> **Regional Band Plan:** **AU915 Sub-band 0** (`au915_0`, uplink channels `0–7 + 64`, `915.2–916.6 MHz`, `RX1_DELAY = 1 s`, `RX2 = 923.3 MHz @ DR8`).

---

## Architecture & How It Works

```text
+-----------------------------------------------------------------------------------+
| Docker network: lorawan-net                                                       |
|                                                                                   |
|  +-----------------------+   Semtech UDP (:1700)   +---------------------------+  |
|  |       esp32-sim       | ----------------------> | chirpstack-gateway-bridge |  |
|  |                       |   PUSH_DATA / PULL_RESP |                           |  |
|  | - setup_chirpstack.py | <---------------------- |  Semtech UDP <-> MQTT PB  |  |
|  | - esp32_lorawan_sim.py|                         +-------------+-------------+  |
|  |   (OTAA + AES-128 +   |                                       |                |
|  |    Class A RX1)       |                   MQTT Protobuf       |                |
|  +-----------+-----------+                   (au915_0/gateway/+) v                |
|              |                                     +---------------------------+  |
|              | gRPC (:8080)                        |         mosquitto         |  |
|              | auto-provisioning                   |  Eclipse Mosquitto :1883  |  |
|              | on startup                          |  (host port :1884)        |  |
|              v                                     +-------------+-------------+  |
|  +-----------------------+   PostgreSQL 14                       |                |
|  |      chirpstack       | <--> (lorawan-postgres)               | MQTT JSON      |
|  |   Network/App Server  |                                       | (event/up)     |
|  |   Web UI + API :8080  | <--> Redis 7 (lorawan-redis)          v                |
|  +-----------------------+                         +---------------------------+  |
|                                                    |  analytics/               |  |
|                                                    |  mqtt_live_monitor.py     |  |
+----------------------------------------------------+---------------------------+--+
```

### End-to-End Flow

1. **Stack Startup & Storage**
   - `postgres` (`postgres:14-alpine`) initializes the `chirpstack` database and enables `pg_trgm` and `hstore` (`configuration/postgresql/initdb/001-extensions.sql`).
   - `redis` (`redis:7-alpine`) stores live device sessions, deduplication state, and frame queues.
   - `mosquitto` (`eclipse-mosquitto:2`) runs an anonymous local MQTT broker on internal port `1883` (mapped to `localhost:1884` to avoid colliding with a host broker).
   - `chirpstack-gateway-bridge` listens on `1700/udp`, converting Semtech UDP Packet Forwarder JSON frames into Protobuf messages on `au915_0/gateway/<GW_EUI>/...`.
   - `chirpstack` loads `configuration/chirpstack/chirpstack.toml` and `region_au915_0.toml`, exposes the Web UI and gRPC API on `:8080`, and publishes decoded application events as JSON over MQTT.

2. **Automatic Provisioning (`esp32-sim/setup_chirpstack.py`)**
   - When `esp32-sim` starts, `entrypoint.sh` runs `setup_chirpstack.py` first.
   - It waits for ChirpStack's gRPC API (`chirpstack:8080`), logs in as `admin`/`admin`, and idempotently creates or updates:
     - **Device Profile** `AU915_OTAA_ClassA`: Region `AU915` (`au915_0`), LoRaWAN `1.0.4` (`RP002_1_0_3`), OTAA enabled, Class A, and the JavaScript codec from `codec/payload_codec.js`.
     - **Gateway** `gw-virtual-01` (`GW_EUI=0102030405060708`).
     - **Application** `Smart_Agriculture`.
     - **Device** `esp32-sim-01` (`DEV_EUI=1122334455667788`) with its OTAA root `AppKey`/`NwkKey` (`00112233445566778899aabbccddeeff`).

3. **OTAA Join & Cryptographic Session (`esp32-sim/esp32_lorawan_sim.py`)**
   - `SemtechUdpGateway` establishes keepalives (`PULL_DATA` every 5 s, `STAT` every 20 s) with Gateway Bridge.
   - `LoRaWanSession` builds a 23-byte LoRaWAN **Join-Request** (`MHDR=0x00 | JoinEUI | DevEUI | DevNonce | 4B AES-CMAC MIC`) and transmits it via `PUSH_DATA` (`rxpk`).
   - ChirpStack returns an encrypted **Join-Accept** inside a `PULL_RESP` packet. The simulator acknowledges with `TX_ACK`, recovers the plaintext via AES-128-ECB, verifies its MIC, stores `DevAddr`, and derives `NwkSKey` and `AppSKey`.

4. **Compact 4-Byte Uplinks & Payload Decoding (`codec/payload_codec.js`)**
   - Every `SEND_INTERVAL_S` seconds (default `5`), `VirtualEsp32Sensor` updates simulated temperature, humidity, and battery readings and packs them into **4 binary bytes** (`>hBB`, big-endian):

     | Byte(s) | Field | Encoding | Example (`0x0992445F`) |
     | :--- | :--- | :--- | :--- |
     | `0..1` | `temperature_c` | `int16` (`°C × 100`) | `0x0992` → `2450` → `24.50 °C` |
     | `2` | `humidity_pct` | `uint8` (`%`) | `0x44` → `68 %` |
     | `3` | `battery_pct` | `uint8` (`%`) | `0x5F` → `95 %` |

   - `LoRaWanSession.build_data_up()` encrypts `FRMPayload` with `AppSKey` (AES-128 counter-mode XOR per LoRaWAN 1.0.x), prepends `MHDR (0x40) | DevAddr | FCtrl | FCnt | FPort=1`, and appends a 4-byte `NwkSKey` AES-CMAC MIC (producing a 17-byte `PHYPayload`).
   - ChirpStack validates the MIC, decrypts `FRMPayload`, executes `decodeUplink()` in `codec/payload_codec.js`, and publishes the decoded JSON object to `application/<app_id>/device/<dev_eui>/event/up`.

5. **Class A Downlink & RX1 Window**
   - After every uplink, `esp32-sim` polls for a `PULL_RESP` frame from Gateway Bridge.
   - Because Class A nodes only open receive slots after an uplink, any queued downlink is held by ChirpStack until the next uplink and scheduled for **RX1** (`rx1_delay = 1 s`, signaled via `txpk.tmst`).
   - The simulator waits `tx_tmst - rx_tmst`, verifies the downlink MIC with `NwkSKey`, decrypts `FRMPayload` with `AppSKey`, and applies the 1-byte irrigation actuator command (`0x01` → `LED GPIO2 = HIGH`, `0x00` → `LED GPIO2 = LOW`).

---

## Repository Structure

```text
seminario-lorawan/
├── docker-compose.yml                              # Full stack: Postgres, Redis, Mosquitto, Gateway Bridge, ChirpStack, esp32-sim
├── configuration/
│   ├── chirpstack/
│   │   ├── chirpstack.toml                         # ChirpStack v4 core config (AU915 enabled, JSON MQTT integration)
│   │   └── region_au915_0.toml                      # AU915 Sub-band 0 channels (0–7 + 64) & RX1/RX2 timing
│   ├── chirpstack-gateway-bridge/
│   │   └── chirpstack-gateway-bridge.toml          # Semtech UDP (:1700) to MQTT Protobuf bridge config
│   ├── mosquitto/
│   │   └── mosquitto.conf                          # Anonymous local Mosquitto broker (:1883)
│   └── postgresql/initdb/
│       └── 001-extensions.sql                      # Enables pg_trgm and hstore for ChirpStack
├── codec/
│   └── payload_codec.js                            # ChirpStack JS codec: 4B uplink decoder + 1B downlink encoder
├── esp32-sim/
│   ├── Dockerfile                                  # Lightweight Python 3.12 image for esp32-sim
│   ├── entrypoint.sh                               # Runs setup_chirpstack.py then esp32_lorawan_sim.py
│   ├── setup_chirpstack.py                         # gRPC auto-provisioner and CLI downlink enqueuer
│   └── esp32_lorawan_sim.py                        # Virtual ESP32 + LoRaWAN 1.0.4 OTAA/AES-128 + Semtech UDP client
└── analytics/
    ├── requirements.txt                            # Python dependencies (matplotlib, numpy, paho-mqtt)
    ├── lorawan_toa_analysis.py                     # Semtech AN1200.22 ToA, Class A latency & battery script
    ├── mqtt_live_monitor.py                        # Terminal subscriber for decoded ChirpStack MQTT uplinks
    └── output/
        ├── toa_vs_sf.png                           # Time on Air vs. Spreading Factor chart
        ├── class_a_latency.png                     # Class A round-trip latency breakdown chart
        ├── battery_and_bitrate.png                 # Battery autonomy vs. raw bitrate chart
        └── toa_summary.csv                         # Tabulated AN1200.22 metrics for SF7–SF12
```

---

## Getting Started

### Prerequisites

- **Docker** and **Docker Compose** (`docker compose` plugin)
- **Python 3.10+** (only needed on the host to run the `analytics/` scripts)

### 1. Start the Entire Stack

```bash
docker compose up -d --build
```

> Rebuild with `--build` whenever you modify `codec/payload_codec.js` or any file under `esp32-sim/`.

### 2. Observe Live Traffic

- **ChirpStack v4 Web UI:** <http://localhost:8080> (default credentials: `admin` / `admin`)
  - Navigate to **Applications → Smart_Agriculture → esp32-sim-01 → Events** to inspect live decoded uplinks (`temperature_c`, `humidity_pct`, `battery_pct`) and LoRaWAN metadata (`RSSI`, `SNR`, `SF`, `FCnt`).
- **Simulated ESP32 Logs:**
  ```bash
  docker compose logs -f esp32-sim
  ```
- **Live MQTT Monitor (optional, host Python):**
  ```bash
  python3 -m venv analytics/venv
  source analytics/venv/bin/activate
  pip install -r analytics/requirements.txt
  python analytics/mqtt_live_monitor.py
  ```
  *(Connects to `localhost:1884` and subscribes to `application/+/device/+/event/up` by default; override with `--host`, `--port`, or `--topic`.)*

### 3. Experiment with Spreading Factor (SF7 vs. SF12)

Change the Spreading Factor dynamically without touching configuration files:

```bash
# Switch simulated node to SF12
LORAWAN_SF=12 docker compose up -d esp32-sim

# Return to default SF7
docker compose up -d esp32-sim
```

### 4. Test Class A Downlink (Virtual Irrigation LED)

Enqueue a 1-byte downlink (`0x01` = ON, `0x00` = OFF) via the included CLI helper:

```bash
# Turn irrigation ON (GPIO 2 HIGH)
docker compose exec esp32-sim python /app/setup_chirpstack.py --downlink 01

# Turn irrigation OFF (GPIO 2 LOW)
docker compose exec esp32-sim python /app/setup_chirpstack.py --downlink 00
```

Or enqueue via the **ChirpStack Web UI** under **esp32-sim-01 → Queue** (using hex `01`/`00` or JSON `{"irrigation": true}` with `encodeDownlink`). Watch `docker compose logs -f esp32-sim`: the command stays queued until the next uplink and is delivered **~1 second later in the `RX1` window**.

### 5. Stop or Reset the Environment

```bash
# Stop containers (preserves Postgres/Redis volumes)
docker compose down

# Stop containers and wipe database/session volumes
docker compose down -v
```

---

## Configuration Reference

Environment variables supported by `esp32-sim` (defaults defined in `docker-compose.yml`, `setup_chirpstack.py`, and `esp32_lorawan_sim.py`):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `LORAWAN_SF` | `7` | Spreading Factor (`7`–`12`, `BW = 125 kHz`, `CR = 4/5`) |
| `SEND_INTERVAL_S` | `5` | Interval between uplinks in seconds |
| `CHIRPSTACK_SERVER` | `chirpstack:8080` | ChirpStack gRPC server address for auto-provisioning |
| `GW_HOST` | `chirpstack-gateway-bridge` | Semtech UDP destination host |
| `GW_PORT` | `1700` | Semtech UDP destination port |
| `GW_EUI` | `0102030405060708` | 8-byte hex Gateway EUI |
| `DEV_EUI` | `1122334455667788` | 8-byte hex Device EUI |
| `JOIN_EUI` | `0000000000000000` | 8-byte hex JoinEUI / AppEUI |
| `APP_KEY` | `00112233445566778899aabbccddeeff` | 16-byte hex OTAA root AES-128 key |

---

## Semtech AN1200.22 Quantitative Analysis (`analytics/`)

To regenerate the Time-on-Air, Class A latency, and battery autonomy plots and CSV table (`analytics/output/`):

```bash
source analytics/venv/bin/activate
python analytics/lorawan_toa_analysis.py
```

### What the Script Models (`BW = 125 kHz`, `CR = 4/5`, `13 B` MAC overhead)

- **Time on Air (`toa_vs_sf.png`)**: Computes exact symbol duration $T_{\text{sym}} = 2^{\text{SF}} / \text{BW}$, preamble duration (`8 + 4.25` symbols), automatic **Low Data Rate Optimize** (`DE = 1` when $T_{\text{sym}} \ge 16\text{ ms}$, i.e., `SF11` and `SF12` at `125 kHz`), and compares 10 B, 25 B, and 50 B application payloads against the typical **400 ms AU915 dwell-time limit**.
  - Example (`25 B` app / `38 B` total): `SF7 = 82.18 ms` vs. `SF12 = 1974.27 ms` (~24× longer airtime).
- **Class A Round-Trip Latency (`class_a_latency.png`)**: Breaks down minimum bidirectional latency ($\text{ToA}_{\text{up}} + \text{RX1\_DELAY (1.0 s)} + \text{ToA}_{\text{down}}$ for 25 B up / 10 B down): `1.144 s` at `SF7` up to `4.457 s` at `SF12`.
- **Battery Life & Bitrate (`battery_and_bitrate.png`)**: Estimates autonomy on a **2400 mAh LiSOCl₂** cell (85% usable capacity, 1 uplink/hour, `80 mA` TX, `12 mA` RX, `5 µA` deep sleep) alongside raw LoRa bitrate (`5468.8 bps` at `SF7` down to `293.0 bps` at `SF12`), exported cleanly to `analytics/output/toa_summary.csv`.

| Time on Air vs. Spreading Factor | Class A Bidirectional Latency | Battery Autonomy & Bitrate |
| :---: | :---: | :---: |
| ![Time on Air vs SF](analytics/output/toa_vs_sf.png) | ![Class A Latency](analytics/output/class_a_latency.png) | ![Battery and Bitrate](analytics/output/battery_and_bitrate.png) |
