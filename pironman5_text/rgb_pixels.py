"""GPL-2.0-only. Manual frames on the existing pm_auto 1.2.5 WS2812 writer."""
from threading import Lock
from math import exp
from time import monotonic, sleep

from rgb_effects import (
    EFFECTS, FRAME_INTERVAL, PIXEL_COUNT, TEMPERATURE_INTERVAL,
    effect_rate, read_cpu_temperature, render_effect, temperature_heat,
)
BLACK = (0, 0, 0)


def _byte(value):
    return type(value) is int and 0 <= value <= 255


def _rgb(value):
    if not isinstance(value, list) or len(value) != 3 or not all(map(_byte, value)):
        raise ValueError("rgb must contain three integers from 0 to 255")
    return tuple(value)


def make_pixel_ws2812(base, styles):
    class PixelWS2812(base):
        def __init__(self, *args, **kwargs):
            self._pixel_lock = Lock()
            self._manual = False
            self._reset_effect()
            super().__init__(*args, **kwargs)
            self._pixels = [(tuple(self.color or BLACK), False, 255)] * PIXEL_COUNT

        def update_config(self, config):
            with self._pixel_lock:
                previous_style = self.style
                style = config.get("rgb_style")
                if style in EFFECTS:
                    super().update_config({key: value for key, value in config.items() if key != "rgb_style"})
                    self.style = style
                else:
                    super().update_config(config)
                if self.style != previous_style:
                    self._reset_effect()
                if (
                    style in styles or style in EFFECTS
                    or isinstance(config.get("rgb_color"), str)
                    or self.led_count != PIXEL_COUNT
                ):
                    self._manual = False

        def _reset_effect(self):
            self._phase = 0.0
            self._last_frame = None
            self._next_temperature = None
            self._heat = 0.0
            self._target_heat = 0.0

        def _render_effect(self, style, now):
            elapsed = 0 if self._last_frame is None else min(now - self._last_frame, 0.25)
            self._last_frame = now
            self._phase += elapsed * effect_rate(self.speed)
            if style == "Temperature Ember":
                if self._next_temperature is None or now >= self._next_temperature:
                    self._target_heat = temperature_heat(read_cpu_temperature())
                    if self._next_temperature is None:
                        self._heat = self._target_heat
                    self._next_temperature = now + TEMPERATURE_INTERVAL
                self._heat += (self._target_heat - self._heat) * (1 - exp(-elapsed / 3))
            self.fill_pattern(render_effect(style, self._phase, self.brightness, self._heat))

        def _supports_pixels(self):
            return self.is_ready() and self.led_count == PIXEL_COUNT and len(self.strip) == PIXEL_COUNT

        def _status(self):
            if not self._supports_pixels():
                return None
            return {
                "active": self._manual,
                "enabled": self.enable,
                "effects": EFFECTS,
                "pixels": [
                    {"rgb": rgb, "on": on, "brightness": brightness}
                    for rgb, on, brightness in self._pixels
                ],
            }

        def pixel_status(self):
            with self._pixel_lock:
                return self._status()

        def set_pixels(self, data):
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            with self._pixel_lock:
                if not self._supports_pixels():
                    raise RuntimeError("Pixel control requires four initialized LEDs")
                if data.keys() == {"colors"}:
                    colors = data["colors"]
                    if not isinstance(colors, list) or len(colors) != PIXEL_COUNT:
                        raise ValueError("colors must contain exactly four RGB values")
                    self._pixels = [(_rgb(color), True, 255) for color in colors]
                else:
                    index = data.get("index")
                    changes = data.keys() - {"index"}
                    if type(index) is not int or not 0 <= index < PIXEL_COUNT:
                        raise ValueError("index must be an integer from 0 to 3")
                    if not changes or changes - {"rgb", "on", "brightness"}:
                        raise ValueError("Specify rgb, on or brightness for this pixel")
                    rgb, on, brightness = self._pixels[index]
                    if "rgb" in data:
                        rgb = _rgb(data["rgb"])
                        on = True
                    on = data.get("on", on)
                    brightness = data.get("brightness", brightness)
                    if type(on) is not bool or not _byte(brightness):
                        raise ValueError("on must be boolean and brightness an integer from 0 to 255")
                    if data.keys() == {"index", "on"} and not on and not self._manual:
                        return self._status()
                    # A new manual session starts with the other pixels off.
                    if not self._manual:
                        self._pixels = [(color, False, level) for color, _, level in self._pixels]
                    self._pixels[index] = (rgb, on, brightness)
                if not self._manual:
                    self._reset_effect()
                self._manual = True
                return self._status()

        def loop(self):
            # The inherited start/stop and legacy styles use this same strip.
            self.counter = 0
            self.counter_max = 100
            if not self.is_ready():
                self.log.error("WS2812 not ready")
                return
            while self.running:
                try:
                    with self._pixel_lock:
                        enabled, manual, style = self.enable, self._manual, self.style
                        effect = enabled and not manual and style in EFFECTS and self._supports_pixels()
                        if not enabled:
                            self._last_frame = None
                            self.clear()
                            self.strip.show()
                        elif manual:
                            self.fill_pattern([
                                tuple(channel * level * self.brightness // 25500 for channel in rgb)
                                if on else BLACK
                                for rgb, on, level in self._pixels
                            ])
                        elif effect:
                            self._render_effect(style, monotonic())
                    if not enabled:
                        sleep(1)
                    elif manual:
                        sleep(0.1)
                    elif effect:
                        sleep(FRAME_INTERVAL)
                    else:
                        getattr(self, style if style in styles else "solid")()
                        self.counter = (self.counter + 1) % self.counter_max
                except Exception as error:
                    self.log.error("WS2812 error: %s", error)
                    sleep(5)

    return PixelWS2812
