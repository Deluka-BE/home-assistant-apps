# Changelog

## 0.1.0-alpha.4

- Describe offset-free floating datetimes in event output schemas so strict MCP
  clients can accept these events without assigning them a timezone.
- Preserve event values, calendar operations and the seven existing tool names
  and argument contracts; add strict output schema regression coverage for all
  four tools that return events.

## 0.1.0-alpha.3

- Add a private ingress log page with DEBUG, INFO, WARN and ERROR levels,
  readable timestamps, severity filtering and confirmed clearing.
- Store only the add-on's own logs; exclude them from add-on backups and do not
  forward them to the central HAOS journal.
- Remove records older than ten days and cap storage at 20,000 records.
- Keep raw HTTP/SDK diagnostics disabled and omit credentials and calendar data.
- Preserve all seven calendar tool contracts and isolate tools from runtime
  logging failures.

## 0.1.0-alpha.2

- Rename the Home Assistant add-on and MCP server to **CalDav MCP**.
- Include startup diagnostics that identify invalid options or internal-network
  settings without logging configuration values or credentials.
- Add the app to the repository catalog and document successful RPi4 calendar
  reads, event creation, updates and verified deletion through MCPHub.

## 0.1.0-alpha.1

- Package the existing seven iCloud calendar tools as a standalone ARM64 HAOS
  add-on with internal Streamable HTTP and Bearer authentication.
- Retain the upstream provider and dependency lock, conditional writes,
  idempotent creation and safe diagnostics.
- Add offline provider, authentication, transport and startup checks.
