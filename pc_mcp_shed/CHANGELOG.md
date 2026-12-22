# Changelog

## 0.1.7
- Add device management in Home Assistant and read-only PC and VM status through MCPHub.
- Add MCPHub connection diagnostics and migrate existing Shed and hub settings to private app storage.
- Keep sleep, hibernate, restart, VM pause and resume disabled in the production build.

## 0.1.6
- Recognize an optional backup-first shutdown handler without claiming the host is off while its backup is queued.

## 0.1.5
- Configure host, SSH account and wake parameters at install time instead of using test site values.
- Keep wake and shutdown disabled until explicitly enabled.
- Add an installable ARM64 package with isolated regression tests.
