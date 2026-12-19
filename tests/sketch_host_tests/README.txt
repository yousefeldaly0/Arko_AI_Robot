Runs the two ESP32 sketches on a normal PC with fake Arduino libraries (no boards needed):
  g++ -std=c++17 -I. -x c++ test_movement.cpp -o test_movement && ./test_movement
  g++ -std=c++17 -I. -x c++ test_face.cpp     -o test_face     && ./test_face
This checks the serial protocol and the motion logic (limits, speed, sleep/wake). It does NOT check
the real screen, the real servos or the I2C wiring - that must be done on the boards.
