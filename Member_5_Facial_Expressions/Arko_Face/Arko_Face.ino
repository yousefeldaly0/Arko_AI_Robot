/*
  Arko - Member 5 - Face + Built-in Speaker board (ESP32-2432S028 "CYD" 2.8" TFT)
  Board : ESP32-2432S028 (2.8" TFT)      Core: ESP32 Arduino 2.0.17, board "ESP32 Dev Module"
  Lib   : "GFX Library for Arduino" (moononournation)

  Protocol (USB serial 460800 OR WiFi TCP port 8881, one line per command, '\n' at the end):
      FACE:NORMAL | HAPPY | SAD | ANGRY | SURPRISED | BLINK | LISTENING | SLEEP
      TALK:ON | OFF        (animates mouth while keeping current emotion)
      BEEP                 (plays a short test chime on the built-in GPIO 26 speaker)
      AUDIO:<bytes>[:<vol_milli>]
                           (streams 16000 Hz 8-bit unsigned PCM to GPIO 26 speaker;
                            board replies "READY", receives <bytes>, plays, then replies "OK")
      PING
  Reply: "OK" or "ERROR <reason>".   Debug text is allowed but must never be exactly "OK".
*/
#include <Arduino_GFX_Library.h>

#ifdef ESP32
#include <math.h>
#include <driver/dac_continuous.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESPmDNS.h>

// ======================= WIFI SETTINGS =======================
const char* WIFI_SSID   = "Yehia";
const char* WIFI_PASS   = "12345678910";
const uint16_t TCP_PORT = 8881;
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

// ======================= DISPLAY SETUP =======================
#define TFT_BL 21
Arduino_DataBus *bus = new Arduino_ESP32SPI(2 /*DC*/, 15 /*CS*/, 14 /*SCK*/, 13 /*MOSI*/, 12 /*MISO*/, HSPI);
Arduino_GFX *gfx = new Arduino_ST7789(bus, GFX_NOT_DEFINED, 1 /*landscape 320x240*/);
// =============================================================

#define C_BLACK 0x0000
#define C_EYE   0x07FF   // cyan
#define C_ANGRY 0xF800   // red
#define C_MOUTH 0xFFFF

#define AUDIO_SAMPLE_RATE 16000
#define DAC_OSR           8
#define DAC_SAMPLE_RATE   (AUDIO_SAMPLE_RATE * DAC_OSR)  // 128 kHz 8x oversampled 1st-order Sigma-Delta DAC

struct LineState {
  char buf[48];
  uint8_t len = 0;
  bool overflow = false;
};

enum FaceState { F_NORMAL, F_HAPPY, F_SAD, F_ANGRY, F_SURPRISED, F_BLINK, F_LISTENING, F_SLEEP };
struct FaceName { const char* name; FaceState state; };
const FaceName FACE_NAMES[] = {
  {"NORMAL", F_NORMAL}, {"HAPPY", F_HAPPY}, {"SAD", F_SAD}, {"ANGRY", F_ANGRY},
  {"SURPRISED", F_SURPRISED}, {"BLINK", F_BLINK}, {"LISTENING", F_LISTENING}, {"SLEEP", F_SLEEP}
};

FaceState face = F_NORMAL;       // the face that stays on screen (never F_BLINK)
bool faceDirty = true;
bool talking = false;

// ---------------------------------------------------------------- animation state
const int EYE_LX = 100, EYE_RX = 220, EY = 90;   // eye centers

bool blinkActive = false;
uint32_t blinkStart = 0, nextAutoBlink = 3000;
const uint16_t BLINK_MS = 180;

int eyeOffX = 0, targetOffX = 0;
uint32_t nextGlanceAt = 2200, lastGlanceStep = 0;

int mouthPhase = 0;
uint32_t lastMouthTick = 0;
int sleepBob = 0;
uint32_t lastSleepTick = 0;

// ---------------------------------------------------------------- drawing helpers
void thickLine(int x0, int y0, int x1, int y1, int t, uint16_t color) {
  for (int o = -t / 2; o <= t / 2; o++) gfx->drawLine(x0, y0 + o, x1, y1 + o, color);
}

void drawEye(int x, int cy, int w, int h, uint16_t color) {
  if (h < 6) h = 6;
  int r = h / 2 < 14 ? h / 2 : 14;
  gfx->fillRoundRect(x - w / 2, cy - h / 2, w, h, r, color);
}

void drawEyes(FaceState f, int open /*0..100*/, int offX, int bob) {
  gfx->fillRect(0, 0, 320, 140, C_BLACK);
  const int lx = EYE_LX + offX;
  const int rx = EYE_RX + offX;
  const int lw = (offX < 0) ? 69 : (offX > 0 ? 61 : 65);
  const int rw = (offX > 0) ? 69 : (offX < 0 ? 61 : 65);

  switch (f) {
    case F_HAPPY:                                   // Arched happy smiling eyes
      for (int i = 0; i < 2; i++) {
        int x = i ? EYE_RX : EYE_LX;
        gfx->fillCircle(x, EY + 14, 28, C_EYE);
        gfx->fillCircle(x, EY + 24, 26, C_BLACK);
        gfx->fillRect(x - 30, EY + 18, 60, 34, C_BLACK);
      }
      break;
    case F_SURPRISED:                               // Big circular astonished eyes
      for (int i = 0; i < 2; i++) {
        int x = i ? EYE_RX : EYE_LX;
        gfx->fillCircle(x, EY, 32, C_EYE);
        gfx->fillCircle(x, EY, 12, C_BLACK);
      }
      break;
    case F_SAD:                                     // Drooping eyes + sad angled eyebrows
      drawEye(EYE_LX, EY + 10, 50, 45 * open / 100, C_EYE);
      drawEye(EYE_RX, EY + 10, 50, 45 * open / 100, C_EYE);
      thickLine(EYE_LX - 30, EY - 20, EYE_LX + 30, EY - 38, 5, C_EYE);
      thickLine(EYE_RX - 30, EY - 38, EYE_RX + 30, EY - 20, 5, C_EYE);
      break;
    case F_ANGRY:                                   // Sharp slanted eyebrows + red eyes with pupils
      thickLine(EYE_LX - 45, EY - 25, EYE_LX + 30, EY + 10, 8, C_ANGRY);
      thickLine(EYE_RX - 30, EY + 10, EYE_RX + 45, EY - 25, 8, C_ANGRY);
      drawEye(EYE_LX, EY + 15, 50, 30 * open / 100, C_ANGRY);
      drawEye(EYE_RX, EY + 15, 50, 30 * open / 100, C_ANGRY);
      if (open > 50) {
        gfx->fillCircle(EYE_LX, EY + 15, 7, C_BLACK);
        gfx->fillCircle(EYE_RX, EY + 15, 7, C_BLACK);
      }
      break;
    case F_LISTENING:                               // Alert symmetrical listening eyes
      drawEye(EYE_LX, EY, 68, 76 * open / 100, C_EYE);
      drawEye(EYE_RX, EY, 68, 76 * open / 100, C_EYE);
      break;
    case F_SLEEP:                                   // Closed line eyes + gently bobbing Zzz
      thickLine(EYE_LX - 35, EY + 10, EYE_LX + 35, EY + 10, 6, C_EYE);
      thickLine(EYE_RX - 35, EY + 10, EYE_RX + 35, EY + 10, 6, C_EYE);
      gfx->setTextColor(C_EYE);
      gfx->setTextSize(3);
      gfx->setCursor(240, 26 - bob);
      gfx->print("Z");
      gfx->setTextSize(2);
      gfx->setCursor(266, 12 + bob);
      gfx->print("z");
      break;
    default:                                        // NORMAL: expressive eyes with idle glances
      drawEye(lx, EY, lw, 65 * open / 100, C_EYE);
      drawEye(rx, EY, rw, 65 * open / 100, C_EYE);
  }
}

void drawMouth(FaceState f, int phase) {
  gfx->fillRect(0, 140, 320, 100, C_BLACK);
  const int cx = 160, my = 175;

  if (talking) {
    const int heights[4] = {8, 22, 34, 18};
    const int widths[4]  = {44, 54, 62, 50};
    int h = heights[phase & 3];
    int w = widths[phase & 3];
    gfx->fillRoundRect(cx - w / 2, my - h / 2, w, h, h / 2, C_MOUTH);
    if (h >= 18) gfx->fillRoundRect(cx - (w - 14) / 2, my - (h - 10) / 2, w - 14, h - 10, (h - 10) / 2, C_BLACK);
    return;
  }

  switch (f) {
    case F_HAPPY:
      thickLine(125, 160, 145, 175, 4, C_MOUTH);
      thickLine(145, 175, 175, 175, 4, C_MOUTH);
      thickLine(175, 175, 195, 160, 4, C_MOUTH);
      break;
    case F_SAD:
      thickLine(125, 175, 145, 160, 4, C_MOUTH);
      thickLine(145, 160, 175, 160, 4, C_MOUTH);
      thickLine(175, 160, 195, 175, 4, C_MOUTH);
      break;
    case F_ANGRY:
      thickLine(125, 180, 145, 165, 4, C_MOUTH);
      thickLine(145, 165, 175, 165, 4, C_MOUTH);
      thickLine(175, 165, 195, 180, 4, C_MOUTH);
      break;
    case F_SURPRISED:
      gfx->fillCircle(cx, my + 5, 20, C_MOUTH);
      gfx->fillCircle(cx, my + 5, 11, C_BLACK);
      break;
    case F_LISTENING: {
      int r = 13 + (phase & 1) * 3;
      gfx->drawCircle(cx, my, r, C_MOUTH);
      gfx->drawCircle(cx, my, r - 1, C_MOUTH);
      break;
    }
    case F_SLEEP:
      thickLine(135, my, 185, my, 4, C_MOUTH);
      break;
    default:
      thickLine(130, my, 190, my, 4, C_MOUTH);
  }
}

// ---------------------------------------------------------------- animation updaters
bool canBlink() { return face == F_NORMAL || face == F_LISTENING || face == F_SAD || face == F_ANGRY; }

int currentEyeOpen() {
  if (!blinkActive) return 100;
  uint32_t d = millis() - blinkStart;
  if (d >= BLINK_MS) { blinkActive = false; return 100; }
  return d < BLINK_MS / 2 ? 100 - (int)(d * 90 / (BLINK_MS / 2))
                          : 10 + (int)((d - BLINK_MS / 2) * 90 / (BLINK_MS / 2));
}

void startBlink() {
  blinkActive = true;
  blinkStart = millis();
}

void updateAnimations() {
  const uint32_t now = millis();

  if (!blinkActive && canBlink() && now >= nextAutoBlink) {
    startBlink();
    nextAutoBlink = now + random(2500, 6000);
  }

  if (face == F_NORMAL) {
    if (now >= nextGlanceAt) {
      const int spots[3] = {-14, 0, 14};
      targetOffX = spots[random(0, 3)];
      nextGlanceAt = now + random(2200, 5000);
    }
    if (eyeOffX != targetOffX && now - lastGlanceStep >= 35) {
      lastGlanceStep = now;
      eyeOffX += (targetOffX > eyeOffX) ? 2 : -2;
    }
  } else {
    eyeOffX = 0;
    targetOffX = 0;
  }

  if (talking && now - lastMouthTick >= 110) {
    lastMouthTick = now;
    mouthPhase = (mouthPhase + 1) & 3;
  } else if (!talking && face == F_LISTENING && now - lastMouthTick >= 450) {
    lastMouthTick = now;
    mouthPhase = (mouthPhase + 1) & 1;
  }

  if (face == F_SLEEP && now - lastSleepTick >= 600) {
    lastSleepTick = now;
    sleepBob = sleepBob ? 0 : 4;
  }
}

// ---------------------------------------------------------------- rendering
FaceState lastDrawn = (FaceState)-1;
int lastOpenQ = -1;
int lastOffX = 0;
int lastBob = -1;
int lastMouthPhase = -1;
bool lastTalking = false;

void render() {
  int open = currentEyeOpen();
  int q = (open / 10) * 10;
  bool eyesChanged = faceDirty || face != lastDrawn || q != lastOpenQ || eyeOffX != lastOffX ||
                     (face == F_SLEEP && sleepBob != lastBob);
  bool mouthChanged = faceDirty || face != lastDrawn || talking != lastTalking ||
                      ((talking || face == F_LISTENING) && mouthPhase != lastMouthPhase);

  if (eyesChanged) {
    drawEyes(face, q, eyeOffX, sleepBob);
    lastOpenQ = q;
    lastOffX = eyeOffX;
    lastBob = sleepBob;
  }
  if (mouthChanged) {
    drawMouth(face, mouthPhase);
    lastMouthPhase = mouthPhase;
    lastTalking = talking;
  }
  if (eyesChanged || mouthChanged) {
    lastDrawn = face;
    faceDirty = false;
  }
}

// ---------------------------------------------------------------- built-in speaker (GPIO 26 DAC -> SC8002B)
// 128 kHz (8x oversampled) 1st-order Sigma-Delta Hardware DMA DAC:
// - Exact 128 kHz 1st-order Sigma-Delta that eliminated both muffling & crispiness (+20.4 dB SNR!)
// - DAC DMA stays OFF while idle (smooth 16 ms soft-ramps 0->128 and 128->0 around playback)
//   so zero DMA clock runs when Arko is not speaking.
#ifdef ESP32
static const uint32_t MAX_AUDIO_BYTES = 96000;  // 6.0 seconds at 16 kHz 8-bit PCM
static uint8_t* audioBuf = nullptr;
static uint32_t audioBufCap = 0;
static dac_continuous_handle_t dacHandle = nullptr;
static bool dacReady = false;

void initAudio() {
  // Allocate DMA DAC channels FIRST, kept DISABLED until speaking!
  dac_continuous_config_t cfg = {};
  cfg.chan_mask = DAC_CHANNEL_MASK_CH1;     // GPIO 26 on classic ESP32 (CYD built-in speaker)
  cfg.desc_num  = 4;
  cfg.buf_size  = 2048;                     // 16 ms per descriptor at 128 kHz
  cfg.freq_hz   = DAC_SAMPLE_RATE;          // 128000 Hz (8x oversampled from 16 kHz!)
  cfg.offset    = 0;
  cfg.clk_src   = DAC_DIGI_CLK_SRC_DEFAULT;
  cfg.chan_mode = DAC_CHANNEL_MODE_SIMUL;
  esp_err_t err = dac_continuous_new_channels(&cfg, &dacHandle);
  if (err == ESP_OK) {
    dacReady = true;
  } else {
    Serial.print("WARN dac_continuous init failed err=");
    Serial.println((int)err);
  }
}

void allocAudioBuffer() {
  // Called AFTER WiFi.begin() so WiFi gets priority on internal heap, then audioBuf grabs up to 96 KB
  if (audioBuf) return;
  const uint32_t sizes[3] = {MAX_AUDIO_BYTES, 72000, 48000};
  for (int i = 0; i < 3; i++) {
    audioBuf = (uint8_t*)malloc(sizes[i]);
    if (audioBuf) {
      audioBufCap = sizes[i];
      Serial.print("AUDIO_RAM ");
      Serial.println(audioBufCap);
      return;
    }
  }
  Serial.println("WARN audioBuf malloc failed");
}

void playBufferDMA(const uint8_t* buf, uint32_t len, int volMilli) {
  if (!dacReady || !dacHandle || !buf || len == 0) return;
  if (volMilli < 15) volMilli = 15;
  if (volMilli > 1000) volMilli = 1000;
  const int32_t gainQ8 = (volMilli * 256 + 500) / 1000;

  static uint8_t dmaChunk[2048];  // 256 input samples * 8 OSR = 2048 bytes (exact DMA descriptor size)
  size_t written = 0;

  // Enable DAC ONLY for this phrase + smooth 16 ms ramp 0 -> 128 (zero turn-on pop)
  dac_continuous_enable(dacHandle);
  for (int i = 0; i < 2048; i++) dmaChunk[i] = (uint8_t)((i * 128) >> 11);
  dac_continuous_write(dacHandle, dmaChunk, sizeof(dmaChunk), &written, 1000);

  // Stream through 128 kHz 8x 1st-order Sigma-Delta (+20.4 dB voice-band SNR!)
  int32_t errQ8 = 0;
  uint32_t pos = 0;
  while (pos < len) {
    uint32_t nIn = len - pos;
    if (nIn > 256) nIn = 256;
    uint32_t outIdx = 0;
    for (uint32_t i = 0; i < nIn; i++) {
      int32_t s0 = (int32_t)buf[pos + i] - 128;
      int32_t s1 = (pos + i + 1 < len) ? ((int32_t)buf[pos + i + 1] - 128) : 0;
      for (int k = 0; k < DAC_OSR; k++) {
        int32_t interpQ3 = s0 * (DAC_OSR - k) + s1 * k;
        int32_t targetQ8 = (128 << 8) + ((interpQ3 * gainQ8) >> 3);
        int32_t v = targetQ8 + errQ8;
        int32_t q = (v + 128) >> 8;
        if (q < 0) q = 0;
        else if (q > 255) q = 255;
        errQ8 = v - (q << 8);
        dmaChunk[outIdx++] = (uint8_t)q;
      }
    }
    while (outIdx < sizeof(dmaChunk)) dmaChunk[outIdx++] = 128;
    dac_continuous_write(dacHandle, dmaChunk, sizeof(dmaChunk), &written, 2000);
    pos += nIn;
  }

  // Smooth 16 ms ramp 128 -> 0, then flush all 4 descriptors with 0 before disabling DAC
  for (int i = 0; i < 2048; i++) dmaChunk[i] = (uint8_t)(128 - ((i * 128) >> 11));
  dac_continuous_write(dacHandle, dmaChunk, sizeof(dmaChunk), &written, 1000);
  memset(dmaChunk, 0, sizeof(dmaChunk));
  for (int k = 0; k < 5; k++) dac_continuous_write(dacHandle, dmaChunk, sizeof(dmaChunk), &written, 1000);
  dac_continuous_disable(dacHandle);
}

void playTestBeep() {
  const uint32_t totalSamples = AUDIO_SAMPLE_RATE / 4;  // 250 ms gentle chime
  if (!audioBuf || totalSamples > audioBufCap) return;
  for (uint32_t i = 0; i < totalSamples; i++) {
    float t = (float)i / (float)AUDIO_SAMPLE_RATE;
    int v = 128 + (int)(120.0f * sinf(2.0f * 3.1415926f * 660.0f * t));
    audioBuf[i] = (uint8_t)v;
  }
  playBufferDMA(audioBuf, totalSamples, 110);
}

void streamAudioFromSerial(uint32_t totalBytes, int volMilli) {
  if (!audioBuf || totalBytes > audioBufCap) {
    IO.println("ERROR audio too large for RAM");
    return;
  }
  if (!dacReady) {
    IO.println("ERROR DAC not ready");
    return;
  }

  // 1. Tell Python we are ready to receive into RAM (zero DAC activity during transfer)
  IO.println("READY");
  IO.flush();

  uint32_t received = 0;
  uint32_t lastRxMs = millis();
  while (received < totalBytes) {
    if (activeIO == &tcpClient && !tcpClient.connected()) return;
    int avail = IO.available();
    if (avail > 0) {
      uint32_t want = totalBytes - received;
      if ((uint32_t)avail < want) want = (uint32_t)avail;
      if (want > 1024) want = 1024;
      size_t got = IO.readBytes(audioBuf + received, want);
      if (got > 0) {
        received += (uint32_t)got;
        lastRxMs = millis();
      }
    } else if (millis() - lastRxMs > 3000) {
      IO.println("ERROR audio timeout");
      return;
    } else {
      yield();
    }
  }

  // Diagnostic: verify min/max/sum received cleanly (full-scale 0..255!)
  uint8_t lo = 255, hi = 0;
  uint32_t sum = 0;
  for (uint32_t i = 0; i < totalBytes; i++) {
    if (audioBuf[i] < lo) lo = audioBuf[i];
    if (audioBuf[i] > hi) hi = audioBuf[i];
    sum += audioBuf[i];
  }
  IO.print("AUDIO_RX min=");
  IO.print(lo);
  IO.print(" max=");
  IO.print(hi);
  IO.print(" sum=");
  IO.println(sum);

  // 2. Show open speaking mouth once BEFORE clean hardware-DMA playback
  talking = true;
  mouthPhase = 1;
  drawMouth(face, mouthPhase);

  // 3. Play straight out of RAM via 128 kHz 8x oversampled Sigma-Delta DMA!
  playBufferDMA(audioBuf, totalBytes, volMilli);

  talking = false;
  mouthPhase = 0;
  faceDirty = true;
  render();
  IO.println("OK");
}
#else
void initAudio() {}
void allocAudioBuffer() {}
void playTestBeep() {}
void streamAudioFromSerial(uint32_t, int) { IO.println("OK"); }
#endif

// ---------------------------------------------------------------- serial + WiFi TCP protocol
LineState serialLine;
#ifdef ESP32
LineState tcpLine;
#endif

void handleLine(char* line) {
  while (*line == ' ') line++;
  for (char* p = line; *p; ++p) *p = (char)toupper((unsigned char)*p);
  int n = (int)strlen(line);
  while (n > 0 && line[n - 1] == ' ') line[--n] = 0;

  if (strcmp(line, "PING") == 0) { IO.println("OK"); return; }

  if (strcmp(line, "BEEP") == 0) {
    playTestBeep();
    IO.println("OK");
    return;
  }

  if (strncmp(line, "AUDIO:", 6) == 0) {
    char* arg = line + 6;
    char* colon = strchr(arg, ':');
    int volMilli = 85;
    if (colon) {
      *colon = 0;
      volMilli = atoi(colon + 1);
    }
    uint32_t len = (uint32_t)atol(arg);
    if (len == 0 || len > 480000) { IO.println("ERROR bad audio length"); return; }
    streamAudioFromSerial(len, volMilli);
    return;
  }

  if (strcmp(line, "TALK:ON") == 0) {
    talking = true;
    lastMouthTick = millis();
    IO.println("OK");
    return;
  }
  if (strcmp(line, "TALK:OFF") == 0) {
    talking = false;
    mouthPhase = 0;
    IO.println("OK");
    return;
  }

  if (strncmp(line, "FACE:", 5) != 0) { IO.println("ERROR unknown command"); return; }
  const char* name = line + 5;
  for (const FaceName& f : FACE_NAMES) {
    if (strcmp(name, f.name) == 0) {
      if (f.state == F_BLINK) {
        if (canBlink()) startBlink();
      } else {
        face = f.state;
        blinkActive = false;
        eyeOffX = 0;
        targetOffX = 0;
        mouthPhase = 0;
        faceDirty = true;
        uint32_t now = millis();
        nextAutoBlink = now + 2500;
        nextGlanceAt = now + 2200;
        lastMouthTick = now;
        lastSleepTick = now;
      }
      IO.println("OK");
      return;
    }
  }
  IO.println("ERROR unknown face");
}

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
void showStatusBanner(const char* msg) {
  gfx->fillRect(0, 214, 320, 26, C_BLACK);
  gfx->setTextColor(C_EYE);
  gfx->setTextSize(2);
  gfx->setCursor(8, 218);
  gfx->print(msg);
}

void initWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);     // keep TCP latency < 2 ms
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  showStatusBanner("WiFi: connecting...");
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - t0) < 8000UL) {
    delay(100);
  }
  if (WiFi.status() == WL_CONNECTED) {
    tcpServer.begin();
    tcpServer.setNoDelay(true);
    mdnsStarted = MDNS.begin("arko-face");
    char msg[40];
    snprintf(msg, sizeof(msg), "IP:%s", WiFi.localIP().toString().c_str());
    showStatusBanner(msg);
    Serial.print("WIFI_IP ");
    Serial.println(WiFi.localIP());
    delay(2000);            // show IP briefly on screen for easy verification without USB!
  } else {
    showStatusBanner("WiFi: USB mode");
    Serial.println("WIFI not connected yet (will retry in background)");
    delay(600);
  }
  faceDirty = true;
  render();
}

void pollWiFi() {
  const uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    if (now - lastWifiRetryMs >= 8000UL) {
      lastWifiRetryMs = now;
      WiFi.reconnect();
    }
    return;
  }
  if (!mdnsStarted) {
    tcpServer.begin();
    tcpServer.setNoDelay(true);
    mdnsStarted = MDNS.begin("arko-face");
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
    discUdp.print("ARKO_FACE 8881");
    discUdp.endPacket();
  }
}
#endif

// ---------------------------------------------------------------- Arduino entry points
void setup() {
  Serial.setRxBufferSize(4096);  // 4 KB UART RX buffer for smooth 16 kHz audio streaming
  Serial.begin(460800);
  randomSeed(esp_random());
  pinMode(TFT_BL, OUTPUT);
  digitalWrite(TFT_BL, HIGH);
  gfx->begin();
  gfx->fillScreen(C_BLACK);
  initAudio();
  render();
#ifdef ESP32
  initWiFi();
  allocAudioBuffer();
#endif
  Serial.println("READY face+audio128k+wifi");
}

void loop() {
  pollSerial();
#ifdef ESP32
  pollWiFi();
#endif
  updateAnimations();
  render();
}
