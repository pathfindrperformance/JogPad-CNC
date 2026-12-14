"""
JogPad CNC v0.92 - jog a Grbl / grblHAL / FluidNC machine with an Xbox or PlayStation controller.

Run:    close your G-code sender first (one program per COM port), then start this file.
Needs:  pip install pygame-ce pyserial
Config: config.json next to this file (created on first start, editable in the app).
"""

import collections
import colorsys
import io
import math
import os
import re
import threading
import time

import pygame
import pygame._sdl2.controller as sdlc
import serial
import serial.tools.list_ports


# ================================================================================================
# Settings (config.json)
# ================================================================================================

DEFAULTS = {
    "connection": {"com_port": "auto", "baud": 115200, "wifi_address": ""},
    "controller": {"layout": "auto", "stick_deadzone": 0.25, "trigger_deadzone": 0.01},
    # not inverted: right = X+, up = Y+, RB / RT = Z+
    "directions": {"invert_x": False, "invert_y": False, "invert_z": False},
    "steps": {"bottom_button_mm": 1.0, "left_button_mm": 0.1, "top_button_mm": 0.01, "feed": 200},
    "jog_speeds": {"dpad": 300, "bumpers": 150, "left_stick_min": 0, "left_stick_max": 600,
                   "right_stick_min": 0, "right_stick_max": 60, "trigger_min": 0, "trigger_max": 400},
    "response": {"stick_curve": 3.5, "trigger_curve": 4.5},
    "advanced": {"segment_time": 0.05, "lead_time": 0.15, "poll_interval": 0.04},
    "safety": {"disable_limits": False},
    "features": {"power_feed": False, "spindle": False, "spindle_rpm": 10000,
                 "travel_limits": False, "travel_x": 100.0, "travel_y": 50.0, "travel_z": 50.0,
                 "return_to_zero": False, "safe_height": 5.0},
    "ui": {"background": "#121418", "accent": "#FFAA28"},
}
# (min, max) for numbers, a tuple of choices, bool, str or "hex" (#RRGGBB)
LIMITS = {
    "connection": {"com_port": str, "baud": (9600, 2000000), "wifi_address": str},
    "controller": {"layout": ("auto", "xbox", "ps"), "stick_deadzone": (0.0, 0.9),
                   "trigger_deadzone": (0.0, 0.5)},
    "directions": {"invert_x": bool, "invert_y": bool, "invert_z": bool},
    "steps": {"bottom_button_mm": (0.001, 10), "left_button_mm": (0.001, 10), "top_button_mm": (0.001, 10),
              "feed": (1, 5000)},
    "jog_speeds": {"dpad": (1, 5000), "bumpers": (1, 5000), "left_stick_min": (0, 5000),
                   "left_stick_max": (1, 5000), "right_stick_min": (0, 5000), "right_stick_max": (1, 5000),
                   "trigger_min": (0, 5000), "trigger_max": (1, 5000)},
    "response": {"stick_curve": (1.0, 5.0), "trigger_curve": (1.0, 5.0)},
    "advanced": {"segment_time": (0.02, 0.2), "lead_time": (0.05, 0.5), "poll_interval": (0.02, 0.2)},
    "safety": {"disable_limits": bool},
    "features": {"power_feed": bool, "spindle": bool, "spindle_rpm": (1, 60000),
                 "travel_limits": bool, "travel_x": (1, 2000), "travel_y": (1, 2000), "travel_z": (1, 2000),
                 "return_to_zero": bool, "safe_height": (0.5, 100)},
    "ui": {"background": "hex", "accent": "hex"},
}
# ranges used instead of LIMITS when safety.disable_limits is on
LOOSE = {
    "controller": {"stick_deadzone": (0.0, 0.99), "trigger_deadzone": (0.0, 0.99)},
    "steps": {"bottom_button_mm": (0.0001, 1000), "left_button_mm": (0.0001, 1000),
              "top_button_mm": (0.0001, 1000), "feed": (1, 100000)},
    "jog_speeds": {k: (0 if k.endswith("_min") else 1, 100000) for k in DEFAULTS["jog_speeds"]},
    "response": {"stick_curve": (0.5, 5.5), "trigger_curve": (0.5, 5.5)},
    "features": {"spindle_rpm": (1, 200000), "travel_x": (0.1, 100000), "travel_y": (0.1, 100000),
                 "travel_z": (0.1, 100000), "safe_height": (0.1, 10000)},
}
CONFIG_WARNINGS = []


def app_dir():
    import sys
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(app_dir(), "config.json")


def limit_for(sec, key, loose):
    if loose and key in LOOSE.get(sec, {}):
        return LOOSE[sec][key]
    return LIMITS[sec][key]


def is_range(limit):
    return isinstance(limit, tuple) and not isinstance(limit[0], str)


def hex_rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def check(value, limit, default):
    if limit == "hex":
        ok = isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)
        return value.upper() if ok else default
    if limit is bool:
        return value if isinstance(value, bool) else default
    if limit is str:
        return value if isinstance(value, str) and value.strip() else default
    if isinstance(limit, tuple) and isinstance(limit[0], str):
        return value if value in limit else default
    if isinstance(value, (int, float)) and not isinstance(value, bool) and limit[0] <= value <= limit[1]:
        return value
    return default


# numbers outside their range snap to the nearest limit, anything else invalid falls back to the default
def normalize(user, warn=None):
    def note(msg):
        if warn is not None:
            warn.append(msg)
    sec_of = lambda s_: user.get(s_) if isinstance(user.get(s_), dict) else {}
    loose = sec_of("safety").get("disable_limits") is True
    cfg = {}
    for sec, items in DEFAULTS.items():
        cfg[sec] = {}
        for key, default in items.items():
            got = sec_of(sec).get(key, default)
            lim = limit_for(sec, key, loose)
            if is_range(lim) and isinstance(got, (int, float)) and not isinstance(got, bool):
                v = min(max(got, lim[0]), lim[1])
                if v != got:
                    note(f"config: {sec}.{key} = {got:g} capped to {v:g}")
                cfg[sec][key] = int(round(v)) if isinstance(default, int) else float(v)
            else:
                cfg[sec][key] = check(got, lim, default)
                if got != default and cfg[sec][key] == default:
                    note(f"config: {sec}.{key} = {got!r} not allowed, using {default!r}")
    j = cfg["jog_speeds"]
    for name in ("left_stick", "right_stick", "trigger"):
        if j[name + "_min"] > j[name + "_max"]:
            note(f"config: {name}_min above {name}_max, using 0")
            j[name + "_min"] = 0
    return cfg


def load_config():
    import json
    readable = True
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            user = json.load(f)
        if not isinstance(user, dict):
            raise ValueError
    except FileNotFoundError:
        user = {}
    except (OSError, ValueError) as e:
        CONFIG_WARNINGS.append(f"config.json unreadable ({e.__class__.__name__}) - using defaults, file left as is")
        user, readable = {}, False
    cfg = normalize(user, CONFIG_WARNINGS)
    if readable:
        save_config(cfg)
    return cfg


def save_config(cfg):
    import json
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except OSError as e:
        CONFIG_WARNINGS.append(f"could not write config.json ({e.__class__.__name__})")


# curve setting 1..5 -> exponent; each step lowers the speed at half travel by 10 % of max (50 / 40 / 30 / 20 / 10 %)
def curve_exp(c):
    mid = max(0.02, 0.5 - 0.1 * (c - 1))
    return math.log(mid) / math.log(0.5)


def apply_config(cfg):
    global CFG, COM_PORT, BAUD, CONTROLLER_LAYOUT, STICK_DEADZONE, TRIGGER_DEADZONE
    global STEPS, STEP_FEED, DIR_KEYS, SX, SY, SZ, DPAD_FEED, BUMPER_FEED, LS_MAX, RS_MAX, TRIG_MAX
    global LS_MIN, RS_MIN, TRIG_MIN
    global STICK_CURVE, TRIG_CURVE, SEG_DT, LEAD, POLL_DT, WIFI
    CFG = cfg
    c = cfg["connection"]
    COM_PORT = None if c["com_port"].lower() == "auto" else c["com_port"]
    # WiFi = FluidNC telnet (raw Grbl protocol over TCP, port 23 unless given as address:port)
    WIFI = None
    if c["com_port"] == "WiFi":
        host, _, port = c["wifi_address"].strip().partition(":")
        WIFI = (host, int(port) if port.isdigit() else 23)
    BAUD = int(c["baud"])
    c = cfg["controller"]
    CONTROLLER_LAYOUT, STICK_DEADZONE, TRIGGER_DEADZONE = c["layout"], c["stick_deadzone"], c["trigger_deadzone"]
    d = cfg["directions"]
    SX, SY, SZ = (-1 if d["invert_x"] else 1), (-1 if d["invert_y"] else 1), (-1 if d["invert_z"] else 1)
    DIR_KEYS = {"RIGHT": ("X", SX), "LEFT": ("X", -SX), "UP": ("Y", SY), "DOWN": ("Y", -SY),
                "RB": ("Z", SZ), "LB": ("Z", -SZ)}
    st = cfg["steps"]
    STEPS = {"A": st["bottom_button_mm"], "X": st["left_button_mm"], "Y": st["top_button_mm"]}
    STEP_FEED = st["feed"]
    j = cfg["jog_speeds"]
    DPAD_FEED, BUMPER_FEED = j["dpad"], j["bumpers"]
    LS_MAX, RS_MAX, TRIG_MAX = j["left_stick_max"], j["right_stick_max"], j["trigger_max"]
    LS_MIN, RS_MIN, TRIG_MIN = j["left_stick_min"], j["right_stick_min"], j["trigger_min"]
    STICK_CURVE, TRIG_CURVE = curve_exp(cfg["response"]["stick_curve"]), curve_exp(cfg["response"]["trigger_curve"])
    a = cfg["advanced"]
    SEG_DT, LEAD, POLL_DT = a["segment_time"], a["lead_time"], a["poll_interval"]

apply_config(load_config())


# ================================================================================================
# Fixed behaviour
# ================================================================================================

VERSION = "0.92"

# VIEW / Create + direction: tap = zero, hold CENTRE_HOLD = halve the reading (X / Y)
ZERO_KEYS = {"LEFT": "X", "RIGHT": "X", "UP": "Y", "DOWN": "Y", "LB": "Z", "RB": "Z"}
CENTRE_HOLD = 2.0
UNLOCK_HOLD = 2.0
LIMIT_SET_HOLD = 1.0
WIFI_LEAD = 0.3          # s of jog moves queued ahead over WiFi (covers network hiccups)
SPINDLE_HOLD = 1.0
SPINDLE_OFF_DELAY = 1.0
# Grbl real-time spindle overrides: +10 / -10 / +1 / -1 %
SPINDLE_OV = {"UP": b"\x9a", "DOWN": b"\x9b", "RIGHT": b"\x9c", "LEFT": b"\x9d"}


# ================================================================================================
# Window layout and colours
# ================================================================================================

W, H = 1000, 990
# everything is drawn at Z x the layout size, then scaled to the window
Z = 2
CW, CH = W * Z, H * Z
PANEL_W = 380
TW = PANEL_W + W
BODY_W = 860
OX, OY = (W - BODY_W) // 2, 105
BG = (18, 20, 24)
BODY_FILL = (210, 215, 225, 38)
OUTLINE = (150, 155, 165)
RING = (120, 126, 136)
CAP = (58, 62, 70)
TXT = (225, 228, 232)
DIM = (140, 146, 156)
ACC = (255, 170, 40)
FACE = {}
LINE = (112, 118, 128)
OKC = (80, 190, 90)
BAD = (220, 70, 70)


def shade(c, d):
    return tuple(max(0, min(255, v + d)) for v in c)


def apply_colors(cfg):
    global BG, ACC, PANEL_BG, BAND, GRID, LOGO_COL
    BG, ACC = hex_rgb(cfg["ui"]["background"]), hex_rgb(cfg["ui"]["accent"])
    PANEL_BG = shade(BG, 6)
    BAND, GRID = shade(BG, 20), shade(BG, 26)
    LOGO_COL = shade(BG, 26)

apply_colors(CFG)


# ================================================================================================
# Controller layouts (Xbox / PlayStation)
# ================================================================================================

# positions in pixels of the original sketches; A/B/X/Y are SDL names (A = bottom, B = right)
LAYOUTS = {
    "xbox": {
        "w": 1524,
        "pos": {
            "LS": (373, 308, 115), "RS": (959, 538, 115),
            "DPAD": (563, 544, 107, 36),
            "Y": (1154, 205, 50), "X": (1048, 307, 50), "B": (1256, 305, 50), "A": (1152, 409, 50),
            "VIEW": (646, 312, 32), "MENU": (871, 312, 32),
            "LB": (285, 535), "RB": (989, 1239),
            "LT": (95, 20), "RT": (1429, 20),
        },
        "names": {"A": "A", "B": "B", "X": "X", "Y": "Y", "LB": "LB", "RB": "RB", "LT": "LT", "RT": "RT",
                  "VIEW": "View", "MENU": "Menu"},
        "face_colors": {"A": (80, 190, 90), "B": (220, 70, 70), "X": (70, 130, 230), "Y": (235, 200, 60)},
        "symbols": False,
    },
    "ps": {
        "w": 1408,
        "pos": {
            "LS": (479, 420, 106), "RS": (928, 420, 106),
            "DPAD": (267, 233, 99, 33),
            "Y": (1138, 133, 46), "X": (1042, 233, 46), "B": (1234, 233, 46), "A": (1138, 333, 46),
            "VIEW": (389, 78, 18), "MENU": (1018, 78, 18),
            "LT": (36, 12), "RT": (1372, 12),
        },
        "names": {"A": "Cross", "B": "Circle", "X": "Square", "Y": "Triangle", "LB": "L1", "RB": "R1",
                  "LT": "L2", "RT": "R2", "VIEW": "Create", "MENU": "Options"},
        "face_colors": {"A": (110, 150, 235), "B": (225, 80, 80), "X": (220, 120, 190), "Y": (60, 200, 170)},
        "symbols": True,
    },
}
PS_KEYWORDS = ("ps3", "ps4", "ps5", "dualsense", "dualshock", "playstation", "sony")
LAYOUT = SRC = NAMES = None
S = 1.0


def set_layout(name):
    global LAYOUT, SRC, NAMES, S, FACE
    LAYOUT = LAYOUTS[name]
    SRC, NAMES, FACE = LAYOUT["pos"], LAYOUT["names"], LAYOUT["face_colors"]
    S = BODY_W / LAYOUT["w"]


def layout_for(pad):
    name = (getattr(pad, "name", "") or "").lower()
    return "ps" if any(k in name for k in PS_KEYWORDS) else "xbox"


def P(x, y):
    return (OX + x * S) * Z, (OY + y * S) * Z


def Pi(x, y):
    px, py = P(x, y)
    return int(round(px)), int(round(py))


def R(r):
    return max(1, int(r * S * Z))


# ================================================================================================
# Controller input
# ================================================================================================

# VIEW / MENU are Create / Options on PlayStation
BTN = {
    "A": pygame.CONTROLLER_BUTTON_A, "B": pygame.CONTROLLER_BUTTON_B,
    "X": pygame.CONTROLLER_BUTTON_X, "Y": pygame.CONTROLLER_BUTTON_Y,
    "LB": pygame.CONTROLLER_BUTTON_LEFTSHOULDER, "RB": pygame.CONTROLLER_BUTTON_RIGHTSHOULDER,
    "VIEW": pygame.CONTROLLER_BUTTON_BACK, "MENU": pygame.CONTROLLER_BUTTON_START,
    "L3": pygame.CONTROLLER_BUTTON_LEFTSTICK, "R3": pygame.CONTROLLER_BUTTON_RIGHTSTICK,
    "GUIDE": pygame.CONTROLLER_BUTTON_GUIDE,
    "UP": pygame.CONTROLLER_BUTTON_DPAD_UP, "DOWN": pygame.CONTROLLER_BUTTON_DPAD_DOWN,
    "LEFT": pygame.CONTROLLER_BUTTON_DPAD_LEFT, "RIGHT": pygame.CONTROLLER_BUTTON_DPAD_RIGHT,
}
AX = {
    "LX": pygame.CONTROLLER_AXIS_LEFTX, "LY": pygame.CONTROLLER_AXIS_LEFTY,
    "RX": pygame.CONTROLLER_AXIS_RIGHTX, "RY": pygame.CONTROLLER_AXIS_RIGHTY,
    "LT": pygame.CONTROLLER_AXIS_TRIGGERLEFT, "RT": pygame.CONTROLLER_AXIS_TRIGGERRIGHT,
}


# sticks -1..1 with up = +, radial deadzone rescaled to start at 0; triggers 0..1
def read_pad(pad):
    s = {}
    for kx, ky in (("LX", "LY"), ("RX", "RY")):
        x = max(-1.0, min(1.0, pad.get_axis(AX[kx]) / 32767.0))
        y = -max(-1.0, min(1.0, pad.get_axis(AX[ky]) / 32767.0))
        m = math.hypot(x, y)
        if m < STICK_DEADZONE:
            x = y = 0.0
        else:
            k = min(1.0, (m - STICK_DEADZONE) / (1.0 - STICK_DEADZONE)) / m
            x, y = x * k, y * k
        s[kx], s[ky] = x, y
    for k in ("LT", "RT"):
        v = max(0.0, min(1.0, pad.get_axis(AX[k]) / 32767.0))
        s[k] = 0.0 if v < TRIGGER_DEADZONE else v
    for k, b in BTN.items():
        s[k] = bool(pad.get_button(b))
    return s


# ================================================================================================
# Serial link to the board
# ================================================================================================

def firmware_name(data):
    if isinstance(data, str):
        data = data.encode()
    if b"FluidNC" in data:
        return "FluidNC"
    if b"grblHAL" in data or b"GrblHAL" in data:
        return "grblHAL"
    if b"Grbl 0." in data or b"[VER:0." in data or b"[0.9" in data:
        return "Grbl 0.x"
    if b"Grbl" in data or b"[VER:1.1" in data:
        return "Grbl 1.1"
    return None


class Grbl:

    # every message also goes into the log; a repeat of the newest one within 2 s is not logged again
    @property
    def msg(self):
        return self._msg

    @msg.setter
    def msg(self, text):
        now = time.monotonic()
        if text and self.log and self.log[0][1] == text and now - self.log[0][0] < 2:
            self.log[0][0] = now
        elif text:
            self.log.appendleft([now, text])
            self.log_n += 1
        self._msg = text

    def __init__(self):
        self.ser = None
        self.port = None
        self.state = "Disconnected"
        self.mpos = (0.0, 0.0, 0.0)
        self.wco = (0.0, 0.0, 0.0)
        self.log = collections.deque(maxlen=100)        # newest first: [time, text]
        self.log_n = 0
        self.msg = ""
        self.max_rate = [None, None, None]
        self.status_seq = 0
        self.fast_poll_until = 0.0
        self.fw = ""
        self.spindle_on = False
        self.spindle_rpm = 0
        self.spindle_ov = 100
        self.reset_needed = False
        self.net = False
        self.session = 0              # +1 on every (re)connect and board reset: machine position may have changed
        self.limit_err = 0            # count of "error:15" (jog beyond the board's own soft limits)
        self.lock = threading.Lock()
        self.alive = True
        threading.Thread(target=self._connect_loop, daemon=True).start()

    @staticmethod
    # Arduino-based boards reboot when the port opens, so ask twice and listen for 2.5 s
    def _find_port():
        if COM_PORT:
            return COM_PORT
        for p in serial.tools.list_ports.comports():
            info = f"{p.description} {p.hwid}".lower()
            if "bluetooth" in info or "bthenum" in info:
                continue
            try:
                with serial.Serial(p.device, BAUD, timeout=0.2) as s:
                    data, t0, asked = b"", time.time(), 0
                    while time.time() - t0 < 2.5:
                        if asked < 2 and time.time() - t0 >= asked * 1.2:
                            s.write(b"\r\n$I\r\n")
                            asked += 1
                        data += s.read(256)
                        if firmware_name(data):
                            return p.device
            except (serial.SerialException, OSError):
                continue
        return None

    def _open(self):
        if WIFI:
            host, port = WIFI
            if not host:
                self.state = "No WiFi address set"
                return None
            self.state = "Connecting"
            ser = serial.serial_for_url(f"socket://{host}:{port}", timeout=0.1, write_timeout=0.5)
            self.net, self.port = True, host
            return ser
        port = self._find_port()
        if not port:
            self.state = "No machine found"
            return None
        ser = serial.Serial(port, BAUD, timeout=0.1, write_timeout=0.5)
        self.net, self.port = False, port
        return ser

    def _connect_loop(self):
        while self.alive:
            if self.ser is None:
                self.state = "Searching"
                try:
                    ser = self._open()
                    if ser is None:
                        time.sleep(2)
                        continue
                    self.ser = ser
                    self.session += 1
                    self.msg = f"Connected on {self.port}"
                    threading.Thread(target=self._reader, daemon=True).start()
                    self.send("$I")
                    self.send("$$")
                except (serial.SerialException, OSError, ValueError) as e:
                    self.msg = f"{self.port or 'Connection'}: {e}"
                    self.state = "No machine found"
                    self.ser = None
                    time.sleep(2)
                    continue
            self._write(b"?")
            time.sleep(0.01 if time.monotonic() < self.fast_poll_until else POLL_DT)

    def _lost(self):
        try:
            self.ser.close()
        except Exception:
            pass
        self.ser = None
        self.state = "Disconnected"
        self.msg = "Connection lost - reconnecting..."

    def _reader(self):
        buf = b""
        ser = self.ser
        while self.alive and ser is not None and self.ser is ser:
            try:
                buf += ser.read(256)
            except Exception:
                if self.alive and ser is self.ser:
                    self._lost()
                return
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                self._parse(line.decode(errors="replace").strip())

    def _parse(self, line):
        if line.startswith("<") and line.endswith(">"):
            fields = line[1:-1].split("|")
            self.state = fields[0].split(":")[0]
            wpos = None
            keys = [f.partition(":")[0] for f in fields[1:]]
            if "Ov" in keys or "A" in keys:
                self.spindle_on = False
            for f in fields[1:]:
                key, _, val = f.partition(":")
                if key == "A":
                    self.spindle_on = "S" in val or "C" in val
                elif key == "FS":
                    try:
                        self.spindle_rpm = int(float(val.split(",")[1]))
                    except (IndexError, ValueError):
                        pass
                elif key == "Ov":
                    try:
                        self.spindle_ov = int(val.split(",")[2])
                    except (IndexError, ValueError):
                        pass
                if key in ("MPos", "WPos", "WCO"):
                    v = tuple(float(x) for x in val.split(",")[:3])
                    if key == "MPos":
                        self.mpos = v
                    elif key == "WCO":
                        self.wco = v
                    else:
                        wpos = v
            if wpos is not None:
                self.mpos = tuple(w + o for w, o in zip(wpos, self.wco))
            self.status_seq += 1
        elif line[:4] in ("$110", "$111", "$112") and "=" in line:
            try:
                self.max_rate[int(line[3])] = float(line.split("=")[1].split()[0])
            except ValueError:
                pass
        elif line.startswith(("[VER:", "[FIRMWARE:", "[0.", "Grbl", "GrblHAL")):
            fw = firmware_name(line)
            if fw and (fw != "Grbl 1.1" or self.fw in ("", "Grbl 1.1")):
                self.fw = fw
            if fw == "Grbl 0.x":
                self.msg = "Grbl 0.9 has no jogging - please update the board to Grbl 1.1 or newer"
            if not line.startswith("["):
                self.session += 1
                self.send("$$")
        elif line == "error:15":
            self.limit_err += 1
            self.msg = "Jog stopped by the board's own soft limits (error:15)"
        elif line.startswith("error:") or line.startswith("ALARM:"):
            self.msg = line
        elif line.startswith("[MSG:"):
            self.msg = line[5:-1]
            if "Reset to continue" in line:
                self.reset_needed = True

    def work_pos(self):
        return tuple(m - o for m, o in zip(self.mpos, self.wco))

    def ready(self):
        return self.ser is not None and self.state in ("Idle", "Jog")

    # one writer at a time (Windows serial ports hang on concurrent writes), never block longer than write_timeout
    def _write(self, data):
        with self.lock:
            ser = self.ser
            if ser is None:
                return
            try:
                ser.write(data)
            except serial.SerialTimeoutException:
                self.msg = "Board not accepting data (write timeout)"
            except (serial.SerialException, OSError):
                self._lost()

    def send(self, text):
        self._write((text + "\n").encode())

    def realtime(self, byte):
        self._write(byte)

    # after a hard limit Grbl wants a soft reset (Ctrl-X) before it accepts $X
    def unlock(self):
        if self.reset_needed:
            self.reset_needed = False
            self._write(b"\x18")
            threading.Timer(0.5, lambda: self.send("$X")).start()
        else:
            self.send("$X")

    def jog_cancel(self):
        self._write(b"\x85")
        # poll fast for a moment so the restart after a stop isn't delayed by the poll interval
        self.fast_poll_until = time.monotonic() + 1.0

    def reconnect(self):
        self.jog_cancel()
        with self.lock:
            ser, self.ser = self.ser, None
        try:
            if ser is not None:
                ser.close()
        except Exception:
            pass
        self.state = "Searching"
        self.msg = "Reconnecting with the new connection settings"

    def close(self):
        self.jog_cancel()
        self.alive = False
        time.sleep(0.15)
        try:
            self.ser.close()
        except Exception:
            pass


# ================================================================================================
# Jog logic
# ================================================================================================

class Jogger:
    def __init__(self, grbl, pad_ref):
        self.g = grbl
        self.pad_ref = pad_ref
        self.armed = False
        self.prepped = None
        self.used = {k: False for k in STEPS}
        self.prev = None
        self.buzz_at = None
        self.consumed = set()
        self.hold = False
        self.streaming = False
        self.t_end = 0.0
        self.wait_seq = None
        self.v = (0.0, 0.0, 0.0)
        self.zero_press = {}
        self.axis_lock = False
        self.pf = None
        self.l3 = None
        self.unlock_at = None
        self.spindle_cmd = False
        self.spindle_off_due = None
        self.spindle_off_sent = -10.0
        self.ref = None               # travel limit reference (machine position of the X min / Y min / Z top corner)
        self.ref_session = None
        self.ref_at = None
        self.qpos = None              # machine position at the end of everything queued so far
        self.q_seq = 0
        self.clipped = set()
        self.limit_err_seen = 0
        self.rtz = None               # return to zero: [phase, targets]
        self.rtz_lock = False

    def rumble(self, strength, ms):
        pad = self.pad_ref()
        try:
            if pad is not None:
                pad.rumble(strength, strength, ms)
        except Exception:
            pass

    def stop(self):
        self.pf = None
        self.g.jog_cancel()
        self.streaming = False
        self.wait_seq = self.g.status_seq
        self.qpos = None
        self.clipped = set()
        if self.rtz is not None:
            self.rtz, self.rtz_lock = None, True
            self.g.msg = "Return to zero stopped"

    def lead(self):
        return max(LEAD, WIFI_LEAD) if self.g.net else LEAD

    # ---- travel limits: window from the reference corner, lost when the board restarts or reconnects
    def window(self):
        f = CFG["features"]
        if not f["travel_limits"] or self.ref is None or self.ref_session != self.g.session:
            return None
        rx, ry, rz = self.ref
        return (rx, ry, rz - f["travel_z"]), (rx + f["travel_x"], ry + f["travel_y"], rz)

    def limits_state(self):
        if not CFG["features"]["travel_limits"]:
            return None
        return self.window() is not None

    # where the machine will be once everything queued has run (None while a cancelled jog is still braking)
    def planned(self):
        if self.qpos is not None and (self.g.state != "Idle" or self.g.status_seq <= self.q_seq + 1):
            return self.qpos
        if self.g.state == "Idle":
            return self.g.mpos
        return None

    # shorten a move so it ends inside the window; buzz once per axis when it gets cut
    def clip(self, base, d):
        win = self.window()
        if win is None:
            return d
        out = []
        for i, (b, di, lo, hi) in enumerate(zip(base, d, *win)):
            c = round(min(max(b + di, lo), hi) - b, 4)
            if abs(c) < 0.0005:
                c = 0.0
            if abs(c - di) > 0.0005:
                side = (i, di > 0)
                if side not in self.clipped:
                    self.clipped.add(side)
                    self.rumble(0.7, 120)
                    self.g.msg = f"{'XYZ'[i]}{'+' if di > 0 else '-'} travel limit reached"
            else:
                self.clipped = {c_ for c_ in self.clipped if c_[0] != i}
            out.append(c)
        return out

    def send_move(self, base, d, feed):
        self.g.send(f"$J=G91 G21 {' '.join(f'{a}{c:.4f}' for a, c in zip('XYZ', d) if c)} F{feed:.0f}")
        self.qpos = tuple(b + c for b, c in zip(base, d))
        self.q_seq = self.g.status_seq

    def disarm(self):
        self.armed = False
        self.prepped = None
        self.stop()

    def velocity(self, s):
        vx = vy = vz = 0.0
        if self.pf:
            axis, sign = self.pf
            return (sign * DPAD_FEED, 0.0, 0.0) if axis == "X" else (0.0, sign * DPAD_FEED, 0.0)
        dpad_held = any(s[k] and k not in self.consumed for k in ("LEFT", "RIGHT", "UP", "DOWN"))
        for key, (axis, sign) in DIR_KEYS.items():
            if axis == "Z" and dpad_held and CFG["features"]["power_feed"]:
                continue
            if s[key] and key not in self.consumed:
                if axis == "X":
                    vx += sign * DPAD_FEED
                elif axis == "Y":
                    vy += sign * DPAD_FEED
                else:
                    vz += sign * BUMPER_FEED
        for kx, ky, vmin, vmax, click in (("LX", "LY", LS_MIN, LS_MAX, "L3"), ("RX", "RY", RS_MIN, RS_MAX, "R3")):
            if s[click]:
                continue
            x, y = s[kx], s[ky]
            if self.axis_lock:
                x, y = (x, 0.0) if abs(x) >= abs(y) else (0.0, y)
            m = math.hypot(x, y)
            if m > 0:
                k = (vmin + (vmax - vmin) * m ** STICK_CURVE) / m
                vx += SX * x * k
                vy += SY * y * k
        trig = lambda t: TRIG_MIN + (TRIG_MAX - TRIG_MIN) * t ** TRIG_CURVE if t > 0 else 0.0
        vz += SZ * (trig(s["RT"]) - trig(s["LT"]))
        return vx, vy, vz

    def segment_time_scale(self, v):
        k = 1.0
        for vi, mr in zip(v, self.g.max_rate):
            if mr and abs(vi) > mr:
                k = min(k, mr / abs(vi))
        return k

    # continuous jog: keep LEAD seconds of short $J segments queued; release / reversal = real-time cancel
    def stream(self, v):
        speed = math.sqrt(sum(c * c for c in v))
        reverse = any(a * b < 0 and abs(a) > 10 and abs(b) > 10 for a, b in zip(v, self.v))
        if speed < 1.0 or self.hold:
            if self.streaming:
                self.stop()
            self.v = (0.0, 0.0, 0.0)
            return
        if self.streaming and reverse:
            self.stop()
        self.v = v
        if not self.streaming:
            if self.g.state != "Idle":
                if self.g.state != "Jog":
                    self.g.msg = f"Not jogging: machine state is {self.g.state}"
                return
            # lines sent while a cancelled jog is still braking get flushed by the board, so wait for a fresh Idle
            if self.wait_seq is not None and self.g.status_seq <= self.wait_seq + 1:
                return
            self.wait_seq = None
            self.streaming = True
            self.t_end = time.monotonic()
            self.qpos = self.planned() or self.g.mpos
        now = time.monotonic()
        k = self.segment_time_scale(v)
        while self.t_end < now + self.lead():
            d = [round(c / 60.0 * SEG_DT, 4) if abs(c) >= 0.5 else 0.0 for c in v]
            d = self.clip(self.qpos, d)
            seg = math.sqrt(sum(c * c for c in d))
            if seg == 0:
                if self.pf:
                    # no cancel: the queued moves end exactly at the limit, let them run out
                    axis, sign = self.pf
                    self.pf, self.streaming = None, False
                    self.g.msg = f"Power feed stopped at the {axis}{'+' if sign > 0 else '-'} travel limit"
                return
            self.send_move(self.qpos, d, seg / SEG_DT * 60.0)
            self.t_end = max(self.t_end, now) + SEG_DT / k

    def update(self, s):
        p = self.prev if self.prev is not None else s
        self.prev = s
        if self.buzz_at is not None and time.monotonic() >= self.buzz_at:
            self.buzz_at = None
            self.rumble(1.0, 120)
        down = lambda k: s[k] and not p[k]
        up = lambda k: p[k] and not s[k]

        for key in DIR_KEYS:
            if not s[key]:
                self.consumed.discard(key)

        if down("B") or down("GUIDE"):
            if self.zero_press:
                self.zero_press.clear()
                self.g.msg = "Zeroing cancelled"
            self.stop()
            self.hold = True
            self.prepped = None
            for k in self.used:
                self.used[k] = True
            for key in DIR_KEYS:
                if s[key]:
                    self.consumed.add(key)
        if down("MENU"):
            if self.armed:
                self.disarm()
                self.rumble(1.0, 120)
                self.buzz_at = time.monotonic() + 0.25
            elif s["VIEW"] and CFG["features"]["travel_limits"]:
                self.ref_at = time.monotonic() + LIMIT_SET_HOLD
            elif self.g.state == "Alarm":
                self.unlock_at = time.monotonic() + UNLOCK_HOLD
            else:
                self.armed = True
                self.prepped = None
                self.buzz_at = None
                self.rumble(1.0, 400)
        if self.unlock_at is not None:
            if not s["MENU"] or self.g.state != "Alarm":
                self.unlock_at = None
            elif time.monotonic() >= self.unlock_at:
                self.unlock_at = None
                self.g.unlock()
                self.rumble(1.0, 400)
                self.g.msg = "Unlocked - position may be off after a limit hit, re-home if you can"
        if self.ref_at is not None:
            if not (s["MENU"] and s["VIEW"]):
                self.ref_at = None
            elif time.monotonic() >= self.ref_at:
                self.ref_at = None
                self.set_reference()
        if down("R3"):
            self.axis_lock = not self.axis_lock
            self.rumble(0.5, 80)
        self.spindle_input(s, down, up)
        if not self.armed:
            self.zero_press.clear()
            return

        for k in STEPS:
            if down(k):
                self.used[k] = s["VIEW"]
            elif up(k) and not self.used[k]:
                self.prepped = k

        self.zeroing(s, down, up)

        held = None if s["VIEW"] else next((k for k in STEPS if s[k]), None)
        self.power_feed(s, down, held)
        for key, (axis, sign) in DIR_KEYS.items():
            if self.pf or not down(key) or key in self.consumed:
                continue
            step_key = held or self.prepped
            if step_key is None:
                continue
            self.consumed.add(key)
            if held:
                self.used[held] = True
            else:
                self.prepped = None
            if not self.g.ready():
                self.g.msg = f"Not moving: machine state is {self.g.state}"
                continue
            base = self.planned()
            if base is None:
                self.g.msg = "Not moving: wait until the machine has stopped"
                continue
            d = [0.0, 0.0, 0.0]
            d["XYZ".index(axis)] = round(STEPS[step_key] * sign, 4)
            d = self.clip(base, d)
            if any(d):
                self.send_move(base, d, STEP_FEED)

        if CFG["features"]["return_to_zero"]:
            if s["VIEW"] and s["A"]:
                self.return_to_zero(s)
                if self.rtz is not None:
                    return
            else:
                self.rtz_lock = False
                if self.rtz is not None:
                    self.stop()
                    self.rtz_lock = False
        v = (0.0, 0.0, 0.0) if s["VIEW"] else self.velocity(s)
        if self.hold and all(abs(c) < 1.0 for c in v) and not any(s[k] for k in DIR_KEYS):
            self.hold = False
        self.stream(v)

    def set_reference(self):
        if self.g.state != "Idle":
            self.g.msg = f"Limits not set: machine state is {self.g.state}"
            return
        self.ref, self.ref_session = self.g.mpos, self.g.session
        f = CFG["features"]
        self.rumble(1.0, 400)
        self.g.msg = (f"Travel limits set from here: X +{f['travel_x']:g}, Y +{f['travel_y']:g}, "
                      f"Z -{f['travel_z']:g} mm")

    # return to zero (hold View + A): Z up to the safe height, X / Y to 0, Z down to 0, streamed like a jog
    def return_to_zero(self, s):
        if self.rtz is None:
            if self.rtz_lock or self.hold or self.pf:
                return
            base = self.planned()
            if self.g.state != "Idle" or base is None or (
                    self.wait_seq is not None and self.g.status_seq <= self.wait_seq + 1):
                return
            self.wait_seq = None
            ox, oy, oz = self.g.wco
            z_safe = oz + max(base[2] - oz, CFG["features"]["safe_height"])
            win = self.window()
            if win is not None and z_safe > win[1][2] + 0.0005:
                self.rtz_lock = True
                self.rumble(0.7, 120)
                self.g.msg = "Return to zero off: safe height is above the Z travel limit"
                return
            self.rtz = [0, [((base[0], base[1], z_safe), TRIG_MAX), ((ox, oy, z_safe), LS_MAX),
                            ((ox, oy, oz), TRIG_MAX)]]
            self.qpos, self.streaming, self.t_end = base, True, time.monotonic()
            self.g.msg = "Returning to zero"
        now = time.monotonic()
        phase, targets = self.rtz
        while phase < len(targets) and self.t_end < now + self.lead():
            target, speed = targets[phase]
            d = [t - q for t, q in zip(target, self.qpos)]
            dist = math.sqrt(sum(c * c for c in d))
            if dist < 0.0005:
                phase += 1
                continue
            step = min(dist, speed / 60.0 * SEG_DT)
            d = self.clip(self.qpos, [round(c / dist * step, 4) for c in d] if step < dist else d)
            seg = math.sqrt(sum(c * c for c in d))
            if seg == 0:
                self.stop()
                self.g.msg = "Return to zero stopped at a travel limit"
                return
            k = self.segment_time_scale([c / SEG_DT * 60.0 for c in d])
            self.send_move(self.qpos, d, speed)
            self.t_end = max(self.t_end, now) + seg / (speed / 60.0) / k
        self.rtz[0] = phase
        if phase == len(targets) and self.g.state == "Idle" and self.g.status_seq > self.q_seq + 1:
            self.rtz, self.rtz_lock, self.streaming = None, True, False
            self.rumble(1.0, 400)
            self.g.msg = "At zero"

    def spindle_running(self):
        recently_off = time.monotonic() - self.spindle_off_sent < 1.5
        return self.spindle_cmd or (self.g.spindle_on and not recently_off)

    # motion first, spindle second: M5 is only sent once the board is Idle and SPINDLE_OFF_DELAY has passed (see tick)
    def request_spindle_off(self):
        if self.spindle_running() and self.spindle_off_due is None:
            self.stop()
            self.spindle_off_due = time.monotonic() + SPINDLE_OFF_DELAY

    def tick(self):
        if self.g.limit_err != self.limit_err_seen:
            self.limit_err_seen = self.g.limit_err
            self.rumble(0.7, 120)
        if self.spindle_off_due is None:
            return
        if time.monotonic() >= self.spindle_off_due and self.g.state == "Idle" and not self.streaming:
            self.g.send("M5")
            self.spindle_cmd = False
            self.spindle_off_due = None
            self.spindle_off_sent = time.monotonic()

    def spindle_input(self, s, down, up):
        if not CFG["features"]["spindle"]:
            self.l3 = None
            return
        now = time.monotonic()
        if down("L3"):
            self.l3 = [now, False, False]
        if self.l3 is None:
            return
        if not s["L3"]:
            self.l3 = None
            return
        for key, byte in SPINDLE_OV.items():
            if down(key):
                self.consumed.add(key)
                self.l3[1] = True
                if self.spindle_running():
                    self.g.realtime(byte)
        # off = L3 + B (B itself already stopped the motion); holding L3 never switches a running spindle off
        if down("B") and self.spindle_running():
            self.l3[2] = True
            self.request_spindle_off()
            self.rumble(1.0, 400)
            return
        if self.spindle_running():
            return
        if not self.l3[1] and not self.l3[2] and now - self.l3[0] >= SPINDLE_HOLD:
            self.l3[2] = True
            if not self.armed:
                self.g.msg = "Arm first to start the spindle"
            elif self.g.state != "Idle" or self.streaming:
                self.g.msg = "Stop moving before starting the spindle"
            else:
                self.g.send(f"M3 S{CFG['features']['spindle_rpm']}")
                self.spindle_cmd = True
                self.rumble(1.0, 400)

    # D-pad direction held + LB and RB: constant feed until stop; with power feed enabled the bumpers never jog Z while a D-pad direction is held
    def power_feed(self, s, down, held):
        if self.pf:
            if self.g.state not in ("Idle", "Jog"):
                self.stop()
                self.g.msg = f"Power feed stopped: machine state is {self.g.state}"
            return
        if not CFG["features"]["power_feed"] or s["VIEW"] or held or self.prepped or self.hold:
            return
        dirs = [k for k in ("LEFT", "RIGHT", "UP", "DOWN") if s[k] and k not in self.consumed]
        if len(dirs) == 1 and s["LB"] and s["RB"] and (down("LB") or down("RB")):
            self.pf = DIR_KEYS[dirs[0]]
            for k in DIR_KEYS:
                if s[k]:
                    self.consumed.add(k)
            axis, sign = self.pf
            self.g.msg = f"Power feed {'+' if sign > 0 else '-'}{axis} started"
            self.rumble(1.0, 250)

    # zero on release (< CENTRE_HOLD), centre once CENTRE_HOLD is reached; B cancels a pending press
    def zeroing(self, s, down, up):
        now = time.monotonic()
        for key, ax in ZERO_KEYS.items():
            if down(key) and s["VIEW"]:
                self.consumed.add(key)
                self.zero_press[key] = [now, False]
            if key not in self.zero_press:
                continue
            t0, done = self.zero_press[key]
            if s[key] and not done and now - t0 >= CENTRE_HOLD:
                self.zero_press[key][1] = True
                if ax == "Z":
                    self.g.msg = "Centre finding is for X and Y only"
                    continue
                if self.g.state != "Idle":
                    self.g.msg = f"Not centring: machine state is {self.g.state}"
                    continue
                w = self.g.work_pos()["XYZ".index(ax)]
                self.g.send(f"G10 L20 P0 {ax}{w / 2:.4f}")
                self.g.msg = f"{ax} centred: {w:.3f} -> {w / 2:.3f} (0 is now in the middle)"
                self.rumble(1.0, 300)
            elif up(key):
                del self.zero_press[key]
                if done:
                    continue
                if self.g.state == "Idle":
                    self.g.send(f"G10 L20 P0 {ax}0")
                    self.g.msg = f"{ax} set to zero"
                    self.rumble(0.6, 100)
                else:
                    self.g.msg = f"Not zeroing: machine state is {self.g.state}"

    def step_label(self, s):
        held = next((k for k in STEPS if s[k]), None)
        if held:
            return f"STEP {STEPS[held]:g} mm  held (every press = 1 step)", ACC
        if self.prepped:
            return f"STEP {STEPS[self.prepped]:g} mm  prepared (next press only)", ACC
        n = NAMES
        return f"Steps: <A> {STEPS['A']:g} / <X> {STEPS['X']:g} / <Y> {STEPS['Y']:g} mm", DIM

    def jog_label(self):
        if self.g.state == "Alarm":
            if self.armed:
                return f"ALARM - disarm, then hold {NAMES['MENU']} 2 s to unlock", BAD
            return f"ALARM - hold {NAMES['MENU']} 2 s to unlock", BAD
        if self.pf:
            return "POWER FEED      STOP = <B>", BAD
        if self.rtz is not None:
            return "RETURN TO ZERO      release to stop", ACC
        if self.hold:
            return "STOPPED - release all to jog again", BAD
        if any(abs(c) >= 1.0 for c in self.v):
            return "JOG  " + "   ".join(f"{a} {c:+.0f}" for a, c in zip("XYZ", self.v)) + "  mm/min", ACC
        if self.zero_press:
            return "Hold = centre (X / Y)      Cancel = <B>", ACC
        return f"{NAMES['VIEW']} + direction = zero, hold = centre", DIM


# ================================================================================================
# Drawing primitives (SVG, cached)
# ================================================================================================

_SVG_CACHE = {}


def rgb(c):
    return f"rgb({c[0]},{c[1]},{c[2]})"


# rasterised by SDL_image (nanosvg, anti-aliased) and cached under key
def svg(body, w, h, key=None):
    if key is not None and key in _SVG_CACHE:
        return _SVG_CACHE[key]
    w, h = max(1, int(w)), max(1, int(h))
    doc = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
           f'viewBox="0 0 {w} {h}">{body}</svg>')
    surf = pygame.image.load(io.BytesIO(doc.encode()), "shape.svg")
    try:
        surf = surf.convert_alpha()
    except pygame.error:
        pass
    if key is not None:
        _SVG_CACHE[key] = surf
    return surf


def rrect(scr, rect, fill=None, edge=None, ew=0, radius=0):
    rect = pygame.Rect(rect)
    ins = ew / 2 if edge else 0
    body = (f'<rect x="{ins}" y="{ins}" width="{rect.w - 2 * ins}" height="{rect.h - 2 * ins}" '
            f'rx="{max(0, radius - ins)}" fill="{rgb(fill) if fill else "none"}"'
            + (f' stroke="{rgb(edge)}" stroke-width="{ew}"' if edge else "") + "/>")
    scr.blit(svg(body, rect.w, rect.h, ("rr", rect.w, rect.h, fill, edge, ew, radius)), rect.topleft)


def symbol_svg(key, cx, cy, k, w, col):
    st = f'fill="none" stroke="{rgb(col)}" stroke-width="{w}" stroke-linecap="round" stroke-linejoin="round"'
    if key == "A":
        return (f'<path d="M{cx - k},{cy - k} L{cx + k},{cy + k} M{cx - k},{cy + k} L{cx + k},{cy - k}" {st}/>')
    if key == "B":
        return f'<circle cx="{cx}" cy="{cy}" r="{k}" {st}/>'
    if key == "X":
        q = k * 0.85
        return f'<rect x="{cx - q}" y="{cy - q}" width="{2 * q}" height="{2 * q}" {st}/>'
    return (f'<polygon points="{cx},{cy - k} {cx + k * 1.05},{cy + k * 0.75} {cx - k * 1.05},{cy + k * 0.75}" '
            f'{st}/>')


def pts_attr(pts):
    return " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)


# regular font drawn twice 1 px apart: semi-bold look with any system font
class SemiBold:

    def __init__(self, font):
        self.f = font

    def render(self, text, aa, color, *bg):
        t = self.f.render(text, aa, color)
        out = pygame.Surface((t.get_width() + 1, t.get_height()), pygame.SRCALPHA)
        out.blit(t, (0, 0))
        out.blit(t, (1, 0))
        return out

    def __getattr__(self, name):
        return getattr(self.f, name)

_BOLD = {}


def bold_small():
    if "fs" not in _BOLD:
        _BOLD["fs"] = pygame.font.SysFont("arial", 16 * Z, bold=True)
    return _BOLD["fs"]


# <A> <B> <X> <Y> in text become the face-button letter (Xbox) or drawn symbol (PlayStation)
def rich(font, text, color, sym_color=None):
    h = font.get_height()
    surfs = []
    for i, part in enumerate(re.split(r"<([ABXY])>", text)):
        if i % 2 == 0:
            if part:
                surfs.append(font.render(part, True, color))
        elif LAYOUT and LAYOUT["symbols"]:
            col = sym_color or FACE[part]
            w = int(h * 1.05)
            surfs.append(svg(symbol_svg(part, w / 2, h / 2 + 1, h * 0.33, max(2, h / 8), col), w, h,
                             ("sym", part, h, col)))
        else:
            surfs.append(font.render(NAMES[part] if NAMES else part, True, color))
    out = pygame.Surface((max(1, sum(x.get_width() for x in surfs)), h), pygame.SRCALPHA)
    x = 0
    for srf in surfs:
        out.blit(srf, (x, (h - srf.get_height()) // 2))
        x += srf.get_width()
    return out


# ================================================================================================
# Controller drawing
# ================================================================================================

AXIS_LOCK = [False]
LOG_SCROLL = [0]
LOG_ROWS, LOG_FADE = 3, (1.0, 0.45, 0.2)
LOG_RECT = pygame.Rect(290 * Z, (745 + 136) * Z, 400 * Z, (LOG_ROWS * 22 + 8) * Z)     # message log, scroll with the mouse wheel
PAD_NAME = [""]
_GFX_NAME = ["xbox"]


def gfx_name():
    return _GFX_NAME[0]


def trace_outline(path, step=3.0):
    tok = re.findall(r"[MLCZ]|-?[\d.]+", path)
    pts, cur, i = [], (0.0, 0.0), 0
    while i < len(tok):
        cmd = tok[i]; i += 1
        if cmd == "Z":
            continue
        n = {"M": 1, "L": 1, "C": 3}[cmd]
        xy = [(float(tok[i + 2 * k]), float(tok[i + 2 * k + 1])) for k in range(n)]
        i += 2 * n
        if cmd == "C":
            p0, (p1, p2, p3) = cur, xy
            length = sum(math.dist(a, b) for a, b in ((p0, p1), (p1, p2), (p2, p3)))
            for k in range(1, max(2, int(length / step)) + 1):
                t = k / max(2, int(length / step)); u = 1 - t
                pts.append(tuple(u**3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t**3 * d
                                 for a, b, c, d in zip(p0, p1, p2, p3)))
        else:
            pts.append(xy[0])
        cur = xy[-1]
    return [(round(x), round(y)) for x, y in pts]


def bumper_path(outline, x0, x1, gap):
    top_y = min(y for x, y in outline)
    seg = [(x, y) for x, y in outline if x0 <= x <= x1 and y < top_y + 170]
    seg.sort(key=lambda p: p[0])
    col = {}
    for x, y in seg:
        col[x] = min(y, col.get(x, y))
    xs = sorted(col)
    pts = [(x, col[x]) for x in xs]
    sm = []
    for i in range(len(pts)):
        a, b = max(0, i - 6), min(len(pts), i + 7)
        sm.append((sum(p[0] for p in pts[a:b]) / (b - a), sum(p[1] for p in pts[a:b]) / (b - a)))
    out = []
    for i, (x, y) in enumerate(sm):
        x_a, y_a = sm[max(0, i - 3)]
        x_b, y_b = sm[min(len(sm) - 1, i + 3)]
        tx, ty = x_b - x_a, y_b - y_a
        n = math.hypot(tx, ty) or 1.0
        nx, ny = ty / n, -tx / n
        if ny > 0:
            nx, ny = -nx, -ny
        out.append((x + nx * gap, y + ny * gap))
    return out[::3]


# background, body, division lines, bumpers and stick bases in one cached layer per LB/RB state
def static_layer(gfx, combo):
    k = S * Z
    sw = lambda px: px / k
    parts = [f'<rect width="{CW}" height="{CH}" fill="{rgb(BG)}"/>',
             f'<g transform="translate({OX * Z},{OY * Z}) scale({k})">',
             f'<path d="{gfx["outline"]}" fill="{rgb(BODY_FILL)}" fill-opacity="{BODY_FILL[3] / 255:.3f}"/>']
    for pl in gfx["lines"]:
        parts.append(f'<path d="{pl}" fill="none" stroke="{rgb(LINE)}" '
                     f'stroke-width="{sw(5 * Z)}" stroke-linecap="round" stroke-linejoin="round"/>')
    parts.append(f'<path d="{gfx["outline"]}" fill="none" stroke="{rgb(OUTLINE)}" '
                 f'stroke-width="{sw(2 * Z)}" stroke-linejoin="round"/>')
    for key, on in zip(("LB", "RB"), combo):
        col = rgb(ACC if on else CAP)
        if gfx["name"] == "ps":
            g = f'translate({LAYOUT["w"]},0) scale(-1,1)' if key == "RB" else ""
            parts.append(f'<g transform="{g}"><path d="{PS_BUMPER_L}" fill="{col}" stroke="{rgb(RING)}" '
                         f'stroke-width="{sw(2 * Z)}" stroke-linejoin="round"/></g>')
        else:
            pa = pts_attr(gfx["bump_paths"][key])
            for c, wpx in ((rgb(RING), 13 * Z), (col, 11 * Z)):
                parts.append(f'<polyline points="{pa}" fill="none" stroke="{c}" stroke-width="{sw(wpx)}" '
                             f'stroke-linecap="round" stroke-linejoin="round"/>')
    parts.append("</g>")
    lw = 130 * Z
    lk = lw / LOGO_W
    parts.append(f'<g transform="translate({CW - 22 * Z - lw},{16 * Z}) scale({lk})">'
                 f'<path d="{LOGO_PATH}" fill="{rgb(LOGO_COL)}" fill-rule="evenodd"/></g>')
    for key in ("LS", "RS"):
        x, y, r = SRC[key]
        (cx, cy), r = P(x, y), r * k
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r * 0.97 - Z}" fill="{rgb(CAP)}" stroke="{rgb(RING)}" '
                     f'stroke-width="{2 * Z}"/>')
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r * 0.80}" fill="none" stroke="{rgb(RING)}" '
                     f'stroke-width="{Z}"/>')
    return svg("".join(parts), CW, CH, ("static", gfx["name"], combo))


def sprite(scr, center, half, body_fn, key):
    cx, cy = center
    size = int(2 * half + 4 * Z)
    ox, oy = int(round(cx)) - size // 2, int(round(cy)) - size // 2
    scr.blit(svg(body_fn(size / 2), size, size, key), (ox, oy))


# a clicked stick (L3 / R3) gets a dark accent dimple in the cap
def stick(scr, key, vx, vy, pressed=False):
    x, y, r = SRC[key]
    (cx, cy), r = P(x, y), r * S * Z
    active = vx != 0 or vy != 0
    cap_c = (cx + vx * r * 0.38, cy - vy * r * 0.38)
    fill = ACC if active or pressed else (78, 83, 93)
    inner = rgb(shade(ACC, -90)) if pressed else "none"
    sprite(scr, cap_c, r * 0.56, lambda c: (
        f'<circle cx="{c}" cy="{c}" r="{r * 0.56}" fill="{rgb(fill)}"/>'
        f'<circle cx="{c}" cy="{c}" r="{r * 0.40}" fill="{inner}" stroke="{rgb(RING)}" stroke-width="{2 * Z}"/>'),
        ("cap", round(r, 1), active, pressed, ACC))


def dpad_piece(half, arm, rad, angle):
    pts = [(-arm, -arm), (-half + rad, -arm)]
    for i in range(1, 8):
        a = math.pi / 2 + i * (math.pi / 2) / 8
        pts.append((-half + rad + rad * math.cos(a), -arm + rad - rad * math.sin(a)))
    pts += [(-half, -arm + rad), (-half, arm - rad)]
    for i in range(1, 8):
        a = math.pi + i * (math.pi / 2) / 8
        pts.append((-half + rad + rad * math.cos(a), arm - rad - rad * math.sin(a)))
    pts += [(-half + rad, arm), (-arm, arm), (0, 0)]
    c, sn = math.cos(angle), math.sin(angle)
    return [(x * c - y * sn, x * sn + y * c) for x, y in pts]

DPAD_DIRS = {"LEFT": 0.0, "UP": math.pi / 2, "RIGHT": math.pi, "DOWN": -math.pi / 2}


def dpad(scr, s):
    x, y, half, arm = SRC["DPAD"]
    c = P(x, y)
    half, arm = half * S * Z, arm * S * Z
    for key, ang in DPAD_DIRS.items():
        col = ACC if s[key] else CAP
        piece = dpad_piece(half, arm, 6 * Z, ang)
        sprite(scr, c, half, lambda m, piece=piece, col=col: (
            f'<polygon points="{pts_attr([(m + px, m + py) for px, py in piece])}" fill="{rgb(col)}" '
            f'stroke="{rgb(RING)}" stroke-width="{Z}" stroke-linejoin="round"/>'),
            ("dpad", gfx_name(), key, s[key]))


def face(scr, key, on, font):
    x, y, r = SRC[key]
    c, r = P(x, y), r * S * Z
    fc, sym = FACE[key], (BG if on else FACE[key])

    def body(m):
        out = (f'<circle cx="{m}" cy="{m}" r="{r - 1.5 * Z}" fill="{rgb(fc if on else CAP)}" '
               f'stroke="{rgb(fc)}" stroke-width="{3 * Z}"/>')
        if LAYOUT["symbols"]:
            out += symbol_svg(key, m, m, r * 0.42, 3 * Z, sym)
        return out
    sprite(scr, c, r, body, ("face", gfx_name(), key, on))
    if not LAYOUT["symbols"]:
        t = font.render(key, True, sym)
        scr.blit(t, t.get_rect(center=(int(round(c[0])), int(round(c[1])))))


def small(scr, key, on):
    x, y, r = SRC[key]
    c, r = P(x, y), r * S * Z
    sprite(scr, c, r, lambda m: (f'<circle cx="{m}" cy="{m}" r="{r - Z}" fill="{rgb(ACC if on else CAP)}" '
                                 f'stroke="{rgb(RING)}" stroke-width="{2 * Z}"/>'), ("small", gfx_name(), key, on))


def trigger(scr, key, val, font):
    x, y = SRC[key]
    cx, top = Pi(x, y)
    bw, bh = 22 * Z, 100 * Z
    fill = int((bh - 4 * Z) * val)
    body = f'<rect x="{Z / 2}" y="{Z / 2}" width="{bw - Z}" height="{bh - Z}" rx="{7 * Z}" fill="{rgb(CAP)}"/>'
    if fill > 0:
        body += (f'<rect x="{2 * Z}" y="{bh - 2 * Z - fill}" width="{bw - 4 * Z}" height="{fill}" '
                 f'rx="{min(5 * Z, fill / 2)}" fill="{rgb(ACC)}"/>')
    body += (f'<rect x="{Z / 2}" y="{Z / 2}" width="{bw - Z}" height="{bh - Z}" rx="{7 * Z}" fill="none" '
             f'stroke="{rgb(RING)}" stroke-width="{Z}"/>')
    scr.blit(svg(body, bw, bh, ("trig", fill)), (cx - bw // 2, top))
    t = font.render(NAMES[key], True, ACC if val > 0.02 else TXT)
    scr.blit(t, t.get_rect(midbottom=(cx, top - 4 * Z)))


def readout(scr, s, fs):
    line = (f"L-stick x {s['LX']:+.2f} y {s['LY']:+.2f}     R-stick x {s['RX']:+.2f} y {s['RY']:+.2f}"
            f"     {NAMES['LT']} {s['LT']:.2f}   {NAMES['RT']} {s['RT']:.2f}")
    t = fs.render(line, True, DIM)
    lock = bold_small().render("     AXIS LOCK", True, ACC) if AXIS_LOCK[0] else None
    x = CW // 2 - (t.get_width() + (lock.get_width() if lock else 0)) // 2
    scr.blit(t, (x, 708 * Z))
    if lock:
        scr.blit(lock, (x + t.get_width(), 708 * Z))


def draw_pad(scr, gfx, s, font, fs):
    scr.blit(static_layer(gfx, (s["LB"], s["RB"])), (0, 0))
    for key in ("LB", "RB"):
        t = font.render(NAMES[key], True, ACC if s[key] else TXT)
        scr.blit(t, t.get_rect(center=gfx["labels"][key]))
    trigger(scr, "LT", s["LT"], font)
    trigger(scr, "RT", s["RT"], font)
    stick(scr, "LS", s["LX"], s["LY"], s["L3"])
    stick(scr, "RS", s["RX"], s["RY"], s["R3"])
    dpad(scr, s)
    for k in ("A", "B", "X", "Y"):
        face(scr, k, s[k], font)
    small(scr, "VIEW", s["VIEW"])
    small(scr, "MENU", s["MENU"])
    readout(scr, s, fs)


def build_graphics(name="xbox"):
    set_layout(name)
    _GFX_NAME[0] = name
    _SVG_CACHE.clear()
    if name == "ps":
        bump = trace_outline(PS_BUMPER_L)
        labels = {}
        for key, pts in (("LB", bump), ("RB", [(LAYOUT["w"] - x, y) for x, y in bump])):
            xs = [x for x, y in pts]
            top = min(y for x, y in pts)
            labels[key] = (P((min(xs) + max(xs)) / 2, top)[0], P(0, top)[1] - 22 * Z)
        return {"name": name, "outline": PS_OUTLINE, "lines": PS_LINES, "labels": labels}
    outline = trace_outline(XBOX_OUTLINE)
    paths, labels = {}, {}
    for key in ("LB", "RB"):
        x0, x1 = SRC[key]
        paths[key] = bumper_path(outline, x0, x1, gap=34)
        top = min(p[1] for p in paths[key])
        mid = paths[key][len(paths[key]) // 2]
        labels[key] = (P(mid[0], top)[0], P(mid[0], top)[1] - 26 * Z)
    return {"name": name, "outline": XBOX_OUTLINE, "lines": [], "bump_paths": paths, "labels": labels}


# ================================================================================================
# Status panel
# ================================================================================================

def draw_panel(scr, g, j, s, font, fs, big):
    y0 = 745 * Z
    if j.pf:
        axis, sign = j.pf
        bar = pygame.Rect(40 * Z, 690 * Z, CW - 80 * Z, 40 * Z)
        pygame.draw.rect(scr, BG, bar.inflate(0, 8 * Z))
        rrect(scr, bar, BAD, radius=8 * Z)
        t = rich(font, f"POWER FEED ACTIVE   {'+' if sign > 0 else '-'}{axis}  {DPAD_FEED:g} mm/min      "
                       f"STOP = <B>", TXT, sym_color=TXT)
        scr.blit(t, t.get_rect(center=bar.center))
    pygame.draw.line(scr, CAP, (40 * Z, y0 - 12 * Z), (CW - 40 * Z, y0 - 12 * Z), Z)

    badge = pygame.Rect(40 * Z, y0, 230 * Z, 64 * Z)
    rrect(scr, badge, OKC if j.armed else CAP, radius=12 * Z)
    t = font.render("ARMED" if j.armed else "DISARMED", True, BG if j.armed else TXT)
    scr.blit(t, t.get_rect(center=badge.center))
    for i, txt in enumerate((f"Arm / Disarm = {NAMES['MENU']}", "Stop / Cancel / Deselect = <B>")):
        scr.blit(rich(fs, txt, DIM), (40 * Z, badge.bottom + (8 + 22 * i) * Z))

    col = OKC if g.state in ("Idle", "Jog") else (BAD if g.state in ("Alarm", "Disconnected", "No machine found") else ACC)
    st = font.render(g.state, True, col)
    scr.blit(st, (300 * Z, y0 + 4 * Z))
    lim = j.limits_state()
    if lim is not None:
        t = bold_small().render("LIMITS SET" if lim else "LIMITS NOT SET", True, OKC if lim else BAD)
        scr.blit(t, t.get_rect(topright=(690 * Z, y0 + 10 * Z)))
    info = "   ·   ".join(x for x in (g.port or "-", g.fw, PAD_NAME[0]) if x)
    port = fs.render(info, True, DIM)
    scr.blit(port, (300 * Z, y0 + 40 * Z), pygame.Rect(0, 0, 390 * Z, 30 * Z))

    for i, (name, v) in enumerate(zip("XYZ", g.work_pos())):
        y = y0 + i * 42 * Z
        scr.blit(font.render(name, True, DIM), (720 * Z, y + 2 * Z))
        val = big.render(f"{v:.3f}", True, TXT)
        scr.blit(val, val.get_rect(topright=(CW - 40 * Z, y)))

    if CFG["features"]["spindle"]:
        y = y0 + 3 * 42 * Z
        if "rpm" not in _BOLD:
            _BOLD["rpm"] = pygame.font.SysFont("consolas", 26 * Z, bold=True)
        scr.blit(font.render("S", True, DIM), (720 * Z, y + 2 * Z))
        if j.spindle_off_due is not None:
            txt, col = "STOPPING", BAD
        elif g.spindle_on or j.spindle_cmd:
            txt, col = f"{g.spindle_rpm} rpm", ACC
            if "ov" not in _BOLD:
                _BOLD["ov"] = pygame.font.SysFont("consolas", 21 * Z, bold=True)
            ov = _BOLD["ov"].render(f"{g.spindle_ov}%", True, ACC)
            scr.blit(ov, (750 * Z, y + 7 * Z))
        else:
            txt, col = "off", DIM
        t = _BOLD["rpm"].render(txt, True, col)
        scr.blit(t, t.get_rect(topright=(CW - 40 * Z, y + 3 * Z)))

    label, lc = j.step_label(s)
    jl, jc = j.jog_label()
    clip = pygame.Rect(0, 0, 390 * Z, 30 * Z)
    scr.blit(rich(bold_small() if lc == ACC else fs, label, lc), (300 * Z, y0 + 84 * Z), clip)
    scr.blit(rich(fs, jl, jc), (300 * Z, y0 + 110 * Z), clip)
    rrect(scr, LOG_RECT, PANEL_BG, CAP, Z, 6 * Z)
    entries = list(g.log)[LOG_SCROLL[0]:LOG_SCROLL[0] + LOG_ROWS]
    for i, (_, text) in enumerate(entries):
        col = tuple(round(b + (d - b) * LOG_FADE[i]) for d, b in zip(DIM, PANEL_BG))
        scr.blit(fs.render(text, True, col), (300 * Z, y0 + (142 + 22 * i) * Z), pygame.Rect(0, 0, 380 * Z, 30 * Z))


# ================================================================================================
# Control scheme overlay
# ================================================================================================

CTRL_BTN = pygame.Rect(22 * Z, 14 * Z, 120 * Z, 30 * Z)


def draw_controls_button(scr, fs, hover):
    rrect(scr, CTRL_BTN, CAP, ACC if hover else RING, 2 * Z, 8 * Z)
    t = fs.render("Controls  ?", True, ACC if hover else TXT)
    scr.blit(t, t.get_rect(center=CTRL_BTN.center))


def control_texts():
    sg = lambda v: "+Z" if v > 0 else "-Z"
    lb, rb = DIR_KEYS["LB"][1], DIR_KEYS["RB"][1]
    return {
        "LT": [f"{sg(-SZ)} Variable Speed"],
        "RT": [f"{sg(SZ)} Variable Speed"],
        "LB": [f"{sg(lb)} Constant Speed", "With Step Button: 1 Step"],
        "RB": [f"{sg(rb)} Constant Speed", "With Step Button: 1 Step"],
        "VIEW": ["+ Direction: Zero Axis", "Hold: Centre (X / Y)"]
                + (["+ <A> (Hold): Return to Zero"] if CFG["features"]["return_to_zero"] else [])
                + ([f"+ {NAMES['MENU']} (Hold): Set Limits"] if CFG["features"]["travel_limits"] else []),
        "MENU": ["Arm / Disarm", "Alarm: Hold 2 s = Unlock"],
        "LS": ["X / Y Jog, Fast"] + (["Click: Spindle (See Below)"] if CFG["features"]["spindle"] else []),
        "RS": ["X / Y Jog, Fine", "Click: Axis Lock"],
        "DPAD": ["X / Y Constant Speed", "With Step Button: 1 Step"],
        "Y": [f"Step {STEPS['Y']:g} mm (Hold or Tap)"],
        "X": [f"Step {STEPS['X']:g} mm (Hold or Tap)"],
        "A": [f"Step {STEPS['A']:g} mm (Hold or Tap)"],
        "B": ["Stop / Cancel / Deselect"],
    }


def control_anchors(gfx):
    a = {}
    for k in ("LS", "RS", "Y", "X", "B", "A", "VIEW", "MENU"):
        x, y = SRC[k][0], SRC[k][1]
        a[k] = P(x, y)
    a["DPAD"] = P(SRC["DPAD"][0], SRC["DPAD"][1])
    for k in ("LB", "RB"):
        lx, ly = gfx["labels"][k]
        a[k] = (lx, ly + 26 * Z)
    for k in ("LT", "RT"):
        cx, top = Pi(*SRC[k])
        a[k] = (cx, top + 50 * Z)
    return a


def draw_controls_overlay(scr, gfx, font, fs):
    area_h = 700 * Z
    if "pad_img" not in gfx:
        img = pygame.Surface((CW, CH))
        idle = {k: False for k in BTN}
        idle.update(LX=0.0, LY=0.0, RX=0.0, RY=0.0, LT=0.0, RT=0.0)
        draw_pad(img, gfx, idle, font, fs)
        pygame.draw.rect(img, BG, (CW - 180 * Z, 0, 180 * Z, 44 * Z))
        gfx["pad_img"] = img.subsurface((0, 0, CW, area_h)).copy()
    k = 0.52
    pw, ph = int(CW * k), int(area_h * k)
    ox, oy = (CW - pw) // 2, 130 * Z
    small_pad = pygame.transform.smoothscale(gfx["pad_img"], (pw, ph))
    scr.fill(small_pad.get_at((2, 2)), (0, 0, CW, area_h))
    scr.blit(small_pad, (ox, oy))
    T = lambda p: (ox + p[0] * k, oy + p[1] * k)
    anchors = {key: T(p) for key, p in control_anchors(gfx).items()}
    texts = control_texts()
    title = font.render("CONTROL SCHEME", True, TXT)
    scr.blit(title, title.get_rect(midtop=(CW // 2, 14 * Z)))
    hb = bold_small()
    if "fx" not in _BOLD:
        _BOLD["fx"] = SemiBold(pygame.font.SysFont("arial", 14 * Z))
    fx = _BOLD["fx"]
    lh, hh = fx.get_height(), hb.get_height()
    line_col = lambda key: FACE[key] if key in ("A", "B", "X", "Y") else DIM
    lines = []
    for key, dx in (("VIEW", -95), ("MENU", 95)):
        ax, ay = anchors[key]
        rows = [rich(hb, NAMES[key], ACC)] + [rich(fx, t, TXT) for t in texts[key]]
        top, y = 58 * Z, 58 * Z
        for i, r in enumerate(rows):
            scr.blit(r, r.get_rect(midtop=(ax + dx * Z, y)))
            y += hh if i == 0 else lh
        lines.append((((ax + dx * Z, y + 4 * Z),), (ax, ay), DIM))
    for side, keys in (("L", ("LT", "LB", "LS", "DPAD")),
                       ("R", ("RT", "RB", "Y", "X", "B", "A", "RS"))):
        keys = sorted(keys, key=lambda q: (round(anchors[q][1] / (8 * Z)), -anchors[q][0]))
        tops, prev_bottom = [], 120 * Z
        for key in keys:
            h = hh + lh * len(texts[key]) + (4 * Z if LAYOUT["symbols"] and key in ("A", "B", "X", "Y") else 0)
            want = anchors[key][1] - hh // 2
            top = max(want, prev_bottom + 18 * Z)
            tops.append(top)
            prev_bottom = top + h
        over = prev_bottom - 600 * Z
        if over > 0:
            tops = [t - over for t in tops]
        edge = ox - 10 * Z if side == "L" else ox + pw + 10 * Z
        blocks = []
        for key in keys:
            name = f"<{key}>" if key in ("A", "B", "X", "Y") else {
                "LS": "Left Stick", "RS": "Right Stick", "DPAD": "D-Pad"}.get(key, NAMES.get(key, key))
            blocks.append((key, rich(hb, name, ACC), [rich(fx, t, TXT) for t in texts[key]]))
        wmax = max(max([h.get_width()] + [r.get_width() for r in rows]) for _, h, rows in blocks)
        dot_x = 24 * Z + wmax + 10 * Z if side == "L" else CW - 24 * Z - wmax - 10 * Z
        dot_x = min(dot_x, edge - 8 * Z) if side == "L" else max(dot_x, edge + 8 * Z)
        for (key, head, rows), top in zip(blocks, tops):
            ly = top + hh / 2
            if side == "L":
                scr.blit(head, head.get_rect(midright=(dot_x - 6 * Z, ly)))
            else:
                scr.blit(head, head.get_rect(midleft=(dot_x + 6 * Z, ly)))
            y = top + hh + (4 * Z if LAYOUT["symbols"] and key in ("A", "B", "X", "Y") else 0)
            for r in rows:
                if side == "L":
                    scr.blit(r, r.get_rect(topright=(dot_x - 6 * Z, y)))
                else:
                    scr.blit(r, (dot_x + 6 * Z, y))
                y += lh
            lines.append((((dot_x, ly), (edge, ly)), anchors[key], line_col(key)))
    body = "".join(f'<polyline points="{pts_attr(list(e) + [a])}" fill="none" stroke="{rgb(c)}" '
                   f'stroke-width="{1.5 * Z}" stroke-linecap="round" stroke-linejoin="round"/>'
                   f'<circle cx="{e[0][0]:.1f}" cy="{e[0][1]:.1f}" r="{2 * Z}" fill="{rgb(c)}"/>'
                   f'<circle cx="{a[0]:.1f}" cy="{a[1]:.1f}" r="{3.5 * Z}" fill="{rgb(ACC)}"/>' for e, a, c in lines)
    scr.blit(svg(body, CW, area_h, ("ctrl_lines", gfx["name"], tuple(lines))), (0, 0))
    foot = rich(fx, f"Power Feed (Enable in Settings > Advanced): Hold a D-Pad Direction, Then Press "
                    f"{NAMES['LB']} + {NAMES['RB']}   -   Stop with <B>", DIM)
    scr.blit(foot, foot.get_rect(midtop=(CW // 2, 625 * Z)))
    foot2 = rich(fx, "Step Buttons: Hold = Every Direction Press Moves One Step,  Tap = Only the Next Press",
                 DIM)
    scr.blit(foot2, foot2.get_rect(midtop=(CW // 2, 652 * Z)))
    if CFG["features"]["spindle"]:
        foot3 = rich(fx, "Spindle: Hold Left Stick Click = On,  Left Stick Click + <B> = Off,  Left Stick Click + D-Pad = RPM "
                         "\u00b110 % (Up / Down)  \u00b11 % (Right / Left)", DIM)
        scr.blit(foot3, foot3.get_rect(midtop=(CW // 2, 679 * Z)))


# ================================================================================================
# Settings panel
# ================================================================================================

class Settings:

    ROW, HEAD, BOX_W, BOX_H = 28, 33, 120, 25
    PLOT_H = 92

    def __init__(self, grbl):
        self.g = grbl
        self.editing = None
        self.text = ""
        self.msg, self.msg_bad = "", False
        self.hits = []
        self.version = 0
        self.confirm = None
        self.layout_changed = False
        self.colors_changed = False
        self.picker = None
        self.scroll = 0
        self.content_h = H

    def items(self):
        n = NAMES
        return [
            ("head", "CONNECTION"),
            ("choice", "connection", "com_port", "Port"),
            ("num", "connection", "baud", "Baud Rate"),
            ("text", "connection", "wifi_address", "WiFi Address"),
            ("head", "CONTROLLER"),
            ("choice", "controller", "layout", "Layout"),
            ("num", "controller", "stick_deadzone", "Stick Deadzone"),
            ("num", "controller", "trigger_deadzone", "Trigger Deadzone"),
            ("head", "DIRECTIONS"),
            ("bool", "directions", "invert_x", "Invert X"),
            ("bool", "directions", "invert_y", "Invert Y"),
            ("bool", "directions", "invert_z", "Invert Z"),
            ("head", "STEP SIZES  (mm)"),
            ("num", "steps", "bottom_button_mm", "Step <A>"),
            ("num", "steps", "left_button_mm", "Step <X>"),
            ("num", "steps", "top_button_mm", "Step <Y>"),
            ("num", "steps", "feed", "Step Feed  (mm/min)"),
            ("head", "JOG SPEEDS  (mm/min)"),
            ("num", "jog_speeds", "dpad", "D-Pad"),
            ("num", "jog_speeds", "bumpers", f"{n['LB']} / {n['RB']}"),
            ("range", "jog_speeds", "left_stick", "Left Stick  min - max"),
            ("range", "jog_speeds", "right_stick", "Right Stick  min - max"),
            ("range", "jog_speeds", "trigger", f"{n['LT']} / {n['RT']}  min - max"),
            ("head", "RESPONSE CURVE  (1 = Linear, 5 = Finest)"),
            ("num", "response", "stick_curve", "Sticks"),
            ("num", "response", "trigger_curve", "Triggers"),
            ("head", "ADVANCED"),
            ("bool", "safety", "disable_limits", "Disable Value Limits"),
            ("bool", "features", "power_feed", "Enable Power Feed"),
            ("bool", "features", "spindle", "Enable Spindle Control"),
            ("num", "features", "spindle_rpm", "Spindle Speed  (rpm)"),
            ("bool", "features", "travel_limits", "Enable Travel Limits"),
            ("num", "features", "travel_x", "Travel X  (mm)"),
            ("num", "features", "travel_y", "Travel Y  (mm)"),
            ("num", "features", "travel_z", "Travel Z  (mm)"),
            ("bool", "features", "return_to_zero", "Enable Return to Zero"),
            ("num", "features", "safe_height", "Safe Height  (mm)"),
            ("head", "CUSTOMIZE UI"),
            ("color", "ui", "background", "Background"),
            ("color", "ui", "accent", "Accent Colour"),
        ]

    def draw(self, full, title_font, fs, fb, armed):
        self.hits = []
        scr = full.subsurface((0, 0, PANEL_W * Z, CH))
        scr.fill(PANEL_BG)
        x0, xr = 28 * Z, (PANEL_W - 28) * Z
        off = self.scroll
        Y = lambda y: (y - off) * Z

        def hit(r, item):
            if r.bottom > 0 and r.top < CH:
                self.hits.append((r, item))

        y = 82
        val_col = DIM if armed else TXT
        for it in self.items():
            kind = it[0]
            if kind == "head":
                y += 10
                scr.blit(fb.render(it[1], True, DIM), (x0, Y(y)))
                y += self.HEAD - 10
                continue
            sec, key, label = it[1], it[2], it[3]
            scr.blit(rich(fs, label, TXT if not armed else DIM), (x0, Y(y + 3)))
            if kind == "range":
                bw = 54
                for i, suffix in enumerate(("_min", "_max")):
                    r = pygame.Rect(xr - (bw + (bw + 12) * (1 - i)) * Z, Y(y), bw * Z, self.BOX_H * Z)
                    self.box(scr, r, sec, key + suffix, fs, val_col)
                    hit(r, ("num", sec, key + suffix, label))
                scr.blit(fs.render("-", True, DIM), (xr - (bw + 9) * Z, Y(y + 2)))
            elif kind == "color":
                r = pygame.Rect(xr - self.BOX_W * Z, Y(y), self.BOX_W * Z, self.BOX_H * Z)
                rrect(scr, r, CAP, RING, 2 * Z, 6 * Z)
                v = CFG[sec][key]
                name = v
                sw = pygame.Rect(r.x + 6 * Z, r.y + 5 * Z, 15 * Z, r.h - 10 * Z)
                rrect(scr, sw, hex_rgb(v), RING, Z, 3 * Z)
                t = fs.render(name, True, val_col)
                scr.blit(t, t.get_rect(midright=(r.right - 8 * Z, r.centery)))
                hit(r, it)
            elif kind == "bool":
                r = pygame.Rect(xr - 24 * Z, Y(y + 1), 24 * Z, 24 * Z)
                if CFG[sec][key]:
                    rrect(scr, r, val_col, radius=4 * Z)
                    tick = svg(f'<polyline points="{5 * Z},{12 * Z} {10 * Z},{18 * Z} {19 * Z},{6 * Z}" '
                               f'fill="none" stroke="{rgb(PANEL_BG)}" stroke-width="{3 * Z}" '
                               f'stroke-linecap="round" stroke-linejoin="round"/>', r.w, r.h, ("tick", r.w))
                    scr.blit(tick, r.topleft)
                else:
                    rrect(scr, r, None, val_col, 2 * Z, 4 * Z)
                hit(r, it)
            else:
                bw = 170 if kind == "text" else self.BOX_W
                r = pygame.Rect(xr - bw * Z, Y(y), bw * Z, self.BOX_H * Z)
                self.box(scr, r, sec, key, fs, val_col)
                hit(r, it)
            y += self.ROW
            if key == "power_feed":
                col = BAD if CFG["features"]["power_feed"] else DIM
                scr.blit(rich(fs, "Runs until <B> is pressed", col, sym_color=col), (x0, Y(y)))
                y += 24
            if key == "spindle":
                col = BAD if CFG["features"]["spindle"] else DIM
                scr.blit(rich(fs, "Hold L3: On,  L3 + <B>: Off", col, sym_color=col), (x0, Y(y)))
                y += 24
            if key == "wifi_address":
                scr.blit(fs.render("FluidNC only, used when Port = WiFi", True, DIM), (x0, Y(y)))
                y += 24
            if key == "travel_limits":
                col = BAD if CFG["features"]["travel_limits"] else DIM
                for line in ("Set: jog to lowest X / Y with Z at the top,",
                             f"then hold {NAMES['VIEW']} + {NAMES['MENU']} (disarmed)"):
                    scr.blit(fs.render(line, True, col), (x0, Y(y)))
                    y += 22
                y += 2
            if key == "return_to_zero":
                col = BAD if CFG["features"]["return_to_zero"] else DIM
                scr.blit(rich(fs, f"Hold {NAMES['VIEW']} + <A>: moves while held", col, sym_color=col), (x0, Y(y)))
                y += 24
            if key == "disable_limits" and (CFG["safety"]["disable_limits"] or self.confirm == "limits"):
                txt = ("Click again to turn the limits off" if self.confirm == "limits"
                       else "Limits off - check every value before arming")
                scr.blit(fs.render(txt, True, BAD), (x0, Y(y)))
                y += 24
        y += 12
        r = pygame.Rect(x0, Y(y), xr - x0, 32 * Z)
        rrect(scr, r, CAP, BAD if self.confirm == "reset" else RING, 2 * Z, 6 * Z)
        lbl = "Click Again to Reset ALL Settings" if self.confirm == "reset" else "Reset to Defaults"
        t = fs.render(lbl, True, val_col)
        scr.blit(t, t.get_rect(center=r.center))
        hit(r, ("reset",))
        y += 64
        scr.blit(fb.render("RESPONSE PLOTS  (speed vs. travel)", True, DIM), (x0, Y(y)))
        y += 30
        n = NAMES
        for title, dz, vmin, vmax, curve in (
                ("Left Stick", STICK_DEADZONE, LS_MIN, LS_MAX, STICK_CURVE),
                ("Right Stick", STICK_DEADZONE, RS_MIN, RS_MAX, STICK_CURVE),
                (f"{n['LT']} / {n['RT']}", TRIGGER_DEADZONE, TRIG_MIN, TRIG_MAX, TRIG_CURVE)):
            y = self.plot(scr, fs, x0, xr, Y, y, title, dz, vmin, vmax, curve)
        self.content_h = y + 20
        pygame.draw.rect(scr, PANEL_BG, (0, 0, PANEL_W * Z, 84 * Z))
        if self.scroll > 0:
            pygame.draw.line(scr, GRID, (0, 84 * Z - Z), (PANEL_W * Z, 84 * Z - Z), Z)
        scr.blit(title_font.render("SETTINGS", True, TXT), (x0, 26 * Z))
        if armed:
            sub, col = "Disarm to change settings", ACC
        elif self.msg:
            sub, col = self.msg, (BAD if self.msg_bad else DIM)
        else:
            sub, col = "Click a value to change it - saved at once", DIM
        scr.blit(fs.render(sub, True, col), (x0, 58 * Z), pygame.Rect(0, 0, xr - x0, 30 * Z))
        if self.content_h > H:
            vis = H / self.content_h
            bh = max(30, int(H * vis))
            by = int((H - bh) * self.scroll / (self.content_h - H))
            rrect(scr, ((PANEL_W - 8) * Z, by * Z, 4 * Z, bh * Z), RING, radius=2 * Z)
        pygame.draw.line(full, RING, (PANEL_W * Z - Z, 0), (PANEL_W * Z - Z, CH), Z)

    def plot(self, scr, fs, x0, xr, Y, y, title, dz, vmin, vmax, curve):
        scr.blit(fs.render(title, True, TXT), (x0, Y(y)))
        lab = fs.render(f"max {vmax:g} mm/min", True, DIM)
        scr.blit(lab, lab.get_rect(topright=(xr, Y(y))))
        y += 26
        left, right = x0 + 34 * Z, xr
        top, bot = Y(y), Y(y + self.PLOT_H)
        w, h = right - left, bot - top
        if dz > 0:
            pygame.draw.rect(scr, BAND, (left, top, int(w * dz), h))
        for f in (0.5, 1.0):
            gy = bot - int(h * f)
            pygame.draw.line(scr, GRID, (left, gy), (right, gy), Z)
        pygame.draw.line(scr, RING, (left, bot), (right, bot), Z)
        pygame.draw.line(scr, RING, (left, top), (left, bot), Z)
        for f, txt in ((0, "0"), (1, f"{vmax:g}")):
            t = fs.render(txt, True, DIM)
            scr.blit(t, t.get_rect(midright=(left - 6 * Z, bot - int(h * f))))
        pts = []
        for i in range(121):
            r = i / 120
            if r <= dz:
                v = 0.0
            else:
                m = (r - dz) / (1 - dz)
                v = vmin + (vmax - vmin) * m ** curve
            pts.append((left + int(w * r), bot - int(h * v / vmax)))
            if r <= dz < (i + 1) / 120 and vmin > 0:
                pts.append((left + int(w * dz), bot))
        x0p, y0p = min(p[0] for p in pts) - 2 * Z, min(p[1] for p in pts) - 2 * Z
        local = [(px - x0p, py - y0p) for px, py in pts]
        wpx = max(p[0] for p in local) + 2 * Z
        hpx = max(p[1] for p in local) + 2 * Z
        curve_img = svg(f'<polyline points="{pts_attr(local)}" fill="none" stroke="{rgb(ACC)}" '
                        f'stroke-width="{2 * Z}" stroke-linejoin="round" stroke-linecap="round"/>',
                        wpx, hpx, ("plot", tuple(local)))
        scr.blit(curve_img, (x0p, y0p))
        y += self.PLOT_H + 6
        for f, txt in ((0, "0 %"), (dz, ""), (1, "100 %")):
            if txt:
                t = fs.render(txt, True, DIM)
                scr.blit(t, t.get_rect(topright=(right, Y(y))) if f else (left - 4 * Z, Y(y)))
        if dz > 0:
            t = fs.render("deadzone", True, DIM)
            if t.get_width() < w * dz + 40 * Z:
                scr.blit(t, (left + 4 * Z, top + 4 * Z))
        return y + 34

    def box(self, scr, r, sec, key, fs, col):
        editing = self.editing == (sec, key)
        rrect(scr, r, CAP, ACC if editing else RING, 2 * Z, 6 * Z)
        v = CFG[sec][key]
        txt = self.text + "|" if editing else (f"{v:g}" if isinstance(v, float) else str(v))
        t = fs.render(txt, True, col)
        scr.blit(t, t.get_rect(midright=(r.right - 8 * Z, r.centery)))

    def say(self, msg, bad=False):
        self.msg, self.msg_bad = msg, bad
        self.version += 1

    def wheel(self, dy):
        self.scroll = max(0, min(self.content_h - H, self.scroll - dy * 40))
        self.version += 1

    def click(self, pos, armed, button=1):
        hit = next((it for r, it in self.hits if r.collidepoint(pos)), None)
        if self.editing and (hit is None or hit[1:3] != self.editing):
            self.commit()
        if hit is None:
            return
        if armed:
            self.say("Disarm (Menu / Options) to change settings", True)
            return
        kind = hit[0]
        waiting, self.confirm = self.confirm, None
        if kind == "reset":
            if waiting == "reset":
                import copy
                self.store(copy.deepcopy(DEFAULTS), "All settings reset to defaults")
            else:
                self.confirm = "reset"
                self.version += 1
        elif kind == "bool" and hit[2] == "disable_limits":
            if CFG["safety"]["disable_limits"]:
                self.set("safety", "disable_limits", False)
            elif waiting == "limits":
                self.set("safety", "disable_limits", True)
            else:
                self.confirm = "limits"
                self.version += 1
        elif kind == "bool":
            self.set(hit[1], hit[2], not CFG[hit[1]][hit[2]])
        elif kind == "color":
            self.picker = ColorPicker(self, hit[2])
            self.version += 1
        elif kind == "choice":
            sec, key = hit[1], hit[2]
            if key == "layout":
                opts = list(LIMITS[sec][key])
            else:
                opts = ["auto"] + [p.device for p in serial.tools.list_ports.comports()] + ["WiFi"]
            cur = CFG[sec][key]
            i = opts.index(cur) if cur in opts else 0
            self.set(sec, key, opts[(i + (1 if button != 3 else -1)) % len(opts)])
        elif kind in ("num", "text"):
            self.editing = (hit[1], hit[2])
            v = CFG[hit[1]][hit[2]]
            self.text = f"{v:g}" if isinstance(v, float) else str(v)
            self.version += 1

    def key(self, e):
        if not self.editing:
            return
        if e.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.commit()
        elif e.key == pygame.K_ESCAPE:
            self.editing = None
        elif e.key == pygame.K_BACKSPACE:
            self.text = self.text[:-1]
        elif self.editing == ("connection", "wifi_address"):
            if e.unicode and (e.unicode.isalnum() or e.unicode in ".:-_") and len(self.text) < 40:
                self.text += e.unicode
        elif e.unicode and e.unicode in "0123456789.,-" and len(self.text) < 10:
            self.text += "." if e.unicode == "," else e.unicode
        self.version += 1

    def commit(self):
        sec, key = self.editing
        self.editing = None
        self.version += 1
        if LIMITS[sec][key] is str:
            self.set(sec, key, self.text.strip())
            return
        try:
            v = float(self.text)
        except ValueError:
            self.say(f"'{self.text}' is not a number", True)
            return
        lo, hi = limit_for(sec, key, CFG["safety"]["disable_limits"])
        capped = min(max(v, lo), hi)
        if isinstance(DEFAULTS[sec][key], int):
            capped = int(round(capped))
        if key.endswith(("_min", "_max")):
            base = key[:-4]
            lo_v = capped if key.endswith("_min") else CFG[sec][base + "_min"]
            hi_v = capped if key.endswith("_max") else CFG[sec][base + "_max"]
            if lo_v > hi_v:
                self.say("Min must not be above max", True)
                return
        self.set(sec, key, capped, f"Capped at {capped:g}" if capped != v else "Saved")

    def set(self, sec, key, value, msg="Saved"):
        import copy
        cfg = copy.deepcopy(CFG)
        cfg[sec][key] = value
        self.store(cfg, msg)

    def store(self, cfg, msg):
        old = CFG
        notes = []
        cfg = normalize(cfg, notes)
        save_config(cfg)
        apply_config(cfg)
        if old["connection"] != cfg["connection"]:
            self.g.reconnect()
        if old["controller"]["layout"] != cfg["controller"]["layout"]:
            self.layout_changed = True
        if old["ui"] != cfg["ui"]:
            apply_colors(cfg)
            self.colors_changed = True
        if notes:
            self.say(notes[0].replace("config: ", ""), True)
        else:
            self.say(msg)


# ================================================================================================
# Colour picker
# ================================================================================================

PICK_BOX = pygame.Rect(140 * Z, 60 * Z, 720 * Z, 494 * Z)
PICK_MAP = pygame.Rect(180 * Z, 118 * Z, 640 * Z, 300 * Z)
PICK_DARK = pygame.Rect(180 * Z, 438 * Z, 640 * Z, 26 * Z)
PICK_SWATCH = pygame.Rect(180 * Z, 490 * Z, 90 * Z, 40 * Z)
PICK_HEX = pygame.Rect(290 * Z, 490 * Z, 170 * Z, 40 * Z)
PICK_DEFAULT = pygame.Rect(560 * Z, 490 * Z, 120 * Z, 40 * Z)
PICK_CLOSE = pygame.Rect(700 * Z, 490 * Z, 120 * Z, 40 * Z)
_MAP_CACHE = {}


class ColorPicker:

    def __init__(self, settings, key):
        self.st, self.key = settings, key
        self.h, self.s, self.v = colorsys.rgb_to_hsv(*[c / 255 for c in hex_rgb(CFG["ui"][key])])
        self.drag = None
        self.text = CFG["ui"][key]
        self.typing = False

    def hex(self):
        r, g, b = colorsys.hsv_to_rgb(self.h, self.s, self.v)
        return "#{:02X}{:02X}{:02X}".format(round(r * 255), round(g * 255), round(b * 255))

    def apply(self):
        self.text = self.hex()
        self.st.set("ui", self.key, self.text, "Colour saved")

    def mouse(self, pos, kind):
        if kind == "down":
            if PICK_MAP.collidepoint(pos):
                self.drag = "map"
            elif PICK_DARK.inflate(0, 16 * Z).collidepoint(pos):
                self.drag = "dark"
            elif PICK_HEX.collidepoint(pos):
                self.typing, self.text = True, ""
            elif PICK_DEFAULT.collidepoint(pos):
                self.text = DEFAULTS["ui"][self.key]
                self.h, self.s, self.v = colorsys.rgb_to_hsv(*[c / 255 for c in hex_rgb(self.text)])
                self.apply()
            elif PICK_CLOSE.collidepoint(pos) or not PICK_BOX.collidepoint(pos):
                return "close"
            if self.drag:
                self.typing = False
        if self.drag and kind in ("down", "drag", "up"):
            if self.drag == "map":
                self.h = min(max((pos[0] - PICK_MAP.x) / PICK_MAP.w, 0.0), 0.999)
                self.s = 1.0 - min(max((pos[1] - PICK_MAP.y) / PICK_MAP.h, 0.0), 1.0)
            else:
                self.v = min(max((pos[0] - PICK_DARK.x) / PICK_DARK.w, 0.0), 1.0)
            self.text = self.hex()
            if kind == "up":
                self.drag = None
                self.apply()
        if kind != "move":
            self.st.version += 1

    def key_input(self, e):
        if not self.typing:
            if e.key == pygame.K_ESCAPE:
                return "close"
            return None
        if e.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            t = self.text if self.text.startswith("#") else "#" + self.text
            if re.fullmatch(r"#[0-9a-fA-F]{6}", t):
                self.h, self.s, self.v = colorsys.rgb_to_hsv(*[c / 255 for c in hex_rgb(t)])
                self.typing = False
                self.apply()
            else:
                self.st.say("Enter a colour as #RRGGBB, e.g. #FFAA28", True)
        elif e.key == pygame.K_ESCAPE:
            self.typing, self.text = False, self.hex()
        elif e.key == pygame.K_BACKSPACE:
            self.text = self.text[:-1]
        elif e.unicode and e.unicode in "#0123456789abcdefABCDEF" and len(self.text) < 7:
            self.text += e.unicode.upper()
        self.st.version += 1
        return None

    def colour_map(self):
        key = (round(self.v, 2), PICK_MAP.size)
        if key not in _MAP_CACHE:
            w, h = 160, 75
            img = pygame.Surface((w, h))
            for x in range(w):
                for y in range(h):
                    r, g, b = colorsys.hsv_to_rgb(x / (w - 1), 1 - y / (h - 1), self.v)
                    img.set_at((x, y), (int(r * 255), int(g * 255), int(b * 255)))
            _MAP_CACHE.clear()
            _MAP_CACHE[key] = pygame.transform.smoothscale(img, PICK_MAP.size)
        return _MAP_CACHE[key]

    def draw(self, scr, font, fs):
        rrect(scr, PICK_BOX, PANEL_BG, RING, 2 * Z, 14 * Z)
        title = "Background Colour" if self.key == "background" else "Accent Colour"
        scr.blit(font.render(title, True, TXT), (PICK_MAP.x, PICK_BOX.y + 16 * Z))
        scr.blit(self.colour_map(), PICK_MAP.topleft)
        pygame.draw.rect(scr, RING, PICK_MAP, Z)
        mx = PICK_MAP.x + self.h * PICK_MAP.w
        my = PICK_MAP.y + (1 - self.s) * PICK_MAP.h
        pygame.draw.circle(scr, (0, 0, 0), (int(mx), int(my)), 9 * Z, 2 * Z)
        pygame.draw.circle(scr, (255, 255, 255), (int(mx), int(my)), 7 * Z, 2 * Z)
        steps = 64
        for i in range(steps):
            r, g, b = colorsys.hsv_to_rgb(self.h, self.s, i / (steps - 1))
            x0 = PICK_DARK.x + PICK_DARK.w * i // steps
            x1 = PICK_DARK.x + PICK_DARK.w * (i + 1) // steps
            pygame.draw.rect(scr, (int(r * 255), int(g * 255), int(b * 255)), (x0, PICK_DARK.y, x1 - x0, PICK_DARK.h))
        pygame.draw.rect(scr, RING, PICK_DARK, Z)
        hx = PICK_DARK.x + self.v * PICK_DARK.w
        rrect(scr, (int(hx) - 5 * Z, PICK_DARK.y - 6 * Z, 10 * Z, PICK_DARK.h + 12 * Z), TXT, (0, 0, 0), Z, 3 * Z)
        rrect(scr, PICK_SWATCH, hex_rgb(self.hex()), RING, 2 * Z, 6 * Z)
        rrect(scr, PICK_HEX, CAP, ACC if self.typing else RING, 2 * Z, 6 * Z)
        t = fs.render(self.text + ("|" if self.typing else ""), True, TXT)
        scr.blit(t, t.get_rect(midleft=(PICK_HEX.x + 12 * Z, PICK_HEX.centery)))
        for r, label in ((PICK_DEFAULT, "Default"), (PICK_CLOSE, "Close")):
            rrect(scr, r, CAP, RING, 2 * Z, 6 * Z)
            t = fs.render(label, True, TXT)
            scr.blit(t, t.get_rect(center=r.center))


# ================================================================================================
# Main loop
# ================================================================================================

FOCUS_LOST = tuple(getattr(pygame, n) for n in ("WINDOWFOCUSLOST", "WINDOWMINIMIZED") if hasattr(pygame, n))
FOCUS_GAINED = tuple(getattr(pygame, n) for n in ("WINDOWFOCUSGAINED",) if hasattr(pygame, n))


# controller or window focus lost: stop motion, end power feed, disarm; spindle off follows after motion
def safety_stop(jog, grbl, reason):
    if jog.armed or jog.pf or jog.streaming:
        jog.disarm()
        jog.prev = None
        grbl.msg = f"{reason} - motion stopped, disarmed"
    if CFG["features"]["spindle"] and jog.spindle_running() and jog.spindle_off_due is None:
        jog.request_spindle_off()
        grbl.msg = f"{reason} - motion stopped, spindle stopping, disarmed"


def window_scale():
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
        return max(1.0, ctypes.windll.user32.GetDpiForSystem() / 96.0)
    except Exception:
        return 1.0


def main():
    ui = window_scale()
    pygame.init()
    sdlc.init()
    try:
        dw, dh = pygame.display.get_desktop_sizes()[0]
        ui = min(ui, 0.95 * dw / TW, 0.9 * dh / H)
    except Exception:
        pass
    windowed = (int(TW * ui), int(H * ui))
    win = pygame.display.set_mode(windowed, pygame.RESIZABLE)
    fullscreen = False
    pygame.display.set_caption(f"JogPad CNC v{VERSION} - gamepad jogging for Grbl / grblHAL")
    full = pygame.Surface((TW * Z, CH))
    canvas = full.subsurface((PANEL_W * Z, 0, CW, CH))
    font = pygame.font.SysFont("arial", 24 * Z, bold=True)
    fs = SemiBold(pygame.font.SysFont("arial", 16 * Z))
    big = pygame.font.SysFont("consolas", 30 * Z, bold=True)
    gfx = build_graphics("xbox" if CONTROLLER_LAYOUT == "auto" else CONTROLLER_LAYOUT)
    clock = pygame.time.Clock()
    pad = None
    grbl = Grbl()
    jog = Jogger(grbl, lambda: pad)
    settings = Settings(grbl)
    title_font = pygame.font.SysFont("arial", 22 * Z, bold=True)
    fb = pygame.font.SysFont("arial", 14 * Z, bold=True)
    last = object()
    last_draw = 0.0
    log_seen = 0
    focused = True

    # the UI keeps its proportions and is scaled to fit: settings panel at the top left, controller centred in the rest
    def view_rects():
        ww, wh = win.get_size()
        k = min(ww / (TW * Z), wh / CH)
        pw, cw, h = max(1, int(PANEL_W * Z * k)), max(1, int(CW * k)), max(1, int(CH * k))
        y = 0
        return k, pygame.Rect(0, y, pw, h), pygame.Rect(pw + (ww - pw - cw) // 2, y, cw, h)

    def to_full(p):
        k, pr, cr = view_rects()
        if p[0] < pr.right:
            return p[0] / k, (p[1] - pr.y) / k
        if cr.left <= p[0] < cr.right:
            return PANEL_W * Z + (p[0] - cr.x) / k, (p[1] - cr.y) / k
        return -10 ** 6, -10 ** 6

    running = True
    while running:
        for e in pygame.event.get():
            if e.type == pygame.QUIT:
                running = False
            elif e.type == pygame.KEYDOWN and (e.key == pygame.K_F11 or (
                    e.key == pygame.K_ESCAPE and fullscreen and not settings.editing and not settings.picker)):
                fullscreen = not fullscreen
                if fullscreen:
                    windowed = win.get_size()
                    win = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
                else:
                    win = pygame.display.set_mode(windowed, pygame.RESIZABLE)
                last = object()
            elif e.type in (pygame.VIDEORESIZE, getattr(pygame, "WINDOWSIZECHANGED", -1)):
                last = object()
            elif e.type == pygame.CONTROLLERDEVICEREMOVED:
                safety_stop(jog, grbl, "Controller disconnected")
                pad = None
            elif e.type == pygame.CONTROLLERDEVICEADDED:
                pad = None
            elif e.type in FOCUS_LOST:
                focused = False
                safety_stop(jog, grbl, "Window lost focus")
            elif e.type in FOCUS_GAINED:
                focused = True
            elif e.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION):
                pos = to_full(e.pos)
                pad_pos = (pos[0] - PANEL_W * Z, pos[1])
                if settings.picker and (jog.armed or settings.picker.mouse(
                        pad_pos, {pygame.MOUSEBUTTONDOWN: "down", pygame.MOUSEBUTTONUP: "up"}.get(
                            e.type, "drag" if e.type == pygame.MOUSEMOTION and e.buttons[0] else "move")) == "close"):
                    settings.picker = None
                    settings.version += 1
                    if e.type == pygame.MOUSEBUTTONDOWN and pos[0] < PANEL_W * Z:
                        settings.click(pos, jog.armed, e.button)
                elif e.type == pygame.MOUSEBUTTONDOWN and e.button in (1, 3) and not settings.picker:
                    settings.click(pos, jog.armed, e.button)
            elif e.type == pygame.KEYDOWN:
                if settings.picker:
                    if settings.picker.key_input(e) == "close":
                        settings.picker = None
                        settings.version += 1
                else:
                    settings.key(e)
            elif e.type == pygame.MOUSEWHEEL:
                mx, my = to_full(pygame.mouse.get_pos())
                if mx < PANEL_W * Z:
                    settings.wheel(e.y)
                elif LOG_RECT.collidepoint(mx - PANEL_W * Z, my):
                    LOG_SCROLL[0] = max(0, min(len(grbl.log) - 1, LOG_SCROLL[0] - e.y))

        if jog.armed and settings.editing:
            settings.editing = None
            settings.version += 1
        if settings.colors_changed:
            settings.colors_changed = False
            gfx = build_graphics(gfx["name"])
            last = object()
        if settings.layout_changed:
            settings.layout_changed = False
            want = layout_for(pad) if (CONTROLLER_LAYOUT == "auto" and pad is not None) else \
                ("xbox" if CONTROLLER_LAYOUT == "auto" else CONTROLLER_LAYOUT)
            if want != gfx["name"]:
                gfx = build_graphics(want)

        if pad is None:
            for i in range(sdlc.get_count()):
                if sdlc.is_controller(i):
                    pad = sdlc.Controller(i)
                    want = layout_for(pad) if CONTROLLER_LAYOUT == "auto" else CONTROLLER_LAYOUT
                    if want != gfx["name"]:
                        gfx = build_graphics(want)
                        last = object()
                    break
        PAD_NAME[0] = (getattr(pad, "name", "") or "Controller") if pad is not None else ""
        if pad is not None and not pad.attached():
            pad = None

        state = read_pad(pad) if pad is not None else None
        if state is None or not focused:
            safety_stop(jog, grbl, "Controller disconnected" if state is None else "Window lost focus")
        if state is not None and focused:
            jog.update(state)
        jog.tick()
        AXIS_LOCK[0] = jog.axis_lock
        if grbl.log_n != log_seen:
            log_seen, LOG_SCROLL[0] = grbl.log_n, 0

        mx, my = to_full(pygame.mouse.get_pos())
        hover_ctrl = pygame.mouse.get_focused() and CTRL_BTN.collidepoint(mx - PANEL_W * Z, my)
        view = (hover_ctrl, settings.version, PAD_NAME[0], grbl.fw, jog.pf, jog.axis_lock, len(jog.zero_press), state, jog.armed, jog.prepped, jog.hold, tuple(round(c) for c in jog.v), grbl.state, grbl.mpos, grbl.wco, grbl.log_n, LOG_SCROLL[0], grbl.port,
                grbl.spindle_on, grbl.spindle_rpm, grbl.spindle_ov, jog.spindle_cmd, jog.spindle_off_due,
                jog.limits_state(), jog.rtz is not None)
        now = time.monotonic()
        if view != last and now - last_draw > 1 / 30:
            last, last_draw = view, now
            full.fill(BG)
            if state is None:
                t = font.render("No controller found - connect the controller (Bluetooth or USB)", True, TXT)
                canvas.blit(t, t.get_rect(center=(CW // 2, 400 * Z)))
                dummy = {k: False for k in BTN}
                draw_panel(canvas, grbl, jog, dummy, font, fs, big)
            else:
                draw_pad(canvas, gfx, state, font, fs)
                draw_panel(canvas, grbl, jog, state, font, fs, big)
            if hover_ctrl and not settings.picker:
                draw_controls_overlay(canvas, gfx, font, fs)
            draw_controls_button(canvas, fs, hover_ctrl)
            if settings.picker:
                settings.picker.draw(canvas, font, fs)
            if CONFIG_WARNINGS:
                info = fs.render(CONFIG_WARNINGS[0] + (f"  (+{len(CONFIG_WARNINGS) - 1} more)"
                                 if len(CONFIG_WARNINGS) > 1 else ""), True, BAD)
            else:
                info = fs.render("Close your G-code sender before starting this app.      F11 = Full Screen", True, DIM)
            canvas.blit(info, (CW // 2 - info.get_width() // 2, (H - 26) * Z))
            ver = fs.render(f"v{VERSION}", True, LOGO_COL)
            canvas.blit(ver, ver.get_rect(topright=(CW - 22 * Z, (16 + 130 * LOGO_H / LOGO_W + 4) * Z)))
            settings.draw(full, title_font, fs, fb, jog.armed)
            k, pr, cr = view_rects()
            win.fill(BG)
            win.fill(PANEL_BG, (0, 0, pr.w, win.get_height()))
            win.blit(pygame.transform.smoothscale(full.subsurface((0, 0, PANEL_W * Z, CH)), pr.size), pr.topleft)
            win.blit(pygame.transform.smoothscale(canvas, cr.size), cr.topleft)
            pygame.display.flip()
        clock.tick(120)

    if CFG["features"]["spindle"] and jog.spindle_running():
        jog.request_spindle_off()
        t_end = time.monotonic() + 5.0
        while jog.spindle_off_due is not None and time.monotonic() < t_end:
            jog.tick()
            time.sleep(0.02)
        time.sleep(0.2)
    grbl.close()
    pygame.quit()


# ================================================================================================
# Shape data (vectorised from the sketches)
# ================================================================================================

XBOX_OUTLINE = (
    "M 135.1 1013.5 C 131.9 1012.4 124.9 1010.3 120.0 1008.4 C 115.0 1006.5 110.1 1004.3 105.3 "
    "1002.0 C 100.5 999.6 95.8 997.1 91.2 994.4 C 86.7 991.7 82.2 988.7 77.9 985.6 C 73.6 982.4 "
    "69.4 979.1 65.4 975.5 C 61.5 972.0 57.6 968.3 54.0 964.4 C 50.4 960.5 46.9 956.4 43.6 952.2 "
    "C 40.4 948.0 37.3 943.6 34.4 939.1 C 31.6 934.6 28.9 929.9 26.5 925.2 C 24.0 920.5 21.8 "
    "915.6 19.7 910.7 C 17.7 905.8 15.8 900.8 14.1 895.7 C 12.4 890.7 10.9 885.6 9.6 880.4 C 8.2 "
    "875.2 7.1 870.0 6.1 864.8 C 5.1 859.5 4.3 854.3 3.6 849.0 C 2.9 843.7 2.3 838.4 1.8 833.1 C "
    "1.4 827.8 1.0 822.4 0.8 817.1 C 0.5 811.8 0.4 806.5 0.3 801.1 C 0.2 795.8 0.3 790.5 0.4 "
    "785.1 C 0.5 779.8 0.7 774.5 0.9 769.1 C 1.2 763.8 1.5 758.5 1.9 753.2 C 2.3 747.9 2.8 742.5 "
    "3.3 737.2 C 3.9 731.9 4.5 726.6 5.1 721.3 C 5.8 716.0 6.5 710.8 7.3 705.5 C 8.1 700.2 8.9 "
    "694.9 9.8 689.7 C 10.7 684.4 11.6 679.2 12.5 673.9 C 13.5 668.7 14.5 663.4 15.5 658.2 C 16.6 "
    "653.0 17.7 647.7 18.8 642.5 C 19.9 637.3 21.0 632.1 22.2 626.9 C 23.4 621.7 24.7 616.5 25.9 "
    "611.3 C 27.2 606.2 28.5 601.0 29.8 595.8 C 31.1 590.6 32.5 585.5 33.8 580.3 C 35.2 575.2 "
    "36.6 570.0 38.0 564.9 C 39.5 559.8 40.9 554.6 42.4 549.5 C 43.8 544.4 45.3 539.3 46.9 534.1 "
    "C 48.4 529.0 49.9 523.9 51.4 518.8 C 52.9 513.7 54.5 508.6 56.0 503.5 C 57.6 498.4 59.1 "
    "493.3 60.7 488.2 C 62.3 483.1 64.0 478.0 65.6 472.9 C 67.2 467.9 68.9 462.8 70.6 457.7 C "
    "72.3 452.7 73.9 447.6 75.6 442.6 C 77.3 437.5 79.0 432.5 80.8 427.4 C 82.5 422.4 84.2 417.3 "
    "85.9 412.3 C 87.6 407.2 89.4 402.2 91.1 397.1 C 92.9 392.1 94.6 387.0 96.4 382.0 C 98.1 "
    "377.0 99.9 371.9 101.7 366.9 C 103.4 361.9 105.2 356.9 107.0 351.8 C 108.8 346.8 110.7 341.8 "
    "112.5 336.8 C 114.3 331.8 116.2 326.8 118.0 321.8 C 119.8 316.8 121.7 311.8 123.5 306.8 C "
    "125.4 301.8 127.3 296.8 129.1 291.8 C 131.0 286.8 132.9 281.8 134.8 276.8 C 136.6 271.8 "
    "138.5 266.8 140.4 261.8 C 142.3 256.9 144.2 251.9 146.1 246.9 C 148.0 241.9 149.9 236.9 "
    "151.8 231.9 C 153.7 226.9 155.5 221.9 157.4 217.0 C 159.3 212.0 161.2 207.0 163.2 202.0 C "
    "165.1 197.1 167.0 192.1 169.2 187.2 C 171.3 182.3 173.5 177.4 176.1 172.8 C 178.7 168.1 "
    "181.5 163.5 184.6 159.2 C 187.7 154.9 191.2 150.9 194.9 147.0 C 198.5 143.1 202.6 139.6 "
    "206.4 135.9 C 210.2 132.2 214.2 128.6 217.6 124.5 C 221.0 120.4 223.9 115.9 226.6 111.3 C "
    "229.3 106.7 231.3 101.7 233.8 97.0 C 236.3 92.3 238.6 87.4 241.8 83.2 C 245.0 79.0 248.9 "
    "75.1 253.0 71.8 C 257.0 68.4 261.7 65.7 266.3 63.0 C 270.9 60.2 275.7 57.9 280.4 55.4 C "
    "285.2 53.0 290.0 50.7 294.8 48.3 C 299.6 46.0 304.4 43.7 309.2 41.5 C 314.1 39.2 318.9 37.0 "
    "323.8 34.9 C 328.7 32.7 333.6 30.6 338.5 28.6 C 343.5 26.6 348.4 24.7 353.5 22.9 C 358.5 "
    "21.1 363.5 19.3 368.6 17.7 C 373.7 16.0 378.8 14.5 383.9 13.1 C 389.1 11.7 394.2 10.4 399.4 "
    "9.3 C 404.7 8.1 409.9 7.1 415.1 6.2 C 420.4 5.2 425.7 4.4 430.9 3.7 C 436.2 3.0 441.5 2.4 "
    "446.9 2.0 C 452.2 1.5 457.5 1.2 462.8 1.1 C 468.2 1.1 473.5 1.1 478.8 1.7 C 484.1 2.3 489.4 "
    "3.2 494.5 4.6 C 499.7 6.0 504.7 8.0 509.5 10.1 C 514.4 12.1 519.1 14.7 523.9 17.2 C 528.6 "
    "19.6 533.3 22.3 538.1 24.5 C 542.9 26.8 547.8 29.1 552.8 30.8 C 557.8 32.5 563.0 33.8 568.3 "
    "34.8 C 573.5 35.7 578.8 36.2 584.2 36.6 C 589.5 37.0 594.8 37.1 600.1 37.3 C 605.5 37.5 "
    "610.8 37.6 616.1 37.7 C 621.5 37.8 626.8 37.9 632.1 37.9 C 637.5 38.0 642.8 38.0 648.1 38.0 "
    "C 653.5 38.1 658.8 38.1 664.1 38.1 C 669.5 38.1 674.8 38.1 680.1 38.2 C 685.5 38.2 690.8 "
    "38.2 696.1 38.2 C 701.5 38.2 706.8 38.2 712.1 38.2 C 717.5 38.2 722.8 38.1 728.1 38.1 C "
    "733.5 38.1 738.8 38.1 744.1 38.1 C 749.5 38.1 754.8 38.1 760.1 38.0 C 765.5 38.0 770.8 38.0 "
    "776.1 38.0 C 781.5 38.0 786.8 37.9 792.1 37.9 C 797.5 37.9 802.8 37.9 808.1 37.9 C 813.5 "
    "37.8 818.8 37.8 824.1 37.8 C 829.5 37.8 834.8 37.8 840.1 37.7 C 845.5 37.7 850.8 37.7 856.1 "
    "37.7 C 861.5 37.7 866.8 37.6 872.1 37.6 C 877.5 37.6 882.8 37.5 888.1 37.5 C 893.5 37.5 "
    "898.8 37.4 904.1 37.4 C 909.5 37.3 914.8 37.3 920.1 37.1 C 925.5 37.0 930.8 37.0 936.1 36.7 "
    "C 941.4 36.3 946.8 36.1 952.1 35.3 C 957.3 34.5 962.6 33.4 967.7 31.8 C 972.7 30.3 977.7 "
    "28.1 982.5 26.0 C 987.4 23.8 992.0 21.1 996.8 18.7 C 1001.6 16.3 1006.2 13.7 1011.1 11.5 C "
    "1015.9 9.3 1020.8 7.1 1025.9 5.6 C 1031.0 4.0 1036.3 2.8 1041.5 2.1 C 1046.8 1.3 1052.1 1.1 "
    "1057.5 1.0 C 1062.8 1.0 1068.1 1.3 1073.5 1.6 C 1078.8 2.0 1084.1 2.6 1089.4 3.3 C 1094.7 "
    "3.9 1099.9 4.7 1105.2 5.6 C 1110.5 6.4 1115.7 7.4 1120.9 8.5 C 1126.1 9.6 1131.3 10.9 1136.5 "
    "12.2 C 1141.6 13.6 1146.7 15.2 1151.8 16.7 C 1156.9 18.3 1162.0 20.0 1167.0 21.8 C 1172.0 "
    "23.6 1177.0 25.4 1182.0 27.4 C 1187.0 29.4 1191.9 31.4 1196.8 33.6 C 1201.7 35.7 1206.5 37.9 "
    "1211.4 40.1 C 1216.2 42.3 1221.0 44.6 1225.8 46.9 C 1230.6 49.2 1235.4 51.6 1240.2 54.0 C "
    "1245.0 56.4 1249.8 58.7 1254.4 61.3 C 1259.1 63.9 1263.9 66.4 1268.1 69.5 C 1272.4 72.7 "
    "1276.6 76.2 1280.0 80.2 C 1283.4 84.2 1286.0 89.0 1288.6 93.7 C 1291.2 98.3 1293.1 103.4 "
    "1295.6 108.0 C 1298.2 112.7 1300.9 117.4 1304.1 121.6 C 1307.3 125.8 1311.2 129.5 1314.9 "
    "133.3 C 1318.7 137.1 1322.9 140.4 1326.6 144.3 C 1330.3 148.1 1333.9 152.0 1337.2 156.2 C "
    "1340.4 160.5 1343.4 165.0 1346.0 169.6 C 1348.7 174.1 1351.1 179.0 1353.3 183.8 C 1355.6 "
    "188.6 1357.5 193.6 1359.5 198.5 C 1361.5 203.5 1363.4 208.5 1365.3 213.5 C 1367.2 218.5 "
    "1369.1 223.5 1370.9 228.4 C 1372.8 233.4 1374.7 238.4 1376.6 243.4 C 1378.5 248.4 1380.4 "
    "253.4 1382.3 258.4 C 1384.1 263.4 1386.0 268.4 1387.9 273.3 C 1389.8 278.3 1391.7 283.3 "
    "1393.5 288.3 C 1395.4 293.3 1397.3 298.3 1399.1 303.3 C 1401.0 308.3 1402.9 313.3 1404.7 "
    "318.3 C 1406.6 323.3 1408.4 328.3 1410.3 333.3 C 1412.1 338.3 1413.9 343.3 1415.7 348.3 C "
    "1417.5 353.4 1419.3 358.4 1421.1 363.4 C 1422.9 368.4 1424.7 373.5 1426.4 378.5 C 1428.2 "
    "383.5 1429.9 388.6 1431.7 393.6 C 1433.4 398.7 1435.2 403.7 1436.9 408.7 C 1438.7 413.8 "
    "1440.4 418.8 1442.1 423.9 C 1443.8 428.9 1445.5 434.0 1447.2 439.0 C 1448.9 444.1 1450.6 "
    "449.2 1452.2 454.2 C 1453.9 459.3 1455.5 464.4 1457.1 469.5 C 1458.8 474.5 1460.4 479.6 "
    "1462.0 484.7 C 1463.6 489.8 1465.2 494.9 1466.8 500.0 C 1468.4 505.0 1470.0 510.1 1471.5 "
    "515.2 C 1473.1 520.3 1474.7 525.4 1476.2 530.6 C 1477.7 535.7 1479.2 540.8 1480.7 545.9 C "
    "1482.2 551.0 1483.6 556.2 1485.1 561.3 C 1486.5 566.4 1487.9 571.6 1489.2 576.7 C 1490.6 "
    "581.9 1492.0 587.1 1493.3 592.2 C 1494.6 597.4 1495.9 602.6 1497.2 607.7 C 1498.4 612.9 "
    "1499.7 618.1 1500.9 623.3 C 1502.1 628.5 1503.3 633.7 1504.4 638.9 C 1505.6 644.1 1506.7 "
    "649.3 1507.7 654.6 C 1508.8 659.8 1509.9 665.0 1510.9 670.3 C 1511.8 675.5 1512.8 680.8 "
    "1513.7 686.0 C 1514.5 691.3 1515.4 696.5 1516.2 701.8 C 1516.9 707.1 1517.7 712.4 1518.4 "
    "717.7 C 1519.1 722.9 1519.7 728.2 1520.3 733.5 C 1520.8 738.8 1521.4 744.2 1521.8 749.5 C "
    "1522.2 754.8 1522.6 760.1 1522.9 765.4 C 1523.2 770.8 1523.4 776.1 1523.5 781.4 C 1523.7 "
    "786.8 1523.7 792.1 1523.7 797.4 C 1523.6 802.8 1523.5 808.1 1523.3 813.4 C 1523.0 818.7 "
    "1522.7 824.1 1522.3 829.4 C 1521.9 834.7 1521.3 840.0 1520.7 845.3 C 1520.0 850.6 1519.2 "
    "855.9 1518.3 861.1 C 1517.3 866.4 1516.3 871.6 1515.0 876.8 C 1513.7 882.0 1512.3 887.1 "
    "1510.7 892.2 C 1509.0 897.2 1507.2 902.3 1505.2 907.2 C 1503.2 912.1 1501.0 917.0 1498.6 "
    "921.8 C 1496.3 926.6 1493.7 931.3 1490.9 935.8 C 1488.2 940.4 1485.3 944.9 1482.1 949.2 C "
    "1479.0 953.5 1475.7 957.7 1472.2 961.7 C 1468.6 965.7 1464.9 969.5 1461.0 973.1 C 1457.1 "
    "976.7 1452.9 980.1 1448.7 983.4 C 1444.4 986.6 1440.0 989.6 1435.5 992.4 C 1431.0 995.2 "
    "1426.3 997.8 1421.6 1000.2 C 1416.8 1002.7 1412.0 1004.9 1407.0 1007.0 C 1402.1 1009.0 "
    "1397.1 1011.0 1392.0 1012.5 C 1386.9 1013.9 1381.6 1015.3 1376.4 1015.5 C 1371.1 1015.7 "
    "1365.6 1015.1 1360.6 1013.6 C 1355.5 1012.1 1350.7 1009.4 1346.2 1006.7 C 1341.6 1004.0 "
    "1337.4 1000.7 1333.1 997.4 C 1328.9 994.2 1324.8 990.7 1320.8 987.3 C 1316.7 983.8 1312.8 "
    "980.2 1308.8 976.6 C 1304.9 973.0 1301.0 969.4 1297.1 965.7 C 1293.3 962.0 1289.5 958.3 "
    "1285.6 954.6 C 1281.8 950.8 1278.0 947.1 1274.3 943.3 C 1270.5 939.6 1266.7 935.8 1262.9 "
    "932.0 C 1259.2 928.3 1255.4 924.5 1251.7 920.7 C 1247.9 916.9 1244.2 913.1 1240.4 909.3 C "
    "1236.7 905.5 1232.9 901.7 1229.2 897.9 C 1225.4 894.1 1221.7 890.3 1218.0 886.5 C 1214.2 "
    "882.7 1210.5 878.9 1206.7 875.2 C 1202.9 871.4 1199.1 867.6 1195.3 863.9 C 1191.4 860.2 "
    "1187.6 856.5 1183.7 852.9 C 1179.8 849.3 1175.8 845.7 1171.9 842.1 C 1167.9 838.5 1163.9 "
    "835.0 1159.9 831.5 C 1155.9 827.9 1151.9 824.4 1147.9 820.9 C 1143.9 817.4 1139.8 813.9 "
    "1135.7 810.5 C 1131.7 807.1 1127.5 803.7 1123.4 800.4 C 1119.2 797.1 1115.0 793.8 1110.7 "
    "790.6 C 1106.4 787.5 1102.0 784.4 1097.5 781.5 C 1093.0 778.7 1088.4 776.0 1083.6 773.7 C "
    "1078.8 771.3 1073.9 769.2 1068.9 767.5 C 1063.8 765.7 1058.7 764.3 1053.5 763.1 C 1048.3 "
    "762.0 1043.0 761.1 1037.7 760.4 C 1032.4 759.7 1027.1 759.3 1021.8 758.9 C 1016.5 758.5 "
    "1011.1 758.3 1005.8 758.1 C 1000.5 757.9 995.1 757.8 989.8 757.7 C 984.5 757.6 979.1 757.6 "
    "973.8 757.5 C 968.5 757.5 963.1 757.4 957.8 757.4 C 952.5 757.4 947.1 757.3 941.8 757.3 C "
    "936.5 757.3 931.1 757.3 925.8 757.3 C 920.5 757.2 915.1 757.2 909.8 757.2 C 904.5 757.2 "
    "899.1 757.2 893.8 757.2 C 888.5 757.1 883.1 757.1 877.8 757.1 C 872.5 757.1 867.1 757.1 "
    "861.8 757.1 C 856.5 757.1 851.1 757.1 845.8 757.1 C 840.5 757.0 835.1 757.0 829.8 757.0 C "
    "824.5 757.0 819.1 757.0 813.8 757.0 C 808.5 757.0 803.1 757.0 797.8 757.0 C 792.5 757.0 "
    "787.1 757.0 781.8 757.0 C 776.5 757.0 771.1 757.0 765.8 757.0 C 760.5 757.0 755.1 757.0 "
    "749.8 757.0 C 744.5 757.0 739.1 757.0 733.8 757.0 C 728.5 757.0 723.1 757.0 717.8 757.0 C "
    "712.5 757.0 707.1 757.0 701.8 757.0 C 696.5 757.0 691.1 757.0 685.8 757.0 C 680.5 757.0 "
    "675.1 757.0 669.8 757.1 C 664.5 757.1 659.1 757.1 653.8 757.1 C 648.5 757.1 643.1 757.1 "
    "637.8 757.1 C 632.5 757.1 627.1 757.1 621.8 757.2 C 616.5 757.2 611.1 757.2 605.8 757.2 C "
    "600.5 757.2 595.1 757.2 589.8 757.3 C 584.5 757.3 579.1 757.3 573.8 757.3 C 568.5 757.4 "
    "563.1 757.4 557.8 757.4 C 552.5 757.5 547.1 757.5 541.8 757.6 C 536.5 757.6 531.1 757.7 "
    "525.8 757.8 C 520.5 758.0 515.1 758.1 509.8 758.4 C 504.5 758.7 499.2 759.0 493.9 759.6 C "
    "488.6 760.1 483.2 760.7 478.0 761.6 C 472.8 762.5 467.5 763.6 462.4 765.1 C 457.3 766.5 "
    "452.2 768.3 447.3 770.3 C 442.4 772.4 437.6 774.8 433.0 777.4 C 428.3 780.0 423.8 783.0 "
    "419.4 786.0 C 415.0 789.0 410.8 792.2 406.5 795.4 C 402.3 798.7 398.2 802.1 394.1 805.4 C "
    "389.9 808.8 385.8 812.3 381.8 815.7 C 377.7 819.2 373.7 822.6 369.7 826.1 C 365.6 829.7 "
    "361.6 833.2 357.7 836.8 C 353.7 840.3 349.8 843.9 345.9 847.6 C 342.0 851.2 338.1 854.8 "
    "334.2 858.5 C 330.4 862.2 326.5 865.9 322.7 869.6 C 318.9 873.4 315.1 877.1 311.3 880.9 C "
    "307.5 884.6 303.7 888.4 300.0 892.1 C 296.2 895.9 292.4 899.7 288.7 903.5 C 284.9 907.3 "
    "281.2 911.1 277.4 914.9 C 273.7 918.7 270.0 922.5 266.2 926.3 C 262.5 930.1 258.7 933.9 "
    "255.0 937.6 C 251.2 941.4 247.4 945.2 243.7 949.0 C 239.9 952.7 236.1 956.5 232.3 960.2 C "
    "228.4 963.9 224.6 967.6 220.7 971.2 C 216.8 974.9 212.8 978.5 208.8 982.0 C 204.8 985.5 "
    "200.8 989.0 196.7 992.4 C 192.5 995.8 188.4 999.2 184.0 1002.2 C 179.7 1005.3 175.3 1008.5 "
    "170.5 1010.7 C 165.7 1012.8 160.5 1014.7 155.3 1015.4 C 150.1 1016.0 142.7 1014.8 139.4 "
    "1014.5 C 136.0 1014.1 138.4 1014.5 135.1 1013.5 Z "
)
PS_OUTLINE = (
    "M 174.4 923.2 C 170.9 922.4 164.0 920.7 158.9 919.3 C 153.7 917.9 148.6 916.3 143.5 914.9 C "
    "138.4 913.4 133.2 911.9 128.1 910.4 C 123.0 908.9 117.9 907.5 112.8 905.8 C 107.7 904.2 "
    "102.6 902.7 97.7 900.7 C 92.7 898.7 87.8 896.5 83.2 893.9 C 78.6 891.3 74.1 888.2 70.0 884.8 "
    "C 65.9 881.5 62.0 877.7 58.4 873.8 C 54.8 869.9 51.5 865.7 48.4 861.4 C 45.3 857.0 42.5 "
    "852.5 39.9 847.8 C 37.2 843.2 34.9 838.4 32.6 833.6 C 30.4 828.8 28.3 823.8 26.4 818.8 C "
    "24.5 813.9 22.8 808.8 21.2 803.7 C 19.6 798.6 18.1 793.5 16.8 788.3 C 15.4 783.2 14.2 778.0 "
    "13.0 772.8 C 11.9 767.6 10.9 762.3 9.9 757.1 C 8.9 751.9 8.1 746.6 7.3 741.3 C 6.5 736.0 5.8 "
    "730.8 5.1 725.5 C 4.5 720.2 3.9 714.9 3.4 709.6 C 2.9 704.2 2.5 698.9 2.1 693.6 C 1.7 688.3 "
    "1.4 683.0 1.2 677.6 C 0.9 672.3 0.7 667.0 0.6 661.6 C 0.4 656.3 0.3 651.0 0.3 645.6 C 0.2 "
    "640.3 0.2 635.0 0.3 629.6 C 0.3 624.3 0.4 619.0 0.5 613.7 C 0.6 608.3 0.7 603.0 0.9 597.7 C "
    "1.0 592.3 1.2 587.0 1.5 581.7 C 1.7 576.3 1.9 571.0 2.2 565.7 C 2.5 560.4 2.9 555.0 3.2 "
    "549.7 C 3.6 544.4 4.0 539.1 4.4 533.8 C 4.8 528.4 5.3 523.1 5.8 517.8 C 6.3 512.5 6.8 507.2 "
    "7.4 501.9 C 7.9 496.6 8.5 491.3 9.2 486.0 C 9.8 480.7 10.5 475.4 11.2 470.1 C 11.9 464.8 "
    "12.7 459.6 13.5 454.3 C 14.3 449.0 15.1 443.8 16.0 438.5 C 16.9 433.2 17.8 428.0 18.7 422.7 "
    "C 19.7 417.5 20.7 412.2 21.7 407.0 C 22.7 401.8 23.8 396.5 24.9 391.3 C 26.0 386.1 27.1 "
    "380.9 28.3 375.7 C 29.5 370.5 30.7 365.3 31.9 360.1 C 33.1 354.9 34.4 349.7 35.7 344.6 C "
    "37.0 339.4 38.4 334.2 39.8 329.1 C 41.2 323.9 42.6 318.8 44.0 313.7 C 45.5 308.5 47.0 303.4 "
    "48.5 298.3 C 50.1 293.2 51.6 288.1 53.2 283.0 C 54.8 277.9 56.5 272.9 58.2 267.8 C 59.9 "
    "262.7 61.6 257.7 63.4 252.7 C 65.1 247.6 66.9 242.6 68.8 237.6 C 70.6 232.6 72.5 227.6 74.4 "
    "222.6 C 76.3 217.7 78.3 212.7 80.3 207.7 C 82.3 202.8 84.3 197.9 86.4 193.0 C 88.4 188.0 "
    "90.5 183.1 92.7 178.3 C 94.9 173.4 97.0 168.5 99.3 163.7 C 101.5 158.8 103.8 154.0 106.1 "
    "149.2 C 108.4 144.4 110.8 139.6 113.2 134.9 C 115.6 130.1 118.1 125.4 120.6 120.7 C 123.1 "
    "116.0 125.7 111.3 128.3 106.7 C 130.9 102.0 133.6 97.4 136.3 92.8 C 139.1 88.2 141.8 83.6 "
    "144.8 79.2 C 147.8 74.8 150.8 70.3 154.4 66.4 C 157.9 62.5 162.0 58.8 166.4 55.9 C 170.8 "
    "53.1 175.9 51.1 180.9 49.3 C 185.8 47.4 191.1 46.3 196.3 45.0 C 201.4 43.7 206.7 42.6 211.9 "
    "41.4 C 217.1 40.2 222.3 39.0 227.5 37.9 C 232.7 36.7 237.9 35.6 243.1 34.5 C 248.3 33.3 "
    "253.5 32.2 258.8 31.2 C 264.0 30.1 269.2 29.1 274.5 28.1 C 279.7 27.2 285.0 26.3 290.2 25.4 "
    "C 295.5 24.6 300.8 23.8 306.1 23.0 C 311.3 22.2 316.6 21.4 321.9 20.6 C 327.2 19.8 332.4 "
    "19.0 337.7 18.2 C 343.0 17.4 348.2 16.5 353.5 15.8 C 358.8 15.0 364.1 14.2 369.3 13.4 C "
    "374.6 12.7 379.9 12.1 385.2 11.5 C 390.5 11.0 395.8 10.5 401.2 10.2 C 406.5 9.8 411.8 9.6 "
    "417.1 9.4 C 422.5 9.1 427.8 9.0 433.1 8.8 C 438.5 8.6 443.8 8.4 449.1 8.2 C 454.5 8.0 459.8 "
    "7.8 465.1 7.6 C 470.4 7.4 475.8 7.2 481.1 7.0 C 486.4 6.8 491.8 6.6 497.1 6.3 C 502.4 6.1 "
    "507.7 5.8 513.1 5.6 C 518.4 5.3 523.7 5.1 529.1 4.8 C 534.4 4.6 539.7 4.3 545.0 4.1 C 550.4 "
    "3.8 555.7 3.6 561.0 3.4 C 566.3 3.1 571.7 2.9 577.0 2.7 C 582.3 2.5 587.7 2.3 593.0 2.1 C "
    "598.3 1.9 603.7 1.7 609.0 1.5 C 614.3 1.4 619.6 1.3 625.0 1.1 C 630.3 1.0 635.6 0.9 641.0 "
    "0.9 C 646.3 0.8 651.6 0.8 657.0 0.7 C 662.3 0.7 667.6 0.7 673.0 0.6 C 678.3 0.6 683.6 0.6 "
    "689.0 0.6 C 694.3 0.6 699.6 0.6 705.0 0.6 C 710.3 0.6 715.6 0.6 721.0 0.6 C 726.3 0.6 731.6 "
    "0.6 737.0 0.7 C 742.3 0.7 747.6 0.7 753.0 0.7 C 758.3 0.8 763.6 0.8 769.0 0.9 C 774.3 1.0 "
    "779.6 1.1 785.0 1.2 C 790.3 1.3 795.6 1.4 801.0 1.6 C 806.3 1.8 811.6 1.9 817.0 2.1 C 822.3 "
    "2.3 827.6 2.5 832.9 2.8 C 838.3 3.0 843.6 3.2 848.9 3.4 C 854.3 3.7 859.6 3.9 864.9 4.2 C "
    "870.2 4.4 875.6 4.7 880.9 4.9 C 886.2 5.2 891.6 5.4 896.9 5.7 C 902.2 5.9 907.5 6.1 912.9 "
    "6.4 C 918.2 6.6 923.5 6.8 928.8 7.1 C 934.2 7.3 939.5 7.5 944.8 7.7 C 950.2 7.9 955.5 8.1 "
    "960.8 8.3 C 966.2 8.4 971.5 8.6 976.8 8.8 C 982.1 9.0 987.5 9.1 992.8 9.4 C 998.1 9.6 1003.5 "
    "9.9 1008.8 10.2 C 1014.1 10.6 1019.4 11.1 1024.7 11.6 C 1030.0 12.2 1035.3 12.9 1040.6 13.6 "
    "C 1045.9 14.3 1051.2 15.1 1056.4 15.9 C 1061.7 16.8 1067.0 17.6 1072.2 18.4 C 1077.5 19.3 "
    "1082.8 20.1 1088.0 20.9 C 1093.3 21.7 1098.6 22.4 1103.9 23.2 C 1109.1 24.0 1114.4 24.8 "
    "1119.7 25.6 C 1124.9 26.5 1130.2 27.4 1135.5 28.3 C 1140.7 29.3 1145.9 30.3 1151.2 31.4 C "
    "1156.4 32.5 1161.6 33.6 1166.8 34.7 C 1172.0 35.8 1177.2 37.0 1182.4 38.1 C 1187.6 39.3 "
    "1192.9 40.5 1198.0 41.7 C 1203.2 42.9 1208.5 44.0 1213.6 45.3 C 1218.8 46.7 1224.0 47.9 "
    "1229.0 49.8 C 1233.9 51.7 1239.0 53.8 1243.3 56.7 C 1247.7 59.7 1251.6 63.6 1255.1 67.5 C "
    "1258.6 71.5 1261.5 76.0 1264.5 80.4 C 1267.5 84.9 1270.2 89.5 1272.9 94.1 C 1275.6 98.6 "
    "1278.3 103.3 1280.9 107.9 C 1283.5 112.6 1286.1 117.3 1288.6 122.0 C 1291.1 126.7 1293.5 "
    "131.4 1296.0 136.2 C 1298.4 140.9 1300.7 145.7 1303.1 150.5 C 1305.4 155.3 1307.7 160.1 "
    "1309.9 164.9 C 1312.1 169.8 1314.3 174.7 1316.5 179.5 C 1318.6 184.4 1320.7 189.3 1322.8 "
    "194.2 C 1324.9 199.1 1326.9 204.1 1328.9 209.0 C 1330.9 214.0 1332.8 218.9 1334.7 223.9 C "
    "1336.6 228.9 1338.5 233.9 1340.3 238.9 C 1342.1 243.9 1343.9 249.0 1345.7 254.0 C 1347.4 "
    "259.0 1349.1 264.1 1350.8 269.1 C 1352.5 274.2 1354.1 279.3 1355.7 284.4 C 1357.3 289.5 "
    "1358.9 294.6 1360.4 299.7 C 1361.9 304.8 1363.4 309.9 1364.9 315.0 C 1366.3 320.2 1367.8 "
    "325.3 1369.1 330.5 C 1370.5 335.6 1371.9 340.8 1373.2 345.9 C 1374.5 351.1 1375.7 356.3 "
    "1377.0 361.5 C 1378.2 366.7 1379.4 371.9 1380.6 377.1 C 1381.7 382.3 1382.8 387.5 1383.9 "
    "392.7 C 1385.0 397.9 1386.1 403.2 1387.1 408.4 C 1388.1 413.6 1389.1 418.9 1390.0 424.1 C "
    "1390.9 429.4 1391.8 434.6 1392.7 439.9 C 1393.5 445.2 1394.4 450.4 1395.1 455.7 C 1395.9 "
    "461.0 1396.7 466.3 1397.4 471.6 C 1398.1 476.8 1398.8 482.1 1399.4 487.4 C 1400.0 492.7 "
    "1400.6 498.0 1401.2 503.3 C 1401.8 508.6 1402.3 513.9 1402.8 519.3 C 1403.3 524.6 1403.8 "
    "529.9 1404.2 535.2 C 1404.6 540.5 1405.0 545.8 1405.4 551.1 C 1405.7 556.5 1406.0 561.8 "
    "1406.3 567.1 C 1406.5 572.4 1406.7 577.8 1406.9 583.1 C 1407.1 588.4 1407.2 593.8 1407.3 "
    "599.1 C 1407.4 604.4 1407.4 609.8 1407.4 615.1 C 1407.5 620.4 1407.5 625.8 1407.5 631.1 C "
    "1407.5 636.4 1407.5 641.8 1407.4 647.1 C 1407.4 652.4 1407.3 657.8 1407.2 663.1 C 1407.1 "
    "668.4 1407.0 673.8 1406.8 679.1 C 1406.6 684.4 1406.4 689.8 1406.1 695.1 C 1405.8 700.4 "
    "1405.4 705.7 1404.9 711.0 C 1404.4 716.3 1403.9 721.6 1403.2 726.9 C 1402.5 732.2 1401.8 "
    "737.5 1401.0 742.8 C 1400.2 748.1 1399.3 753.3 1398.3 758.6 C 1397.4 763.8 1396.3 769.0 "
    "1395.1 774.2 C 1394.0 779.4 1392.7 784.6 1391.3 789.8 C 1390.0 794.9 1388.5 800.1 1386.8 "
    "805.1 C 1385.2 810.2 1383.5 815.3 1381.5 820.2 C 1379.6 825.2 1377.5 830.1 1375.3 835.0 C "
    "1373.0 839.8 1370.6 844.5 1367.9 849.1 C 1365.2 853.7 1362.3 858.3 1359.2 862.6 C 1356.0 "
    "866.8 1352.7 871.0 1349.0 874.9 C 1345.4 878.8 1341.5 882.5 1337.3 885.8 C 1333.1 889.1 "
    "1328.6 892.0 1324.0 894.6 C 1319.3 897.2 1314.4 899.2 1309.4 901.1 C 1304.4 903.1 1299.3 "
    "904.6 1294.2 906.2 C 1289.1 907.8 1284.0 909.3 1278.9 910.8 C 1273.8 912.3 1268.7 913.8 "
    "1263.5 915.3 C 1258.4 916.7 1253.3 918.3 1248.1 919.7 C 1243.0 921.0 1237.8 922.6 1232.6 "
    "923.5 C 1227.4 924.3 1221.8 925.4 1216.7 924.6 C 1211.6 923.8 1206.1 921.8 1202.1 918.7 C "
    "1198.2 915.5 1195.4 910.4 1192.9 905.7 C 1190.5 901.1 1189.0 895.8 1187.3 890.8 C 1185.5 "
    "885.7 1184.1 880.6 1182.5 875.5 C 1181.0 870.4 1179.4 865.3 1177.9 860.2 C 1176.4 855.1 "
    "1174.8 849.9 1173.3 844.8 C 1171.7 839.7 1170.2 834.6 1168.6 829.6 C 1167.0 824.5 1165.4 "
    "819.4 1163.8 814.3 C 1162.2 809.2 1160.6 804.1 1158.9 799.0 C 1157.3 794.0 1155.7 788.9 "
    "1154.0 783.8 C 1152.3 778.8 1150.7 773.7 1149.0 768.6 C 1147.3 763.6 1145.6 758.5 1143.8 "
    "753.5 C 1142.1 748.4 1140.3 743.4 1138.6 738.4 C 1136.8 733.3 1135.0 728.3 1133.2 723.3 C "
    "1131.4 718.3 1129.5 713.3 1127.7 708.3 C 1125.8 703.3 1123.9 698.3 1121.9 693.3 C 1120.0 "
    "688.4 1118.0 683.4 1116.0 678.5 C 1114.0 673.5 1112.0 668.6 1109.8 663.7 C 1107.7 658.8 "
    "1105.5 654.0 1103.2 649.2 C 1100.9 644.4 1098.5 639.6 1096.0 634.9 C 1093.4 630.2 1090.8 "
    "625.6 1087.9 621.1 C 1085.0 616.6 1082.0 612.2 1078.7 608.0 C 1075.4 603.9 1071.9 599.7 "
    "1068.0 596.1 C 1064.2 592.4 1060.1 588.9 1055.6 586.0 C 1051.2 583.1 1046.4 580.6 1041.4 "
    "578.7 C 1036.5 576.8 1031.2 575.5 1026.0 574.5 C 1020.8 573.5 1015.4 573.2 1010.1 572.9 C "
    "1004.8 572.6 999.4 572.6 994.1 572.5 C 988.8 572.5 983.4 572.5 978.1 572.5 C 972.8 572.5 "
    "967.4 572.5 962.1 572.5 C 956.8 572.5 951.4 572.5 946.1 572.5 C 940.8 572.5 935.4 572.5 "
    "930.1 572.5 C 924.8 572.5 919.4 572.5 914.1 572.5 C 908.8 572.5 903.4 572.5 898.1 572.5 C "
    "892.8 572.5 887.4 572.5 882.1 572.5 C 876.8 572.5 871.4 572.5 866.1 572.5 C 860.8 572.5 "
    "855.4 572.5 850.1 572.5 C 844.8 572.5 839.4 572.5 834.1 572.5 C 828.8 572.5 823.4 572.5 "
    "818.1 572.5 C 812.8 572.5 807.4 572.5 802.1 572.5 C 796.8 572.5 791.4 572.5 786.1 572.5 C "
    "780.8 572.5 775.4 572.5 770.1 572.5 C 764.8 572.5 759.4 572.5 754.1 572.5 C 748.8 572.5 "
    "743.4 572.5 738.1 572.5 C 732.8 572.5 727.4 572.5 722.1 572.5 C 716.8 572.5 711.4 572.5 "
    "706.1 572.5 C 700.8 572.5 695.4 572.5 690.1 572.5 C 684.8 572.5 679.4 572.5 674.1 572.5 C "
    "668.8 572.5 663.4 572.5 658.1 572.5 C 652.8 572.5 647.4 572.5 642.1 572.5 C 636.8 572.5 "
    "631.4 572.5 626.1 572.5 C 620.8 572.5 615.4 572.5 610.1 572.5 C 604.8 572.5 599.4 572.5 "
    "594.1 572.5 C 588.8 572.5 583.4 572.5 578.1 572.5 C 572.8 572.5 567.4 572.5 562.1 572.5 C "
    "556.8 572.5 551.4 572.5 546.1 572.5 C 540.8 572.5 535.4 572.5 530.1 572.5 C 524.8 572.5 "
    "519.4 572.5 514.1 572.5 C 508.8 572.5 503.4 572.5 498.1 572.5 C 492.8 572.5 487.4 572.5 "
    "482.1 572.5 C 476.8 572.5 471.4 572.5 466.1 572.5 C 460.8 572.5 455.4 572.5 450.1 572.5 C "
    "444.8 572.5 439.4 572.5 434.1 572.5 C 428.8 572.5 423.4 572.5 418.1 572.5 C 412.8 572.6 "
    "407.4 572.5 402.1 572.7 C 396.8 573.0 391.4 573.2 386.2 574.0 C 380.9 574.8 375.6 575.8 "
    "370.6 577.5 C 365.6 579.2 360.6 581.5 356.1 584.2 C 351.5 586.8 347.2 590.1 343.2 593.6 C "
    "339.2 597.1 335.6 601.1 332.1 605.2 C 328.7 609.2 325.6 613.6 322.6 618.0 C 319.6 622.4 "
    "316.9 627.0 314.3 631.7 C 311.7 636.3 309.3 641.1 307.0 645.9 C 304.6 650.7 302.5 655.6 "
    "300.3 660.4 C 298.1 665.3 296.1 670.2 294.0 675.2 C 292.0 680.1 290.0 685.0 288.0 690.0 C "
    "286.1 695.0 284.1 699.9 282.2 704.9 C 280.3 709.9 278.5 714.9 276.6 719.9 C 274.8 724.9 "
    "273.0 729.9 271.2 734.9 C 269.4 740.0 267.6 745.0 265.8 750.0 C 264.1 755.1 262.3 760.1 "
    "260.6 765.2 C 258.9 770.2 257.2 775.3 255.5 780.3 C 253.9 785.4 252.2 790.5 250.6 795.5 C "
    "248.9 800.6 247.3 805.7 245.7 810.8 C 244.1 815.9 242.5 820.9 240.9 826.0 C 239.3 831.1 "
    "237.8 836.2 236.2 841.3 C 234.7 846.4 233.1 851.5 231.6 856.7 C 230.1 861.8 228.6 866.9 "
    "227.0 872.0 C 225.5 877.1 224.1 882.2 222.4 887.3 C 220.8 892.4 219.4 897.6 217.2 902.4 C "
    "214.9 907.2 212.6 912.5 209.0 916.1 C 205.4 919.7 200.4 922.7 195.5 924.1 C 190.6 925.4 "
    "183.1 924.3 179.6 924.2 C 176.0 924.0 177.8 924.0 174.4 923.2 Z "
)
PS_BUMPER_L = (
    "M 177.4 32.3 C 177.0 30.5 175.2 25.6 175.9 22.7 C 176.6 19.8 179.1 16.8 181.5 14.7 C 183.9 "
    "12.6 187.3 11.5 190.3 10.0 C 193.3 8.6 196.4 7.4 199.5 6.2 C 202.6 4.9 205.7 3.7 208.9 2.6 C "
    "212.0 1.4 215.1 0.3 218.3 -0.8 C 221.4 -1.9 224.6 -3.0 227.8 -3.9 C 231.0 -4.9 234.2 -5.9 "
    "237.4 -6.8 C 240.6 -7.7 243.8 -8.5 247.0 -9.3 C 250.3 -10.1 253.5 -10.8 256.8 -11.5 C 260.1 "
    "-12.2 263.3 -12.8 266.6 -13.4 C 269.9 -13.9 273.2 -14.5 276.5 -14.9 C 279.8 -15.4 283.1 "
    "-15.8 286.4 -16.2 C 289.7 -16.6 293.0 -16.9 296.4 -17.2 C 299.7 -17.4 303.0 -17.6 306.3 "
    "-17.8 C 309.7 -18.0 313.0 -18.1 316.3 -18.2 C 319.7 -18.3 323.0 -18.4 326.3 -18.4 C 329.7 "
    "-18.4 333.0 -18.5 336.3 -18.4 C 339.7 -18.2 343.1 -18.3 346.3 -17.5 C 349.5 -16.7 353.0 "
    "-15.6 355.3 -13.5 C 357.7 -11.4 360.4 -7.8 360.4 -5.2 C 360.3 -2.5 357.5 0.8 355.0 2.4 C "
    "352.5 4.0 348.5 3.8 345.2 4.3 C 341.9 4.8 338.6 4.9 335.2 5.2 C 331.9 5.5 328.6 5.9 325.3 "
    "6.2 C 322.0 6.6 318.7 7.0 315.4 7.4 C 312.1 7.8 308.7 8.3 305.4 8.7 C 302.1 9.2 298.9 9.7 "
    "295.6 10.2 C 292.3 10.7 289.0 11.2 285.7 11.8 C 282.4 12.4 279.1 12.9 275.8 13.6 C 272.6 "
    "14.2 269.3 14.8 266.0 15.4 C 262.7 16.1 259.5 16.7 256.2 17.4 C 253.0 18.1 249.7 18.8 246.4 "
    "19.5 C 243.2 20.2 239.9 20.9 236.7 21.7 C 233.4 22.4 230.2 23.2 226.9 23.9 C 223.7 24.7 "
    "220.5 25.5 217.2 26.3 C 214.0 27.1 210.7 27.9 207.5 28.7 C 204.3 29.5 201.0 30.3 197.8 31.1 "
    "C 194.6 31.9 191.3 33.1 188.1 33.4 C 184.8 33.8 180.1 33.3 178.4 33.1 C 176.6 32.9 177.9 "
    "34.0 177.4 32.3 Z "
)
PS_LINES = [
    (
        "M 106.0 898.0 C 108.2 897.1 115.0 895.2 119.0 892.9 C 123.0 890.6 126.8 887.7 130.0 884.3 C "
        "133.2 881.0 135.8 877.0 138.2 873.0 C 140.6 869.1 142.5 864.8 144.4 860.5 C 146.3 856.2 "
        "147.9 851.8 149.5 847.4 C 151.1 843.1 152.5 838.6 153.9 834.2 C 155.3 829.7 156.7 825.3 "
        "158.1 820.8 C 159.5 816.4 160.9 811.9 162.3 807.4 C 163.7 803.0 165.1 798.5 166.5 794.1 C "
        "167.8 789.6 169.2 785.2 170.6 780.7 C 172.0 776.3 173.4 771.8 174.8 767.3 C 176.2 762.9 "
        "177.6 758.4 179.0 754.0 C 180.4 749.5 181.7 745.1 183.1 740.6 C 184.5 736.2 185.9 731.7 "
        "187.3 727.3 C 188.7 722.8 190.1 718.4 191.6 713.9 C 193.1 709.5 194.6 705.1 196.2 700.7 C "
        "197.7 696.3 199.3 691.9 201.0 687.5 C 202.6 683.2 204.2 678.8 205.8 674.4 C 207.4 670.0 "
        "209.1 665.7 210.7 661.3 C 212.4 656.9 214.0 652.6 215.7 648.2 C 217.4 643.9 219.1 639.5 "
        "220.8 635.2 C 222.5 630.8 224.3 626.5 226.0 622.2 C 227.7 617.8 229.4 613.5 231.1 609.1 C "
        "232.8 604.8 234.5 600.5 236.3 596.1 C 238.0 591.8 239.7 587.4 241.5 583.1 C 243.3 578.8 "
        "245.1 574.5 247.0 570.3 C 248.9 566.0 250.9 561.8 252.9 557.6 C 254.9 553.3 256.9 549.1 "
        "258.9 544.9 C 260.9 540.7 262.9 536.5 265.0 532.3 C 267.0 528.1 269.0 523.9 271.0 519.7 C "
        "273.1 515.5 275.1 511.3 277.2 507.1 C 279.3 503.0 281.5 498.8 283.6 494.7 C 285.8 490.6 "
        "288.1 486.5 290.3 482.4 C 292.5 478.3 294.8 474.2 297.0 470.1 C 299.2 466.0 301.5 461.9 "
        "303.7 457.8 C 306.0 453.7 308.2 449.6 310.5 445.6 C 312.8 441.5 315.2 437.5 317.6 433.5 C "
        "320.0 429.5 322.5 425.5 324.9 421.6 C 327.4 417.6 329.8 413.6 332.3 409.7 C 334.8 405.7 "
        "337.3 401.8 339.9 397.9 C 342.4 394.0 345.0 390.1 347.7 386.3 C 350.4 382.4 353.1 378.7 "
        "355.9 374.9 C 358.6 371.1 361.4 367.4 364.2 363.7 C 367.1 360.0 370.0 356.3 372.9 352.7 C "
        "375.8 349.1 378.9 345.5 381.9 341.9 C 384.9 338.4 387.9 334.8 391.0 331.3 C 394.0 327.7 "
        "397.0 324.2 400.0 320.6 C 403.0 317.0 406.0 313.4 408.8 309.7 C 411.7 306.1 414.5 302.3 "
        "417.1 298.5 C 419.8 294.6 422.3 290.7 424.7 286.7 C 427.2 282.7 429.4 278.7 431.6 274.5 C "
        "433.8 270.4 435.8 266.2 437.8 262.0 C 439.8 257.8 441.7 253.3 443.8 249.3 C 445.8 245.3 "
        "449.0 239.9 450.0 238.0 "
    ),
    (
        "M 1301.0 898.0 C 1298.9 897.1 1292.1 894.9 1288.1 892.5 C 1284.2 890.1 1280.5 887.1 1277.3 "
        "883.8 C 1274.1 880.4 1271.5 876.4 1269.1 872.5 C 1266.7 868.5 1264.7 864.2 1262.8 859.9 C "
        "1261.0 855.7 1259.4 851.3 1257.8 846.9 C 1256.2 842.5 1254.8 838.0 1253.4 833.6 C 1252.0 "
        "829.1 1250.8 824.6 1249.5 820.2 C 1248.2 815.7 1246.9 811.2 1245.6 806.7 C 1244.3 802.2 "
        "1243.0 797.7 1241.6 793.3 C 1240.2 788.8 1238.8 784.4 1237.4 779.9 C 1235.9 775.5 1234.5 "
        "771.1 1233.0 766.6 C 1231.6 762.2 1230.1 757.8 1228.7 753.3 C 1227.2 748.9 1225.7 744.5 "
        "1224.3 740.0 C 1222.8 735.6 1221.3 731.2 1219.7 726.8 C 1218.2 722.4 1216.6 718.0 1215.1 "
        "713.6 C 1213.5 709.2 1211.9 704.8 1210.4 700.4 C 1208.8 696.0 1207.2 691.6 1205.7 687.2 C "
        "1204.1 682.8 1202.6 678.4 1201.0 674.0 C 1199.4 669.6 1197.9 665.2 1196.3 660.8 C 1194.7 "
        "656.4 1193.1 652.1 1191.5 647.7 C 1189.8 643.3 1188.1 639.0 1186.4 634.6 C 1184.8 630.3 "
        "1183.0 625.9 1181.3 621.6 C 1179.6 617.3 1177.9 612.9 1176.1 608.6 C 1174.4 604.2 1172.7 "
        "599.9 1171.0 595.6 C 1169.2 591.2 1167.5 586.9 1165.7 582.6 C 1163.9 578.3 1162.1 574.0 "
        "1160.2 569.7 C 1158.3 565.5 1156.4 561.2 1154.5 557.0 C 1152.5 552.7 1150.5 548.5 1148.5 "
        "544.3 C 1146.6 540.1 1144.5 535.9 1142.5 531.7 C 1140.4 527.5 1138.4 523.3 1136.3 519.1 C "
        "1134.3 514.9 1132.2 510.7 1130.1 506.5 C 1128.0 502.4 1125.8 498.2 1123.6 494.1 C 1121.4 "
        "490.0 1119.2 485.9 1117.0 481.8 C 1114.7 477.7 1112.5 473.6 1110.2 469.6 C 1107.9 465.5 "
        "1105.7 461.4 1103.4 457.3 C 1101.1 453.2 1098.9 449.2 1096.5 445.1 C 1094.1 441.1 1091.7 "
        "437.1 1089.3 433.1 C 1086.8 429.2 1084.3 425.2 1081.8 421.3 C 1079.3 417.4 1076.8 413.4 "
        "1074.3 409.5 C 1071.8 405.6 1069.3 401.6 1066.7 397.7 C 1064.2 393.8 1061.6 389.9 1058.9 "
        "386.1 C 1056.3 382.2 1053.6 378.5 1050.8 374.7 C 1048.1 370.9 1045.3 367.2 1042.4 363.5 C "
        "1039.6 359.7 1036.8 356.1 1033.9 352.4 C 1031.0 348.7 1028.0 345.1 1025.1 341.5 C 1022.1 "
        "337.9 1019.2 334.3 1016.2 330.7 C 1013.3 327.0 1010.3 323.4 1007.3 319.8 C 1004.4 316.2 "
        "1001.4 312.6 998.6 308.9 C 995.7 305.3 992.8 301.6 990.0 297.8 C 987.3 294.1 984.6 290.2 "
        "982.1 286.3 C 979.7 282.3 977.4 278.2 975.2 274.1 C 973.0 270.0 971.0 265.8 969.0 261.6 C "
        "966.9 257.4 964.9 252.9 962.9 249.0 C 960.9 245.0 958.0 239.8 957.0 238.0 "
    ),
    (
        "M 997.0 24.0 C 995.7 25.9 991.2 31.4 989.0 35.5 C 986.9 39.6 985.6 44.2 984.3 48.6 C 983.0 "
        "53.1 982.2 57.7 981.3 62.3 C 980.4 66.9 979.7 71.5 978.9 76.1 C 978.1 80.7 977.3 85.3 976.6 "
        "89.9 C 975.8 94.5 975.0 99.1 974.3 103.7 C 973.5 108.3 972.8 112.9 972.0 117.5 C 971.2 122.1 "
        "970.5 126.7 969.7 131.3 C 968.9 135.9 968.2 140.5 967.4 145.1 C 966.7 149.7 965.9 154.3 "
        "965.1 159.0 C 964.4 163.6 963.6 168.2 962.9 172.8 C 962.2 177.4 961.4 182.0 960.8 186.6 C "
        "960.1 191.2 959.4 195.9 958.9 200.5 C 958.3 205.1 957.8 209.8 957.4 214.4 C 957.0 219.0 "
        "956.7 224.6 956.4 228.4 C 956.2 232.1 956.1 235.6 956.0 237.0 "
    ),
    (
        "M 452.0 238.0 C 453.5 239.8 457.9 245.2 460.8 248.9 C 463.7 252.5 466.3 256.4 469.3 260.0 C "
        "472.3 263.6 475.3 267.2 478.7 270.4 C 482.1 273.5 485.9 276.3 489.9 278.8 C 493.8 281.2 "
        "498.1 283.2 502.5 284.8 C 506.8 286.5 511.3 287.8 515.9 288.7 C 520.4 289.7 525.1 290.2 "
        "529.8 290.6 C 534.4 291.1 539.1 291.3 543.7 291.5 C 548.4 291.7 553.1 291.8 557.7 291.9 C "
        "562.4 292.0 567.1 292.0 571.7 292.0 C 576.4 292.0 581.1 292.0 585.7 292.0 C 590.4 292.0 "
        "595.1 292.0 599.7 292.0 C 604.4 292.0 609.1 292.0 613.7 292.0 C 618.4 291.9 623.1 291.9 "
        "627.7 291.8 C 632.4 291.7 637.0 291.5 641.7 291.4 C 646.4 291.3 651.0 291.2 655.7 291.1 C "
        "660.4 291.1 665.0 291.1 669.7 291.1 C 674.4 291.1 679.0 291.1 683.7 291.2 C 688.4 291.2 "
        "693.0 291.2 697.7 291.2 C 702.4 291.3 707.0 291.3 711.7 291.3 C 716.4 291.3 721.0 291.3 "
        "725.7 291.4 C 730.4 291.4 735.0 291.4 739.7 291.4 C 744.4 291.5 749.0 291.5 753.7 291.5 C "
        "758.4 291.5 763.0 291.6 767.7 291.6 C 772.4 291.6 777.0 291.6 781.7 291.6 C 786.4 291.7 "
        "791.0 291.7 795.7 291.7 C 800.4 291.7 805.0 291.8 809.7 291.8 C 814.4 291.8 819.0 291.8 "
        "823.7 291.8 C 828.4 291.9 833.0 291.9 837.7 291.9 C 842.4 291.9 847.0 291.9 851.7 291.8 C "
        "856.4 291.7 861.0 291.5 865.7 291.3 C 870.4 291.0 875.0 290.7 879.7 290.2 C 884.3 289.7 "
        "889.0 289.2 893.5 288.2 C 898.0 287.2 902.6 286.0 906.9 284.3 C 911.2 282.5 915.5 280.4 "
        "919.3 277.8 C 923.2 275.2 926.7 272.1 930.0 268.8 C 933.3 265.6 936.2 261.8 939.1 258.2 C "
        "942.0 254.5 944.9 250.3 947.5 247.0 C 950.2 243.6 953.8 239.5 955.0 238.0 "
    ),
    (
        "M 416.0 26.0 C 416.8 28.2 419.3 34.7 420.7 39.2 C 422.0 43.7 423.0 48.2 424.1 52.8 C 425.1 "
        "57.3 426.0 61.9 426.9 66.5 C 427.7 71.1 428.6 75.7 429.4 80.3 C 430.2 84.8 431.0 89.5 431.7 "
        "94.1 C 432.5 98.7 433.3 103.3 434.0 107.9 C 434.7 112.5 435.5 117.1 436.2 121.7 C 437.0 "
        "126.3 437.7 130.9 438.5 135.5 C 439.2 140.1 440.0 144.7 440.7 149.3 C 441.5 153.9 442.2 "
        "158.5 442.9 163.2 C 443.6 167.8 444.4 172.4 445.0 177.0 C 445.6 181.6 446.2 186.3 446.7 "
        "190.9 C 447.2 195.5 447.6 200.2 448.1 204.8 C 448.5 209.5 448.9 214.1 449.3 218.8 C 449.8 "
        "223.4 450.3 229.7 450.6 232.7 C 450.9 235.8 450.9 236.3 451.0 237.0 "
    ),
]
LOGO_PATH = (
    "M 587.0 56.5 L 587.0 6.0 L 607.0 6.0 L 627.0 6.0 L 627.0 56.5 L 627.0 107.0 L 607.0 107.0 L "
    "587.0 107.0 L 587.0 56.5 Z M 645.5 105.8 C 645.2 105.1 645.1 82.2 645.2 55.0 L 645.5 5.5 L "
    "666.0 5.5 L 686.5 5.5 L 699.8 23.0 C 707.1 32.6 715.5 43.8 718.3 47.8 L 723.5 55.2 L 724.0 "
    "30.3 L 724.5 5.5 L 741.8 5.2 L 759.0 5.0 L 759.0 56.0 L 759.0 107.0 L 740.8 106.8 L 722.7 "
    "106.5 L 705.8 83.5 C 696.5 70.8 687.2 57.8 685.2 54.6 L 681.5 48.6 L 681.2 77.8 L 681.0 "
    "107.0 L 663.5 107.0 C 650.4 107.0 645.8 106.7 645.5 105.8 Z M 778.0 56.5 L 778.0 6.0 L 809.8 "
    "6.0 C 845.4 6.0 850.5 6.7 862.7 12.5 C 875.3 18.4 885.7 30.3 889.4 42.9 C 891.7 50.9 891.5 "
    "64.5 888.9 72.2 C 883.6 88.1 869.2 100.9 851.4 105.5 L 845.6 107.0 L 811.8 107.0 L 778.0 "
    "107.0 L 778.0 56.5 Z M 247.0 69.5 L 247.0 33.0 L 226.5 33.0 L 205.9 33.0 L 206.2 19.2 L "
    "206.5 5.5 L 265.8 5.2 L 325.0 5.0 L 325.0 19.0 L 325.0 33.0 L 304.0 33.0 L 283.0 33.0 L "
    "283.0 69.5 L 283.0 106.0 L 265.0 106.0 L 247.0 106.0 L 247.0 69.5 Z M 341.0 55.5 L 341.0 5.0 "
    "L 358.5 5.0 L 376.0 5.0 L 376.0 23.5 L 376.0 42.0 L 393.0 42.0 L 410.0 42.0 L 410.0 23.5 L "
    "410.0 5.0 L 428.0 5.0 L 446.0 5.0 L 446.0 55.5 L 446.0 106.0 L 428.0 106.0 L 410.0 106.0 L "
    "410.0 87.0 L 410.0 68.0 L 393.0 68.0 L 376.0 68.0 L 376.0 87.0 L 376.0 106.0 L 358.5 106.0 L "
    "341.0 106.0 L 341.0 55.5 Z M 466.0 55.5 L 466.0 5.0 L 519.0 5.0 L 572.0 5.0 L 572.0 18.0 L "
    "572.0 31.0 L 538.2 31.2 L 504.5 31.5 L 504.2 41.8 L 503.9 52.0 L 528.5 52.0 L 553.0 52.0 L "
    "553.0 64.0 L 553.0 76.0 L 528.5 76.0 L 504.0 76.0 L 504.0 91.0 L 504.0 106.0 L 485.0 106.0 L "
    "466.0 106.0 L 466.0 55.5 Z M 904.0 55.5 L 904.0 4.9 L 944.2 5.2 L 984.5 5.5 L 990.2 8.2 C "
    "997.1 11.4 1003.8 17.9 1007.1 24.5 L 1009.5 29.5 L 1009.5 39.5 L 1009.5 49.5 L 1006.4 55.0 C "
    "1003.7 59.8 995.3 68.1 992.0 69.2 C 991.3 69.4 995.1 76.6 1001.4 87.3 C 1007.2 97.1 1012.0 "
    "105.3 1012.0 105.5 C 1012.0 105.8 1002.8 106.0 991.7 106.0 L 971.3 106.0 L 962.3 90.8 L "
    "953.4 75.5 L 946.2 75.2 L 939.0 74.9 L 939.0 90.5 L 939.0 106.0 L 921.5 106.0 L 904.0 106.0 "
    "L 904.0 55.5 Z M 0.0 51.9 L 0.0 -0.1 L 37.8 0.2 L 75.5 0.5 L 81.2 2.8 C 88.8 5.9 97.1 13.6 "
    "100.7 20.8 L 103.5 26.5 L 103.5 35.5 C 103.4 46.3 101.5 51.4 94.6 58.8 C 85.4 68.7 74.2 72.0 "
    "49.8 72.0 L 34.0 72.0 L 34.0 88.0 L 34.0 104.0 L 17.0 104.0 L 0.0 104.0 L 0.0 51.9 Z M 98.2 "
    "102.2 C 99.1 99.3 133.2 6.6 134.2 4.7 L 135.1 3.0 L 157.7 3.2 L 180.3 3.5 L 197.6 52.9 C "
    "207.2 80.1 215.0 102.7 215.0 103.2 C 215.0 103.7 207.5 103.9 198.2 103.8 L 181.5 103.5 L "
    "178.5 94.7 L 175.5 86.0 L 156.1 86.2 L 136.7 86.5 L 133.6 95.2 L 130.5 104.0 L 114.1 104.0 L "
    "97.8 104.0 L 98.2 102.2 Z M 835.9 82.0 C 840.2 80.8 844.5 76.8 847.3 71.5 C 848.8 68.6 849.5 "
    "65.1 849.8 58.5 L 850.2 49.5 L 848.1 43.8 C 846.7 40.2 844.5 36.9 842.0 34.6 L 838.0 31.0 L "
    "827.5 31.0 L 817.0 31.0 L 817.0 56.3 C 817.0 70.3 817.3 82.0 817.7 82.3 C 818.7 83.4 832.1 "
    "83.1 835.9 82.0 Z M 170.0 62.6 C 170.0 61.5 157.7 28.4 157.1 27.7 C 156.6 27.2 155.5 28.8 "
    "154.6 31.2 C 151.1 40.7 144.0 61.5 144.0 62.2 C 144.0 62.6 149.8 63.0 157.0 63.0 C 164.2 "
    "63.0 170.0 62.8 170.0 62.6 Z M 962.5 50.0 C 972.8 47.6 975.5 34.8 966.5 30.5 C 964.0 29.4 "
    "959.9 29.0 950.1 29.0 L 937.0 29.0 L 937.0 40.0 L 937.0 51.0 L 947.8 51.0 C 953.7 51.0 960.3 "
    "50.5 962.5 50.0 Z M 61.0 45.2 C 63.6 44.0 64.9 42.4 66.0 39.3 L 67.4 35.1 L 65.7 31.5 C 63.2 "
    "26.2 59.4 25.0 45.0 25.0 L 33.0 25.0 L 33.0 36.0 L 33.0 47.0 L 45.2 47.0 C 54.9 47.0 58.2 "
    "46.6 61.0 45.2 Z "
)
LOGO_W, LOGO_H = 1012, 107


if __name__ == "__main__":
    main()
