"""Talking-avatar speech client. Python 3.10+."""
import asyncio
from dataclasses import dataclass
from decimal import Decimal
import inspect
import json
import math
import re
import struct

from websockets.asyncio.client import connect as _connect
from websockets.exceptions import ConnectionClosed

from _sdk_tls import TLS_CONTEXT


class connect(_connect):
    """An upgrade may never change the configured destination."""
    def process_redirect(self, exc):
        return exc


ENDPOINT = "wss://demo.tokenlum.cn/v1/live/audio"
# Keep backpressure on media bursts but never leave the control reader waiting
# indefinitely for a stalled callback. 256 maximum-sized events fit in 52 MiB.
_MAX_EVENTS = 256


class TurnInterrupted(RuntimeError):
    """The gateway replaced the lease. This turn will never be replayed."""


def _options(mode, recovery):
    if mode != "AUDIO":
        raise ValueError("Expected AUDIO mode")
    if type(recovery) is not bool:
        raise ValueError("recovery must be a boolean")


def _valid_phase(value):
    return type(value) is int and 0 <= value < 2**53


def _valid_id(value):
    return isinstance(value, str) and bool(value.strip())


def _rate(receipt):
    rate = receipt.get("rate")
    if type(rate) not in (Decimal, int) or not 0 < rate < 1000000:
        raise ValueError("invalid recovery rate")
    return Decimal(rate)


async def _notify(callback, segment_id):
    if callback:
        result = callback(segment_id)
        if inspect.isawaitable(result):
            await result


@dataclass(frozen=True)
class Frame:
    turn: int
    sequence: int
    h264: bytes
    pcm: bytes  # Valid PCM16LE samples only. Empty for padding frames.

    @property
    def time_ms(self):
        return self.sequence * 40


def decode(data, turn, index):
    if not isinstance(data, bytes) or len(data) < 14:
        raise ValueError("expected media")
    number, seq, valid, size = struct.unpack_from(">IIHI", data)
    if (number != turn or seq != index or valid > 1920 or
            not 0 < size <= 196608 or len(data) != size + 3854):
        raise ValueError("invalid media frame")
    return Frame(turn, index, data[14:14+size], data[14+size:14+size+valid*2])


async def _parts(source):
    if isinstance(source, (str, bytes)):
        yield source
    elif hasattr(source, "__aiter__"):
        async for part in source:
            yield part
    else:
        for part in source:
            yield part


class Session:
    """One billable connection. Use async with and await each turn before starting the next."""

    def __init__(self, api_key=None, avatar_id=None, mode="AUDIO", *,
                 queue_timeout=60, response_timeout=60, on_session_id=None,
                 recovery=False, recovery_phase=None, on_recovering=None, on_recovered=None):
        if api_key is None or avatar_id is None:
            from sdk_defaults import API_KEY, AVATAR_ID
            api_key = API_KEY if api_key is None else api_key
            avatar_id = AVATAR_ID if avatar_id is None else avatar_id
        self._on_session_id = on_session_id
        _options(mode, recovery)
        if recovery_phase is not None and not callable(recovery_phase) and not _valid_phase(recovery_phase):
            raise ValueError("invalid recovery phase")
        for seconds in (queue_timeout, response_timeout):
            if type(seconds) not in (float, int) or seconds <= 0 or not math.isfinite(seconds):
                raise ValueError("timeouts must be positive finite seconds")
        self._queue_timeout, self._response_timeout = queue_timeout, response_timeout
        if not api_key:
            raise ValueError("Set AVATAR_API_KEY before opening a session.")
        if mode != "AUDIO" or not avatar_id:
            raise ValueError("expected avatar_id and AUDIO mode")
        self._hello = dict(apiKey=api_key, avatarId=avatar_id, mode=mode, readyAck=True)
        self._recovery, self._avatar = recovery, avatar_id
        self._on_recovering, self._on_recovered = on_recovering, on_recovered
        self._recovery_phase = recovery_phase
        self._next_phase = self._confirmed_turn = 0
        self._reader = self._worker = self._events = self._failure = None
        self._interrupted = False
        self._settled = asyncio.Event()
        self.opening_phase = self.segment_id = self.generation = self.rate = None
        if recovery:
            self._hello["recovery"] = True
        self._mode = mode
        self._ws = None
        self._turn = 0
        self._active = self._started = self._cancel = False
        self.id = self.status = None

    async def __aenter__(self):
        if not self._hello:
            raise RuntimeError("create a new session")
        self._ws = await connect(ENDPOINT, compression=None, open_timeout=10,
                                 ping_interval=10, close_timeout=3, max_size=210000,
                                 ssl=TLS_CONTEXT)
        try:
            await self._ws.send(json.dumps(self._hello, ensure_ascii=False))
            self._hello.clear()
            first = json.loads(await asyncio.wait_for(self._ws.recv(), 15), parse_float=Decimal)
            self.id = first["id"]
            self.segment_id = self.id
            if first.get("status") not in ("QUEUED", "OFFERED"):
                raise ValueError("invalid service handshake")
            self.status = first["status"]
            if self._recovery:
                if (not _valid_id(self.id) or first.get("sessionId") != self.id or
                        type(first.get("generation")) is not int or first["generation"] != 1 or
                        "rate" not in first or "op" in first):
                    raise RuntimeError("RECOVERY_UNSUPPORTED")
                self.generation, self.rate = 1, _rate(first)
            if self._on_session_id:
                self._on_session_id(self.id)
            # The receipt echoes the request before the worker confirms support.
            signal = await asyncio.wait_for(self._ws.recv(), self._queue_timeout)
            if signal == "confirmReady":
                await self._ws.send('{"op":"readyAck"}')
                signal = await asyncio.wait_for(self._ws.recv(), self._response_timeout)
            elif self._recovery:
                raise RuntimeError("RECOVERY_UNSUPPORTED")
            if signal != "ready":
                raise ValueError("invalid service handshake")
            self.status = "ready"
            if self._recovery:
                self._settled.set()
                self._reader = asyncio.create_task(self._listen())
            return self
        except BaseException:
            await self.close()
            raise

    async def close(self):
        if self._ws is not None and self.status != "closed":
            self.status = "closed"
            self._settled.set()
            current = asyncio.current_task()
            if self._worker and self._worker is not current and not self._interrupted:
                self._worker.cancel()
            if self._reader and self._reader is not current:
                self._reader.cancel()
                await asyncio.gather(self._reader, return_exceptions=True)
            await self._ws.close()

    async def cancel_recovery(self):
        """Release both the recovery request and this connection."""
        if self.status == "recovering":
            self.status = "cancelling"
            try:
                await self._ws.send('{"op":"cancelRecovery","generation":2}')
            finally:
                await self.close()

    async def wait_recovered(self):
        """After interruption, wait for a confirmed replacement or raise on failure."""
        if not self._recovery or self._reader is None:
            raise RuntimeError("recovery is not active")
        await self._settled.wait()
        if self.status != "ready":
            raise self._failure or ConnectionError("session closed")
        return self.segment_id

    async def _listen(self):
        # Exactly one reader, including between turns and while the window drains.
        try:
            while self.status == "ready":
                event = await self._ws.recv()
                if isinstance(event, str) and event.lstrip().startswith("{"):
                    receipt = json.loads(event, parse_float=Decimal)
                    if receipt.get("op") == "recovering":
                        await self._recover(receipt)
                        continue
                if self._events is None:
                    raise ValueError("unexpected idle message")
                if self._events.full():
                    try:
                        await asyncio.wait_for(self._events.put(event), min(1, self._response_timeout))
                    except asyncio.TimeoutError:
                        raise RuntimeError("MEDIA_BACKLOG_FULL") from None
                else:
                    self._events.put_nowait(event)
                await asyncio.sleep(0)
        except Exception as error:
            self._failure = error
            await self.close()

    async def _recover(self, offer):
        last = offer.get("lastTurn")
        if (self.generation != 1 or offer.get("sessionId") != self.id or
                not _valid_id(offer.get("id")) or offer["id"] == self.id or
                type(offer.get("generation")) is not int or offer["generation"] != 2 or
                offer.get("status") not in ("QUEUED", "OFFERED") or
                offer.get("avatarId") != self._avatar or offer.get("mode") != self._mode or
                ("voiceId" in offer and offer["voiceId"] not in (None, "")) or
                _rate(offer) != self.rate or type(last) is not int or
                not self._confirmed_turn <= last < 2**32 - 1):
            raise ValueError("invalid recovery offer")
        deadline = asyncio.get_running_loop().time() + 30
        self._settled.clear()
        self.status = "recovering"
        self.segment_id, self.generation = offer["id"], 2
        if self._worker is not None and not self._worker.done():
            self._interrupted = self._cancel = True
            self._worker.cancel()
        await _notify(self._on_recovering, self.segment_id)
        if self.status != "recovering":
            return
        self._turn = max(self._turn, last)

        async def expect(signal, timeout):
            remaining = deadline - asyncio.get_running_loop().time()
            if await asyncio.wait_for(self._ws.recv(), min(remaining, timeout)) != signal:
                raise ValueError("invalid recovery handshake")

        await expect("confirmReady", self._queue_timeout)
        if self.status != "recovering":
            return
        phase = self._next_phase if self._recovery_phase is None else self._recovery_phase
        if callable(phase):
            phase = phase()
        if not _valid_phase(phase):
            raise ValueError("invalid recovery phase")
        await self._ws.send(json.dumps(dict(op="readyAck", generation=2, phase=phase)))
        await expect("ready", self._response_timeout)
        if self.status == "recovering":
            self.opening_phase = phase
            self.status = "ready"
            self._settled.set()
            await _notify(self._on_recovered, self.segment_id)

    async def _receive(self):
        if self._recovery:
            if self._interrupted:
                raise TurnInterrupted("turn interrupted by recovery")
            if self.status != "ready":
                raise self._failure or ConnectionError("session closed")
            return await self._events.get()
        return await self._ws.recv()

    async def __aexit__(self, *args):
        await self.close()

    async def _command(self, op, **fields):
        if self._interrupted:
            raise TurnInterrupted("turn interrupted by recovery")
        await self._ws.send(json.dumps(dict(op=op, turn=self._turn, **fields), ensure_ascii=False))

    async def cancel(self):
        """Stop the active turn. Billing continues until close()."""
        if self._active and not self._cancel:
            self._cancel = True
            self._cancel_deadline = asyncio.get_running_loop().time() + self._response_timeout
            if self._started:
                await self._command("cancel")

    async def audio(self, source, on_frame, phase=0):
        if self._mode != "AUDIO":
            raise ValueError("audio requires AUDIO mode")
        return await self._run("audio", source, on_frame, phase)

    async def _upload(self, kind, source, ack):
        total = chunk = 0
        async for block in _parts(source):
            if self._cancel:
                return
            if not isinstance(block, bytes) or len(block) % 2:
                raise ValueError("Expected complete mono 48 kHz PCM16LE samples")
            total += len(block)
            if total > 60 * 96000:
                raise ValueError("Limit each turn to 60 seconds")
            for offset in range(0, len(block), 38400):
                if self._cancel:
                    return
                part = block[offset:offset+38400]
                ack.clear()
                await self._ws.send(struct.pack(">II", self._turn, chunk) + part)
                chunk += 1
                await asyncio.wait_for(ack.wait(), self._response_timeout)
        if not self._cancel:
            if not total:
                raise ValueError("Empty audio")
            await self._command("end")
            return total

    async def _run(self, kind, source, on_frame, phase):
        if self._failure:
            raise self._failure
        if self.status != "ready" or self._active:
            raise RuntimeError("session unavailable or turn already active")
        if not callable(on_frame) or (not callable(phase) and not _valid_phase(phase)):
            raise ValueError("invalid phase or callback")
        if self._turn >= 2**32 - 1:
            raise OverflowError("turn number exhausted")
        if self.opening_phase is not None:
            phase, self.opening_phase = self.opening_phase, None
        self._active = True
        self._cancel = self._interrupted = False
        self._turn += 1
        try:
            if not self._recovery:
                return await self._perform(kind, source, on_frame, phase)
            self._events = asyncio.Queue(_MAX_EVENTS)
            self._worker = asyncio.create_task(self._perform(kind, source, on_frame, phase))
            try:
                result = await self._worker
            except asyncio.CancelledError:
                if self._interrupted:
                    raise TurnInterrupted("turn interrupted by recovery") from None
                if self.status == "closed":
                    raise self._failure or ConnectionError("session closed") from None
                raise
            if self._interrupted:
                raise TurnInterrupted("turn interrupted by recovery")
            return result
        except TurnInterrupted:
            if not self._interrupted:
                await self.close()
            raise
        except BaseException:
            await self.close()
            raise
        finally:
            self._events = self._worker = None
            self._active = self._started = False

    async def _perform(self, kind, source, on_frame, phase):
        deferred = callable(phase)
        n = padding = received = 0
        uploaded = None
        tail = False
        tasks = set()
        try:
            positioned = not deferred
            if deferred:
                await self._command("begin", input=kind, phase=0, deferPhase=True)
            else:
                self._next_phase = phase
                await self._command("begin", input=kind, phase=phase)
            if await asyncio.wait_for(self._receive(), self._response_timeout) != "started":
                raise ValueError("turn rejected")
            self._confirmed_turn = self._turn
            self._started = True
            ack = asyncio.Event()
            if self._cancel:
                await self._command("cancel")
            else:
                upload = asyncio.create_task(self._upload(kind, source, ack))
                tasks.add(upload)
            while True:
                read = asyncio.create_task(self._receive())
                tasks.add(read)
                while read in tasks:
                    timeout = self._response_timeout
                    if self._cancel:
                        timeout = self._cancel_deadline - asyncio.get_running_loop().time()
                    done, _ = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                    if not done or timeout <= 0:
                        raise asyncio.TimeoutError("gateway response timeout")
                    for task in done:
                        tasks.remove(task)
                        if task is not read:
                            uploaded = task.result()
                event = read.result()
                if event == "idle":
                    self._started = False
                    if not self._cancel and (not n or n % 4):
                        raise ValueError("incomplete media")
                    if not self._cancel and kind == "audio" and received != uploaded:
                        raise ValueError("incomplete or excess PCM audio")
                    return n
                if event == "accepted":
                    ack.set()
                    continue
                if isinstance(event, str) and deferred:
                    msg = json.loads(event)
                    if msg.get("op") == "position":
                        if positioned or msg.get("turn") != self._turn:
                            raise ValueError("unexpected position request")
                        if not self._cancel:
                            start = phase()
                            if type(start) is not int or not 1 <= start < 2**53:
                                raise ValueError("Deferred phase must be an integer from 1 to 2^53 - 1.")
                            await self._command("phase", phase=start)
                            self._next_phase = start
                            positioned = True
                        continue
                if self._cancel and isinstance(event, bytes):
                    continue
                if not positioned:
                    raise ValueError("missing position request before media")
                frame = decode(event, self._turn, n)
                if not frame.pcm:
                    padding += 1
                if (tail and frame.pcm) or padding > 3 or (not n and not frame.pcm):
                    raise ValueError("invalid tail padding")
                tail = len(frame.pcm) < 3840
                received += len(frame.pcm)
                n += 1
                self._next_phase += 1
                result = on_frame(frame)
                if inspect.isawaitable(result):
                    await result
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
