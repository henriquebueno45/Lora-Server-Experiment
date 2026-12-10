FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1

WORKDIR /app

RUN pip install --no-cache-dir \
    cryptography>=42.0.0 \
    chirpstack-api>=4.8.0 \
    grpcio>=1.60.0

COPY codec/payload_codec.js /app/codec/payload_codec.js
COPY esp32-sim/setup_chirpstack.py /app/setup_chirpstack.py
COPY esp32-sim/esp32_lorawan_sim.py /app/esp32_lorawan_sim.py
COPY esp32-sim/entrypoint.sh /app/entrypoint.sh

CMD ["sh", "/app/entrypoint.sh"]
