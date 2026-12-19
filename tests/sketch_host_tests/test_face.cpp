#include "Arduino.h"
#include "Arduino_GFX_Library.h"
#include "../../Member_5_Facial_Expressions/Arko_Face/Arko_Face.ino"
#include <iostream>
static int fails = 0;
#define CHECK(c) do { if(!(c)) { ++fails; std::cerr << "FAIL line " << __LINE__ << ": " #c "\n"; } } while(0)
static void run(int ms) { for (int t = 0; t < ms; t += 5) { g_millis += 5; loop(); } }
static std::string say(const std::string& cmd) { Serial.out.clear(); Serial.feed(cmd + "\n"); run(10); return Serial.out; }
int main() {
  setup();
  for (const char* n : {"NORMAL","HAPPY","SAD","ANGRY","SURPRISED","BLINK","LISTENING","SLEEP"})
    CHECK(say(std::string("FACE:") + n) == "OK\n");
  CHECK(say("face:happy") == "OK\n"); CHECK(face == F_HAPPY);
  CHECK(say("FACE:SAD") == "OK\n"); CHECK(face == F_SAD);
  CHECK(say("FACE:BANANA") == "ERROR unknown face\n");
  CHECK(say("HAPPY:FACE") == "ERROR unknown command\n");
  CHECK(say("PING") == "OK\n");
  CHECK(say("FACE:SLEEP") == "OK\n"); CHECK(face == F_SLEEP);
  CHECK(say("FACE:BLINK") == "OK\n"); CHECK(face == F_SLEEP);   // blink never replaces the face
  // blink keeps the current face and returns
  say("FACE:NORMAL"); say("FACE:BLINK"); run(400); CHECK(face == F_NORMAL && !blinkActive);
  // screen only redraws when something changes
  int before = gfx->calls; run(100); CHECK(gfx->calls == before);
  CHECK(say(std::string(100,'X')) == "ERROR line too long\n");
  if (!fails) std::cout << "face: all checks passed\n";
  return fails ? 1 : 0;
}
