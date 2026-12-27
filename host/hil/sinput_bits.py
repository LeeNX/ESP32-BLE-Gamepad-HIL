"""Where the `sinput` profile's controls sit in SInput's 32-bit button field (input report 0x01, bytes 3-6). Shared by
tester/sinput_hil.py and the desktop suite, whose SDL2 shows that field as 32 plain buttons."""

# ESP32-BLE-Gamepad's SInput packing (BleGamepad.cpp): button n -> SInput button bit. Not n-1: 5/6 are the
# bumpers (bits 10/11), 7/8 the stick clicks (8/9), 13 capture (19). D-pad bits 4-7 come from hat 1, and
# start/back/guide (16/17/18) from special buttons 0 (start), 1 (select) and 3 (home).
LIB_BIT = {
    1: 0,
    2: 1,
    3: 2,
    4: 3,
    5: 10,
    6: 11,
    7: 8,
    8: 9,
    9: 12,
    10: 13,
    11: 14,
    12: 15,
    13: 19,
    14: 20,
    15: 21,
    16: 22,
    17: 23,
    18: 24,
    19: 25,
    20: 26,
    21: 27,
    22: 28,
    23: 29,
    24: 30,
    25: 31,
}
SPECIAL_BIT = {0: 16, 1: 17, 3: 18}  # start, select -> back, home -> guide
# HAT 1's directions: SInput's d-pad is buttons, not a hat.
DPAD_BIT = {"up": 4, "down": 5, "left": 6, "right": 7}
FIELD_BYTE = 3  # first byte of the field, counting the report ID as byte 0
FIELD_BITS = 32
