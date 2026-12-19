#include "Arduino.h"
#include "Wire.h"
#include "Adafruit_PWMServoDriver.h"
#include "../../Member_6_Movement_Control/Arko_Movement/Arko_Movement.ino"
#include <cassert>
#include <iostream>
#include <algorithm>
#include <vector>
static int fails = 0;
#define CHECK(c) do { if(!(c)) { ++fails; std::cerr << "FAIL line " << __LINE__ << ": " #c "\n"; } } while(0)
static void run(int ms) { for (int t = 0; t < ms; t += 5) { g_millis += 5; loop(); } }
static std::string say(const std::string& cmd) { Serial.out.clear(); Serial.feed(cmd + "\n"); run(10); return Serial.out; }
int main() {
  setup();
  CHECK(pcaOk);
  CHECK(say("PING") == "OK\n");
  CHECK(say("MOVE:DANCE") == "ERROR unknown move\n");
  CHECK(say("HAPPY:FACE") == "ERROR unknown command\n");
  CHECK(say("move:wave ") == "OK\n");          // case/space tolerant
  // monitor every joint during the whole wave: arms stay in limits & speed-limited, head stays STOPPED
  std::vector<float> prev(NJ); for (int j=0;j<NJ;j++) prev[j]=cur[j];
  bool leftLimits=false, tooFast=false, headMoved=false; float minL=999, minR=999;
  for (int t = 0; t < 8000; t += 5) { g_millis += 5; loop();
    for (int j=0;j<NJ;j++){
      if(cur[j]<JOINTS[j].minA-0.01f||cur[j]>JOINTS[j].maxA+0.01f) leftLimits=true;
      if(!JOINTS[j].continuous && fabsf(cur[j]-prev[j])>MAX_STEP_DEG+0.01f) tooFast=true;
      if(JOINTS[j].continuous && cur[j]!=CONT_STOP) headMoved=true;
      prev[j]=cur[j];
    }
    minL=std::min(minL,cur[J_LARM]); minR=std::min(minR,cur[J_RARM]); }
  CHECK(!leftLimits); CHECK(!tooFast); CHECK(!headMoved);
  CHECK(minL < 80 && minR < 80);                 // both arms really went up
  for (int j=0;j<NJ;j++) CHECK(fabsf(cur[j]-JOINTS[j].neutral) < 0.6f);   // back to neutral/STOP
  CHECK(seq == nullptr);

  // right hand only: right arm lifts, left arm and head stay completely still
  CHECK(say("MOVE:RIGHT_HAND") == "OK\n");
  minL = 999; minR = 999; headMoved = false;
  for (int t = 0; t < 4000; t += 5) { g_millis += 5; loop();
    if (cur[J_PAN] != CONT_STOP || cur[J_TILT] != CONT_STOP) headMoved = true;
    minL = std::min(minL, cur[J_LARM]); minR = std::min(minR, cur[J_RARM]); }
  CHECK(!headMoved && minR < 80 && fabsf(minL - L_N) < 0.6f && seq == nullptr);

  // left hand only: left arm lifts, right arm and head stay completely still
  CHECK(say("MOVE:LEFT_HAND") == "OK\n");
  minL = 999; minR = 999; headMoved = false;
  for (int t = 0; t < 4000; t += 5) { g_millis += 5; loop();
    if (cur[J_PAN] != CONT_STOP || cur[J_TILT] != CONT_STOP) headMoved = true;
    minL = std::min(minL, cur[J_LARM]); minR = std::min(minR, cur[J_RARM]); }
  CHECK(!headMoved && minL < 80 && fabsf(minR - R_N) < 0.6f && seq == nullptr);

  // look left: spins briefly, brakes at 380, stops while holding, spins back, brakes, ends STOPPED
  CHECK(say("MOVE:LOOK_LEFT") == "OK\n");
  CHECK(cur[J_PAN] == PAN_SPEED_LEFT);
  run(PAN_TURN_MS + BRAKE_MS + 50);
  CHECK(cur[J_PAN] == CONT_STOP);                // stopped during hold!
  run(PAN_RIGHT_MS + BRAKE_MS + 1000);
  CHECK(cur[J_PAN] == CONT_STOP && seq == nullptr);

  // preempt: new command during a motion ends cleanly STOPPED
  say("MOVE:WAVE"); run(300); CHECK(say("MOVE:LOOK_RIGHT") == "OK\n"); run(PAN_LEFT_MS + PAN_RIGHT_MS + 2 * BRAKE_MS + 1000);
  CHECK(cur[J_PAN] == CONT_STOP && cur[J_TILT] == CONT_STOP && seq == nullptr);

  // sleep / wake: brief timed tilt + brake then STOP (never spins forever!)
  CHECK(say("MOVE:HEAD_UP") == "OK\n");
  CHECK(cur[J_TILT] == TILT_SPEED_UP);
  run(HEAD_UP_MS + BRAKE_MS + 100);
  CHECK(cur[J_TILT] == CONT_STOP && seq == nullptr);
  CHECK(say("MOVE:SLEEP") == "OK\n");
  run(TILT_NOD_MS + BRAKE_MS + 500);
  CHECK(cur[J_TILT] == CONT_STOP && asleep);     // stopped while asleep!
  CHECK(say("MOVE:WAVE") == "ERROR asleep\n");
  CHECK(say("MOVE:IDLE") == "OK\n"); run(500); CHECK(cur[J_TILT] == CONT_STOP && asleep);
  CHECK(say("MOVE:WAKE") == "OK\n");
  run(TILT_NOD_MS + BRAKE_MS + 500);
  CHECK(cur[J_TILT] == CONT_STOP && !asleep);
  CHECK(say("MOVE:WAVE") == "OK\n");

  // emergency STOP command
  say("MOVE:LOOK_LEFT");
  CHECK(say("STOP") == "OK\n");
  CHECK(cur[J_PAN] == CONT_STOP && seq == nullptr);

  // safety watchdog: even if forced spinning manually, stops after MAX_CONT_RUN_MS
  cur[J_PAN] = PAN_SPEED_LEFT; contStartMs[J_PAN] = millis();
  run(MAX_CONT_RUN_MS + 50);
  CHECK(cur[J_PAN] == CONT_STOP);

  // overlong line & clamping
  CHECK(say(std::string(100, 'A')) == "ERROR line too long\n");
  tgt[J_PAN] = clampJoint(J_PAN, 500); CHECK(tgt[J_PAN] == JOINTS[J_PAN].maxA);

  // missing driver
  Wire.endResult = 5; setup(); CHECK(!pcaOk); CHECK(say("MOVE:WAVE") == "ERROR PCA9685 not found\n");
  if (!fails) std::cout << "movement: all checks passed\n";
  return fails ? 1 : 0;
}
