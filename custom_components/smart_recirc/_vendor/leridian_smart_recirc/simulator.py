"""Synthetic controller for offline tests; listens on loopback only by default."""

import asyncio
from contextlib import suppress
from dataclasses import replace

from .framing import Decoder, Frame, encode
from .identifiers import Identifier
from .settings import SETTINGS, STATUS, parse_schedules


class Simulator:
    def __init__(self) -> None:
        self.values = {
            Identifier.IDENTITY: bytes.fromhex("020000000001"),
            Identifier.AUTH_STATE: b"\x00",
            Identifier.NAME: b"Simulated recirculator",
            Identifier.FIRMWARE: b"6.2.2",
            Identifier.TEMPERATURE_PAIR: b"72.9,75.2",
        }
        self.values.update(
            {setting.identifier: bytes([setting.minimum]) for setting in SETTINGS.values()}
        )
        self.values.update({identifier: b"\x00" for identifier in STATUS.values()})
        self.values.update(
            {
                Identifier.FLOW: b"\x00",
                Identifier.TEMPERATURE_DIFFERENCES: b"\x08\x0c",
                Identifier.SCHEDULES: b"",
                Identifier.LOG_FORMAT: b"YMDhmsftt",
                Identifier.LOGS: bytes([26, 9, 23, 12, 0, 128, 2, 72, 80, 0x12]),
            }
        )
        self.received: list[Frame] = []
        self.delay = 0.0
        self.fragment = False
        self.wrong_identifier = False
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self.writers: set[asyncio.StreamWriter] = set()
        self.request_received = asyncio.Event()
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def push(self, identifier: int, payload: bytes) -> None:
        for writer in list(self.writers):
            writer.write(encode(Frame(identifier, payload), request=False))
            await writer.drain()

    async def disconnect_clients(self) -> None:
        for writer in list(self.writers):
            writer.close()
            await writer.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task
        self._tasks.add(task)
        self.writers.add(writer)
        decoder = Decoder(request=True)
        try:
            while data := await reader.read(4096):
                for frame in decoder.feed(data):
                    self.received.append(frame)
                    self.request_received.set()
                    if frame.mode == 1:
                        if frame.identifier == Identifier.TRIGGER:
                            self.values[Identifier.PUMP_RUNNING] = frame.payload
                            writer.write(
                                encode(Frame(Identifier.PUMP_RUNNING, frame.payload), request=False)
                            )
                            await writer.drain()
                        elif frame.identifier in (
                            Identifier.SET_SCHEDULE,
                            Identifier.DELETE_SCHEDULE,
                        ):
                            items = list(parse_schedules(self.values[Identifier.SCHEDULES]))
                            new = (
                                parse_schedules(frame.payload)[0]
                                if frame.identifier == Identifier.SET_SCHEDULE
                                else None
                            )
                            slot = new.slot if new else frame.payload[0]
                            items = [item for item in items if item.slot != slot] + (
                                [new] if new else []
                            )
                            items.sort(key=lambda item: item.slot)
                            if not new:
                                items = [
                                    replace(item, slot=index) for index, item in enumerate(items)
                                ]
                            self.values[Identifier.SCHEDULES] = b"".join(
                                item.encode() for item in items
                            )
                        else:
                            self.values[Identifier(frame.identifier)] = frame.payload
                        continue
                    if frame.mode != 0 or frame.payload or frame.identifier not in self.values:
                        return
                    await asyncio.sleep(self.delay)
                    identifier = frame.identifier + int(self.wrong_identifier)
                    response = encode(
                        Frame(identifier, self.values[Identifier(frame.identifier)]), request=False
                    )
                    chunks = [bytes([b]) for b in response] if self.fragment else [response]
                    for chunk in chunks:
                        writer.write(chunk)
                        await writer.drain()
                        await asyncio.sleep(0)
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            self._tasks.discard(task)
            self.writers.discard(writer)
