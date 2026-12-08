# Changelog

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
