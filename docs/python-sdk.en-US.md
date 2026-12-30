# Python SDK 0.9.5

Set `AVATAR_API_KEY` in your environment before starting Python. Email `wpyyym@gmail.com` to request a test key. Keep it out of source files and logs. The service receives your audio and bills for the time the session stays open, including idle time.

Run in `sdk/python/` with your own input files. The commands below use Windows paths. On Linux and macOS, use `.venv/bin/python`. MP4 export was tested on Windows x64 with CPython 3.15.3. The dependency files select PyAV 16, NumPy 2.2 and OpenCV 4.12 on 3.10–3.13. Python 3.14 and 3.15 use PyAV 19, NumPy 2.5 and OpenCV 5.1. Start with a new virtual environment.

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -r player-requirements.txt
.venv/Scripts/python player.py --version
.venv/Scripts/python player.py --wav input.wav --output result.mp4
```

Use `requirements.txt` for transport, `player-requirements.txt` for video export and `desktop-requirements.txt` for live SDL2 playback. None requires pygame.

```sh
.venv/Scripts/python -m pip install -r desktop-requirements.txt
.venv/Scripts/python player.py --wav input.wav --play
.venv/Scripts/python player.py --pcm input.pcm --play --output result.mp4
```

Supply uncompressed mono 48 kHz 16-bit WAV or headerless PCM16LE with `--pcm`. Limit one turn to 60 seconds. Set `--phase 0` to start at the beginning. Supply both `--avatar-id` and `--pack` to switch avatars. The bundled avatar is the default. `AVATAR_ID` overrides its ID.

## Certificate validation and switching avatars

REST and WebSocket use the same `_sdk_tls.py`. It keeps the system trust store, adds `certifi==2026.11.20` and checks both the certificate chain and the host name. The dependency files include it. To update an existing environment, run the following from `sdk/python/` with the same interpreter you use for playback.

```sh
python -m pip install --upgrade -r requirements.txt
python -c "import certifi, ssl, _sdk_tls as t; print(certifi.__version__, t.TLS_CONTEXT.verify_mode == ssl.CERT_REQUIRED, t.TLS_CONTEXT.check_hostname)"
```

The output is `2026.11.20 True True`. If `CERTIFICATE_VERIFY_FAILED` persists, check the system date, device trust store and any managed TLS inspection root. Keep certificate checks enabled. HTTP 401 after a successful TLS handshake is an API authorization issue. A WebSocket upgrade alone does not authorize the session.

Use the selected item's `avatarId` and `zip.sha256` together. Download the ZIP with `download_avatar_zip`. Close the current `Player` and `Session` before selecting another avatar. Start the next playback with a fresh output path.

```sh
python player.py --avatar-id "sha256:<AVATAR_DIGEST>" --pack "AvatarPack.zip" --wav input.wav --output next.mp4
```

## Export from an application

```python
import asyncio
from pathlib import Path
from player import Player, read_wav

async def run():
    player = Player(output=Path("result.mp4"), play=False, phase=0)
    try:
        count = await player.render_pcm(read_wav("input.wav"))
        print(count, player.valid_samples)
    finally:
        player.close()

asyncio.run(run())
```

The result is the integer frame count. The player closes the connection at `idle` and drains the local queue. Cancellation and exceptions also trigger cleanup. Never automatically replay submitted audio.

## Receive H.264 and PCM directly

```python
import asyncio
from pathlib import Path
from avatar_session import Session

async def run():
    async with Session() as session:
        count = await session.audio(Path("input.pcm").read_bytes(),
                                    lambda f: print(f.turn, f.sequence, len(f.pcm)))
        print(count)

asyncio.run(run())
```

Each `f.h264` holds a picture and `f.pcm` contains only valid audio. `Session.audio` returns an integer. Use `Player` to compose video.
