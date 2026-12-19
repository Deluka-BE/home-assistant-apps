# Changelog

## Unreleased
- Recognize an optional backup-first shutdown handler without claiming the host is off while its backup is queued.

## 0.1.5
- Configure host, SSH account and wake parameters at install time instead of using test site values.
- Keep wake and shutdown disabled until explicitly enabled.
- Add an installable ARM64 package with isolated regression tests.
