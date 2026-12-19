#pragma once
#include "Wire.h"
#include <vector>
struct Adafruit_PWMServoDriver {
  uint16_t last[16] = {0};
  std::vector<std::pair<int,int>> history;   // (channel, ticks)
  Adafruit_PWMServoDriver(uint8_t, TwoWire&) {}
  void begin() {}
  void setOscillatorFrequency(uint32_t) {}
  void setPWMFreq(float) {}
  void setPWM(uint8_t ch, uint16_t, uint16_t off) { last[ch] = off; history.push_back({ch, off}); }
};
