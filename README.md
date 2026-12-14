# JogPad CNC v0.92

> **Pre-release for testing.** Everything works on the author's machine; please report how it works on yours.

**Jog your Grbl / grblHAL / FluidNC CNC machine with an Xbox or PlayStation controller.**

A free, standalone Windows app (also runs on Linux and macOS with Python) that turns a game controller
into a pendant for manual milling: continuous jogging with sticks, triggers and D-pad, exact step moves,
zeroing, centre finding and an optional power feed.

![JogPad CNC with an Xbox controller](docs/screenshot_xbox.png)

---

## ⚠ Safety first

- **This app does not replace a hardware emergency stop.** Your machine needs a real E-stop that cuts power
  to the motors **and the spindle**. Keep a hand near it when testing.
- Test every new setup **without a tool fitted**, with short D-pad taps first, and check that every axis
  moves in the direction you expect.
- Releasing a button or stick stops the machine immediately. Jog moves are also only ever queued
  0.15 seconds ahead, so if the app, the PC or the controller connection freezes, the machine runs out of
  moves and stops by itself after at most 0.15 s of travel (but don't rely on that alone).
- Jogging only stops at the end of travel if **homing and soft limits** are set up on your board, or if you
  set up JogPad's own **travel limits** (see below). Without either, the app will happily jog into the end stops.
- Use at your own risk (see License).

---

![Control scheme for Xbox and PlayStation](docs/controls.png)

## Features

- **Continuous jogging** - D-pad (constant speed), left stick (fast), right stick (fine),
  triggers for Z (variable), bumpers for Z (constant)
- **Step moves** - hold or tap a face button to pick 1 / 0.1 / 0.01 mm, then every direction press moves
  exactly one step
- **Arm / disarm** - nothing moves until you arm; one long buzz = armed, two short = disarmed
- **Instant stop** - B / ○ cancels all motion, queued steps and a prepared step
- **Zero an axis** and **centre finding** (like the ½ key on a DRO)
- **Axis lock** - sticks move only the axis they are pushed furthest along (for straight cuts)
- **Power feed** (optional) - constant feed in X or Y until you press stop, like on a manual mill
- **Spindle control** (optional) - spindle on / off and speed override from the controller
- **Travel limits** (optional) - virtual end stops for machines without limit switches; jogs, steps and the
  power feed stop at the edge of the travel with a short buzz
- **Return to zero** (optional) - hold a button combo: Z goes up to a safe height, X / Y move to 0, then Z goes down to 0
- **Settings panel** - speeds, step sizes, directions, deadzones, response curves, all saved to `config.json`
- **Control scheme** - hover over "Controls ?" to see what every button does with your current settings
- **Message log** - the latest messages under the machine state; scroll with the mouse wheel for older ones
- **Xbox and PlayStation layouts** - picked automatically from the controller, with the right button
  names and symbols everywhere
- Works with **Grbl 1.1, grblHAL and FluidNC** over USB (port found automatically), FluidNC also over **WiFi**

![JogPad CNC with a PlayStation controller](docs/screenshot_ps.png)

---

## Download & start

### Windows - portable app (easiest)

1. Download `JogPadCNC.exe` from the [Releases](../../releases) page.
2. Close your G-code sender (ioSender, UGS, gSender, CNCjs, ...) - **only one program can use the
   machine's COM port at a time**.
3. Connect the controller (USB cable or Bluetooth) and the machine (USB).
4. Double-click `JogPadCNC.exe`. No installation needed.

Windows may show a blue "Windows protected your PC" window because the app isn't signed:
click **More info → Run anyway**. Some antivirus programs also flag apps made with PyInstaller by mistake.

`config.json` (your settings) is created next to the `.exe` on the first start.
The window can be resized to any shape; **F11** switches to full screen (F11 or Esc to leave).

### Any OS - run the Python script

1. Install Python 3.10 or newer.
2. `pip install -r requirements.txt` (installs `pygame-ce` and `pyserial`)
3. `python jogpad_cnc.pyw` (on Windows you can also just double-click the file)

### FluidNC over WiFi

In **Settings → Connection**, set **Port** to `WiFi` (click the port box until it shows WiFi) and enter the
board's IP address under **WiFi Address**, e.g. `192.168.1.50` (telnet port 23 is used unless you add one,
e.g. `192.168.1.50:2323`). Over WiFi the app queues 0.3 s of jog moves instead of 0.15 s to ride out network
hiccups, so the machine coasts a little further after you let go and stops later if the connection drops.

---

## Before you start: check your board settings

The app only sends jog commands - everything physical comes from your controller board.
Check these in your usual G-code sender first:

| Setting | What it does |
|---|---|
| `$100` `$101` `$102` | Steps per mm... decides whether 1 mm is really 1 mm. Check with a dial indicator. |
| `$110` `$111` `$112` | Max speed per axis (mm/min)... The board never moves faster than this, whatever the app asks for. |
| `$120` `$121` `$122` | Acceleration (mm/s²)... Low values make stops and direction changes feel slow. |
| `$140`... (grblHAL with Trinamic drivers) | Motor current... set it for your motors, not in this app. |
| `$20` `$22` `$130`-`$132` | Soft limits, homing and travel... needed if jogging should stop before the end stops. |

---

## Button map

| Action | Xbox | PlayStation |
|---|---|---|
| Arm / disarm | **Menu** | **Options** |
| Unlock after an alarm (disarmed) | hold **Menu** 2 s | hold **Options** 2 s |
| Stop / cancel / deselect | **B** | **○** |
| Step size (default 1 / 0.1 / 0.01 mm) | **A** / **X** / **Y** | **✕** / **□** / **△** |
| X / Y at constant speed | D-pad | D-pad |
| X / Y variable (fast) | Left stick | Left stick |
| X / Y variable (fine) | Right stick | Right stick |
| Z at constant speed | LB / RB | L1 / R1 |
| Z variable | LT / RT | L2 / R2 |
| Zero an axis | **View** + direction (tap) | **Create** + direction (tap) |
| Centre an axis (X / Y) | **View** + direction, hold 2 s | **Create** + direction, hold 2 s |
| Axis lock on / off | Right stick click (R3) | Right stick click (R3) |
| Power feed (if enabled) | hold a D-pad direction, press LB + RB | hold a D-pad direction, press L1 + R1 |
| Spindle on (if enabled) | hold left stick click (L3) 1 s | hold left stick click (L3) 1 s |
| Spindle off (if enabled) | L3 + B | L3 + ○ |
| Spindle speed (if enabled) | L3 + D-pad: up / down ±10 %, right / left ±1 % | same |
| Set travel limits (if enabled, disarmed) | hold **View** + **Menu** | hold **Create** + **Options** |
| Return to zero (if enabled) | hold **View** + **A** (moves only while held) | hold **Create** + **✕** |

Directions for zeroing: left / right = X, up / down = Y, LB / RB (L1 / R1) = Z.

### Step moves

- **Hold** a step button: every D-pad or bumper press while it is held moves exactly one step.
- **Tap** a step button: the next direction press moves one step, then step mode ends.
- **B / ○** cancels a prepared step.

### Zero and centre finding

1. Touch the first edge of the part, then tap **View/Create + left or right** → X = 0.
2. Jog to the opposite edge and touch it (e.g. X now reads 40.000).
3. Hold **View/Create + left or right** for 2 seconds → X is halved (20.000), so 0 is now exactly in the middle.

The zero is set in the **work coordinate system** (G54) and stored on the board, so your G-code sender
sees it too. The machine coordinates from homing / limit switches are not touched. Nothing is zeroed while
the machine is moving, and **B / ○** cancels a zero that is still being held.

**Tool radius:** when you touch an edge with the cutter or an edge finder, the spindle centre is one
radius away from that edge. Jog by the radius before zeroing (e.g. 3 mm for a 6 mm end mill), or
include it in your CAM setup. For Z, account for the paper or feeler gauge you touch off with.
Centre finding doesn't need this (radius cancels out because both edges are touched the same way).

### Power feed (optional)

Enable it in **Settings → Advanced**. Hold a D-pad direction, then press LB + RB (L1 + R1): the machine
feeds in that direction at the D-pad speed and you can let go of everything. A red banner shows while it
runs. **B / ○**, the Xbox / PS button, disarming or any machine alarm stops it. X and Y only.

### Travel limits (optional)

Virtual end stops for machines without limit switches. Enable them in **Settings → Advanced** and enter
the travel of each axis. Then, every time you start:

1. Jog to the corner where the X and Y readings are lowest, with Z all the way up.
2. Disarm and hold **View + Menu** (Create + Options) until the long buzz; the status panel shows **LIMITS SET**.

From then on every jog, step and power feed is cut off at the edge of the travel window, with a short buzz
when an axis reaches it. The window is measured from the machine position, so zeroing your work
coordinates doesn't move it. The board forgets its position when it restarts or the connection is lost,
so the app then shows **LIMITS NOT SET** until you set them again.

With homing switches and the board's own soft limits (`$20=1`, `$22=1`, `$130`-`$132`) you don't need this:
the board stops the jog itself, and the app buzzes when that happens.

### Return to zero (optional)

Enable it in **Settings → Advanced** and set the safe height (default 5 mm). Hold **View + A**
(Create + ✕): Z first goes up to the safe height above work zero (or stays where it is if it's already
higher), then X and Y move to 0, then Z goes down to 0. It only moves while you hold both buttons;
let go to stop. X / Y move at the left stick's max speed, Z at the triggers' max speed. Travel limits
apply here too: if the safe height is above the Z travel limit, return to zero doesn't start and the
message log says why.

### Spindle control (optional, pre-release: testers wanted!)

For spindles that are switched and speed-controlled by the board (PWM, relay or VFD set up in your firmware).
Enable it in **Settings → Advanced** and set the start speed. Hold the left stick click (L3) for 1 second to
switch the spindle on (only while armed and standing still); press **L3 + B / ○** to switch it off. While
holding L3, the D-pad changes the speed by ±10 % / ±1 % (the board limits overrides to 10-200 % and to its
max spindle speed `$30`). Holding L3 never switches a running spindle off, so adjusting the speed is safe.
The status panel shows the spindle speed and override under the coordinates. **B / ○ stops motion only, not the spindle**.

Board setup: max spindle speed `$30` (FluidNC: config file) must be set, and laser mode must be off (`$32=0`),
otherwise the spindle only runs while the machine moves.

**Safety stop:** if the controller disconnects (cable, batteries, Bluetooth) or the app window loses
focus (another window, the Xbox Game Bar), all motion stops, power feed ends and the app disarms.
Nothing resumes by itself, you have to arm again. Note: with Bluetooth, the operating system needs a
second or two to notice a controller that died; a USB cable is detected instantly.
With spindle control enabled, the spindle is switched off
too, **but only after the machine has stopped moving** (at least 1 s and the board reporting Idle), so the
cutter never stops while it is still feeding. Closing the app does the same.

⚠ Motion stops by itself even if the PC or USB link dies (the queued moves simply run out). The spindle does
**not**, "spindle off" has to reach the board. If the PC or cable fails, only your hardware E-stop stops it.

**Highly recommended:** switch off the overlays that grab the Xbox / PS button, so a stray press can't
interrupt you mid-cut: *Windows Settings → Gaming → Xbox Game Bar →* turn off *"Open Xbox Game Bar using
this button on a controller"*, and if you use Steam, turn off its Guide-button / Big Picture shortcut
(or close Steam while milling).

---

## Settings

Everything can be changed in the panel on the left (only while disarmed) and is saved to `config.json`.
Values are checked: anything outside the allowed range snaps to the nearest limit.
**Settings → Advanced → Disable Value Limits** removes the caps (with a warning) for unusual machines.

| Setting | Default | Notes |
|---|---|---|
| Port / Baud Rate | auto / 115200 | "auto" searches all ports for a Grbl-type board; "WiFi" uses the WiFi address |
| WiFi Address | (empty) | FluidNC board's IP address, optionally with `:port` |
| Layout | auto | auto / xbox / ps |
| Stick / Trigger Deadzone | 0.25 / 0.01 | raise the stick deadzone if the machine creeps with the sticks released |
| Invert X / Y / Z | off | not inverted: right = X+, up = Y+, RB / RT = Z+ |
| Step sizes | 1 / 0.1 / 0.01 mm | step feed 200 mm/min |
| D-pad / bumpers | 300 / 150 mm/min | |
| Left stick / right stick / triggers | 0-600 / 0-60 / 0-400 mm/min | min - max; a min > 0 makes the machine start moving right away |
| Spindle control / speed | off / 10000 rpm | start speed for "spindle on" |
| Travel limits / X / Y / Z | off / 100 / 50 / 50 mm | travel measured from the reference corner (X / Y lowest, Z top) |
| Return to zero / safe height | off / 5 mm | height above work zero for the X / Y move |
| Background / Accent Colour | #121418 / #FFAA28 | click to open the colour picker: colour map, brightness slider and a `#RRGGBB` field |
| Response curve | 3.5 sticks / 4.5 triggers | 1 = linear ... 5 = finest control at low speed (see the plots at the bottom of the panel) |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "No machine found" | Close your G-code sender, check the USB cable, or set the port by hand in Settings. |
| Controller not found | Pair / plug it in before starting, or restart the app. Xbox, PlayStation and most XInput pads work. |
| Axis moves the wrong way | Settings → Directions → Invert. |
| Machine creeps with the sticks released | Raise the stick deadzone (watch the stick values under the controller drawing). |
| Stops and reversing feel slow | Raise the acceleration `$120`-`$122` if your motors can handle it. |
| "Grbl 0.9 has no jogging" | Update the board firmware to Grbl 1.1, grblHAL or FluidNC. |
| Machine in Alarm (limit switch hit, homing required) | Disarm, then hold Menu / Options for 2 s to unlock (`$X`). After a limit hit the position may be off - re-home if your machine has switches. |
| "LIMITS NOT SET" | The board restarted or reconnected and forgot its position: jog to the reference corner and set the limits again. |
| Jog stops before the edge I expected | Travel limits are cutting it off: check the travel values and the reference corner. |
| WiFi doesn't connect | Check the IP address (shown on the FluidNC web page or in its boot messages) and that telnet is enabled on the board. |
| Xbox button opens the Game Bar | Not used by this app; you can switch that off in Windows settings. |

---

## Compatibility

| Tested | Result |
|---|---|
| grblHAL (BTT SKR Pico), Xbox controller, Windows | ✅ works |
| everything else | please report! |

**Help test it:** if you try JogPad CNC with another board, firmware, controller or OS, please open an
issue with the **Test report** template - working or not. Supported firmware: Grbl 1.1, grblHAL, FluidNC.
Not supported: Grbl 0.9, LinuxCNC, Mach3 / Mach4, Marlin and other 3D-printer firmwares.

---

## Building the .exe yourself

```
py -m pip install pyinstaller pygame-ce pyserial
py -m PyInstaller --onefile --windowed --name JogPadCNC jogpad_cnc.pyw
```

(`py` is the Python launcher on Windows; use `python3` on Linux / macOS.)

The app ends up in `dist/JogPadCNC.exe`.

---

## Support

JogPad CNC is free. If it saves you time and you'd like to support the project (and the mill it was
built for), there's a donate button at the top of this page. Thank you! :)

Made by **Gero Szabo** - pathfindrperformance@gmail.com

## License

MIT - see [LICENSE](LICENSE). Provided as is, without warranty of any kind.
