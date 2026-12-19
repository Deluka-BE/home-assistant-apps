import asyncio
from settings import prepare_identity
from endpoint import serve

async def main():
    try:
        ready = prepare_identity()
    except (OSError, ValueError):
        ready = False
        print("PC_MCP_CONFIGURATION_REQUIRED: check the host, SSH user and pinned host key", flush=True)
    if ready:
        await serve()
    await asyncio.Event().wait()

asyncio.run(main())
