#include <BluetoothSerial.h>
#include <Wire.h>
#include <SensirionI2cScd4x.h>

#if !defined(CONFIG_BT_SPP_ENABLED)
#error "Select a classic ESP32 board with Bluetooth SPP support."
#endif

BluetoothSerial bluetooth;
bool clientConnected = false;

void publish(const String& line) {
  Serial.println(line);
  if (bluetooth.hasClient()) bluetooth.println(line);
}

SensirionI2cScd4x scd4x;

const int SDA_PIN = 21;
const int SCL_PIN = 22;
const int REED_PIN = 27;

const unsigned long DEBOUNCE_MS = 50;
const unsigned long SENSOR_CHECK_MS = 1000;

int lastRawState;
int stableState;

unsigned long lastChangeTime = 0;
unsigned long lastSensorCheck = 0;
unsigned long lastDataTime = 0;

bool sensorStarted = false;

// 0 = window closed, 1 = window open
int windowOpen() {
  return stableState == HIGH ? 1 : 0;
}

void printError(const char* operation, int16_t error) {
  Serial.print("# ERROR,");
  Serial.print(operation);
  Serial.print(",");
  Serial.println(error);
}

// Output the initial state or a window switch event
void printWindowEvent(const char* eventType) {
  publish(String(eventType) + "," + String(millis() / 1000.0, 3) + "," + String(windowOpen()));
}

void updateWindow() {
  unsigned long now = millis();
  int rawState = digitalRead(REED_PIN);

  if (rawState != lastRawState) {
    lastRawState = rawState;
    lastChangeTime = now;
  }

  if (rawState != stableState &&
      now - lastChangeTime >= DEBOUNCE_MS) {
    stableState = rawState;
    printWindowEvent("#WINDOW");
  }
}

void setup() {
  Serial.begin(115200);
  if (!bluetooth.begin("CO2-Monitor-BT")) {
    Serial.println("# ERROR,Bluetooth startup failed");
  }
  pinMode(REED_PIN, INPUT_PULLUP);
  delay(1000);

  lastRawState = digitalRead(REED_PIN);
  stableState = lastRawState;
  lastChangeTime = millis();

  Serial.println("# BOOT");
  Serial.println(
    "elapsed_s,co2_ppm,temperature_c,humidity_pct,window_open"
  );

  // The initial state is not an actual switch event, so mark it separately
  printWindowEvent("#WINDOW_INIT");

  Wire.begin(SDA_PIN, SCL_PIN);
  Wire.setClock(100000);

  Wire.beginTransmission(0x62);
  if (Wire.endTransmission() != 0) {
    Serial.println("# ERROR,SCD41 not found at 0x62");
    return;
  }

  scd4x.begin(Wire, 0x62);

  int16_t error = scd4x.stopPeriodicMeasurement();
  if (error != 0) {
    printError("stopPeriodicMeasurement", error);
    return;
  }

  delay(500);

  error = scd4x.startPeriodicMeasurement();
  if (error != 0) {
    printError("startPeriodicMeasurement", error);
    return;
  }

  sensorStarted = true;
  lastDataTime = millis();
  Serial.println("# SCD41 started; first sample in about 5 seconds");
}

void loop() {
  const bool connected = bluetooth.hasClient();
  if (connected && !clientConnected) printWindowEvent("#WINDOW_INIT");
  clientConnected = connected;
  // Check the reed switch on every loop iteration without using delay(5000)
  updateWindow();

  // The reed switch can continue to work even if SCD41 initialization fails
  if (!sensorStarted) {
    return;
  }

  unsigned long now = millis();

  if (now - lastSensorCheck < SENSOR_CHECK_MS) {
    return;
  }
  lastSensorCheck = now;

  bool dataReady = false;
  int16_t error = scd4x.getDataReadyStatus(dataReady);

  if (error != 0) {
    printError("getDataReadyStatus", error);
    return;
  }

  if (!dataReady) {
    if (now - lastDataTime >= 15000) {
      Serial.println("# WARNING,No new measurement for 15 seconds");
      lastDataTime = now;
    }
    return;
  }

  uint16_t co2 = 0;
  float temperature = 0.0f;
  float humidity = 0.0f;

  error = scd4x.readMeasurement(co2, temperature, humidity);

  if (error != 0) {
    printError("readMeasurement", error);
    return;
  }

  if (co2 == 0) {
    Serial.println("# WARNING,Invalid zero CO2 sample skipped");
    return;
  }

  lastDataTime = millis();
  updateWindow();

  publish(String(millis() / 1000.0, 3) + "," + String(co2) + "," +
          String(temperature, 2) + "," + String(humidity, 2) + "," + String(windowOpen()));
}
