"""Prepare internal settings on an offline copy of effective alpha.10 app data."""

import argparse
import json

from pathlib import Path

from devices import Registry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app_data_copy", type=Path)
    args = parser.parse_args()
    directory = args.app_data_copy
    try:
        effective = json.loads((directory / "options.json").read_text())
        registry = Registry(directory / "pc-mcp" / "devices.json")
        if not isinstance(effective, dict) or not {"allow_wake", "allow_shutdown"} <= effective.keys():
            raise ValueError("Expected effective alpha.10 options")
        registry.migrate_settings(effective, check_registry=True)
    except (ValueError, OSError):
        parser.exit(1, "Migratie niet voltooid. Controleer de effectieve alpha.10-appdata.\n")
    print("App-instellingen voorbereid.")


if __name__ == "__main__":
    main()
