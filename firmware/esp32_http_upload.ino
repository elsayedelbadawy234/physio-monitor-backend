/*
 * Physio Monitor AI - device upload patch
 * ---------------------------------------
 * NOT FLASHED AND NOT TESTED ON HARDWARE. This is the change to apply to
 * Physio_Monitor_Ai/Physio_Monitor_Pro/firmware/esp32_max30102.ino: keep the
 * sampling, filtering and beat detection exactly as they are, and replace the
 * Serial.print block in loop() with an HTTP POST.
 *
 * What the board measures: heart rate and SpO2 from a MAX30102. Nothing else.
 * The original sketch printed "bpm,spo2,36.8" where 36.8 is a literal constant -
 * do not send it. The API refuses an unsourced temperature for that reason.
 *
 * Wiring: SDA=D21, SCL=D22, 3V3, GND (same as the existing sketch).
 * Libraries: WiFi.h and HTTPClient.h ship with the ESP32 core.
 */

#include <WiFi.h>
#include <HTTPClient.h>

// --- configure these ------------------------------------------------------
const char* WIFI_SSID  = "YOUR_WIFI";
const char* WIFI_PASS  = "YOUR_PASSWORD";
const char* API_URL    = "http://192.168.1.20:4000/api/v1/device/readings";
const char* DEVICE_ID  = "esp32-physio-01";
const char* DEVICE_KEY = "dev_replace_with_the_key_from_create_device";

const unsigned long REPORTING_PERIOD_MS = 3000;  // one POST every 3 s while a finger is on
// --------------------------------------------------------------------------

unsigned long lastPostMs = 0;
unsigned long readingSeq = 0;
bool wifiStarted = false;

void ensureWifi() {
    if (WiFi.status() == WL_CONNECTED) return;
    if (!wifiStarted) {
        WiFi.mode(WIFI_STA);
        WiFi.begin(WIFI_SSID, WIFI_PASS);
        wifiStarted = true;
        return;
    }
    // Reconnect without blocking the sampling loop.
    static unsigned long lastAttempt = 0;
    if (millis() - lastAttempt > 10000) {
        lastAttempt = millis();
        WiFi.disconnect();
        WiFi.begin(WIFI_SSID, WIFI_PASS);
    }
}

void postReading(float bpm, float spo2) {
    if (WiFi.status() != WL_CONNECTED) return;  // drop the sample rather than block

    char body[320];
    snprintf(body, sizeof(body),
             "{\"device_id\":\"%s\",\"client_ref\":\"%s-%lu\","
             "\"heart_rate\":%.1f,\"spo2\":%.1f,\"finger_detected\":true}",
             DEVICE_ID, DEVICE_ID, ++readingSeq, bpm, spo2);

    HTTPClient http;
    http.begin(API_URL);
    http.addHeader("Content-Type", "application/json");
    http.addHeader("X-Device-Key", DEVICE_KEY);
    http.setTimeout(3000);

    int code = http.POST((uint8_t*)body, strlen(body));
    // 201 = stored, 200 = duplicate client_ref (safe retry), 4xx = rejected
    Serial.printf("POST %d\n", code);
    http.end();
}

void setup() {
    Serial.begin(115200);
    delay(300);
    // ... existing sensor setup stays here (autoDetectSensor(), resetVitals(), etc.)
    ensureWifi();
}

void loop() {
    // ... existing sensor reading, filtering and beat detection stay here ...

    // Replace this block from the original sketch:
    //     Serial.print(bpm, 1); Serial.print(",");
    //     Serial.print(spo2, 1); Serial.println(",36.8");
    // with a POST, and send nothing while there is no finger on the sensor.
    //
    // if (ready && bpm >= 45.0f && bpm <= 160.0f && spo2 >= 90.0f && spo2 <= 100.0f
    //     && millis() - lastPostMs >= REPORTING_PERIOD_MS) {
    //     lastPostMs = millis();
    //     postReading(bpm, spo2);
    // }

    ensureWifi();
}

/*
 * Notes for whoever flashes this
 * -----------------------------
 * 1. DEVICE_KEY must not be committed. Put it in a gitignored header, or pass it
 *    at build time: -DDEVICE_KEY=\"dev_...\".
 * 2. HTTPClient blocks for up to the timeout. Move postReading() into a FreeRTOS
 *    task pinned to the other core before raising the sampling rate.
 * 3. Provision the device first:  python -m scripts.create_device --device-id
 *    esp32-physio-01 --patient-id <uuid>   (prints the key once).
 * 4. Offline buffering is not implemented. A retry with the same client_ref is
 *    safe; a retry with a new one creates a second reading.
 */
