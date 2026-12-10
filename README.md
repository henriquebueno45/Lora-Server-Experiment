# Seminário Prático de LoRaWAN (ESP32 Simulado + ChirpStack v4)

Ambiente completo em Docker Compose no Linux com um **container simulando o nó ESP32** (`esp32-sim`), protocolo **LoRaWAN 1.0.4 OTAA / Semtech UDP**, **ChirpStack v4** auto-provisionado e análise quantitativa em Python (**Semtech AN1200.22**).

> **Plano Regional:** **AU915 Sub-banda 0** (`au915_0`, canais `0–7 + 64`, 915–928 MHz — Anatel).

---

## Estrutura do Projeto

```text
seminario-lorawan/
├── docker-compose.yml                  # ChirpStack v4 + Gateway Bridge + Mosquitto + Postgres + Redis + esp32-sim
├── configuration/                      # Configurações AU915, Mosquitto, Gateway Bridge e Postgres
├── codec/
│   └── payload_codec.js                # Decodificador 4 bytes (uplink) + 1 byte (downlink)
├── esp32-sim/
│   ├── Dockerfile                      # Container Python leve que simula o nó ESP32
│   ├── entrypoint.sh                   # Provisiona o ChirpStack e inicia o nó ESP32 simulado
│   ├── setup_chirpstack.py             # Cria Device Profile, Gateway, Aplicação e Device via gRPC
│   └── esp32_lorawan_sim.py            # Gera leituras aleatórias a cada 5s + OTAA + AES-128 + RX1
├── analytics/
│   ├── requirements.txt                # Dependências para os gráficos AN1200.22 e monitor MQTT
│   ├── lorawan_toa_analysis.py         # Gráficos Semtech AN1200.22 (ToA, Latência Classe A, Bateria)
│   ├── mqtt_live_monitor.py            # Monitor MQTT ao vivo dos JSONs decodificados
│   └── output/                         # Gráficos PNG e tabela CSV
└── docs/
    ├── slides.tex / slides.pdf         # Apresentação Beamer 16:9 (18 slides)
    ├── roteiro_video.md                # Roteiro de fala passo a passo
    └── referencias.md                  # Bibliografia técnica e acadêmica
```

---

## Como Rodar a Demonstração (1 Comando)

### 1. Subir toda a bancada (provisionamento automático)
```bash
docker compose up -d --build
```
Assim que o ChirpStack iniciar, o container `esp32-sim` cria automaticamente o *Device Profile* (`AU915_OTAA_ClassA` com o codec JS), o *Gateway* (`0102030405060708`), a aplicação `Monitoramento_Agricola` e o dispositivo `esp32-sim-01`, executa o **OTAA Join** e passa a enviar telemetria aleatória de 4 bytes a cada 5 s.

### 2. Acompanhar ao vivo
* **ChirpStack v4 Web UI:** <http://localhost:8080> (login: `admin` / `admin`)
* **Logs do nó ESP32 simulado:**
  ```bash
  docker compose logs -f esp32-sim
  ```
* *(Opcional)* **Monitor MQTT em Python** (com o `venv` em `analytics/`):
  ```bash
  source analytics/venv/bin/activate
  python analytics/mqtt_live_monitor.py
  ```

### 3. Comparar SF7 vs. SF12 e testar Downlink Classe A
* **Trocar o Spreading Factor para SF12:**
  ```bash
  LORAWAN_SF=12 docker compose up -d esp32-sim
  ```
  *(Para voltar ao padrão SF7: `docker compose up -d esp32-sim`.)*
* **Enviar um Downlink Classe A (acionar LED virtual de irrigação):**
  Enfileire `01` (hex) na aba **Queue** do ChirpStack Web UI ou execute:
  ```bash
  docker compose exec esp32-sim python /app/setup_chirpstack.py --downlink 01
  ```
  Observe nos logs do `esp32-sim` que o comando aguarda o próximo *uplink* e só é entregue **1 segundo depois (janela `RX1`)**, mudando o estado para `LED GPIO2 = HIGH`. Para desligar, envie `--downlink 00`.

### 4. Parar tudo
```bash
docker compose down
```

---

## Análise Semtech AN1200.22 e Slides (`analytics/` e `docs/`)

```bash
source analytics/venv/bin/activate
python analytics/lorawan_toa_analysis.py
cd docs && pdflatex -interaction=nonstopmode slides.tex && pdflatex -interaction=nonstopmode slides.tex
```
