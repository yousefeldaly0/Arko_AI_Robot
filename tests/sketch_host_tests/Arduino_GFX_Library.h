#pragma once
#include "Arduino.h"
#define GFX_NOT_DEFINED -1
struct Arduino_DataBus {};
struct Arduino_ESP32SPI : Arduino_DataBus { Arduino_ESP32SPI(int,int,int,int,int,int) {} };
#define HSPI 2
struct Arduino_GFX {
  int calls = 0; int lastColorsSeen = 0;
  virtual ~Arduino_GFX() {}
  void begin() {} void fillScreen(uint16_t) { calls++; }
  void fillRect(int,int,int,int,uint16_t) { calls++; }
  void fillRoundRect(int,int,int,int,int,uint16_t) { calls++; }
  void drawLine(int,int,int,int,uint16_t) { calls++; }
  void fillCircle(int,int,int,uint16_t) { calls++; }
  void drawCircle(int,int,int,uint16_t) { calls++; }
  void fillTriangle(int,int,int,int,int,int,uint16_t) { calls++; }
  void setTextColor(uint16_t) {} void setTextSize(int) {} void setCursor(int,int) {} void print(const char*) { calls++; }
};
struct Arduino_ILI9341 : Arduino_GFX { Arduino_ILI9341(Arduino_DataBus*, int, int) {} };
struct Arduino_ST7789 : Arduino_GFX { Arduino_ST7789(Arduino_DataBus*, int, int) {} };
