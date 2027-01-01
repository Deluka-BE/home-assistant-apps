"""GPL-2.0-only. Version-checked launcher, no changes to installed source files."""
from importlib import import_module
import json
from pathlib import Path

EXPECTED = {'pironman5': '1.2.6', 'pm_auto': '1.2.5', 'pm_dashboard': '1.2.6'}


def main(config_path=Path('/data/config.json'), seed=Path('/config/initial-config.json')):
    for package, expected in EXPECTED.items():
        actual = import_module(package + '.version').__version__
        if actual != expected:
            raise RuntimeError(f'Unsupported {package} {actual}; expected {expected}. Stop this test add-on and use the original.')
        print(f'{package}: {actual}', flush=True)

    from text_oled import make_text_oled
    from api import register
    from rgb_pixels import make_pixel_ws2812
    import pm_auto.pm_auto as auto_module
    import pm_auto.ws2812 as rgb_module
    from pm_auto.oled import OLED
    auto_module.OLED = make_text_oled(OLED)
    rgb_module.WS2812 = make_pixel_ws2812(rgb_module.WS2812, rgb_module.RGB_STYLES)

    from pironman5.pironman5 import Pironman5
    import pm_dashboard.pm_dashboard as dashboard_module

    if not config_path.exists() and seed.exists():
        config = json.loads(seed.read_text())
        if not isinstance(config, dict) or not isinstance(config.get('system'), dict):
            raise ValueError('initial-config.json must be the data object from get-config')
        config_path.write_text(json.dumps(config, indent=2))

    service = Pironman5(config_path=str(config_path))
    register(dashboard_module.__app__, service.pm_auto.oled, service.pm_auto.ws2812)
    service.set_debug_level('INFO')
    print('OLED text extension 0.3.0-alpha.2 ready; API port 34001', flush=True)
    service.start()


if __name__ == '__main__':
    main()
