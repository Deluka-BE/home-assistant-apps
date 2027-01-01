"""GPL-2.0-only. Deterministic RGB frames for the four Pironman LEDs."""
from colorsys import hsv_to_rgb
from math import isfinite, sin, tau
from pathlib import Path

EFFECTS = ("Ember", "Aurora", "Scanner", "Temperature Ember")
PIXEL_COUNT = 4
FRAME_INTERVAL = 0.05
TEMPERATURE_INTERVAL = 2.0
CPU_TEMPERATURE = Path("/sys/class/thermal/thermal_zone0/temp")


def clamp(value, maximum=1):
    return min(maximum, max(0, value))


def read_cpu_temperature():
    try:
        return int(CPU_TEMPERATURE.read_text()) / 1000
    except (OSError, ValueError):
        return None


def temperature_heat(celsius):
    if celsius is None or not isfinite(celsius) or not 0 <= celsius <= 120:
        return 0.0
    return clamp((celsius - 40) / 40)


def effect_rate(speed):
    return 0.35 + 1.65 * clamp(speed, 100) / 100


def ember(index, phase, heat):
    glow = 0.5 + 0.29 * sin(phase * (1.3 + index * 0.17) + index * 2.1)
    glow += 0.18 * sin(phase * (2.1 + index * 0.11) + index * 3.2)
    return (140 + 55 * heat + 50 * glow,
            12 + 73 * heat + 99 * glow,
            1 + 13 * heat + 4 * glow)


def aurora(index, phase):
    angle = phase * 0.52 - index * 0.95
    hue = 0.51 + 0.24 * sin(angle)
    value = 0.62 + 0.20 * sin(angle + 0.8)
    return tuple(channel * 255 for channel in hsv_to_rgb(hue, 0.8, value))


def scanner(index, phase):
    edge = PIXEL_COUNT - 1
    # Sample where the moving point was, retaining the tail through reversals.
    level = 0.0
    for lag, decay in ((0, 1), (0.32, 0.43), (0.64, 0.18), (0.96, 0.07)):
        position = edge - abs(((phase - lag) * 2) % (2 * edge) - edge)
        level = max(level, decay * clamp(1 - abs(index - position)))
    return (245 * level, 18 * level, 3 * level)


def render_effect(style, phase, brightness, heat=0.0):
    scale = clamp(brightness, 100) / 100
    if style == "Temperature Ember":
        # At the cool end or with no reading, use a subdued red ember.
        scale *= 0.36 + 0.64 * heat
    frame = []
    for index in range(PIXEL_COUNT):
        if style == "Aurora":
            rgb = aurora(index, phase)
        elif style == "Scanner":
            rgb = scanner(index, phase)
        else:
            rgb = ember(index, phase, heat if style == "Temperature Ember" else 0.2)
        frame.append(tuple(round(channel * scale) for channel in rgb))
    return frame
