#pragma once
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <string>
#define HIGH 1
#define LOW 0
#define OUTPUT 1
inline uint32_t g_millis = 0;
inline uint32_t millis() { return g_millis; }
inline void delay(uint32_t ms) { g_millis += ms; }
inline void pinMode(int, int) {}
inline void digitalWrite(int, int) {}
inline void randomSeed(uint32_t) {}
inline uint32_t esp_random() { return 1; }
inline long random(long a, long b) { return a + (b - a) / 2; }
struct FakeSerial {
  std::deque<char> in; std::string out;
  void begin(int) {}
  void setRxBufferSize(int) {}
  int available() { return (int)in.size(); }
  int read() { char c = in.front(); in.pop_front(); return c; }
  void println(const char* s) { out += s; out += "\n"; }
  void feed(const std::string& s) { for (char c : s) in.push_back(c); }
};
inline FakeSerial Serial;
