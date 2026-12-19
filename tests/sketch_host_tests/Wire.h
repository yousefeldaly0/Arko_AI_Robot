#pragma once
#include "Arduino.h"
struct TwoWire {
  int endResult = 0;
  void begin(int, int) {}
  void beginTransmission(int) {}
  int endTransmission() { return endResult; }
};
inline TwoWire Wire;
