# Device path: ESP32 → API

Status: the firmware patch exists as `firmware/esp32_http_upload.ino` (and inline
below). It has NOT been flashed or tested on hardware.

## What the current firmware does

`firmware/esp32_max30102.ino` (in the existing Python repo) sends one line per
report over USB serial at 115200 baud:

```
78.5,97.0,36.8     ← bpm, spo2, and a hardcoded temperature literal
0,0,0              ← no finger / not ready
NO_SENSOR          ← sensor not detected on the I2C bus
```

The third value is `Serial.println(",36.8")` in the sketch — a constant, not a
measurement. The Streamlit app read the first two values and ignored the third;
the newer browser app expected five values and therefore showed nothing at all.
The firmware has no blood-pressure sensor, no ECG front end and no thermometer.

## The change

Keep the sampling, filtering and beat detection exactly as they are. Replace the
serial print with an HTTP POST, and keep the serial line for debugging:

```cpp
#include <WiFi.h>
#include <HTTPClient.h>

const char* WIFI_SSID  = "…";
const char* WIFI_PASS  = "…";
const char* API_URL    = "http://192.168.1.20:4000/api/v1/device/readings";
const char* DEVICE_ID  = "esp32-physio-01";
const char* DEVICE_KEY = "…";   // provisioned by the server, not in the git repo
unsigned long readingSeq = 0;

void postReading(float bpm, float spo2, bool finger) {
  if (WiFi.status() != WL_CONNECTED) return;          // keep the loop non-blocking

  HTTPClient http;
  http.begin(API_URL);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-Key", DEVICE_KEY);
  http.setTimeout(3000);

  char body[320];
  snprintf(body, sizeof(body),
    "{\"device_id\":\"%s\",\"client_ref\":\"%s-%lu\","
    "\"heart_rate\":%.1f,\"spo2\":%.1f,\"finger_detected\":%s}",
    DEVICE_ID, DEVICE_ID, ++readingSeq, bpm, spo2, finger ? "true" : "false");

  int code = http.POST((uint8_t*)body, strlen(body));
  Serial.printf("POST %d\n", code);                   // 201 new, 200 duplicate, 4xx rejected
  http.end();
}
```

In `loop()`, where the sketch currently does:

```cpp
if (ready && bpm >= 45.0f && bpm <= 160.0f && spo2 >= 90.0f && spo2 <= 100.0f) {
    Serial.print(bpm, 1); Serial.print(",");
    Serial.print(spo2, 1); Serial.println(",36.8");
}
```

call `postReading(bpm, spo2, true)` instead, and send nothing at all when the
finger is off the sensor (`ready == false`). Sending `0,0` is a waste of a request
and the API rejects it anyway.

Notes for whoever flashes it:

* `DEVICE_KEY` must not be committed. Put it in a header file that is gitignored,
  or flash it with `-DDEVICE_KEY=\"…\"`.
* The POST is blocking for up to 3 s. The sampling loop keeps running on the other
  core only if you move this to a FreeRTOS task (`xTaskCreatePinnedToCore`), which
  is the right next step once the basic path works.
* WiFi reconnect handling is not in this snippet; the existing sketch has no WiFi
  code at all, so `WiFi.begin()` + a reconnect check in `loop()` is new code.
* Offline buffering (a small ring buffer flushed when WiFi returns) is a follow-up,
  not part of v1. The API is idempotent via `client_ref`, so a naive retry of the
  last reading is safe.

## Testing without hardware

```bash
curl -s -X POST http://localhost:4000/api/v1/device/readings \
  -H "content-type: application/json" \
  -H "X-Device-Key: $DEVICE_KEY" \
  -d '{"device_id":"esp32-physio-01","client_ref":"sim-1","heart_rate":78.5,"spo2":97.0,"finger_detected":true}'
```

Expected: `201` with `not_measured: ["blood_pressure","temperature"]`. Repeat the
same `client_ref` and expect `200 { "duplicate": true }`.

## What the API will not accept from a device

| Field | Why |
| --- | --- |
| `temperature_c` without `temperature_source` | the firmware's 36.8 is a constant; accepting it would fabricate a measurement |
| `systolic_bp` / `diastolic_bp` | no pressure sensor exists on this hardware |
| `heart_rate` = 0 or `spo2` = 0 | that is the "no finger" state, not a reading |
| an ECG waveform | there is no ECG front end; the app draws a sine wave for display |

If a second sensor is added later (a real thermometer or a cuff), the schema
already accepts the value — it just has to arrive with a source that says where it
came from.
