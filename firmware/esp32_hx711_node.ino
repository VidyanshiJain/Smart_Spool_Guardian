/*
 * Smart Spool Guardian — ESP32 + HX711 Headless Load Cell Node
 *
 * Headless IoT Architecture:
 *   - ESP32 DevKit + 5 kg Load Cell + HX711 Amplifier
 *   - Fixed PTFE guide tube mounted on the rigid stand frame to isolate
 *     extruder pull tension from vertical spool weight measurements.
 *   - NO OLED screen, NO physical buzzer, and NO RFID reader.
 *
 * Finalized Hardware Wiring:
 *   - HX711 VCC       -> ESP32 3.3V
 *   - HX711 GND       -> ESP32 GND
 *   - HX711 DT (DOUT) -> ESP32 GPIO 4
 *   - HX711 SCK       -> ESP32 GPIO 5
 *
 * Required Arduino Libraries:
 *   - HX711 (by Bogdan Necula)
 *   - WiFi & HTTPClient (built into ESP32 Arduino Core)
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <HX711.h>
#include <math.h>

// ============================================================================
// TODO: [HARDWARE CALIBRATION / CONFIG]
// Update the Wi-Fi credentials, backend PC IP address, and load-cell
// calibration factor before flashing to the ESP32 node.
// ============================================================================
// TODO: [HARDWARE CALIBRATION / CONFIG] Set your lab Wi-Fi SSID & password
const char* WIFI_SSID = "YOUR_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";

// TODO: [HARDWARE CALIBRATION / CONFIG] Replace <PC_SERVER_IP> with the FastAPI host IP
const char* SERVER_URL = "http://<PC_SERVER_IP>:8000/api/sensor/weight";

// TODO: [HARDWARE CALIBRATION / CONFIG] Unique identifier for this scale node
const char* DEVICE_ID = "esp32_spool_01";

// TODO: [HARDWARE CALIBRATION / CONFIG] Calibrate with a known reference mass (e.g. 500 g)
const float CALIBRATION_FACTOR = 420.0f;

// Finalized HX711 GPIO pin mapping
const int HX711_DOUT_PIN = 4;
const int HX711_SCK_PIN = 5;

// Exponential Moving Average (EMA) vibration filter & upload cadence
const float EMA_ALPHA = 0.25f;
const float ZERO_DRIFT_CLAMP_G = 0.5f;
const unsigned long SAMPLE_INTERVAL_MS = 200UL;
const unsigned long POST_INTERVAL_MS = 2000UL;
const unsigned long WIFI_CONNECT_TIMEOUT_MS = 10000UL;

HX711 scale;

float filtered_weight_g = 0.0f;
bool ema_initialized = false;
unsigned long last_sample_ms = 0;
unsigned long last_post_ms = 0;

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) {
    return;
  }

  Serial.print("[WiFi] Connecting to ");
  Serial.println(WIFI_SSID);

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  unsigned long start_ms = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - start_ms) < WIFI_CONNECT_TIMEOUT_MS) {
    delay(250);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("[WiFi] Connected! IP address: ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("[WiFi] Connection attempt timed out; will retry on next cycle.");
  }
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\n=== Smart Spool Guardian: ESP32 + HX711 Node ===");

  // Initialize HX711 on DT -> GPIO 4, SCK -> GPIO 5
  scale.begin(HX711_DOUT_PIN, HX711_SCK_PIN);

  Serial.println("[HX711] Waiting for load cell ADC to become ready...");
  unsigned long hx_wait_start = millis();
  while (!scale.is_ready() && (millis() - hx_wait_start) < 5000UL) {
    delay(100);
  }

  if (scale.is_ready()) {
    scale.set_scale(CALIBRATION_FACTOR);
    scale.tare();
    Serial.print("[HX711] Ready and tared on GPIO 4 (DT) / GPIO 5 (SCK). Calibration factor = ");
    Serial.println(CALIBRATION_FACTOR, 2);
  } else {
    scale.set_scale(CALIBRATION_FACTOR);
    Serial.println("[HX711] WARNING: HX711 not detected at boot. Check 3.3V/GND/GPIO4/GPIO5 wiring.");
  }

  connectWiFi();
  last_sample_ms = millis();
  last_post_ms = millis();
}

void sampleLoadCell() {
  if (!scale.is_ready()) {
    return;
  }

  float raw_weight_g = scale.get_units(1);
  if (!isfinite(raw_weight_g)) {
    return;
  }

  if (!ema_initialized) {
    filtered_weight_g = raw_weight_g;
    ema_initialized = true;
  } else {
    // Exponential Moving Average (EMA) filter to suppress stepper/bed vibration noise
    filtered_weight_g = (EMA_ALPHA * raw_weight_g) + ((1.0f - EMA_ALPHA) * filtered_weight_g);
  }

  // Clamp tiny negative or near-zero load cell drift (< 0.5 g) cleanly to 0.0 g
  if (filtered_weight_g < ZERO_DRIFT_CLAMP_G) {
    filtered_weight_g = 0.0f;
  }
}

void postWeightTelemetry() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[WiFi] Disconnected — attempting automatic reconnect...");
    connectWiFi();
    if (WiFi.status() != WL_CONNECTED) {
      Serial.println("[HTTP] Skipping upload until Wi-Fi is restored.");
      return;
    }
  }

  if (!ema_initialized) {
    Serial.println("[HX711] Waiting for first valid weight reading before upload.");
    return;
  }

  char payload[128];
  snprintf(
      payload,
      sizeof(payload),
      "{\"weight_g\": %.2f, \"device_id\": \"%s\"}",
      filtered_weight_g,
      DEVICE_ID
  );

  HTTPClient http;
  http.setTimeout(3000);
  if (!http.begin(SERVER_URL)) {
    Serial.println("[HTTP] Failed to initialize HTTPClient for SERVER_URL.");
    http.end();
    return;
  }

  http.addHeader("Content-Type", "application/json");
  int http_code = http.POST(reinterpret_cast<uint8_t*>(payload), strlen(payload));

  Serial.print("[HTTP] POST ");
  Serial.print(payload);
  Serial.print(" -> status ");
  Serial.println(http_code);

  http.end();
}

void loop() {
  unsigned long now_ms = millis();

  if (now_ms - last_sample_ms >= SAMPLE_INTERVAL_MS) {
    last_sample_ms = now_ms;
    sampleLoadCell();
  }

  if (now_ms - last_post_ms >= POST_INTERVAL_MS) {
    last_post_ms = now_ms;
    postWeightTelemetry();
  }
}
