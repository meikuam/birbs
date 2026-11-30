#include <Wire.h> 
#include <iarduino_I2C_connect.h>
#include <iarduino_HC_SR04_tmr.h>


const uint8_t device_address = 0x62;
uint8_t device_register[10] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0};
bool device_register_mask[10] = {0, 0, 0, 0, 1, 1, 1, 1, 1, 1}; // master can write if values 1

/**
 * 0x0 - water level 1 (pop), мм, 0-255
 * 0x1 - water level 2 (pek), мм, 0-255
 */


uint8_t pinTrig1 = 3;// зеленый
uint8_t pinEcho1 = 2;
uint8_t pinTrig2 = 5;
uint8_t pinEcho2 = 4;

const uint16_t poll_time = 50; // период опроса датчика, мс (минимум, который разрешает библиотека)
const uint16_t MAX_VALID_MM = 300; // сырые значения выше этого = промах/отражение, не учитываем

// Фильтр: окно из 5 последних образцов.
// Результат = среднее из образцов в пределах ±25 мм от медианы окна.
// Медиана режет выбросы (промахи эха), среднее сглаживает квантование таймера (~8.6 мм/тикс)
// и даёт устойчивое значение между пороговыми точками.
struct WaterFilter {
  uint16_t buf[5];
  uint8_t n = 0;
  uint8_t pos = 0;
  bool valid = false;
  uint16_t out = 0;

  void push(uint16_t v) {
    if (v > MAX_VALID_MM) return; // промах (библиотека отдаёт 4000) - не трогать результат
    if (n < 5) {
      buf[n] = v;
      n++;
      if (n < 5) return;
    } else {
      buf[pos] = v;
      pos = (pos + 1) % 5;
    }
    uint16_t a[5] = {buf[0], buf[1], buf[2], buf[3], buf[4]};
    for (uint8_t i = 0; i < 4; i++)
      for (uint8_t j = 0; j < 4 - i; j++)
        if (a[j] > a[j + 1]) { uint16_t t = a[j]; a[j] = a[j + 1]; a[j + 1] = t; }
    int16_t med = a[2];
    long sum = 0;
    uint8_t cnt = 0;
    for (uint8_t i = 0; i < 5; i++)
      if (abs(a[i] - med) <= 25) { sum += a[i]; cnt++; }
    out = (uint16_t)(sum / cnt);
    if (out > 255) out = 255; // регистрация 1 байт, не даём обрезке выглядеть как валидный уровень
    valid = true;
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
  // Слот 25 мс + период 50 мс = 20 замеров/с на датчик (вместо 10 при слотах 50/50 и периоде 100).
  bool s1 = millis() % 50 < 25;

  water_level_sensor1.work(s1);
  water_level_sensor2.work(!s1);

  if (s1) {
    uint16_t raw = (uint16_t)water_level_sensor1.distance();
    if (raw != lastRaw1) { // новый замер (значение меняется только при получении эха)
      lastRaw1 = raw;
      filter1.push(raw);
    }
  } else {
    uint16_t raw = (uint16_t)water_level_sensor2.distance();
    if (raw != lastRaw2) {
      lastRaw2 = raw;
      filter2.push(raw);
    }
  }

  // в регистр пишем только валидный отфильтрованный уровень; до момента, пока окно не заполнится,
  // значение не трогаем (лучше старое, чем мусор 4000 -> 192)
  if (filter1.valid) device_register[0] = filter1.out;
  if (filter2.valid) device_register[1] = filter2.out;
}
