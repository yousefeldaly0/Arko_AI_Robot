/*
  Arko - Member 6 - Movement board
  Board : ESP32-S3 + PCA9685 16-channel servo driver      Core: ESP32 Arduino 2.0.17
  Lib   : "Adafruit PWM Servo Driver Library"

  Protocol (USB serial 460800 OR WiFi TCP port 8882, one line per command, '\n' at the end):
      MOVE:WAVE | RIGHT_HAND | LEFT_HAND | LOOK_LEFT | LOOK_RIGHT | HEAD_UP | SLEEP | WAKE | IDLE
      CENTER    (returns head & arms to tracked center; works after head starts centered or ZERO)
      ZERO      (marks the head's current physical position as the new center)
      NUDGE:R | L | U | D  (tiny 60ms adjustment)
      MIC:TEST  (reads 0.5s from INMP441 and prints rms/peak level)
      MIC:START (streams framed 16 kHz 16-bit mono PCM until laptop sends 'S')
      STOP      (emergency stop: immediately cuts all 16 channels FULL_OFF)
      PING
  Reply: "OK" (command accepted, motion starts) or "ERROR <reason>".

  Servo channels (verified with TEST:0..3):
    Ch 0 : Left Arm   - Standard 180° positional SG90    -> smooth angle ramping
    Ch 1 : Right Arm  - Standard 180° positional SG90    -> smooth angle ramping
    Ch 2 : Head Pan   - MG995 Continuous Rotation (360°) -> timed pulse + FULL_OFF (4096)
    Ch 3 : Head Tilt  - MG995 Continuous Rotation (360°) -> timed pulse + FULL_OFF (4096)

  INMP441 I2S Microphone pins (ESP32-S3, Core 3.x ESP_I2S.h):
    VDD -> 3.3V, GND -> GND, L/R -> GND (Left channel)
    SCK -> GPIO 4, WS -> GPIO 5, SD -> GPIO 6

  !!! CALIBRATE WITH THE HEAD DETACHED FIRST !!!
  1. Power up and check that Ch 0 & Ch 1 are completely STILL at rest.
     If one creeps slowly, tweak PAN_STOP_US / TILT_STOP_US by ±10..30 until it stops dead.
  2. Test MOVE:LOOK_LEFT and MOVE:SLEEP with no head attached first, then tune
     PAN_TURN_MS, TILT_NOD_MS, and the gentle speeds (PAN_SPEED_* / TILT_SPEED_*)
     so it turns only ~30-40° and never twists cables.
  3. Built-in safety watchdog: continuous servos auto-STOP after MAX_CONT_RUN_MS (500 ms).
  4. Power: MG995 servos need a dedicated 5-6 V supply (3 A+) into PCA9685 V+ with shared GND.
*/
#include <Wire.h>
#include <Adafruit_PWMServoDriver.h>
#ifdef ESP32
#include <ESP_I2S.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESPmDNS.h>

// ======================= WIFI SETTINGS =======================
const char* WIFI_SSID   = "Yehia";
const char* WIFI_PASS   = "12345678910";
const uint16_t TCP_PORT = 8882;
const uint16_t UDP_DISC_PORT = 8880;
WiFiServer tcpServer(TCP_PORT);
WiFiClient tcpClient;
WiFiUDP    discUdp;
uint32_t   lastBeaconMs = 0;
uint32_t   lastWifiRetryMs = 0;
bool       mdnsStarted = false;
Stream*    activeIO = &Serial;
#define IO (*activeIO)
#else
#define IO Serial
#endif

struct LineState {
  char buf[48];
  uint8_t len = 0;
  bool overflow = false;
};

// ---------------------------------------------------------------- hardware settings
#define I2C_SDA 8          // PCA9685 I2C
#define I2C_SCL 9
#define PCA_ADDR 0x40

#define MIC_I2S_SCK 4      // INMP441 SCK (BCLK)
#define MIC_I2S_WS  5      // INMP441 WS  (LRCLK)
#define MIC_I2S_SD  6      // INMP441 SD  (DOUT -> ESP32 DIN)
#define MIC_SAMPLE_RATE 16000
const float SERVO_US_MIN = 600;    // pulse at 0 degrees
const float SERVO_US_MAX = 2400;   // pulse at 180 degrees (center = 1500 us at 90°)
const float MAX_STEP_DEG = 1.5f;   // speed limit for positional arm servos (100 deg/s)

// ---------------------------------------------------------------- continuous-servo tuning (Ch 2 & Ch 3)
// Exact calibrated MG995 ticks on this robot's PCA9685 (50 Hz, default 25 MHz oscillator):
//   Neutral brake = 380 ticks (held 120 ms to stop momentum cleanly, then FULL_OFF 4096)
//   Pan  (Ch 2): LEFT = 380 + 35 = 415 ticks, RIGHT = 380 - 35 = 345 ticks, duration = 1500 ms
//   Tilt (Ch 3): UP   = 380 + 40 = 420 ticks, DOWN  = 380 - 40 = 340 ticks, duration = 450 ms
constexpr uint16_t PAN_NEUTRAL_TICKS  = 380;
constexpr int      PAN_DELTA_TICKS    = 35;
constexpr uint16_t TILT_NEUTRAL_TICKS = 380;
constexpr int      TILT_DELTA_TICKS   = 40;
constexpr uint16_t BRAKE_MS           = 120;  // active neutral brake before FULL_OFF

constexpr float CONT_STOP       = 90.0f;  // -> FULL_OFF (4096)
constexpr float CONT_BRAKE      = 90.5f;  // -> active brake at 380 ticks
constexpr float PAN_SPEED_LEFT  = 120.0f; // -> 380 + 35 = 415 ticks (LEFT)
constexpr float PAN_SPEED_RIGHT = 60.0f;  // -> 380 - 35 = 345 ticks (RIGHT)
constexpr float TILT_SPEED_UP   = 120.0f; // -> 380 + 40 = 420 ticks (UP)
constexpr float TILT_SPEED_DOWN = 60.0f;  // -> 380 - 40 = 340 ticks (DOWN)

constexpr uint16_t PAN_LEFT_MS    = 1250; // trimmed a little so LOOK_RIGHT return stops right at center
constexpr uint16_t PAN_RIGHT_MS   = 1700; // added a little so LOOK_LEFT return reaches all the way to center
constexpr uint16_t TILT_DOWN_MS   = 450;  // smooth sleep tilt down (strong enough to overcome deadband + head weight)
constexpr uint16_t TILT_UP_MS     = 450;  // smooth wake tilt back up (matches down!)
constexpr uint16_t HEAD_UP_MS     = 280;  // tilt head up and hold there (does NOT return to center)
constexpr uint16_t PAN_TURN_MS    = PAN_LEFT_MS;  // alias for host test
constexpr uint16_t TILT_NOD_MS    = TILT_DOWN_MS; // alias for host test
constexpr uint16_t MAX_CONT_RUN_MS = 1900; // hard safety cutoff safely above PAN_RIGHT_MS (1700 ms)

// ---------------------------------------------------------------- joints and safe limits
enum { J_PAN = 0, J_TILT = 1, J_RARM = 2, J_LARM = 3, NJ = 4 };

// neutral (rest) values: 90° = FULL_OFF for continuous head; higher angle = arms down (verified by TEST:0/1)
constexpr float PAN_N = CONT_STOP, TILT_N = CONT_STOP, R_N = 140, L_N = 125;

struct Joint { uint8_t channel; float minA, maxA, neutral; bool continuous; uint16_t neutralTicks; };
Joint JOINTS[NJ] = {
  {2,  30, 150, PAN_N,  true,  PAN_NEUTRAL_TICKS},   // Ch 2: head pan  (MG995 continuous)
  {3,  30, 150, TILT_N, true,  TILT_NEUTRAL_TICKS},  // Ch 3: head tilt (MG995 continuous)
  {1,  30, 170, R_N,    false, 307},                 // Ch 1: right arm (SG90 positional, higher = down)
  {0,  30, 170, L_N,    false, 307},                 // Ch 0: left arm  (SG90 positional, higher = down)
};

// arm poses (clamped inside [minA, maxA]; lower angle = arm raised)
constexpr float R_UP = 65,  R_SWING = 85;
constexpr float L_UP = 55,  L_SWING = 75;

// ---------------------------------------------------------------- motion sequences
constexpr float K = -1000;                        // "keep current target" (for arms; continuous joints default to STOP)
struct Step { float a[NJ]; uint16_t holdMs; };    // a[] = pan, tilt, right arm, left arm

const Step SEQ_NEUTRAL[] = { {{CONT_STOP, CONT_STOP, R_N, L_N}, 0} };

const Step SEQ_WAVE[] = {
  {{CONT_STOP, CONT_STOP, R_UP,    L_UP},    250},
  {{CONT_STOP, CONT_STOP, R_SWING, L_SWING}, 200},
  {{CONT_STOP, CONT_STOP, R_UP,    L_UP},    200},
  {{CONT_STOP, CONT_STOP, R_SWING, L_SWING}, 200},
  {{CONT_STOP, CONT_STOP, R_UP,    L_UP},    200},
  {{CONT_STOP, CONT_STOP, R_N,     L_N},     0},
};

const Step SEQ_RIGHT_HAND[] = {
  {{CONT_STOP, CONT_STOP, R_UP,    L_N}, 350},
  {{CONT_STOP, CONT_STOP, R_SWING, L_N}, 220},
  {{CONT_STOP, CONT_STOP, R_UP,    L_N}, 350},
  {{CONT_STOP, CONT_STOP, R_N,     L_N}, 0},
};

const Step SEQ_LEFT_HAND[] = {
  {{CONT_STOP, CONT_STOP, R_N, L_UP},    350},
  {{CONT_STOP, CONT_STOP, R_N, L_SWING}, 220},
  {{CONT_STOP, CONT_STOP, R_N, L_UP},    350},
  {{CONT_STOP, CONT_STOP, R_N, L_N},     0},
};

const Step SEQ_LOOK_LEFT[] = {
  {{PAN_SPEED_LEFT,  CONT_STOP, K, K}, PAN_LEFT_MS},   // smooth turn left (415 ticks)
  {{CONT_BRAKE,      CONT_STOP, K, K}, BRAKE_MS},      // active brake at 380 ticks
  {{CONT_STOP,       CONT_STOP, K, K}, 450},           // FULL_OFF hold looking left
  {{PAN_SPEED_RIGHT, CONT_STOP, K, K}, PAN_RIGHT_MS},  // smooth return right (345 ticks)
  {{CONT_BRAKE,      CONT_STOP, K, K}, BRAKE_MS},      // active brake at 380 ticks
  {{CONT_STOP,       CONT_STOP, K, K}, 0},             // FULL_OFF STOP
};

const Step SEQ_LOOK_RIGHT[] = {
  {{PAN_SPEED_RIGHT, CONT_STOP, K, K}, PAN_RIGHT_MS},  // smooth turn right (345 ticks)
  {{CONT_BRAKE,      CONT_STOP, K, K}, BRAKE_MS},      // active brake at 380 ticks
  {{CONT_STOP,       CONT_STOP, K, K}, 450},           // FULL_OFF hold looking right
  {{PAN_SPEED_LEFT,  CONT_STOP, K, K}, PAN_LEFT_MS},   // smooth return left (415 ticks)
  {{CONT_BRAKE,      CONT_STOP, K, K}, BRAKE_MS},      // active brake at 380 ticks
  {{CONT_STOP,       CONT_STOP, K, K}, 0},             // FULL_OFF STOP
};

const Step SEQ_SLEEP[] = {
  {{CONT_STOP, TILT_SPEED_DOWN, K,   K},   TILT_DOWN_MS}, // smooth tilt down (363 ticks)
  {{CONT_STOP, CONT_BRAKE,      K,   K},   BRAKE_MS},     // active brake at 380 ticks
  {{CONT_STOP, CONT_STOP,       R_N, L_N}, 0},            // FULL_OFF STOP + arms neutral
};

const Step SEQ_WAKE[] = {
  {{CONT_STOP, TILT_SPEED_UP, K,   K},   TILT_UP_MS},     // smooth tilt back up (420 ticks)
  {{CONT_STOP, CONT_BRAKE,    K,   K},   BRAKE_MS},       // active brake at 380 ticks
  {{CONT_STOP, CONT_STOP,     R_N, L_N}, 0},              // FULL_OFF STOP + arms neutral
};

const Step SEQ_HEAD_UP[] = {
  {{CONT_STOP, TILT_SPEED_UP, K, K}, HEAD_UP_MS},         // tilt head up (420 ticks)
  {{CONT_STOP, CONT_BRAKE,    K, K}, BRAKE_MS},           // active brake at 380 ticks
  {{CONT_STOP, CONT_STOP,     K, K}, 0},                  // FULL_OFF STOP — stays tilted up!
};

#define COUNT(x) ((uint8_t)(sizeof(x) / sizeof((x)[0])))

// ---------------------------------------------------------------- state
Adafruit_PWMServoDriver pwm(PCA_ADDR, Wire);
bool pcaOk = false;
bool asleep = false;
float cur[NJ], tgt[NJ];
uint32_t contStartMs[NJ] = {0, 0, 0, 0};          // watchdog + dead-reckoning timer for continuous joints
float panPos = 0.0f;                              // tracked pan position: -1.0 = full left, +1.0 = full right, 0 = center
float tiltPos = 0.0f;                             // tracked tilt position: -1.0 = down, +1.0 = up, 0 = center
const Step* seq = nullptr;
uint8_t seqLen = 0, seqIdx = 0;
bool stepArrived = false;
uint32_t stepArrivedAt = 0, lastTick = 0;
bool armsDetached = true;                         // arms start FULL_OFF at boot; auto-detach 350ms after resting
uint32_t armsSettledAt = 0;

float clampJoint(int j, float a) {
  if (a < JOINTS[j].minA) return JOINTS[j].minA;
  if (a > JOINTS[j].maxA) return JOINTS[j].maxA;
  return a;
}

uint16_t usToTicks(float us) {
  if (us < 500.0f) us = 500.0f;
  if (us > 2500.0f) us = 2500.0f;
  return (uint16_t)(us * 4096.0f / 20000.0f);     // 50 Hz = 20000 us per 4096 ticks
}

uint16_t angleToTicks(int j, float a) {
  if (a < 0) a = 0;
  if (a > 180) a = 180;
  if (JOINTS[j].continuous) {
    if (a == CONT_BRAKE) return JOINTS[j].neutralTicks;
    int delta = (j == J_PAN) ? PAN_DELTA_TICKS : TILT_DELTA_TICKS;
    if (a > CONT_BRAKE) return (uint16_t)(JOINTS[j].neutralTicks + delta);  // LEFT (415) / UP (397)
    return (uint16_t)(JOINTS[j].neutralTicks - delta);                      // RIGHT (345) / DOWN (363)
  }
  float us = SERVO_US_MIN + (a / 180.0f) * (SERVO_US_MAX - SERVO_US_MIN);
  return usToTicks(us);
}

void writeJoint(int j) {
  if (JOINTS[j].continuous && cur[j] == CONT_STOP) {
    pwm.setPWM(JOINTS[j].channel, 0, 4096);  // PCA9685 FULL_OFF (bit 12) = true 0V LOW, zero creep!
    return;
  }
  if (!JOINTS[j].continuous) {
    armsDetached = false;
    armsSettledAt = 0;
  }
  pwm.setPWM(JOINTS[j].channel, 0, angleToTicks(j, cur[j]));
}

void recordContTravel(int j, uint32_t now) {
  if (!JOINTS[j].continuous || cur[j] == CONT_STOP || cur[j] == CONT_BRAKE || contStartMs[j] == 0) return;
  uint32_t dt = now - contStartMs[j];
  if (j == J_PAN) {
    if (cur[j] > CONT_BRAKE) panPos -= (float)dt / (float)PAN_LEFT_MS;
    else                     panPos += (float)dt / (float)PAN_RIGHT_MS;
  } else if (j == J_TILT) {
    if (cur[j] > CONT_BRAKE) tiltPos += (float)dt / (float)TILT_UP_MS;
    else                     tiltPos -= (float)dt / (float)TILT_DOWN_MS;
  }
}

void stopContinuousServos() {
  const uint32_t now = millis();
  for (int j = 0; j < NJ; j++) {
    if (JOINTS[j].continuous) {
      recordContTravel(j, now);
      cur[j] = tgt[j] = CONT_STOP;
      contStartMs[j] = 0;
      if (pcaOk) writeJoint(j);
    }
  }
}

bool atTarget() {
  for (int j = 0; j < NJ; j++) {
    if (JOINTS[j].continuous) continue;  // continuous joints are driven immediately + timed by holdMs
    float d = tgt[j] - cur[j];
    if (d > 0.5f || d < -0.5f) return false;
  }
  return true;
}

void applyStep(uint8_t i) {
  const uint32_t now = millis();
  bool contActive = false;
  for (int j = 0; j < NJ; j++) {
    if (JOINTS[j].continuous) recordContTravel(j, now);
    if (seq[i].a[j] != K) {
      tgt[j] = clampJoint(j, seq[i].a[j]);
    } else if (JOINTS[j].continuous) {
      tgt[j] = CONT_STOP;  // never leave a continuous servo spinning across a K step
    }
    if (JOINTS[j].continuous) {
      cur[j] = tgt[j];
      contStartMs[j] = (cur[j] != CONT_STOP && cur[j] != CONT_BRAKE) ? now : 0;
      if (cur[j] != CONT_STOP) contActive = true;
      if (pcaOk) writeJoint(j);
    }
  }
  // Start holdMs timer immediately for any continuous head turn/brake so arms can never stretch its duration
  if (contActive || atTarget()) {
    stepArrived = true;
    stepArrivedAt = now;
  } else {
    stepArrived = false;
  }
}

void startSequence(const Step* s, uint8_t n) {
  stopContinuousServos();  // always stop head cleanly before starting a new sequence
  seq = s; seqLen = n; seqIdx = 0;
  applyStep(0);
}

void updateMotion() {
  const uint32_t now = millis();

  // Safety watchdog: never allow a continuous servo to spin longer than MAX_CONT_RUN_MS
  for (int j = 0; j < NJ; j++) {
    if (JOINTS[j].continuous && cur[j] != CONT_STOP && contStartMs[j] != 0 &&
        (now - contStartMs[j]) >= MAX_CONT_RUN_MS) {
      recordContTravel(j, now);
      cur[j] = tgt[j] = CONT_STOP;
      contStartMs[j] = 0;
      writeJoint(j);
    }
  }

  // Smooth, speed-limited movement for positional arms (every 15 ms)
  if (now - lastTick >= 15) {
    lastTick = now;
    for (int j = 0; j < NJ; j++) {
      if (JOINTS[j].continuous) continue;
      float d = tgt[j] - cur[j];
      if (d > MAX_STEP_DEG) d = MAX_STEP_DEG;
      if (d < -MAX_STEP_DEG) d = -MAX_STEP_DEG;
      if (d != 0) { cur[j] += d; writeJoint(j); }
    }
  }

  // Sequence runner runs at full 1ms precision so outward & return head pulses match identically!
  if (!seq) {
    // Auto-detach positional SG90 arm servos 350ms after they reach rest so they never buzz,
    // twitch on their own, or drain the battery while idle!
    if (!armsDetached && atTarget()) {
      if (armsSettledAt == 0) {
        armsSettledAt = now;
      } else if (now - armsSettledAt >= 350) {
        pwm.setPWM(JOINTS[J_RARM].channel, 0, 4096);
        pwm.setPWM(JOINTS[J_LARM].channel, 0, 4096);
        armsDetached = true;
        armsSettledAt = 0;
      }
    }
    return;
  }
  if (!stepArrived) {
    if (atTarget()) { stepArrived = true; stepArrivedAt = now; }
    return;
  }
  if (now - stepArrivedAt >= seq[seqIdx].holdMs) {
    if (++seqIdx >= seqLen) {
      stopContinuousServos();                     // guarantee head is stopped when sequence ends
      seq = nullptr;
      return;
    }
    applyStep(seqIdx);
  }
}

// ---------------------------------------------------------------- INMP441 I2S microphone (ESP32 Core 3.x)
#ifdef ESP32
I2SClass micI2S;
bool micOk = false;

void initMic() {
  micI2S.setPins(MIC_I2S_SCK, MIC_I2S_WS, -1, MIC_I2S_SD);
  micOk = micI2S.begin(I2S_MODE_STD, MIC_SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO);
  if (!micOk) Serial.println("WARN INMP441 I2S init failed - check GPIO 4/5/6 and 3.3V");
}

void readMicChunk(int16_t* out16, int count, float& dcState) {
  int32_t raw[256];
  int done = 0;
  while (done < count) {
    int want = (count - done) < 256 ? (count - done) : 256;
    size_t got = micI2S.readBytes((char*)raw, (size_t)want * sizeof(int32_t));
    int n = (int)(got / sizeof(int32_t));
    if (n <= 0) { delay(1); continue; }
    for (int i = 0; i < n; i++) {
      // INMP441 is 24-bit left-aligned in 32-bit word; >>14 gives clean +12 dB vocal gain into 16-bit
      float x = (float)(raw[i] >> 14);
      dcState = dcState * 0.995f + x * 0.005f;
      int32_t v = (int32_t)(x - dcState);
      if (v > 32767) v = 32767;
      if (v < -32768) v = -32768;
      out16[done++] = (int16_t)v;
    }
  }
}

void runMicTest() {
  if (!micOk) { IO.println("ERROR mic not initialized"); return; }
  int16_t buf[256];
  float dc = 0.0f;
  // Discard first 100 ms so DC filter settles
  for (int k = 0; k < 6; k++) readMicChunk(buf, 256, dc);
  double sumSq = 0.0;
  int peak = 0;
  const int blocks = 30;  // ~0.48 s
  for (int k = 0; k < blocks; k++) {
    readMicChunk(buf, 256, dc);
    for (int i = 0; i < 256; i++) {
      int a = buf[i] < 0 ? -buf[i] : buf[i];
      if (a > peak) peak = a;
      double f = (double)buf[i] / 32768.0;
      sumSq += f * f;
    }
  }
  float rms = sqrtf((float)(sumSq / (blocks * 256)));
  IO.print("MIC rms=");
  IO.print(rms, 4);
  IO.print(" peak=");
  IO.println(peak);
  IO.println("OK");
}

void streamMicToSerial() {
  if (!micOk) { IO.println("ERROR mic not initialized"); return; }
  IO.println("MIC_READY");
  IO.flush();

  uint8_t pkt[4 + 512];                  // single contiguous 516-byte packet (clean single TCP frame!)
  int16_t* buf = (int16_t*)(pkt + 4);
  const uint16_t byteLen = 512;          // 256 samples = 16 ms
  pkt[0] = 0xAA;
  pkt[1] = 0x55;
  pkt[2] = (uint8_t)(byteLen & 0xFF);
  pkt[3] = (uint8_t)(byteLen >> 8);

  float dc = 0.0f;
  // Brief settle (~64 ms) to remove startup DC pop
  for (int k = 0; k < 4; k++) readMicChunk(buf, 256, dc);

  const uint32_t startMs = millis();
  while (millis() - startMs < 25000UL) {  // hard 25s safety cap
    if (activeIO == &tcpClient && !tcpClient.connected()) break;
    if (IO.available() > 0) {
      bool stopReq = false;
      while (IO.available() > 0) {
        char c = (char)IO.read();
        if (c == 'S' || c == 's' || c == 'X' || c == 'x') stopReq = true;
      }
      if (stopReq) break;
    }
    readMicChunk(buf, 256, dc);
    if (IO.write(pkt, sizeof(pkt)) != sizeof(pkt)) break;
  }
  // Send zero-length EOF frame so Python knows binary stream ended cleanly
  if (activeIO != &tcpClient || tcpClient.connected()) {
    uint8_t eof[4] = {0xAA, 0x55, 0x00, 0x00};
    IO.write(eof, 4);
    IO.flush();
  }
}
#else
void initMic() {}
void runMicTest() { IO.println("OK"); }
void streamMicToSerial() { IO.println("MIC_READY"); }
#endif

// ---------------------------------------------------------------- command handling
void handleMove(const char* name) {
  if (!pcaOk) { IO.println("ERROR PCA9685 not found"); return; }

  if (strcmp(name, "WAKE") == 0) {
    const bool wasAsleep = asleep;
    asleep = false;
    if (wasAsleep) startSequence(SEQ_WAKE, COUNT(SEQ_WAKE));
    else startSequence(SEQ_NEUTRAL, COUNT(SEQ_NEUTRAL));
    IO.println("OK");
    return;
  }
  if (strcmp(name, "SLEEP") == 0) {
    const bool wasAsleep = asleep;
    asleep = true;
    if (!wasAsleep) startSequence(SEQ_SLEEP, COUNT(SEQ_SLEEP));
    else stopContinuousServos();
    IO.println("OK");
    return;
  }
  if (strcmp(name, "IDLE") == 0) {
    // Let any in-progress self-returning sequence (LOOK_LEFT/LOOK_RIGHT/WAVE) finish returning to center!
    if (!asleep && seq == nullptr) startSequence(SEQ_NEUTRAL, COUNT(SEQ_NEUTRAL));
    IO.println("OK");
    return;
  }
  const Step* s = nullptr; uint8_t n = 0;
  if (strcmp(name, "WAVE") == 0)            { s = SEQ_WAVE;       n = COUNT(SEQ_WAVE); }
  else if (strcmp(name, "RIGHT_HAND") == 0) { s = SEQ_RIGHT_HAND; n = COUNT(SEQ_RIGHT_HAND); }
  else if (strcmp(name, "LEFT_HAND") == 0)  { s = SEQ_LEFT_HAND;  n = COUNT(SEQ_LEFT_HAND); }
  else if (strcmp(name, "LOOK_LEFT") == 0)  { s = SEQ_LOOK_LEFT;  n = COUNT(SEQ_LOOK_LEFT); }
  else if (strcmp(name, "LOOK_RIGHT") == 0) { s = SEQ_LOOK_RIGHT; n = COUNT(SEQ_LOOK_RIGHT); }
  else if (strcmp(name, "HEAD_UP") == 0)    { s = SEQ_HEAD_UP;    n = COUNT(SEQ_HEAD_UP); }
  else { IO.println("ERROR unknown move"); return; }

  if (asleep) { IO.println("ERROR asleep"); return; }
  startSequence(s, n);
  IO.println("OK");
}

void handleLine(char* line) {
  while (*line == ' ') line++;
  for (char* p = line; *p; ++p) *p = (char)toupper((unsigned char)*p);
  int n = (int)strlen(line);
  while (n > 0 && line[n - 1] == ' ') line[--n] = 0;

  if (strcmp(line, "PING") == 0) { IO.println("OK"); return; }
  if (strcmp(line, "MIC:TEST") == 0) { runMicTest(); return; }
  if (strcmp(line, "MIC:START") == 0) {
    // Let any in-progress head/arm return sequence finish cleanly before starting mic capture
    // (guarantees full symmetric return AND keeps servo noise out of the INMP441!)
    uint32_t waitEnd = millis() + 4500UL;
    while (pcaOk && seq != nullptr && (int32_t)(waitEnd - millis()) > 0) {
      updateMotion();
      delay(1);
    }
    if (pcaOk) stopContinuousServos();
    streamMicToSerial();
    return;
  }
  if (strcmp(line, "STOP") == 0) {
    stopContinuousServos();
    if (pcaOk) for (int ch = 0; ch < 16; ch++) pwm.setPWM(ch, 0, 4096);  // ALL channels FULL_OFF
    seq = nullptr;
    IO.println("OK");
    return;
  }
  if (strncmp(line, "TEST:", 5) == 0) {
    if (!pcaOk) { IO.println("ERROR PCA9685 not found"); return; }
    int ch = atoi(line + 5);
    if (ch < 0 || ch > 15) { IO.println("ERROR bad channel"); return; }
    stopContinuousServos();
    seq = nullptr;
    pwm.setPWM(ch, 0, usToTicks(1620.0f));  // gentle 150ms nudge on ONLY this channel
    delay(150);
    pwm.setPWM(ch, 0, 4096);                // back to FULL_OFF
    IO.println("OK");
    return;
  }
  if (strncmp(line, "PULSE:", 6) == 0) {    // PULSE:<ch>:<us> -> safe 150ms pulse then FULL_OFF
    if (!pcaOk) { IO.println("ERROR PCA9685 not found"); return; }
    char* colon = strchr(line + 6, ':');
    if (!colon) { IO.println("ERROR use PULSE:<ch>:<us>"); return; }
    *colon = 0;
    int ch = atoi(line + 6);
    int us = atoi(colon + 1);
    if (ch < 0 || ch > 15 || us < 600 || us > 2400) { IO.println("ERROR bad args"); return; }
    stopContinuousServos();
    seq = nullptr;
    pwm.setPWM(ch, 0, usToTicks((float)us));
    delay(150);
    pwm.setPWM(ch, 0, 4096);
    IO.println("OK");
    return;
  }
  if (strcmp(line, "ZERO") == 0) {
    stopContinuousServos();
    panPos = 0.0f;
    tiltPos = 0.0f;
    asleep = false;
    IO.println("OK");
    return;
  }
  if (strcmp(line, "CENTER") == 0) {
    if (!pcaOk) { IO.println("ERROR PCA9685 not found"); return; }
    stopContinuousServos();
    seq = nullptr;
    asleep = false;
    // Undo tracked pan offset back to 0 (with 120ms active neutral brake)
    if (fabsf(panPos) > 0.05f) {
      bool goRight = (panPos < 0.0f);
      float dur = fabsf(panPos) * (goRight ? (float)PAN_RIGHT_MS : (float)PAN_LEFT_MS);
      if (dur > MAX_CONT_RUN_MS) dur = MAX_CONT_RUN_MS;
      cur[J_PAN] = tgt[J_PAN] = goRight ? PAN_SPEED_RIGHT : PAN_SPEED_LEFT;
      writeJoint(J_PAN);
      delay((uint16_t)dur);
      cur[J_PAN] = tgt[J_PAN] = CONT_BRAKE;
      writeJoint(J_PAN);
      delay(BRAKE_MS);
      cur[J_PAN] = tgt[J_PAN] = CONT_STOP;
      writeJoint(J_PAN);
      panPos = 0.0f;
    }
    // Undo tracked tilt offset back to 0 (with 120ms active neutral brake)
    if (fabsf(tiltPos) > 0.05f) {
      bool goUp = (tiltPos < 0.0f);
      float dur = fabsf(tiltPos) * (goUp ? (float)TILT_UP_MS : (float)TILT_DOWN_MS);
      if (dur > MAX_CONT_RUN_MS) dur = MAX_CONT_RUN_MS;
      cur[J_TILT] = tgt[J_TILT] = goUp ? TILT_SPEED_UP : TILT_SPEED_DOWN;
      writeJoint(J_TILT);
      delay((uint16_t)dur);
      cur[J_TILT] = tgt[J_TILT] = CONT_BRAKE;
      writeJoint(J_TILT);
      delay(BRAKE_MS);
      cur[J_TILT] = tgt[J_TILT] = CONT_STOP;
      writeJoint(J_TILT);
      tiltPos = 0.0f;
    }
    startSequence(SEQ_NEUTRAL, COUNT(SEQ_NEUTRAL));  // also return arms to neutral
    IO.println("OK");
    return;
  }
  if (strncmp(line, "NUDGE:", 6) == 0) {    // NUDGE:R | L | U | D -> tiny adjustment
    if (!pcaOk) { IO.println("ERROR PCA9685 not found"); return; }
    char dir = line[6];
    int j = -1; float spd = CONT_STOP;
    if (dir == 'R') { j = J_PAN;  spd = PAN_SPEED_RIGHT; }
    else if (dir == 'L') { j = J_PAN;  spd = PAN_SPEED_LEFT; }
    else if (dir == 'U') { j = J_TILT; spd = TILT_SPEED_UP; }
    else if (dir == 'D') { j = J_TILT; spd = TILT_SPEED_DOWN; }
    else { IO.println("ERROR use NUDGE:R|L|U|D"); return; }
    stopContinuousServos();
    seq = nullptr;
    cur[j] = tgt[j] = spd;
    contStartMs[j] = millis();
    writeJoint(j);
    delay(150);
    cur[j] = tgt[j] = CONT_BRAKE;
    writeJoint(j);
    delay(BRAKE_MS);
    stopContinuousServos();
    IO.println("OK");
    return;
  }
  if (strncmp(line, "MOVE:", 5) == 0) { handleMove(line + 5); return; }
  IO.println("ERROR unknown command");
}

LineState serialLine;
#ifdef ESP32
LineState tcpLine;
#endif

void feedLineByte(struct LineState& st, char c) {
  if (c == '\r') return;
  if (c == '\n') {
    if (st.overflow) IO.println("ERROR line too long");
    else if (st.len > 0) { st.buf[st.len] = 0; handleLine(st.buf); }
    st.len = 0; st.overflow = false;
    return;
  }
  if (st.len < sizeof(st.buf) - 1) st.buf[st.len++] = c;
  else st.overflow = true;
}

void pollSerial() {
#ifdef ESP32
  activeIO = &Serial;
#endif
  while (Serial.available()) feedLineByte(serialLine, (char)Serial.read());
}

#ifdef ESP32
void startWiFiConnect() {
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  WiFi.setTxPower(WIFI_POWER_8_5dBm);  // prevents ESP32-S3 20 dBm TX brownout / antenna-mismatch drop!
  WiFi.setSleep(false);                // keep TCP latency < 2 ms for smooth mic + move
  WiFi.setAutoReconnect(true);
}

void initWiFi() {
  startWiFiConnect();
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - t0) < 10000UL) {
    delay(100);
  }
  if (WiFi.status() == WL_CONNECTED) {
    tcpServer.begin();
    tcpServer.setNoDelay(true);
    mdnsStarted = MDNS.begin("arko-move");
    Serial.print("WIFI_IP ");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("WIFI not connected yet (will retry in background)");
  }
}

void pollWiFi() {
  const uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    mdnsStarted = false;
    if (now - lastWifiRetryMs >= 8000UL) {
      lastWifiRetryMs = now;
      WiFi.disconnect(false);
      startWiFiConnect();
    }
    return;
  }
  if (!mdnsStarted) {
    tcpServer.begin();
    tcpServer.setNoDelay(true);
    mdnsStarted = MDNS.begin("arko-move");
    Serial.print("WIFI_IP ");
    Serial.println(WiFi.localIP());
  }
  if (tcpServer.hasClient()) {
    if (tcpClient) tcpClient.stop();
    tcpClient = tcpServer.accept();
    tcpClient.setNoDelay(true);
    tcpLine.len = 0;
    tcpLine.overflow = false;
  }
  if (tcpClient && tcpClient.connected()) {
    activeIO = &tcpClient;
    while (tcpClient.available()) feedLineByte(tcpLine, (char)tcpClient.read());
    activeIO = &Serial;
  } else if (now - lastBeaconMs >= 1500UL) {
    lastBeaconMs = now;
    discUdp.beginPacket(IPAddress(255, 255, 255, 255), UDP_DISC_PORT);
    discUdp.print("ARKO_MOVE 8882");
    discUdp.endPacket();
  }
}
#endif

// ---------------------------------------------------------------- Arduino entry points
void setup() {
  Serial.begin(460800);
  Wire.begin(I2C_SDA, I2C_SCL);

  Wire.beginTransmission(PCA_ADDR);                 // I2C connection test
  pcaOk = (Wire.endTransmission() == 0);
  if (!pcaOk) {
    Serial.println("ERROR PCA9685 not found - check SDA/SCL wiring and power");
  } else {
    pwm.begin();
    pwm.setPWMFreq(50);   // matches calibrated 380 ± 35 (pan) / 380 ± 40 (tilt) tick table
    delay(10);
    // Put ALL 16 PCA9685 channels into true FULL_OFF (0V) at boot so NOTHING moves on power-up
    for (int ch = 0; ch < 16; ch++) pwm.setPWM(ch, 0, 4096);
    for (int j = 0; j < NJ; j++) { cur[j] = tgt[j] = JOINTS[j].neutral; }
  }
  initMic();
#ifdef ESP32
  initWiFi();
#endif
  Serial.println("READY movement+mic+wifi v22");
}

void loop() {
  pollSerial();
#ifdef ESP32
  pollWiFi();
#endif
  if (pcaOk) updateMotion();
}
