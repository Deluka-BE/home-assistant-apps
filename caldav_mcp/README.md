# CalDav MCP

Standalone Home Assistant OS add-on for the existing iCloud CalDAV provider,
available for ARM64 (`aarch64`). HAOS builds the image locally from this
directory. This add-on does not import or configure the old Gateway, Auth0,
Hevy, Funnel or MCPHub.

The local `0.1.0-alpha.4` candidate extends the event output schemas to describe
offset-free floating datetimes correctly; event values and timezone semantics
are preserved. Version `0.1.0-alpha.3` adds a private log page.
Version `0.1.0-alpha.2` named the add-on and MCP server
**CalDav MCP**. The first alpha was
tested on the user's RPi4 through its MCPHub: calendar and event reads, event
creation, updates and deletion succeeded, including verification that temporary
test events were removed. The rename has been checked with the offline suite;
publishing it does not install or update a running add-on. See
[OVERDRACHT.md](OVERDRACHT.md) for the test record and [CHANGELOG.md](CHANGELOG.md)
for version changes.

The seven tool names, argument schemas and annotations come from
`hevy_mcp/providers/calendar/tools.py` at upstream commit
`184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf`:

- `calendar_list_calendars`
- `calendar_list_events`
- `calendar_get_event`
- `calendar_get_timezone_diagnostic`
- `calendar_create_event`
- `calendar_update_event`
- `calendar_delete_event`

`CalendarEvent.start/end` output schemas add a bounded local datetime pattern
alongside the existing RFC3339 timestamp and date formats. This corrects strict
MCP client validation of floating events without assigning an offset. Other
provider behavior is unchanged. `UPSTREAM.json` records upstream Git blob hashes
and explicitly adapted model/test files. Original remaining calendar tests are copied
unchanged. Four checks for the old Gateway bootstrap, its 26-tool set and Auth0
are replaced by standalone options/auth/HTTP checks. The secured create/read
test now uses the standalone app, retaining the unauthorized-no-write check.

## Configuration and internal endpoint

Local HAOS options are required: `mcp_token`, `caldav_url`, `caldav_username`,
`caldav_password`, and `caldav_timeout`. Configure an independently generated
random MCP token of 32–512 printable ASCII characters, the iCloud HTTPS URL,
Apple account name and Apple app-specific password. The timeout is 1–60 seconds.
Options are read from `/data/options.json`, never rewritten or printed, and
replace all inherited CalDAV settings. Empty/incomplete options refuse startup.

The endpoint is `http://<add-on-hostname>:8765/mcp` on the Supervisor bridge
network, using `Authorization: Bearer <mcp_token>`. The hostname is the internal
hostname returned by Supervisor for this add-on; it is not a host/LAN address.
Configure MCPHub to use that internal URL and header from the same HAOS bridge.
Do not use the add-on's bridge hostname from another HAOS host. No MCPHub
configuration changes are included in the add-on.

## Private logs

Open **Web UI** on the add-on page to view CalDav MCP's own logs through
Home Assistant ingress. The log page accepts only the Supervisor ingress proxy;
it does not publish an extra host port or grant access to the MCP endpoint.
The seven calendar tools still require their existing Bearer authentication.

Choose `debug`, `info`, `warn` or `error` in the add-on's `log_level` option
(default `info`). Existing configurations without the new option default to
`info`. The page can also change the active level until the next restart and
filter the displayed severity separately. Each record has a readable timestamp
with an explicit UTC offset, using the add-on's `TZ` environment setting or UTC
when it is absent or invalid.

Logs stay in `/data/caldav_logs/logs.sqlite3`, owned by this add-on. Records
older than ten days are removed on startup, writes and reads, with a background
cleanup every minute. A 20,000-record cap additionally bounds storage during
debug logging. The page shows the latest 500 records matching its filter.
The log directory is excluded from new HAOS add-on backups.

**Logs leegmaken** permanently removes all of this add-on's stored log records.
Only new records appear afterwards. Clearing does not restart the add-on or
change appointments, credentials or other files. The operation requires a
confirmation on the page and a CSRF-protected POST.

The add-on does not forward these logs to stdout or stderr, so they are not
copied into the central HAOS journal. Existing historical HAOS logs are not
imported, displayed or deleted by this feature; HAOS may still record its own
container lifecycle messages independently. If startup cannot complete, the
private startup error is stored for inspection after a successful start.

Even `debug` records only operation names, duration and fixed error categories.
It never enables raw SDK/HTTP debug traces or stores tool arguments, calendar
names, event content, IDs, credentials, headers or URLs. A runtime logging
failure does not change successful calendar tool results.

Transport is stateless MCP Streamable HTTP with JSON responses. Initialize,
notifications, tool discovery and calls use POST; GET SSE and DELETE sessions
are not supported (405). No session ID or persistent session is required.
Requests accept MCP's `application/json, text/event-stream` media types. The
body limit is 64 KiB. Duplicate/missing/incorrect Authorization is rejected;
Origin headers, query strings, other paths and unapproved Host headers are
rejected. Tokens must be supplied in the Authorization header.

There is no host networking or Funnel. Ingress serves only the private log page
through the Supervisor. The `8765/tcp: null` setting
leaves the host port unpublished. Before listening, the add-on uses its injected
Supervisor token only for `GET /addons/self/info`. It requires Supervisor to
confirm bridge networking, its internal hostname and no mapped host ports.
Failure, absent fields or an unexpected response refuse startup. Supervisor
API access is requested for this check; Home Assistant API access is not.

Internal HTTP relies on the isolated HAOS bridge; the bearer is sent in plaintext
inside that network. Do not expose this port externally. Startup verification
is a snapshot, not continuous monitoring of Supervisor network configuration.

SDK diagnostics are suppressed and Uvicorn access logging and forwarded-header
trust are disabled. The provider retains its existing safe errors and bounded
diagnostics. Writes still require an explicit tool call, use the existing
conditional mutation guards and never automatically follow redirects/retry.

## Local ARM64 build packaging

The catalog entry advertises only `aarch64`, defaults to manual startup, and has
no `image` field: HAOS builds from this directory. The Dockerfile uses
`python:3.14-slim-bookworm` and installs the unchanged upstream runtime lock with
binary wheels only. It copies only the provider and standalone entry points.
The full upstream lock is retained, including currently unused dependencies;
dependency pruning is outside this proof of concept.

For a separately authorized ARM64 build environment, the build context is
`caldav_mcp/` and the target platform is `linux/arm64`. A build requires the base
image and matching wheels to be available. Neither the image nor ARM64 wheels
were fetched or built in this task. There is no claim of an offline-complete
image build performed by the local offline suite. RPi4 build/start and the
successful live calendar checks are recorded separately in `OVERDRACHT.md`.

## Offline verification

Use the provided task venv; do not install dependencies as part of testing:

```sh
cd /home/philip/ai-machine/caldav-task-c29056d1-9/caldav_mcp
timeout 30 /home/philip/ai-machine/caldav-test-venv/bin/python -X faulthandler -m tests.run_offline
```

The standard-library unittest runner blocks socket connections, DNS resolution
and datagram sends while using the original mocked CalDAV fixtures, mocked
Supervisor responses and an in-process ASGI client. It opens no HTTP listener.
It also checks log retention/clearing, ingress access, CSRF, matching tool
contracts with and without logging, strict event output schema validation and
calendar calls during log failures. If Node is available, run
`node tests/log_ui_runtime.cjs` from this directory for the offline UI race and
text-rendering checks; Node is not a runtime dependency of the add-on.
See `VALIDATION.md` for the initial local checks and `OVERDRACHT.md` for the
current live validation and remaining work.

See [RELEASE_ACCEPTANCE.md](RELEASE_ACCEPTANCE.md) for the bounded rollout
proposal, native acceptance checks and rollback requirements. A local candidate
does not update the existing RPi4 installation.
