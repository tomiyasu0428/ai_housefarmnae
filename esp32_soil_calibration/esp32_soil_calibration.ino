#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>

const int SOIL_PIN = 34;
const int SAMPLE_COUNT = 32;
const int SAMPLE_DELAY_MS = 8;
const int PRINT_INTERVAL_MS = 1000;
const int WIFI_CONNECT_TIMEOUT_MS = 12000;
const int WIFI_RETRY_INTERVAL_MS = 30000;
const char *SETUP_AP_PASSWORD = "soilsetup";

Preferences calPrefs;
Preferences wifiPrefs;
WebServer server(80);

int dryValue = 0;
int wetValue = 0;
unsigned long lastPrintMs = 0;
unsigned long lastWifiAttemptMs = 0;
unsigned long restartAtMs = 0;
bool setupApActive = false;
bool restartRequested = false;

String wifiSsid;
String wifiPassword;
String setupApSsid;
String serialLine;

int readSoilRaw() {
  long total = 0;
  for (int i = 0; i < SAMPLE_COUNT; i++) {
    total += analogRead(SOIL_PIN);
    delay(SAMPLE_DELAY_MS);
  }
  return total / SAMPLE_COUNT;
}

int moisturePercent(int raw) {
  if (dryValue == wetValue) {
    return -1;
  }

  int moisture = map(raw, dryValue, wetValue, 0, 100);
  return constrain(moisture, 0, 100);
}

String deviceId() {
  uint64_t mac = ESP.getEfuseMac();
  char buffer[7];
  snprintf(buffer, sizeof(buffer), "%06X", (uint32_t)(mac & 0xFFFFFF));
  return String(buffer);
}

String ipAddressString() {
  if (WiFi.getMode() == WIFI_AP || WiFi.getMode() == WIFI_AP_STA) {
    return WiFi.softAPIP().toString();
  }
  return WiFi.localIP().toString();
}

String htmlEscape(const String &value) {
  String escaped;
  escaped.reserve(value.length());
  for (size_t i = 0; i < value.length(); i++) {
    char c = value[i];
    if (c == '&') {
      escaped += F("&amp;");
    } else if (c == '<') {
      escaped += F("&lt;");
    } else if (c == '>') {
      escaped += F("&gt;");
    } else if (c == '"') {
      escaped += F("&quot;");
    } else {
      escaped += c;
    }
  }
  return escaped;
}

String wifiModeLabel() {
  if (setupApActive) {
    return F("setup-ap");
  }
  if (WiFi.status() == WL_CONNECTED) {
    return F("station");
  }
  return F("disconnected");
}

void saveDryValue(int value) {
  dryValue = value;
  calPrefs.putInt("dry", dryValue);
}

void saveWetValue(int value) {
  wetValue = value;
  calPrefs.putInt("wet", wetValue);
}

void clearCalibration() {
  dryValue = 0;
  wetValue = 0;
  calPrefs.clear();
}

void loadWifiConfig() {
  wifiSsid = wifiPrefs.getString("ssid", "");
  wifiPassword = wifiPrefs.getString("pass", "");
}

void saveWifiConfig(const String &ssid, const String &password) {
  wifiPrefs.putString("ssid", ssid);
  wifiPrefs.putString("pass", password);
  wifiSsid = ssid;
  wifiPassword = password;
}

void clearWifiConfig() {
  wifiPrefs.clear();
  wifiSsid = "";
  wifiPassword = "";
}

void requestRestart() {
  restartRequested = true;
  restartAtMs = millis() + 1500;
}

String statusJson() {
  int raw = readSoilRaw();
  int moisture = -1;
  if (dryValue != 0 && wetValue != 0 && dryValue != wetValue) {
    moisture = moisturePercent(raw);
  }

  String json = "{";
  json += "\"raw\":";
  json += raw;
  json += ",\"moisture\":";
  json += moisture;
  json += ",\"soil_moisture\":";
  json += moisture;
  json += ",\"dry\":";
  json += dryValue;
  json += ",\"wet\":";
  json += wetValue;
  json += ",\"wifi\":\"";
  json += wifiModeLabel();
  json += "\",\"ip\":\"";
  json += ipAddressString();
  json += "\"}";
  return json;
}

String indexHtml() {
  int raw = readSoilRaw();
  int moisture = -1;
  if (dryValue != 0 && wetValue != 0 && dryValue != wetValue) {
    moisture = moisturePercent(raw);
  }

  String html = F("<!doctype html><html><head><meta charset='utf-8'>"
                  "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                  "<meta http-equiv='refresh' content='5'>"
                  "<title>ESP32 Soil Sensor</title>"
                  "<style>"
                  "body{font-family:system-ui,-apple-system,sans-serif;margin:24px;max-width:680px;line-height:1.4}"
                  "code{background:#eee;padding:2px 5px;border-radius:4px}"
                  "input,button{font:inherit;padding:10px;margin:4px 0;width:100%;box-sizing:border-box}"
                  "button{cursor:pointer}"
                  ".row{display:grid;grid-template-columns:1fr 1fr;gap:12px}"
                  ".box{border:1px solid #ddd;border-radius:8px;padding:16px;margin:14px 0}"
                  "</style></head><body>");

  html += F("<h1>ESP32 Soil Sensor</h1><div class='box'>");
  html += F("<p>raw: <code>");
  html += raw;
  html += F("</code></p><p>moisture: <code>");
  if (moisture >= 0) {
    html += moisture;
    html += F("%");
  } else {
    html += F("not calibrated");
  }
  html += F("</code></p><p>dry: <code>");
  html += dryValue;
  html += F("</code> wet: <code>");
  html += wetValue;
  html += F("</code></p><p>wifi: <code>");
  html += wifiModeLabel();
  html += F("</code> ip: <code>");
  html += ipAddressString();
  html += F("</code></p><p><a href='/soil.json'>soil.json</a> / <a href='/sensor'>sensor</a></p></div>");

  html += F("<div class='box'><h2>Calibration</h2><div class='row'>"
            "<form method='post' action='/calibrate/dry'><button>Save current as dry</button></form>"
            "<form method='post' action='/calibrate/wet'><button>Save current as wet</button></form>"
            "</div></div>");

  html += F("<div class='box'><h2>Wi-Fi</h2><form method='post' action='/wifi'>"
            "<label>SSID</label><input name='ssid' required value='");
  html += htmlEscape(wifiSsid);
  html += F("'><label>Password</label><input name='pass' type='password'>"
            "<button>Save Wi-Fi and reboot</button></form>"
            "<form method='post' action='/reset-wifi'><button>Clear Wi-Fi settings</button></form></div>");

  html += F("</body></html>");
  return html;
}

void handleIndex() {
  server.send(200, "text/html", indexHtml());
}

void handleJson() {
  server.send(200, "application/json", statusJson());
}

void handleSaveWifi() {
  String ssid = server.arg("ssid");
  String password = server.arg("pass");
  ssid.trim();

  if (ssid.length() == 0) {
    server.send(400, "text/plain", "SSID is required.");
    return;
  }

  saveWifiConfig(ssid, password);
  server.send(200, "text/html", "<p>Wi-Fi saved. Rebooting...</p>");
  requestRestart();
}

void handleResetWifi() {
  clearWifiConfig();
  server.send(200, "text/html", "<p>Wi-Fi settings cleared. Rebooting...</p>");
  requestRestart();
}

void handleCalibrateDry() {
  int raw = readSoilRaw();
  saveDryValue(raw);
  server.sendHeader("Location", "/");
  server.send(303);
}

void handleCalibrateWet() {
  int raw = readSoilRaw();
  saveWetValue(raw);
  server.sendHeader("Location", "/");
  server.send(303);
}

void setupWebServer() {
  server.on("/", HTTP_GET, handleIndex);
  server.on("/soil.json", HTTP_GET, handleJson);
  server.on("/sensor", HTTP_GET, handleJson);
  server.on("/wifi", HTTP_POST, handleSaveWifi);
  server.on("/reset-wifi", HTTP_POST, handleResetWifi);
  server.on("/calibrate/dry", HTTP_POST, handleCalibrateDry);
  server.on("/calibrate/wet", HTTP_POST, handleCalibrateWet);
  server.begin();
}

bool connectToWifi() {
  if (wifiSsid.length() == 0) {
    return false;
  }

  setupApActive = false;
  WiFi.mode(WIFI_STA);
  WiFi.begin(wifiSsid.c_str(), wifiPassword.c_str());
  Serial.print("Connecting to Wi-Fi SSID: ");
  Serial.println(wifiSsid);

  unsigned long startMs = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startMs < WIFI_CONNECT_TIMEOUT_MS) {
    delay(250);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("Wi-Fi connected: http://");
    Serial.print(WiFi.localIP());
    Serial.println("/");
    return true;
  }

  Serial.println("Wi-Fi connection failed.");
  WiFi.disconnect(true);
  return false;
}

void startSetupAp() {
  setupApSsid = "NAE-Soil-" + deviceId();
  WiFi.mode(WIFI_AP);
  WiFi.softAP(setupApSsid.c_str(), SETUP_AP_PASSWORD);
  setupApActive = true;

  Serial.println("Started setup access point.");
  Serial.print("SSID: ");
  Serial.println(setupApSsid);
  Serial.print("Password: ");
  Serial.println(SETUP_AP_PASSWORD);
  Serial.println("Open: http://192.168.4.1/");
}

void setupWifi() {
  loadWifiConfig();
  if (!connectToWifi()) {
    startSetupAp();
  }
}

void printNetworkInfo() {
  Serial.print("Wi-Fi mode: ");
  Serial.println(wifiModeLabel());
  if (setupApActive) {
    Serial.print("Setup SSID: ");
    Serial.println(setupApSsid);
    Serial.print("Setup URL: http://");
    Serial.print(WiFi.softAPIP());
    Serial.println("/");
    Serial.print("Setup password: ");
    Serial.println(SETUP_AP_PASSWORD);
    return;
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("URL: http://");
    Serial.print(WiFi.localIP());
    Serial.println("/");
  }
}

void printHelp() {
  Serial.println();
  Serial.println("ESP32 soil moisture calibration");
  Serial.println("Commands:");
  Serial.println("  d = save current reading as dry value");
  Serial.println("  w = save current reading as wet value");
  Serial.println("  c = clear saved calibration");
  Serial.println("  x = clear saved Wi-Fi and reboot");
  Serial.println("  i = print network info");
  Serial.println("  wifi <ssid> <password> = save Wi-Fi and reboot");
  Serial.println("  h = show help");
  Serial.println();
  Serial.println("Wiring:");
  Serial.println("  Sensor VCC  -> ESP32 3V3");
  Serial.println("  Sensor GND  -> ESP32 GND");
  Serial.println("  Sensor AOUT -> ESP32 GPIO34");
  Serial.println();
}

void printStatus(int raw) {
  Serial.print("raw=");
  Serial.print(raw);

  if (dryValue != 0) {
    Serial.print(" dry=");
    Serial.print(dryValue);
  }

  if (wetValue != 0) {
    Serial.print(" wet=");
    Serial.print(wetValue);
  }

  if (dryValue != 0 && wetValue != 0 && dryValue != wetValue) {
    Serial.print(" moisture=");
    Serial.print(moisturePercent(raw));
    Serial.print("%");
  } else {
    Serial.print(" moisture=not-calibrated");
  }

  Serial.println();
}

void processSerialCommand(String command) {
  command.trim();
  if (command.length() == 0) {
    return;
  }

  int raw = readSoilRaw();

  if (command == "d" || command == "D") {
    saveDryValue(raw);
    Serial.print("Saved dry value: ");
    Serial.println(dryValue);
  } else if (command == "w" || command == "W") {
    saveWetValue(raw);
    Serial.print("Saved wet value: ");
    Serial.println(wetValue);
  } else if (command == "c" || command == "C") {
    clearCalibration();
    Serial.println("Cleared calibration values.");
  } else if (command == "x" || command == "X") {
    clearWifiConfig();
    Serial.println("Cleared Wi-Fi settings. Rebooting...");
    requestRestart();
  } else if (command == "i" || command == "I") {
    printNetworkInfo();
  } else if (command == "h" || command == "H") {
    printHelp();
  } else if (command.startsWith("wifi ")) {
    int separator = command.indexOf(' ', 5);
    if (separator < 0) {
      Serial.println("Usage: wifi <ssid> <password>");
    } else {
      String ssid = command.substring(5, separator);
      String password = command.substring(separator + 1);
      ssid.trim();
      password.trim();
      if (ssid.length() == 0) {
        Serial.println("SSID is required.");
      } else {
        saveWifiConfig(ssid, password);
        Serial.print("Saved Wi-Fi SSID: ");
        Serial.println(ssid);
        Serial.println("Rebooting to connect...");
        requestRestart();
      }
    }
  } else {
    Serial.print("Unknown command: ");
    Serial.println(command);
  }

  printStatus(raw);
}

void handleSerialInput() {
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '\r') {
      continue;
    }

    if (c == '\n') {
      processSerialCommand(serialLine);
      serialLine = "";
      continue;
    }

    if (serialLine.length() < 160) {
      serialLine += c;
    } else {
      serialLine = "";
      Serial.println("Serial command too long.");
    }
  }
}

void setup() {
  Serial.begin(115200);
  delay(1000);

  analogReadResolution(12);
  analogSetPinAttenuation(SOIL_PIN, ADC_11db);

  calPrefs.begin("soil-cal", false);
  wifiPrefs.begin("soil-wifi", false);
  dryValue = calPrefs.getInt("dry", 0);
  wetValue = calPrefs.getInt("wet", 0);

  printHelp();
  setupWifi();
  setupWebServer();
  printNetworkInfo();
}

void loop() {
  server.handleClient();

  if (restartRequested && millis() >= restartAtMs) {
    ESP.restart();
  }

  if (!setupApActive && wifiSsid.length() > 0 && WiFi.status() != WL_CONNECTED) {
    unsigned long now = millis();
    if (now - lastWifiAttemptMs >= WIFI_RETRY_INTERVAL_MS) {
      lastWifiAttemptMs = now;
      connectToWifi();
    }
  }

  handleSerialInput();

  unsigned long now = millis();
  if (now - lastPrintMs >= PRINT_INTERVAL_MS) {
    lastPrintMs = now;
    printStatus(readSoilRaw());
  }
}
