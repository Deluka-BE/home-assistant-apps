# Task task-c29056d1-9 — local validation

> Historical record of the initial local validation. For the current status,
> completed RPi4 live read/write checks on 8 December 2026, working access route and
> remaining work, read [OVERDRACHT.md](OVERDRACHT.md). The remaining-check and
> review-status statements below describe the initial validation milestone,
> not the current project status.

Repository: isolated local clone of `Deluka-BE/home-assistant-apps` at
`/home/philip/ai-machine/caldav-task-c29056d1-9`.
Branch: `caldav-standalone-task-c29056d1-9`.
Catalog base: `b507fb8aa6cc591eb45e5506f9fb923d2a1b54d7` (known local origin/main).
Provider source: `Deluka-BE/personal-mcp-gateway` commit
`184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf`.

## Evidence

Local test runtime: Python **3.14.4**, **x86_64** Linux.

- `timeout 30 /home/philip/ai-machine/caldav-test-venv/bin/python -X faulthandler -m tests.run_offline`
  from `caldav_mcp/`: **190 tests passed in 1.086 seconds**, exit 0. No external
  service requests; standard socket connect/DNS/datagram APIs denied by runner.
- `/home/philip/ai-machine/caldav-test-venv/bin/python -m compileall -q caldav_mcp`
  from repository root: passed.
- `git diff --cached --check`: passed after normalizing a trailing blank line
  in the adapted `tests/test_calendar.py`. Staged paths are confined to
  `caldav_mcp/`; private-key and GitHub-token pattern checks found no matches.
- `/home/philip/ai-machine/caldav-test-venv/bin/python -m pip check`: no broken
  requirements. All **48** runtime lock pins independently compared with
  installed package metadata; all match. No dependencies downloaded/installed
  during Lex's resumed work.
- Packaging tests verify provider Git blob identities, seven original tool
  contracts over HTTP, locked dependency copy, ARM64-only catalog entry, no
  published host port, no image reference or elevated container privileges.
- Added transport tests cover initialization, notification handling, fresh app
  lifecycle/shutdown, sessionless discovery/calls, all seven tools, create retry
  with identical target/If-None-Match, and recurring deletion using EXDATE and
  conditional PUT with If-Match. Negative tests cover Bearer auth, duplicate
  Authorization, browser Origin, paths/query, methods, Host, 64 KiB body limit
  and error redaction. Supervisor and startup checks are mocked.
- Reused provider tests cover ce2 filename/UID/recurrence scope, iCloud discovery,
  resource GET instead of UID REPORT, timezone/floating behavior, idempotency,
  prepared authentication/TLS/timeout, ETag conflicts, EXDATE, write redirect
  refusal, ambiguous failures without retries, and safe errors/diagnostics.

## Initial failures and previous hang

The handoff reported a prior MCP asyncio hang and an interrupted escalated run;
neither was a completed test run. No prior task test process was visible in the
current process namespace. No process was killed and no escalation was used.

The supplied venv has no pytest. The attempted `python -m pytest` therefore
failed immediately. These suites are unittest-based; no pytest is needed.
The first unittest provider run ran 176 tests and found one old Gateway-only
import in the create/read transport test. That test now uses the standalone app.
During new test development, assertions were corrected to match the original
provider contract: an idempotent retry uses a second conditional PUT against the
same resource, and the SDK emits the delete dict as JSON text content rather
than structuredContent. No provider behavior or schema was changed.

The isolated HTTP suite and final complete guarded suite finish promptly in the
current sandbox. The earlier hang was not reproduced; its original cause is
unknown. TestClient validates ASGI lifecycle, not Uvicorn's actual socket server.
No dedicated lint tool is available; syntax compilation and Git whitespace
checking are the local static checks.

## Remaining checks, outside this local result

Under separate authorization in an ARM64 test environment:

1. Build the image, checking Python base-image availability and binary wheels
   for every retained lock pin; start it on native ARM64.
2. Verify actual Supervisor option/schema handling, self-info authorization and
   response fields, internal hostname resolution, no host port mapping and
   startup refusal when a host port is mapped.
3. Check Uvicorn startup/shutdown and HTTP reachability from a test MCPHub on the
   same HAOS bridge, including Bearer headers and initialization/notifications.
4. Repeat tool flows against synthetic CalDAV fixtures in that runtime, including
   auth failures, conflicts, redirects, EXDATE and restart/idempotency behavior.

No production HAOS, live iCloud writes, old Gateway, MCPHub configuration,
Windows, secrets, access grants, downloads, push, publication or deployment were
used or changed. Gemi review is pending coordination by Planning; task -9 stays
open for review fixes.
