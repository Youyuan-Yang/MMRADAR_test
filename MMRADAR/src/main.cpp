#include <Arduino.h>
#include <U8x8lib.h>
#include "Seeed_Arduino_mmWave.h"
#include <Adafruit_NeoPixel.h>
#include <NimBLEDevice.h>

#ifdef ESP32
#  include <HardwareSerial.h>
HardwareSerial mmWaveSerial(0);
#else
#  define mmWaveSerial Serial1
#endif

U8X8_SSD1306_128X64_NONAME_SW_I2C u8x8(
    /* clock=*/D0, /* data=*/D10,
    /* reset=*/U8X8_PIN_NONE);  // OLEDs without Reset of the Display

Adafruit_NeoPixel pixels = Adafruit_NeoPixel(1, D1, NEO_GRB + NEO_KHZ800);

typedef enum { LABEL_BREATH, LABEL_HEART, LABEL_DISTANCE } Label;

void updateDisplay(Label label, float value) {
  static float last_breath_rate = -1.0;
  static float last_heart_rate  = -1.0;
  static float last_distance    = -1.0;
  switch (label) {
    case LABEL_BREATH:
      if (value == last_breath_rate)
        break;
      u8x8.setCursor(11, 3);
      u8x8.print(value);
      last_breath_rate = value;
      break;
    case LABEL_HEART:
      if (value == last_heart_rate)
        break;
      u8x8.setCursor(11, 5);
      u8x8.print(value);
      last_heart_rate = value;
      break;
    case LABEL_DISTANCE:
      if (value == last_distance)
        break;

      u8x8.setCursor(11, 7);
      u8x8.print(value);
      last_distance = value;
      break;
    default:
      break;
  }
}

void create_page(void) {}

SEEED_MR60BHA2 mmWave;
static const char* TAG_Breath   = "BreathRate";
static const char* TAG_Heart    = "HeartRate";
static const char* TAG_Distance = "Distance";

static const float PRESENCE_MAX_DISTANCE_CM = 300.0;

static const char* BLE_DEVICE_NAME = "MMRADAR";
static const char* BLE_SERVICE_UUID =
    "6E400001-B5A3-F393-E0A9-E50E24DCCA9E";  // Nordic UART Service
static const char* BLE_TX_UUID =
    "6E400003-B5A3-F393-E0A9-E50E24DCCA9E";  // device -> computer

static NimBLECharacteristic* ble_tx_characteristic = nullptr;
static bool ble_client_connected = false;

class MMRadarServerCallbacks : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* server, NimBLEConnInfo& connInfo) override {
    ble_client_connected = true;
    Serial.print("BLE connected: ");
    Serial.println(connInfo.getAddress().toString().c_str());
  }

  void onDisconnect(NimBLEServer* server, NimBLEConnInfo& connInfo,
                    int reason) override {
    ble_client_connected = false;
    Serial.println("BLE disconnected, advertising again...");
    NimBLEDevice::startAdvertising();
  }
};

void setupBle() {
  NimBLEDevice::init(BLE_DEVICE_NAME);
  NimBLEDevice::setPower(ESP_PWR_LVL_P9);

  NimBLEServer* server = NimBLEDevice::createServer();
  server->setCallbacks(new MMRadarServerCallbacks());

  NimBLEService* service = server->createService(BLE_SERVICE_UUID);
  ble_tx_characteristic = service->createCharacteristic(
      BLE_TX_UUID, NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::NOTIFY);
  ble_tx_characteristic->setValue("MMRADAR ready\n");
  service->start();

  NimBLEAdvertising* advertising = NimBLEDevice::getAdvertising();
  advertising->addServiceUUID(BLE_SERVICE_UUID);
  advertising->setName(BLE_DEVICE_NAME);
  advertising->start();

  Serial.print("BLE advertising as ");
  Serial.println(BLE_DEVICE_NAME);
}

void publishLine(const char* line) {
  Serial.print(line);

  if (!ble_client_connected || ble_tx_characteristic == nullptr) {
    return;
  }

  ble_tx_characteristic->setValue(reinterpret_cast<const uint8_t*>(line),
                                  strlen(line));
  ble_tx_characteristic->notify();
}

void publishValue(const char* label, float value) {
  char line[48];
  snprintf(line, sizeof(line), "%-11s: %.2f\n", label, value);
  publishLine(line);
}

void publishPresence(bool detected) {
  publishLine(detected ? "presence: 1\n" : "presence: 0\n");
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  Serial.println("Booting MMRADAR...");

  mmWave.begin(&mmWaveSerial);
  Serial.println("Welcome, my heart is beatin'");
  setupBle();

  pixels.begin();                                    // 初始化 RGB 灯控制
  pixels.setPixelColor(0, pixels.Color(0, 125, 0));  // 初始化 RGB 灯为Green
  pixels.setBrightness(8);
  pixels.show();

  u8x8.begin();
  u8x8.setFlipMode(
      3);  // set number from 1 to 3, the screen word will rotary 180
  u8x8.clearDisplay();
  u8x8.setFont(u8x8_font_victoriamedium8_r);
  u8x8.setCursor(1, 0);
  u8x8.print("Rate & Distance");

  u8x8.setCursor(0, 3);
  u8x8.print(TAG_Breath);

  u8x8.setCursor(0, 5);
  u8x8.print(TAG_Heart);

  u8x8.setCursor(0, 7);
  u8x8.print(TAG_Distance);
  u8x8.setFont(u8x8_font_chroma48medium8_n);
}

void loop() {
  static uint32_t last_waiting_log = 0;
  static uint32_t last_presence_log = 0;
  static uint32_t last_human_report_at = 0;
  static bool human_detected = false;
  static bool last_published_presence = true;
  static float latest_distance = 0;

  if (mmWave.update(100)) {
    float breath_rate = 0;
    float heart_rate  = 0;
    float distance    = 0;
    bool has_human_report = false;

    bool detected = false;
    if (mmWave.getHumanDetected(detected)) {
      has_human_report = true;
      last_human_report_at = millis();
      if (detected != human_detected || detected != last_published_presence) {
        human_detected = detected;
        publishPresence(human_detected);
        last_published_presence = human_detected;
      }
    }

    if (mmWave.getDistance(distance)) {
      latest_distance = distance;
      updateDisplay(LABEL_DISTANCE, distance);
      publishValue("distance", latest_distance);

      // Some firmware versions do not report human presence reliably.
      // Fall back to distance so the PC app does not get stuck waiting.
      if (!has_human_report && millis() - last_human_report_at > 3000) {
        bool distance_detected =
            distance > 0 && distance <= PRESENCE_MAX_DISTANCE_CM;
        if (distance_detected != human_detected ||
            distance_detected != last_published_presence) {
          human_detected = distance_detected;
          publishPresence(human_detected);
          last_published_presence = human_detected;
        }
      }
    }

    if (mmWave.getBreathRate(breath_rate)) {
      updateDisplay(LABEL_BREATH, breath_rate);
      publishValue("breath_rate", breath_rate);
    }

    if (mmWave.getHeartRate(heart_rate)) {
      if ((heart_rate - 75) < 0) {
        pixels.setPixelColor(
            0, pixels.Color(125, 0, 0));  // if heart is lower than 75, red
      } else {
        pixels.setPixelColor(0, pixels.Color(0, 125, 0));
      }
      pixels.show();
      updateDisplay(LABEL_HEART, heart_rate);
      publishValue("heart_rate", heart_rate);
    }

    if (!human_detected && millis() - last_presence_log > 1000) {
      publishPresence(false);
      last_published_presence = false;
      last_presence_log = millis();
    }
  } else if (millis() - last_waiting_log > 2000) {
    publishLine("Waiting for mmWave data...\n");
    last_waiting_log = millis();
  }
}
