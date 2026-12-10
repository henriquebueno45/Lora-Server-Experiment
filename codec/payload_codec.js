// ChirpStack v4 Payload Codec (JavaScript)
// Application: Monitoramento_Agricola
// Decodifica 4 bytes compactos enviados pelo ESP32 simulado (esp32-sim/esp32_lorawan_sim.py):
//   byte[0..1]: temperatura * 100 (int16 big-endian, ex: 24.50 C -> 2450 -> 0x09 0x92)
//   byte[2]:    umidade relativa (%) (uint8, ex: 68% -> 0x44)
//   byte[3]:    nível de bateria (%) (uint8, ex: 95% -> 0x5F)
// Exemplo de payload em Hex: 0992445F (Base64: CZJEXw==)

function decodeUplink(input) {
  var b = input.bytes;
  if (!b || b.length < 4) {
    return {
      errors: ["Payload inválido: esperados pelo menos 4 bytes."]
    };
  }

  var rawTemp = (b[0] << 8) | b[1];
  if (rawTemp & 0x8000) {
    rawTemp -= 0x10000; // sinal negativo (int16)
  }

  return {
    data: {
      temperatura_c: rawTemp / 100.0,
      umidade_pct: b[2],
      bateria_pct: b[3]
    }
  };
}

// Codifica comando Downlink simples (1 byte: 0x01 = ligar irrigação, 0x00 = desligar)
function encodeDownlink(input) {
  var cmd = input.data && input.data.irrigacao ? 1 : 0;
  return {
    bytes: [cmd]
  };
}
