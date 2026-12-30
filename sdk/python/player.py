"""Play a single AUDIO turn, export an MP4, or do both on the same connection."""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from fractions import Fraction
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import wave

import av
import numpy as np

from avatar_session import Session
from avatar_portrait import Portrait, REFORMAT, rgb24

try:
    import sdk_defaults as defaults
except ModuleNotFoundError as exc:
    if exc.name != "sdk_defaults":
        raise
    defaults = None


FPS = 25
RATE = 48_000
SAMPLES = RATE // FPS
SLOT = SAMPLES * 2
MAX_PENDING_FRAMES = 3000
MAX_PENDING_BYTES = 64 * 1024 * 1024


class PlayerError(RuntimeError):
    """A local media or configuration failure."""


class PlaybackStopped(PlayerError):
    """The user closed the window or requested a stop."""


def _setting(name, field):
    return os.environ.get(name, getattr(defaults, field, "")).strip()


def _pack_path(pack):
    if pack is not None:
        return Path(pack)
    matches = list(Path(__file__).resolve().parent.joinpath("avatar-pack").rglob("AvatarPack.zip"))
    if len(matches) != 1:
        raise PlayerError("Select a local AvatarPack.zip with --pack.")
    return matches[0]


def _silent(pcm: bytes, previous: bool = True) -> bool:
    """Use the same peak and hysteretic RMS test as the mobile renderer."""
    if not pcm:
        return True
    if len(pcm) > SLOT or len(pcm) % 2:
        raise PlayerError("Invalid PCM16LE slot.")
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64) / 32768.0
    # Missing samples in a short final slot are zeros. Use the full denominator.
    return bool(np.max(np.abs(samples)) < .005 and
                np.dot(samples, samples) < SAMPLES * (.001 if previous else .0005) ** 2)


class _MouthDecoder:
    def __init__(self):
        self.codec = av.CodecContext.create("h264", "r")
        self.codec.thread_count = 1
        self.ahead = None

    def decode(self, payload):
        pictures = self.codec.decode(av.Packet(payload))
        if len(pictures) != 1 or (pictures[0].width, pictures[0].height) != (256, 256):
            raise PlayerError("Expected one 256 by 256 H.264 mouth picture per slot.")
        return rgb24(pictures[0])

    def picture(self, frame, neighbor):
        """Confirm a single quiet slot only after decoding its voiced neighbor."""
        if self.ahead is None:
            mouth = self.decode(frame.h264)
        else:
            expected, mouth = self.ahead
            self.ahead = None
            if frame is not expected:
                raise PlayerError("Unexpected lookahead frame.")
        if neighbor is not None:
            if neighbor.sequence != frame.sequence + 1:
                raise PlayerError("Nonadjacent lookahead frame.")
            # Never feed a picture twice to the predictive decoder.
            self.ahead = neighbor, self.decode(neighbor.h264)
        return mouth, self.ahead is not None


class _Mp4Writer:
    """Represent each 40 ms picture and its entire audio slot on one timeline."""

    def __init__(self, container, width, height):
        self.file = container
        self.video = container.add_stream("libx264", rate=FPS)
        video = self.video.codec_context
        video.width, video.height = width, height
        video.pix_fmt = "yuv420p"
        video.options = {"preset": "ultrafast", "crf": "18", "tune": "zerolatency"}
        video.thread_count = 1
        self.audio = container.add_stream("aac", rate=RATE)
        audio = self.audio.codec_context
        audio.layout = "mono"
        audio.bit_rate = 128_000
        audio.thread_count = 1
        container.start_encoding()

    def write(self, sequence, image, pcm):
        video = av.VideoFrame.from_ndarray(image, format="rgb24")
        if REFORMAT:
            video = video.reformat(format="yuv420p", **REFORMAT)
        video.pts, video.time_base = sequence, Fraction(1, FPS)
        for packet in self.video.encode(video):
            self.file.mux(packet)

        samples = np.frombuffer(pcm, dtype="<i2").reshape(1, -1)
        audio = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        audio.pts, audio.time_base = sequence * SAMPLES, Fraction(1, RATE)
        audio.sample_rate = RATE
        for packet in self.audio.encode(audio):
            self.file.mux(packet)

    def finish(self):
        for stream in (self.video, self.audio):
            for packet in stream.encode(None):
                self.file.mux(packet)


@contextmanager
def _record(target, portrait):
    """Commit a complete file only after successful drain and codec flush."""
    if target.suffix.lower() != ".mp4" or target.is_dir():
        raise PlayerError("Select an MP4 file for --output.")
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".mp4", delete=False) as temp:
        path = Path(temp.name)
    try:
        with av.open(str(path), "w", format="mp4", options={"movflags": "+faststart"}) as file:
            writer = _Mp4Writer(file, portrait.width, portrait.height)
            yield writer
            writer.finish()
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)


class _Frames:
    """Bound compressed input independently from display and encoding speed."""

    def __init__(self, phase):
        self.phase = phase
        self.queue = deque()
        self.changed = asyncio.Event()
        self.count = self.samples = self.pending_bytes = 0
        self.finished = self.tail = False
        self.quiet = True

    async def accept(self, frame):
        if frame.sequence != self.count:
            raise PlayerError("Unexpected media sequence.")
        # Reject malformed Annex B access units before any queued composition.
        # The decoder still validates the complete picture and its dimensions.
        nalu = frame.h264.lstrip(b"\0")
        if (len(nalu) < 3 or len(frame.h264) - len(nalu) < 2 or nalu[0] != 1
                or nalu[1] & 0x80 or not 0 < (nalu[1] & 31) < 24):
            raise PlayerError("Invalid H.264 access unit.")
        if (self.tail and frame.pcm) or (not self.count and not frame.pcm):
            raise PlayerError("Unexpected media padding.")
        size = len(frame.h264) + len(frame.pcm)
        if len(self.queue) >= MAX_PENDING_FRAMES or self.pending_bytes + size > MAX_PENDING_BYTES:
            raise PlayerError("Playback backlog exceeded the local memory limit.")
        self.tail = len(frame.pcm) < SLOT
        self.quiet = _silent(frame.pcm, self.quiet)
        self.queue.append((frame, self.quiet))
        self.pending_bytes += size
        self.samples += len(frame.pcm) // 2
        self.count += 1
        self.changed.set()
        await asyncio.sleep(0)

    def end(self, count, input_size):
        expected = ((input_size + SLOT * 4 - 1) // (SLOT * 4)) * 4
        if count != self.count or count != expected or self.samples * 2 != input_size:
            raise PlayerError("Incomplete audio or media sequence.")
        self.finished = True
        self.changed.set()

    async def pairs(self):
        # PCM identifies a candidate. The decoder must confirm its picture.
        previous_quiet = True
        while True:
            if len(self.queue) >= 2 or (self.finished and self.queue):
                frame, quiet = self.queue.popleft()
                self.pending_bytes -= len(frame.h264) + len(frame.pcm)
                neighbor = None
                if not previous_quiet and quiet and self.queue and not self.queue[0][1]:
                    neighbor = self.queue[0][0]
                previous_quiet = quiet
                yield frame, quiet, neighbor
            elif self.finished:
                return
            else:
                self.changed.clear()
                await self.changed.wait()


class Player:
    """One connection and one turn per render_pcm call. No automatic retries.

    With no output file, playback is the default. Supply an output file to
    export without a window, or add play=True to listen while recording.
    Call stop() from another thread or task to end an active call.
    """

    def __init__(self, api_key=None, avatar_id=None, pack=None, output=None, *,
                 play=None, phase=0):
        self._api_key = _setting("AVATAR_API_KEY", "API_KEY") if api_key is None else api_key
        self.avatar_id = _setting("AVATAR_ID", "AVATAR_ID") if avatar_id is None else avatar_id
        if not self._api_key or not self.avatar_id:
            raise PlayerError("Set AVATAR_API_KEY and check the avatar ID.")
        if type(phase) is not int or not 0 <= phase < 2**53:
            raise PlayerError("Phase must be a nonnegative 25 Hz tick below 2^53.")
        self.pack, self.phase = _pack_path(pack), phase
        self.output = Path(output) if output is not None else None
        self.play = self.output is None if play is None else play
        if self.output is None and not self.play:
            raise PlayerError("Select playback or an MP4 output.")
        if self.output is not None and self.output.resolve() == self.pack.resolve():
            raise PlayerError("The output cannot replace the avatar pack.")
        self._stop = Event()
        self._active = self._closed = False
        self.last_sequence, self.valid_samples = -1, 0

    def stop(self):
        """Abort the active turn, including a pending connection or local drain."""
        self._stop.set()

    def close(self):
        self._closed = True
        self.stop()

    async def render_pcm(self, pcm: bytes) -> int:
        """Send raw mono PCM16LE at 48 kHz. Return the slot count including padding."""
        if self._closed or self._active:
            raise PlayerError("Player is closed or already running.")
        if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2:
            raise PlayerError("Expected nonempty PCM16LE bytes with complete samples.")
        if pcm[:4] == b"RIFF" and pcm[8:12] == b"WAVE":
            raise PlayerError("Use --wav for WAVE files or pass only raw PCM samples.")
        self._stop.clear()
        self.last_sequence, self.valid_samples = -1, 0
        self._active = True
        try:
            with ExitStack() as stack:
                # Verify local assets, device and codecs before opening a connection.
                portrait = Portrait(self.pack, self.avatar_id)
                stack.callback(portrait.close)
                decoder = _MouthDecoder()
                writer = window = None
                if self.output is not None:
                    writer = stack.enter_context(_record(self.output, portrait))
                if self.play:
                    from _player_sdl import PlaybackError, Window
                    try:
                        window = Window(portrait.width, portrait.height, portrait.render(self.phase),
                                        RATE, SAMPLES)
                    except PlaybackError as exc:
                        raise PlayerError(str(exc)) from exc
                    stack.callback(window.close)
                if self._stop.is_set() or (window and window.stopped()):
                    raise PlaybackStopped("Playback stopped.")
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
                # Start the worker before opening a billable connection.
                pool.submit(lambda: None).result()
                frames = _Frames(self.phase)
                await self._run(pcm, frames, portrait, decoder, window, writer, pool)
                self.valid_samples = frames.samples
                return frames.count
        finally:
            self._active = False

    async def _run(self, pcm, frames, portrait, decoder, window, writer, pool):
        loop = asyncio.get_running_loop()
        rendered = False
        connection = Session(self._api_key, self.avatar_id, "AUDIO")

        async def receive():
            # Close immediately at idle. Local playback and MP4 flushing do not
            # need an open connection, even if a large buffer remains.
            async with connection as session:
                # The start is known before upload, so send a fixed phase. A deferred
                # position reply must be 1 or greater and would reject --phase 0.
                count = await session.audio(pcm, frames.accept, phase=frames.phase)
                frames.end(count, len(pcm))

        def compose(frame, quiet, neighbor):
            mouth, single = decoder.picture(frame, neighbor)
            image = portrait.render(self.phase + frame.sequence, mouth, quiet, single)
            slot = frame.pcm.ljust(SLOT, b"\0")
            if writer is not None:
                writer.write(frame.sequence, image, slot)
            return image, slot, portrait.background

        async def render():
            nonlocal rendered
            async for frame, quiet, neighbor in frames.pairs():
                while window and window.full:
                    await asyncio.sleep(.003)
                pair = await loop.run_in_executor(pool, compose, frame, quiet, neighbor)
                if window:
                    window.enqueue(*pair)
                self.last_sequence = frame.sequence
            rendered = True

        async def control():
            while True:
                if self._stop.is_set() or (window and window.stopped()):
                    raise PlaybackStopped("Playback stopped.")
                complete = window.tick(rendered) if window else rendered
                if complete:
                    return
                await asyncio.sleep(.003 if window else .01)

        tasks = [asyncio.create_task(job()) for job in (receive, render, control)]
        try:
            # wait() leaves child cancellation to this owner. A cancelled
            # gather() followed by another cancel can interrupt socket close.
            pending = set(tasks)
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
        finally:
            for task in tasks:
                if task is tasks[0] and connection.status == "closed":
                    continue  # The close handshake is already in progress.
                task.cancel()
            try:
                if window:
                    window.close()
            finally:
                await asyncio.gather(*tasks, return_exceptions=True)


def read_wav(path):
    """Extract PCM without sending a WAVE header to the service."""
    with wave.open(str(path), "rb") as file:
        if (file.getframerate(), file.getnchannels(), file.getsampwidth(),
                file.getcomptype()) != (RATE, 1, 2, "NONE"):
            raise PlayerError("Expected uncompressed 48 kHz mono 16-bit WAVE audio.")
        data = file.readframes(file.getnframes())
        if len(data) != file.getnframes() * 2:
            raise PlayerError("Incomplete WAVE audio.")
        return data


async def _main(args):
    source = args.wav or args.pcm
    if args.output and args.output.resolve() == source.resolve():
        raise PlayerError("The output cannot replace the input file.")
    pcm = read_wav(source) if args.wav else source.read_bytes()
    player = Player(avatar_id=args.avatar_id, pack=args.pack, output=args.output,
                    play=args.play or not args.output, phase=args.phase)
    try:
        count = await player.render_pcm(pcm)
        print(f"frames={count} valid_samples={player.valid_samples} "
              f"duration={count / FPS:.3f}s")
    finally:
        player.close()


def main():
    parser = argparse.ArgumentParser(description="Play or record one AUDIO turn.")
    parser.add_argument("--version", action="version", version=str(getattr(defaults, "VERSION", "local")))
    parser.add_argument("--avatar-id", help="override AVATAR_ID")
    parser.add_argument("--pack", type=Path, help="local AvatarPack.zip")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pcm", type=Path, help="raw 48 kHz mono PCM16LE")
    source.add_argument("--wav", type=Path, help="48 kHz mono 16-bit WAVE file")
    parser.add_argument("--phase", type=int, default=0, help="initial position in 25 Hz ticks")
    parser.add_argument("--play", action="store_true", help="open a window even when recording")
    parser.add_argument("--output", type=Path, help="record an MP4 file (default: play only)")
    try:
        asyncio.run(_main(parser.parse_args()))
    except (PlaybackStopped, KeyboardInterrupt):
        parser.exit(130, "Playback stopped.\n")
    except PlayerError as exc:
        parser.exit(1, f"{exc}\n")
    except Exception as exc:
        # Avoid echoing credentials, paths and untrusted network messages.
        parser.exit(1, f"Playback failed ({type(exc).__name__}).\n")


if __name__ == "__main__":
    import cv2
    cv2.setNumThreads(1)
    main()
