"""Local RGB compositor for a single playback thread. Positions are absolute 25 Hz ticks."""

import io
import json
import re
import struct
import zipfile

import av
import cv2
import numpy as np


_HEADER = struct.Struct(">4i6f")
# Newer FFmpeg can spawn a whole CPU pool for every tiny color conversion.
# Use this supported PyAV option for both mouth and portrait images.
REFORMAT = {"threads": 1} if int(av.__version__.split(".")[0]) >= 19 else {}


def rgb24(frame):
    return frame.to_ndarray(format="rgb24", **REFORMAT)


def _mask(data, width, height):
    if len(data) < _HEADER.size:
        raise ValueError("Truncated mask")
    x, y, w, h, *values = _HEADER.unpack_from(data)
    if (min(x, y) < 0 or min(w, h) < 1 or x + w > width or y + h > height
            or len(data) != _HEADER.size + w * h):
        raise ValueError("Invalid mask rectangle or size")
    matrix = np.array(values).reshape(2, 3)
    if not np.isfinite(matrix).all() or np.linalg.det(matrix[:, :2]) == 0:
        raise ValueError("Invalid mask affine")
    inverse = cv2.invertAffineTransform(matrix)
    # Convert GL half-integer pixel centers to array indices.
    inverse[:, 2] += inverse[:, :2].sum(axis=1) * 0.5 - 0.5
    alpha = np.frombuffer(data, np.uint8, offset=_HEADER.size).reshape(h, w)
    # Skip transparent margins while preserving the original local coordinates.
    left, top, w, h = cv2.boundingRect(alpha)
    inverse[:, 2] += inverse[:, :2] @ (left, top)
    inverse = inverse.astype(np.float32)
    if not np.isfinite(inverse).all():
        raise ValueError("Invalid inverse affine")
    return x + left, y + top, inverse, alpha[top:top+h, left:left+w]


def _sample(mouth, inverse, w, h):
    # GL_LINEAR with CLAMP_TO_EDGE. warpAffine rounds the fractional part
    # to 1/32 and quantizes the result before the final blend.
    y, x = np.ogrid[:h, :w]
    x, y = x.astype(np.float32), y.astype(np.float32)

    def axis(a, b, c):
        coord = (a * x + b * y + c).clip(0, 255)
        lower = coord.astype(np.int16).clip(max=254)
        fraction = coord - lower.astype(np.float32)
        return lower, cv2.merge([fraction] * 3)

    u, dx = axis(*inverse[0])
    v, dy = axis(*inverse[1])
    indices = cv2.merge((u, v))
    pixels = mouth.astype(np.float32)

    def row(offset):
        strip = pixels[offset:offset+255]
        left = cv2.remap(strip, indices, None, cv2.INTER_NEAREST)
        right = cv2.remap(strip[:, 1:], indices, None, cv2.INTER_NEAREST)
        right -= left
        right *= dx
        left += right
        return left

    top = row(0)
    bottom = row(1)
    bottom -= top
    bottom *= dy
    top += bottom
    return top


def _read_pack(pack, avatar_id):
    with zipfile.ZipFile(pack) as archive:
        names = archive.namelist()
        roots = [r for r in ("", "assets/") if r + "packs.json" in names]
        if len(roots) != 1 or len(set(names)) != len(names):
            raise ValueError("Missing or ambiguous avatar pack")
        root = roots[0]
        meta = json.loads(archive.read(root + "packs.json"))
        if not isinstance(meta, dict) or not isinstance(meta.get("avatars"), dict):
            raise ValueError("Invalid manifest")
        catalog = meta["avatars"]
        for key, path in catalog.items():
            if (not re.fullmatch(r"sha256:[0-9a-f]{64}", key)
                    or not isinstance(path, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", path)):
                raise ValueError("Invalid avatar catalog")
        if avatar_id not in catalog:
            raise ValueError("Unknown avatarId")
        width, height, loop = (meta.get(k) for k in ("width", "height", "loopFrames"))
        mode = meta.get("loopMode", "pingpong")
        forward = mode == "forward"
        if (any(type(v) is not int or v <= 0 for v in (width, height, loop))
                or mode not in ("pingpong", "forward") or meta.get("fps") != 24
                or (loop < 3 if forward else loop % 2)):
            raise ValueError("Invalid source timeline or dimensions")
        count = loop if forward else loop // 2 + 1
        if (count > len(names)
                or f"{root}{catalog[avatar_id]}/{count}.mask" in names):
            raise ValueError("Invalid mask timeline")
        directory = root + catalog[avatar_id] + "/"
        try:
            masks = [_mask(archive.read(f"{directory}{i}.mask"), width, height)
                     for i in range(count)]
            return width, height, loop, forward, masks, archive.read(directory + "loop.mp4")
        except KeyError as exc:
            raise ValueError("Incomplete avatar pack") from exc


class Portrait:
    """Decode the full movie. Only pingpong folds the reference and mask indices."""

    def __init__(self, pack, avatar_id):
        self.width, self.height, self._loop, self._forward, self._masks, video = _read_pack(pack, avatar_id)
        self._index = -1
        self._rgb = None
        self.reset_blend()
        self._video = av.open(io.BytesIO(video), format="mp4")
        try:
            streams = self._video.streams.video
            if len(streams) != 1:
                raise ValueError("Expected one portrait video")
            stream = self._stream = streams[0]
            codec = stream.codec_context
            if (codec.name != "h264" or stream.average_rate != 24
                    or stream.frames != self._loop
                    or (codec.width, codec.height) != (self.width, self.height)):
                raise ValueError("Invalid portrait track or loop length")
            codec.thread_count = 1
            self._frames = self._video.decode(stream)
            self._background(0)
        except BaseException:
            self.close()
            raise

    def _background(self, index):
        if index < self._index:
            self._video.seek(0, stream=self._stream)
            self._frames = self._video.decode(self._stream)
            self._index = -1
        while self._index < index:
            frame = next(self._frames, None)
            if (frame is None or frame.pts is None
                    or abs(frame.pts * frame.time_base - (self._index + 1) / 24) > 1e-6
                    or (frame.width, frame.height) != (self.width, self.height)):
                raise ValueError("Invalid portrait frame or timestamp")
            self._index += 1
            if self._index == index:
                self._rgb = rgb24(frame)
        return self._rgb.copy()

    def reset_blend(self):
        self._last_voice = -2
        self._smooth = None

    @property
    def background(self):
        """Unmodified pixels for the most recent pose. The display only reads them."""
        return self._rgb

    def render(self, position: int, mouth=None, quiet=True, single=False):
        if self._video is None:
            raise RuntimeError("Portrait closed")
        if type(position) is not int or position < 0:
            raise ValueError("Expected a nonnegative integer playback position")
        voice = mouth is not None and not quiet
        if voice and (not isinstance(mouth, np.ndarray) or mouth.dtype != np.uint8
                      or mouth.shape != (256, 256, 3)):
            raise ValueError("Expected a 256x256 RGB uint8 mouth")
        index = position * 24 // 25 % self._loop
        image = self._background(index)
        continuing = self._last_voice + 1 == position
        if voice:
            self._smooth = (cv2.addWeighted(mouth, 194 / 255, self._smooth, 61 / 255, 0)
                            if continuing else mouth.copy())
            weight = 255 if continuing else 204
            self._last_voice = position
        elif continuing:
            # As in Portrait.java, use only the previous smooth texture on
            # the first quiet slot. Never use a silent packet's generated lips.
            weight = 204 if single else 82
            self._last_voice = -2
        else:
            self.reset_blend()
            return image

        ref = index if self._forward else min(index, self._loop - index)
        x, y, inverse, alpha = self._masks[ref]
        if not alpha.size:
            return image
        h, w = alpha.shape
        patch = _sample(self._smooth, inverse, w, h)
        target = image[y:y+h, x:x+w]
        patch -= target
        cv2.multiply(patch, cv2.merge([alpha] * 3), dst=patch,
                     scale=weight / (255 * 255), dtype=cv2.CV_32F)
        cv2.add(patch, target, dst=target, dtype=cv2.CV_8U)
        return image

    def close(self):
        if self._video is not None:
            self._video.close()
            self._video = self._frames = self._stream = self._rgb = None
            self._masks.clear()
            self.reset_blend()
