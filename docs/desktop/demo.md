# See what the gamepad can do

![The demo: sticks in circles and eights, buttons, triggers, tilt, battery, rumble and light](gamepad-demo.gif)

One command plays a 30-second show on an ESP32 and draws it in your browser: the sticks go round, the buttons light up, the
pad tilts, its battery drains and charges, it rumbles and changes colour.

It's all real. Your computer tells the board over the USB cable what to do, the board sends it back over Bluetooth, as any
gamepad does, and the page draws what arrived. Rumble and light go the other way: the computer sends them, and the page
draws what the board says it got. Nothing needs to be wired to the board.

## What you need

- An ESP32 board. An **esp32dev** (the common board with an ESP32-WROOM module) is the easiest.
- A USB cable that carries data. Many only charge: if the computer doesn't notice the board, try another cable.
- A Mac or a Windows PC with Bluetooth, and Python 3.13.

## Set it up, once

1. **Get the tools.** Follow the TL;DR for [macOS](setup-macos.md) or [Windows](setup-windows.md) up to
   `pip install -r requirements.txt`. The commands below run from the `desktop` folder. On Windows, write
   `.venv\Scripts\python` for `.venv/bin/python`.
2. **Get SDL3**, which reads the gamepad. On a Mac: `../tester/bootstrap-sdl3.sh`. On Windows:
   [four lines to paste](setup-windows.md#-m-sinput-on-windows).
3. **Put the `sinput` firmware on the board.** [firmware.md](firmware.md) shows how to get it and flash it. Choose the one
   with `sinput` in its name.
4. **Pair it.** This prints the board's name, then waits:

   ```bash
   .venv/bin/python pair-assist.py --port <the board's port>
   ```

   Pick that name in your computer's Bluetooth settings.

## Watch it

```bash
.venv/bin/python demo.py
```

It finds the board and opens the page. Ctrl-C ends it.

To make a video of it, with Chrome installed: `.venv/bin/python demo.py --film show.webm`. No window opens; it takes about a
minute.

## If it doesn't work

| It says | Do this |
|---|---|
| No board with the sinput firmware found | Check the cable, close other programs that use the port, or flash `sinput` (step 3) |
| ... isn't linked | Pair it (step 4) |
| SDL3 sees no gamepad | Remove the board in the Bluetooth settings and pair it again: the computer remembers its old firmware |
| SDL3 isn't installed | Step 2 |

## Any other gamepad

Open [`desktop/gamepad.html`](../../desktop/gamepad.html) in Chrome and press a button on the gamepad. The page then shows
the sticks and their paths, and the buttons and triggers. Battery, motion, rumble and light are missing there, because
browsers don't pass them on; that's why the demo reads the gamepad with SDL3, as many games do.
