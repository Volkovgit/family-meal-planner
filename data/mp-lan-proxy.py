import asyncio

LISTEN_HOST = "192.168.3.198"
LISTEN_PORT = 8000
TARGET_HOST = "127.0.0.1"
TARGET_PORT = 8000


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection(TARGET_HOST, TARGET_PORT)
    except OSError:
        writer.close()
        return
    await asyncio.gather(
        pump(reader, upstream_writer),
        pump(upstream_reader, writer),
        return_exceptions=True,
    )
    try:
        writer.close()
    except OSError:
        pass


async def main() -> None:
    server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT)
    print("PROXY_READY", flush=True)
    async with server:
        await server.serve_forever()


asyncio.run(main())
