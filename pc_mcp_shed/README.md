# PC MCP

Home Assistant OS app for checking a local Linux host and its VM through MCPHub. Wake-on-LAN and graceful shutdown are independently disabled by default.

## Start with status only

1. Configure the target's private IPv4 address and dedicated SSH username. Set the verified Ed25519 host public key as type and base64 only. Set a unique random MCP bearer (at least 32 ASCII characters). Do not share the bearer.
2. Start the app. Copy only its client public key, shown on the `SHED_CLIENT_PUBLIC_KEY` log line. The key stays private to this app instance.
3. On the managed host, use a dedicated SSH identity with a source-IP restriction, no forwarding, no interactive shell and a fixed server-side command handler. Allow only the literal `status` request for the initial test. The handler returns JSON with `host`, `vm` and `outcome`; never grant this key general command execution. A host-side handler is required and not installed by this app.
4. Add a Streamable HTTP MCPHub entry at `http://172.30.32.1:18796/mcp` with the bearer header. This is the internal Supervisor bridge, not a LAN address. Do not forward the port or put the raw app endpoint on the internet. Run `shed_status` first.

Keep wake and shutdown disabled until tested separately with authorization. Wake needs a configured MAC on the local wired network and a verified broadcast route. Shutdown needs a VM-first server-side handler that accepts only the documented literal actions; it must refuse unsafe power-off and not force the VM off. Enable shutdown only when the MCPHub and proxy read timeouts cover the full request, including the VM-stop window and bounded retry (allow at least 16 minutes). An uncertain result is not success and must not be blindly retried.

This app does not expose a general shell, accept arbitrary commands, run rclone, or manage backups.


An optional backup-first handler may answer `backup-poweroff-approved` to
`poweroff-check`, then `backup_queued` or `backup_already_pending` to the
single `poweroff` request. These are not shutdown confirmations. Read
`shed_status` again to see the host-side status; do not retry an uncertain
request. The existing VM-first synchronous handler remains supported.
