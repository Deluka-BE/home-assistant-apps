#!/bin/sh
# Called by the native ARM64 smoke test after its TLS/browser checks.
set -eu
test_dir="$(pwd)/apple_music_browser/tests"
server_id=$(docker run -d --network apple-test --network-alias apple-internal \
  --add-host supervisor:127.0.0.1 -v "$test_dir:/tests:ro" \
  --entrypoint /opt/venv/bin/python apple-music-test /tests/internal_http_network.py serve)
trap 'docker logs "$server_id"; docker rm -f "$server_id"' EXIT
docker inspect "$server_id" | python3 -c '
import json,sys
info=json.load(sys.stdin)[0]
assert not info["HostConfig"]["PortBindings"]
assert not info["HostConfig"]["PublishAllPorts"]
assert not info["HostConfig"]["Privileged"]
assert not info["NetworkSettings"]["Ports"]
print("Internal HTTP Docker fixture: no host port published, no privileged mode: PASS")'
docker run --rm --network apple-test -v "$test_dir:/tests:ro" \
  --entrypoint /opt/venv/bin/python apple-music-test \
  /tests/internal_http_network.py probe http://apple-internal:8765/mcp
