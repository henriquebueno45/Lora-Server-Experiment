// ChirpStack v4 Payload Codec (JavaScript)
// Application: Smart_Agriculture
// Decodes the 4-byte binary payload sent by the simulated ESP32 node (esp32-sim/esp32_lorawan_sim.py):
//   byte[0..1]: temperature * 100 (int16 big-endian, e.g., 24.50 C -> 2450 -> 0x09 0x92)
//   byte[2]:    relative humidity (%) (uint8, e.g., 68% -> 0x44)
//   byte[3]:    battery level (%) (uint8, e.g., 95% -> 0x5F)
// Example payload in Hex: 0992445F (Base64: CZJEXw==)

function decodeUplink(input) {
  var b = input.bytes;
  if (!b || b.length < 4) {
    return {
      errors: ["Invalid payload: expected at least 4 bytes."]
    };
  }

  var rawTemp = (b[0] << 8) | b[1];
  if (rawTemp & 0x8000) {
    rawTemp -= 0x10000; // two's complement sign extension (int16)
  }

  return {
    data: {
      temperature_c: rawTemp / 100.0,
      humidity_pct: b[2],
      battery_pct: b[3]
    }
  };
}

// Encodes a simple 1-byte Downlink command (0x01 = irrigation ON, 0x00 = irrigation OFF)
function encodeDownlink(input) {
  var cmd = input.data && input.data.irrigation ? 1 : 0;
  return {
    bytes: [cmd]
  };
}
