const int ADC_PINS[] = {32, 33, 34, 35, 36, 39};
const int PIN_COUNT = sizeof(ADC_PINS) / sizeof(ADC_PINS[0]);
const int SAMPLE_COUNT = 16;

int readAverage(int pin) {
  long total = 0;
  for (int i = 0; i < SAMPLE_COUNT; i++) {
    total += analogRead(pin);
    delay(4);
  }
  return total / SAMPLE_COUNT;
}

void setup() {
  Serial.begin(115200);
  delay(1000);

  analogReadResolution(12);
  for (int i = 0; i < PIN_COUNT; i++) {
    analogSetPinAttenuation(ADC_PINS[i], ADC_11db);
  }

  Serial.println("ESP32 ADC scan");
  Serial.println("Connect sensor AOUT to one of GPIO32, 33, 34, 35, 36, 39.");
}

void loop() {
  for (int i = 0; i < PIN_COUNT; i++) {
    int pin = ADC_PINS[i];
    Serial.print("GPIO");
    Serial.print(pin);
    Serial.print("=");
    Serial.print(readAverage(pin));
    Serial.print(i == PIN_COUNT - 1 ? "\n" : "  ");
  }

  delay(1000);
}
