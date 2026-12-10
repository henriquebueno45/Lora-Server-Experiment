#!/bin/sh
set -e

python /app/setup_chirpstack.py
exec python /app/esp32_lorawan_sim.py
