#include <Wire.h> 
#include <iarduino_I2C_connect.h>
#include <iarduino_HC_SR04_tmr.h>


const uint8_t device_address = 0x62;
uint8_t device_register[10] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0};
bool device_register_mask[10] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0}; // все регистры read-only: мастер ничего не пишет

/**
 * 0x0 - water level 1 (pop), filtered, мм
 * 0x1 - water level 2 (pek), filtered, мм
 * 0x8 - sensor 1: last raw measurement (read-only)
 * 0x9 - sensor 2: last raw measurement (read-only)
 */


uint8_t pinTrig1 = 3;// зеленый
uint8_t pinEcho1 = 2;
uint8_t pinTrig2 = 5;
uint8_t pinEcho2 = 4;

const uint16_t poll_time = 50;      // период опроса, мс: каждый датчик меряет раз в poll_time
const uint16_t MIN_VALID_MM = 20;   // FIX: сырые значения ниже этого — промах/блик, не учитываем
const uint16_t MAX_VALID_MM = 300;  // сырые значения выше этого — промах (библиотека отдаёт 4000)
const uint8_t  WIN = 5;             // FIX: окно фильтра 5 замеров = 5 x 50 мс = 250 мс (WIN нечётный, >= 3)
const uint8_t  BAND = 12;           // полоса выбросов вокруг медианы, мм (квант таймера ~8.6 мм)

// Фильтр: окно из WIN последних образцов.
// Медиана окна устойчива, пока аномальных значений меньше половины;
// среднее берём по образцам в пределах ±BAND от медианы (режет спайки,
// но сохраняет суб-квантовое сглаживание). Лёгкий IIR гасит остаточную «качку».
struct WaterFilter {
  uint16_t buf[WIN];
  uint8_t n = 0;
  uint8_t pos = 0;
  bool valid = false;
  uint16_t out = 0;

  void push(uint16_t v) {
    // FIX: отсекаем и промахи сверху, и мусор снизу
    if (v < MIN_VALID_MM || v > MAX_VALID_MM) return;

    if (n < WIN) {
      buf[n] = v;
      n++;
      if (n < WIN) return;
    } else {
      buf[pos] = v;
      pos = (pos + 1) % WIN;
    }
    // insertion sort копии окна
    uint16_t a[WIN];
    for (uint8_t i = 0; i < WIN; i++) a[i] = buf[i];
    for (uint8_t i = 1; i < WIN; i++) {
      uint16_t key = a[i];
      uint8_t j = i;
      while (j > 0 && a[j - 1] > key) { a[j] = a[j - 1]; j--; }
      a[j] = key;
    }
    int16_t med = a[WIN / 2];
    long sum = 0;
    uint8_t cnt = 0;
    for (uint8_t i = 0; i < WIN; i++)
      if (abs((int16_t)a[i] - med) <= BAND) { sum += a[i]; cnt++; }
    uint16_t target = (uint16_t)(sum / cnt);

    if (!valid) { out = target; valid = true; }
    // FIX: IIR alpha≈0.33 — чуть мягче, чем 0.5
    else out = (uint16_t)(((uint32_t)out * 2 + target) / 3);

    if (out > 255) out = 255; // регистр — 1 байт
  }
};


iarduino_I2C_connect I2C_device;
iarduino_HC_SR04_tmr water_level_sensor1(pinTrig1, pinEcho1);
iarduino_HC_SR04_tmr water_level_sensor2(pinTrig2, pinEcho2);

WaterFilter filter1, filter2;
uint16_t lastRaw1 = 65535;
uint16_t lastRaw2 = 65535;

void setup() {
  // инициируем подключение к шине I2C в качестве ведомого (slave) устройства, с указанием своего адреса на шине.
  Wire.begin(device_address); 
  I2C_device.begin(device_register);
  I2C_device.writeMask(device_register_mask);
  water_level_sensor1.averaging = 0; // усредняем сами в фильтре, одинаково для обоих датчиков
  water_level_sensor2.averaging = 0;
  water_level_sensor1.begin(poll_time);
  water_level_sensor2.begin(poll_time);
}


void loop() {
  // Чередование: датчики стреляют по очереди, чтобы не ловить эхо друг друга.
  // Полный цикл = poll_time, слот каждого = poll_time/2 => 1 замер/датчик за poll_time.
  bool s1 = millis() % poll_time < poll_time / 2;

  water_level_sensor1.work(s1);
  water_level_sensor2.work(!s1);

  if (s1) {
    uint16_t raw = (uint16_t)water_level_sensor1.distance();
    lastRaw1 = raw;
    filter1.push(raw);   // FIX: пушим каждый цикл, push() сам отбросит промах
  } else {
    uint16_t raw = (uint16_t)water_level_sensor2.distance();
    lastRaw2 = raw;
    filter2.push(raw);
  }

  if (filter1.valid) device_register[0] = (uint8_t)filter1.out;
  if (filter2.valid) device_register[1] = (uint8_t)filter2.out;
  if (lastRaw1 != 65535) device_register[8] = lastRaw1 > 255 ? 255 : (uint8_t)lastRaw1;
  if (lastRaw2 != 65535) device_register[9] = lastRaw2 > 255 ? 255 : (uint8_t)lastRaw2;
}
