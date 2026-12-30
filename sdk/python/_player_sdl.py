"""Optional desktop playback. SDL2 owns the device queue and the audio clock."""
from __future__ import annotations

from collections import deque
import ctypes as c
import ctypes.util
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
import sys
from time import monotonic

import numpy as np


class PlaybackError(RuntimeError):
    """Desktop output could not start or stopped responding."""


class _AudioSpec(c.Structure):
    _fields_ = [
        ("freq", c.c_int), ("format", c.c_uint16), ("channels", c.c_uint8),
        ("silence", c.c_uint8), ("samples", c.c_uint16), ("padding", c.c_uint16),
        ("size", c.c_uint32), ("callback", c.c_void_p), ("userdata", c.c_void_p),
    ]


def _libraries():
    # Use an installed binary distribution when available. Never import its
    # Python extension or search for a DLL relative to the current directory.
    for package in ("PySDL2-dll", "pygame-ce", "pygame"):
        try:
            dist = distribution(package)
        except PackageNotFoundError:
            continue
        for entry in dist.files or ():
            name = entry.name
            if (name == "SDL2.dll" or name.startswith("libSDL2") and
                    ("-2." in name or name.startswith("libSDL2.so") or name.startswith("libSDL2-"))):
                path = Path(dist.locate_file(entry)).resolve()
                if path.is_file() and path.suffix.lower() not in (".txt", ".json"):
                    yield str(path)
    if sys.platform != "win32":
        library = ctypes.util.find_library("SDL2-2.0") or ctypes.util.find_library("SDL2")
        if library:
            yield library


def _load():
    for name in _libraries():
        try:
            lib = c.CDLL(name)
            if hasattr(lib, "SDL_QueueAudio"):
                break
        except OSError:
            continue
    else:
        raise PlaybackError("Install SDL2 or the desktop requirements to play audio.")

    def bind(symbol, result, *args):
        fn = getattr(lib, "SDL_" + symbol)
        fn.restype, fn.argtypes = result, args

    ptr, integer, uint = c.c_void_p, c.c_int, c.c_uint32
    bind("SetMainReady", None)
    bind("InitSubSystem", integer, uint)
    bind("QuitSubSystem", None, uint)
    bind("CreateWindow", ptr, c.c_char_p, integer, integer, integer, integer, uint)
    bind("DestroyWindow", None, ptr)
    bind("CreateRenderer", ptr, ptr, integer, uint)
    bind("DestroyRenderer", None, ptr)
    bind("RenderSetLogicalSize", integer, ptr, integer, integer)
    bind("CreateTexture", ptr, ptr, uint, integer, integer, integer)
    bind("DestroyTexture", None, ptr)
    bind("UpdateTexture", integer, ptr, ptr, ptr, integer)
    bind("RenderClear", integer, ptr)
    bind("RenderCopy", integer, ptr, ptr, ptr, ptr)
    bind("RenderPresent", None, ptr)
    bind("PollEvent", integer, ptr)
    bind("OpenAudioDevice", uint, c.c_char_p, integer, ptr, ptr, integer)
    bind("CloseAudioDevice", None, uint)
    bind("ClearQueuedAudio", None, uint)
    bind("PauseAudioDevice", None, uint, integer)
    bind("GetAudioDeviceStatus", integer, uint)
    bind("QueueAudio", integer, uint, c.c_char_p, uint)
    bind("GetQueuedAudioSize", uint, uint)
    return lib


def _check(code):
    if code < 0:
        raise PlaybackError("The playback device rejected the media.")


class Window:
    """One SDL2 window and audio output, owned by the main event loop.

    Clock positions count only media samples removed from the device queue.
    A network gap may emit device silence, but it never advances the portrait.
    """
    _flags = 0x10 | 0x20  # AUDIO | VIDEO
    _ahead = 8
    _warmup = 4

    def __init__(self, width, height, first, sample_rate, samples_per_slot, callback=None):
        self.lib = s = _load()
        self.window = self.renderer = self.texture = self.device = None
        self.rate, self.slot = sample_rate, samples_per_slot
        self.frames = deque()
        self.written = self.consumed = self.played = 0
        self.running = False
        self.last_change = monotonic()
        self.empty_since = None
        self.background = None
        self._event = (c.c_uint64 * 8)()
        s.SDL_SetMainReady()
        if s.SDL_InitSubSystem(self._flags) < 0:
            raise PlaybackError("A display and an audio output are required.")
        try:
            centered = 0x2FFF0000
            scale = min(1, 960 / width, 720 / height)
            self.window = s.SDL_CreateWindow(
                b"Avatar Player", centered, centered, max(1, int(width * scale)),
                max(1, int(height * scale)), 0x24)  # SHOWN | RESIZABLE
            if not self.window:
                raise PlaybackError("Unable to open the playback window.")
            self.renderer = s.SDL_CreateRenderer(self.window, -1, 0)
            if not self.renderer:
                raise PlaybackError("Unable to start the video renderer.")
            _check(s.SDL_RenderSetLogicalSize(self.renderer, width, height))
            self.texture = s.SDL_CreateTexture(
                self.renderer, 0x17101803, 1, width, height)  # RGB24, streaming
            if not self.texture:
                raise PlaybackError("Unable to create an RGB video texture.")
            want = _AudioSpec(freq=sample_rate, format=0x8010, channels=1, samples=512)
            self._pull = None
            if callback is not None:
                # The long-lived IPC player owns its gap-aware byte clock.
                # Keep the trampoline alive through SDL_CloseAudioDevice.
                @c.CFUNCTYPE(None, c.c_void_p, c.c_void_p, c.c_int)
                def pull(_unused, stream, length):
                    try:
                        callback(None, (c.c_ubyte * length).from_address(stream))
                    except Exception:
                        c.memset(stream, 0, length)
                        self._failed = True

                self._failed = False
                self._pull = pull
                want.callback = c.cast(pull, c.c_void_p).value
            got = _AudioSpec()
            self.device = s.SDL_OpenAudioDevice(None, 0, c.byref(want), c.byref(got), 0)
            if not self.device or (got.freq, got.format, got.channels) != (sample_rate, 0x8010, 1):
                raise PlaybackError("Unable to open the 48 kHz mono audio output.")
            self.period = got.samples
            self.show(first)
            if callback is not None:
                s.SDL_PauseAudioDevice(self.device, 0)
        except BaseException:
            self.close()
            raise

    @property
    def full(self):
        return len(self.frames) >= self._ahead

    def enqueue(self, image, pcm, background=None):
        if len(pcm) != 2 * self.slot or self.full:
            raise PlaybackError("Invalid playback buffer.")
        _check(self.lib.SDL_QueueAudio(self.device, pcm, len(pcm)))
        self.frames.append((self.written, image))
        # Only the queue tail can remain on screen through an underrun.
        self.background = background
        self.written += self.slot
        self.empty_since = None

    def show(self, image):
        rgb = np.ascontiguousarray(image)
        s = self.lib
        _check(s.SDL_UpdateTexture(self.texture, None, rgb.ctypes.data, rgb.strides[0]))
        _check(s.SDL_RenderClear(self.renderer))
        _check(s.SDL_RenderCopy(self.renderer, self.texture, None, None))
        s.SDL_RenderPresent(self.renderer)

    def stopped(self):
        if self._pull is not None and self._failed:
            raise PlaybackError("The audio callback failed.")
        while self.lib.SDL_PollEvent(c.byref(self._event)):
            data = bytes(self._event)
            kind = int.from_bytes(data[:4], sys.byteorder)
            if (kind == 0x100 or (kind == 0x200 and data[12] == 14) or
                    (kind == 0x300 and int.from_bytes(data[20:24], sys.byteorder) == 27)):
                return True  # Quit, close, or Escape.
            if kind == 0x1101 and int.from_bytes(data[8:12], sys.byteorder) == self.device:
                raise PlaybackError("The audio device was disconnected.")
        return False

    def tick(self, finished):
        """Present the latest due picture and return True after the final period."""
        now = monotonic()
        if not self.running:
            if len(self.frames) < self._warmup and not finished:
                return False
            if not self.frames:
                raise PlaybackError("No media to play.")
            self.show(self.frames.popleft()[1])
            self.lib.SDL_PauseAudioDevice(self.device, 0)
            self.running, self.last_change = True, now
            return False

        if self.lib.SDL_GetAudioDeviceStatus(self.device) != 1:
            raise PlaybackError("The audio device stopped.")
        left = self.lib.SDL_GetQueuedAudioSize(self.device) // 2
        consumed = self.written - left
        if consumed != self.consumed or not left:
            self.last_change = now
        if now - self.last_change > 3:
            raise PlaybackError("The audio device is not advancing.")
        self.consumed = consumed
        # SDL removes a period from the queue at the start of that period.
        self.played = max(self.played, consumed - self.period)
        if not left:
            if self.empty_since is None:
                self.empty_since = now
            if now - self.empty_since >= self.period / self.rate:
                self.played = consumed
        due = None
        while self.frames and self.frames[0][0] <= self.played:
            due = self.frames.popleft()[1]
        if not finished and self.played == self.written and self.background is not None:
            due, self.background = self.background, None
        if due is not None:
            self.show(due)
        return finished and self.played == self.written and not self.frames

    def close(self):
        s = self.lib
        if s is None:
            return
        if self.device:
            if self._pull is None:
                s.SDL_ClearQueuedAudio(self.device)
            # CDLL releases the GIL while waiting for the native device thread.
            s.SDL_CloseAudioDevice(self.device)
            self._pull = None
            self.device = None
        if self.texture:
            s.SDL_DestroyTexture(self.texture)
            self.texture = None
        if self.renderer:
            s.SDL_DestroyRenderer(self.renderer)
            self.renderer = None
        if self.window:
            s.SDL_DestroyWindow(self.window)
            self.window = None
        self.frames.clear()
        self.background = None
        s.SDL_QuitSubSystem(self._flags)
        self.lib = None
