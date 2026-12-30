# Talking avatar integration guide · SDK 0.9.5

**AUDIO · API v1 · Python**

| Service | Endpoint |
|---|---|
| Avatar jobs and downloads | `https://demo.tokenlum.cn` |
| Audio streaming | `wss://demo.tokenlum.cn/v1/live/audio` |

## Built-in avatar, no creation needed

The Python SDK ships with a built-in avatar ID and avatar package. **You do not need to call the Part 1 creation API or download a package.** Start with Part 2.

| Item | Value |
|---|---|
| Avatar name | `presenter_12328b_pingpong` |
| `avatarId` | `sha256:e565bd5f0ba324614749d2826c1b12eef5aa2d946fad8c73bfee4ea3d63620c6` |
| Avatar package | `sdk/python/avatar-pack/presenter_12328b_pingpong/AvatarPack.zip` |
| In Python | `AVATAR_ID` in `sdk/python/sdk_defaults.py` |

Python `Session()`, `Player()` and `player.py` use this avatar when no avatar argument is given. Complete Part 1 only when you need a different avatar. Replace placeholders, example IDs, digests and prices with real values. Keep credentials out of URLs, logs and screenshots.

| Common question | Quick answer |
|---|---|
| How large is a PCM chunk? | The Python SDK sends **38,400 B** per chunk. Each binary message carries at most **40,960 B of PCM plus an 8 B header**. |
| Why 76 frames for 3 seconds? | 75 audio slots plus one padding slot produce 3.04 s at 25 fps. |
| What proves completion? | Wait for `idle` and validate frame and sample totals on an uncancelled turn. |
| How do I release a session? | Close the WebSocket or SDK session explicitly. `end`, `cancel` and `idle` leave the connection open. |

## 1 Avatar jobs and downloads

### 1.1 Request and response conventions

Send `Authorization: Bearer <API_KEY>` once per REST request. Use `Content-Type: application/json` for POST. A successful request returns HTTP 200 with a JSON object or array, or the binary file for downloads. Timestamps are Unix milliseconds. Use decimal arithmetic for rate and amount strings. Ignore new fields you do not recognize.

| Method and path | Request | Successful response |
|---|---|---|
| `GET /v1/job-rates` | No body | Use `version` and `AVATAR` |
| `POST /v1/jobs` | Creation body and a unique `Idempotency-Key` header | Job write receipt |
| `POST /v1/jobs/{id}/resume` | `{"sha256":"<SHA256_HEX>"}` | Confirmed `received` byte offset |
| `POST /v1/jobs/{id}/chunk` | `{"offset":0,"base64":"<BASE64>"}` | Updated `received` byte offset |
| `POST /v1/jobs/{id}/submit` | `{}` | Read the state and attempt number |
| `GET /v1/jobs/{id}` | No body | One job detail |
| `GET /v1/jobs?limit=20` | For the next page, append `&cursor=<cursor>` | `{"items":[],"next_cursor":null}` |
| `POST /v1/jobs/{id}/retry` | `{"attempt":1}` using the latest `attempt` | Upload or queue, according to failure |
| `POST /v1/jobs/{id}/cancel` | `{}` | Uploading, format failure or already cancelled |
| `POST /v1/jobs/{id}/settle` | `{}` | Check the returned state after funding |
| `GET /v1/avatars` | No body | Authorized avatar array |
| `GET /v1/avatars/{avatarId}/zip` | Keep the literal `sha256:` prefix | Binary resource ZIP |

Without query parameters, `GET /v1/jobs` returns an array, with `X-Next-Cursor` when another page exists. With `limit` or `cursor` it returns an object. Stop when `next_cursor` is null. The default page size is 100, allowed range 1–200. Reuse a cursor only on the same account and list.

### 1.2 Create and resume

Read the current quote first. Only relevant fields are shown here. Copy `version` into `priceVersion`.

```json
{"version":7,"AVATAR":"0.010000"}
```

```http
POST /v1/jobs HTTP/1.1
Host: demo.tokenlum.cn
Authorization: Bearer <API_KEY>
Idempotency-Key: 61cbb4db-ebe9-477e-ac33-bb7e57a86325
Content-Type: application/json

{"kind":"AVATAR","name":"Presenter","bytes":12345678,"sha256":"<SHA256_HEX>","priceVersion":7,"loopMode":"pingpong"}
```

Use a 12-byte to 256 MiB MP4 with `ftyp` at bytes 4–7. Compute size and lowercase SHA-256 over the entire original file. Use a nonblank name of at most 80 UTF-16 units. Every new avatar uses `"loopMode":"pingpong"`: it plays forward and automatically returns in reverse. N source frames give 2N−2 loop frames without duplicating either endpoint. The generated background already includes the reverse segment, so do not reverse it again. Send only `loopMode` for the loop; there is no blending option.

Persist one unique creation key per job, preferably a UUID. Use a nonempty value of at most 128 characters, without commas or control characters. Retry an uncertain creation with the **same key and body**. Upload sequentially, with at most 196,608 original bytes or 262,144 standard Base64 characters per chunk. Omit any data URI prefix. Count offsets in original bytes. After a lost acknowledgment, resume from the confirmed `received` value. Submit only when `received == bytes`.

**Example write receipt**

```json
{
  "id": "3d338444-09ee-45c3-a613-d7f55d5bdc49",
  "developerId": "example-account",
  "kind": "AVATAR",
  "name": "Presenter",
  "loopMode": "pingpong",
  "bytes": 12345678, "received": 196608,
  "state": "UPLOADING", "attempt": 0, "progress": 0,
  "assetId": null, "error": null,
  "priceVersion": 7, "rate": "0.010000",
  "durationMs": null, "amount": null, "settledMs": null, "receiptId": null,
  "createdMs": 1760000000000, "updatedMs": 1760000001000
}
```

**Example job detail**

```json
{
  "id": "3d338444-09ee-45c3-a613-d7f55d5bdc49",
  "kind": "AVATAR", "name": "Presenter",
  "loopMode": "pingpong",
  "state": "SUCCEEDED", "attempt": 1, "progress": 100,
  "assetId": "sha256:e565bd5f0ba324614749d2826c1b12eef5aa2d946fad8c73bfee4ea3d63620c6",
  "error": null, "durationMs": 30000,
  "rate": "0.010000", "amount": "0.300000000",
  "settledMs": 1760000099000, "receiptId": "example-receipt",
  "createdMs": 1760000000000, "updatedMs": 1760000099000
}
```

Job detail and list entries omit `developerId`, `bytes`, `received` and `priceVersion`. Use `resume` to recover the offset. `durationMs` measures source duration. It does not predict the time remaining. The timestamps are illustrative.

### 1.3 States, concurrency and timing

| `state` | Client action |
|---|---|
| `UPLOADING` | Resume and submit once all bytes are confirmed. |
| `QUEUED` | Keep the job ID and poll. |
| `RUNNING` | Processing. Progress is capped at 99. |
| `AWAITING_FUNDS` | Fund the account and settle. A value of 100 alone does not grant access. |
| `SUCCEEDED` | Use the nonempty asset ID to find and download the avatar. |
| `FAILED` | Read the job error before retrying. |
| `CANCELLED` | Stop polling. |

**Four outstanding production jobs per account** are allowed across uploading, queued, running and awaiting funds. Creation or retry above this quota returns HTTP 429 with `JOB_LIMIT`. Wait for a slot. Avoid parallel polling of one job.

The job has no ETA field. Poll every five seconds. The Python `wait_job` helper makes at most 120 checks, five seconds apart. A local timeout does not cancel the job. Continue with the same ID. Handle `AWAITING_FUNDS` explicitly when polling.

### 1.4 Errors

Application errors carry a JSON `error` string, for example HTTP 409 with `{"error":"UPLOAD_OFFSET"}`. Check the HTTP status and content type before decoding. A job query can return HTTP 200 with `"state":"FAILED"`, so always read `state`.

| HTTP | `error` | Action |
|---|---|---|
| 400 | `INVALID_KEY`, `INVALID_JOB`, `INVALID_kind`, `INVALID_name`, `INVALID_sha256` | Check key, types, size and digest. |
| 400 | `INVALID_REQUEST`, `INVALID_PAGE` | Check parameters, cursor and page size. |
| 401 / 403 | `UNAUTHORIZED` or denied access | Check the key, account and grant. |
| 404 / 405 | `NOT_FOUND`, `METHOD_NOT_ALLOWED` | Check ownership, path, ID and method. |
| 409 | `KEY_CONFLICT`, `JOB_PRICE_CHANGED` | Verify the saved request or refresh the quote. |
| 409 | `UPLOAD_MISMATCH`, `UPLOAD_OFFSET`, `UPLOAD_INCOMPLETE` | Check the file, resume offset and size. |
| 409 | `JOB_STATE` | Refresh the state and attempt before the next action. |
| 413 / 415 | `PAYLOAD_TOO_LARGE`, `UNSUPPORTED_MEDIA_TYPE` | Use JSON. Keep normal job bodies within 4 KiB and upload chunk bodies within 320 KiB. |
| 429 | `JOB_LIMIT` | Wait for a free job slot. |
| 503 | `JOB_STORAGE_UNAVAILABLE`, `PACK_ROOT_UNAVAILABLE`, `MAINTENANCE` | Back off and check the existing job. |

The public `error` field of a `FAILED` job uses the following values.

- `UPLOAD_INVALID` — File size or digest mismatch. Submit `retry` with the latest `attempt` and re-upload the original file from `received=0`.
- `UPLOAD_FORMAT` — Invalid file header. Correct the input and create a new job with a fresh key.
- `PRODUCTION_FAILED` — Processing failed. Check the source and retry with the current `attempt`. Avoid automatic retry loops.

### 1.5 Find and download the finished avatar

`GET /v1/avatars` returns an array. Select only entries authorized for the current key. Match `job.assetId == item.avatarId` after a successful job. This example shows the relevant fields for the supplied avatar. File sizes are in bytes. Verify the ZIP with its own `zip.sha256`, which is a different value from the avatar ID.

```json
[
  {
    "developerId": "example-account",
    "name": "presenter_12328b_pingpong",
    "avatarId": "sha256:e565bd5f0ba324614749d2826c1b12eef5aa2d946fad8c73bfee4ea3d63620c6",
    "zip": {
      "bytes": 37054308,
      "sha256": "a150b3fa3d695cf02cbc5a6ab1e2d85d6d30f32cb3858acebf9c682a3c272985"
    }
  }
]
```

Put the full ID into `https://demo.tokenlum.cn/v1/avatars/{avatarId}/zip`. Send GET with the same authorization header. Read the binary body into a temporary file and reject redirects. Verify length and SHA-256 before replacing local files.

### 1.6 Python job example

Install `requirements.txt` in `sdk/python/`. Read the quote, then generate and persist a request key with `str(uuid.uuid4())`. Save `job["id"]` immediately on receipt. Defining these functions does not start a paid job. Check that the source file is unchanged before resuming. `upload_job` performs resume, chunk upload and submission.

```python
import uuid
from api_client import (
    request_job_rates, create_job, upload_job, request,
    list_avatars, download_avatar_zip,
)

def submit(path, request_id, price_version):
    job = create_job("AVATAR", path, "Presenter", price_version,
                     loop_mode="pingpong",
                     idempotency_key=request_id)
    print("Job ID", job["id"], flush=True)
    return upload_job(job, path) if job["state"] == "UPLOADING" else job

def check_and_fetch(job_id):
    job = request("GET", f"/v1/jobs/{job_id}")
    if job["state"] != "SUCCEEDED":
        return job["state"], job.get("error")
    avatar = next((a for a in list_avatars() if a["avatarId"] == job["assetId"]), None)
    if avatar is None:
        raise LookupError("Avatar unavailable for this key")
    aid = avatar["avatarId"]
    download_avatar_zip(aid, "AvatarPack.zip", avatar["zip"])
    return "SUCCEEDED", aid

# quote = request_job_rates()
# job = submit("source.mp4", saved_request_id, quote["version"])
# state, detail = check_and_fetch(job["id"])
```

## 2 Stream audio and play the avatar

### 2.1 Connection and message types

Connect to `wss://demo.tokenlum.cn/v1/live/audio`. HTTP `101` confirms the upgrade only. Within 10 seconds of upgrade send the first JSON text message. Put the raw key in `apiKey` without a Bearer prefix. Send each message separately with no line terminator or extra envelope.

```json
{"apiKey":"<API_KEY>","avatarId":"sha256:e565bd5f0ba324614749d2826c1b12eef5aa2d946fad8c73bfee4ea3d63620c6","mode":"AUDIO","readyAck":true}
```

| Wire type | Message and direction |
|---|---|
| Text frame containing a JSON object | Client sends the initial request, `readyAck`, `begin`, `phase`, `end`, `cancel` or `cancelRecovery`. Server sends a receipt, optional queue updates, `position` or `recovering`. |
| Plain text frame | Server sends `confirmReady`, `ready`, `started`, `accepted` or `idle`. Client can send `ping` and receive `pong`. Case sensitive, with no quotation marks. |
| Binary frame | Client uploads audio chunks. Server returns mouth video and audio. Dispatch by message type before parsing the binary header. |
| Control frame | WebSocket Ping, Pong and Close. These are separate from the lower-case text heartbeat. |

### 2.2 Message order on one connection

This example uses turn 1 on a single connection. Substitute the actual receipt ID for `s1`. Keep one continuous receive loop and signal the sender when the expected reply arrives. A position request or media frame can arrive before a chunk acknowledgement.

| Step | Message | Receiver action |
|---|---|---|
| 1 | S → C `{"id":"s1","status":"QUEUED"}` or `{"id":"s1","status":"OFFERED"}` | Save the ID, maintain heartbeats and wait for the server prompt. |
| 2 | S → C `confirmReady` | C replies within 10 seconds with exactly `{"op":"readyAck"}`. |
| 3 | S → C `ready` | The client can now start a turn. |
| 4 | C → S `{"op":"begin","turn":1,"input":"audio","phase":0}` | Wait for S → C `started`. |
| 5 | C → S binary audio | Wait for one `accepted` per chunk before sending the next. Each acknowledgement covers one chunk only. |
| 6 | C → S `{"op":"end","turn":1}` | Send after acknowledgement of the final chunk. Continue processing media. |
| 7 | S → C `idle` | Verify frame and sample totals. Increase the turn number for new input or close the connection. |

Use increasing integer `turn` values from 1 to 4,294,967,295. Submit turns serially. To interrupt a turn, stop uploading, send `{"op":"cancel","turn":1}`, discard late media for that turn and wait for `idle` before starting a new one. On timeout close the session. Do not send `end` after cancellation or replay the input automatically.

A custom client can add `"queueUpdates":true` in the first message. Queue updates are JSON. Keep the defaults in the Python SDK. Answer protocol Ping, or implement text `ping` and `pong` every 10 seconds. Queue time is excluded from the 60-second opening budget after allocation. An active turn can terminate after 60 seconds without a compute response or 30 minutes overall.

Python `Session` defaults both `queue_timeout` and `response_timeout` to 60 seconds.

### 2.3 PCM upload and chunking

Use signed 16-bit little-endian mono PCM at 48,000 Hz, or 96,000 bytes per second. Each turn takes 1 to 2,880,000 samples, up to 60 seconds or 5,760,000 bytes. Remove any WAV header. The first two unsigned integers in each binary message are **big-endian**. The PCM itself stays **little-endian**.

| Byte offset | Format | Meaning |
|---|---|---|
| 0–3 | uint32 BE | `turn` matching `begin` |
| 4–7 | uint32 BE | `chunk`, zero-based and increasing by one per turn |
| 8… | PCM16LE | Nonempty payload up to 40,960 bytes. Split at whole samples into even byte counts. |

**The Python SDK sends 38,400-byte chunks**, 19,200 samples or exactly 400 ms. Any even size up to 40,960 bytes is valid. The extra 8-byte header makes the maximum message 40,968 bytes. For three seconds, Python sends seven 38,400-byte chunks and a final 19,200 bytes, 288,000 bytes in eight chunks. Leave the final chunk unpadded. Upload boundaries do not determine output frame count. REST Base64 file chunks are independent of PCM chunks.

```python
import struct

def audio_packets(pcm, turn, block_size=38400):
    if not 0 < turn < 2**32 or not 0 < len(pcm) <= 5760000 or len(pcm) % 2:
        raise ValueError("Invalid turn or PCM length")
    if not 2 <= block_size <= 40960 or block_size % 2:
        raise ValueError("Invalid block size")
    for chunk, start in enumerate(range(0, len(pcm), block_size)):
        yield struct.pack(">II", turn, chunk) + pcm[start:start + block_size]
```

### 2.4 Media messages and padding validation

By default each server binary message contains one frame. Check lengths before reading the 14-byte `>IIHI` header and the payload.

| Offset | Bytes | Field |
|---|---|---|
| 0 | 4 | `turn`, current turn number |
| 4 | 4 | `sequence`, consecutive from zero |
| 8 | 2 | `valid`, 0–1,920 valid PCM samples in this slot |
| 10 | 4 | `size`, 1–196,608 bytes of H.264 |
| 14 | `size` | 256 x 256 H.264 Annex B mouth picture, with SPS, PPS and IDR in the first access unit |
| `14 + size` | 3,840 | Fixed PCM slot. Only the first `2 * valid` bytes carry valid audio. |

```python
import struct

def unpack_frame(data, turn, sequence, input_samples):
    if not isinstance(data, bytes) or len(data) < 14:
        raise ValueError("Missing binary header")
    t, i, valid, size = struct.unpack_from(">IIHI", data)
    total = 4 * ((input_samples + 7679) // 7680)
    if (t, i) != (turn, sequence) or i >= total:
        raise ValueError("Unexpected turn or frame")
    if not 1 <= size <= 196608 or len(data) != size + 3854:
        raise ValueError("Invalid media length")
    if valid != min(1920, max(0, input_samples - i * 1920)):
        raise ValueError("Invalid valid-sample count")
    return data[14:14 + size], data[14 + size:14 + size + 2 * valid]
```

One 40 ms slot holds 1,920 samples. With `S = input bytes / 2`, the input occupies `N = ceil(S / 1920)` audio slots. A complete turn must return `F = 4 × ceil(N / 4)` frames, a positive multiple of four with at most three trailing `valid=0` frames. The last nonempty slot can be short. Valid audio never follows a short or padding slot. Silence in the input still counts as valid samples.

| Input | Valid samples | Audio slots | Padding | Total frames | Padded duration |
|---|---|---|---|---|---|
| 3 s | 144,000 | 75 | 1 | 76 | 3.04 s |
| 30 s | 1,440,000 | 750 | 2 | 752 | 30.08 s |
| 60 s | 2,880,000 | 1,500 | 0 | 1,500 | 60.00 s |

At `idle` verify `sum(valid) == S`, continuous sequence numbers and exactly `F` frames. Never treat a failed, cancelled or interrupted turn as complete. The Python SDK uses the default layout.

### 2.5 Choosing the starting frame

**Send a fixed phase when the starting point is known.** `begin.phase` is the initial 25 Hz tick, in the range 0–9,007,199,254,740,991. File export defaults to zero. The client chooses the start and the server returns a relative `sequence`. Both use `phase + sequence`. There is no per-frame upload of display positions.

**Use deferred positioning for a moving background.** The first `phase:0` below is a placeholder. The server asks for `position` after upload starts and the first processing window is available. Reply once within five seconds with the same turn and a positive integer `phase` from 1 to 9,007,199,254,740,991. A zero response is invalid. There is no chunk `accepted` for this reply. Replace 82 with a tick from your playback clock.

```text
C -> S  {"op":"begin","turn":2,"input":"audio","phase":0,"deferPhase":true}
S -> C  started
C -> S  [binary PCM chunks, waiting for accepted after each]
S -> C  {"op":"position","turn":2}
C -> S  {"op":"phase","turn":2,"phase":82}
```

Reserve a tick that has not been displayed yet and composite locally with the same value. The Python player knows its start and sends a fixed value. For `Session.audio`, an integer selects fixed positioning and a callable selects deferred positioning. Mask and background indexing are described below.

### 2.6 Authorization, errors and close codes

REST reports errors in JSON such as `{"error":"UNAUTHORIZED"}`. Live connections have no universal JSON error envelope. Application authorization runs after the upgrade. An invalid key, missing permissions or a malformed first message can close the socket before the receipt, with only a close code or an empty reason. Check `GET /v1/avatars` with the same key first.

The table includes detailed policy and service codes recognized by version 0.9.5. Record these only when received.

| Observation | Possible reason | Action |
|---|---|---|
| 1000 | Empty | Use the stage. A deliberate close after validated media and `idle` is normal. A turn that closes before `idle` is not complete. |
| 1001 | Going away | Record stage and session ID. Check the app lifecycle. |
| 1003 | `ASSET_INCOMPATIBLE` | Check availability and compatibility of the selected avatar. |
| 1006 | Locally reported abnormal closure | No clean close frame. Check the network and TLS. This code is never sent in a close frame. |
| 1008 | `UNAUTHORIZED` | Authentication failed. Check the active key and its status without logging it. |
| 1008 | `INSUFFICIENT_FUNDS` | Insufficient available balance. Check existing sessions and available funds. |
| 1008 | `AVATAR_NOT_GRANTED` | The avatar is unavailable for this key. Check `GET /v1/avatars` and reselect. |
| 1008 | `PRODUCT_NOT_GRANTED`, `DEVELOPER_REQUIRED`, `ACCESS_DENIED` | Check product access, developer identity and active permissions. |
| 1008 | `CLIENT_PROTOCOL` | Check opening fields, types, message order and acknowledgement stage. |
| 1009 | `PCM_WINDOW` or message too large | Check message size and the outstanding window. |
| 1011 | `LEASE_INVALID`, `SCHEDULER_ERROR`, `TRANSPORT_ERROR` | Invalid session state, scheduling failure or transport failure, respectively. Stop the turn and check release. |
| 1011 | `TIMEOUT`, `PCM_MISMATCH` | Check handshake timing, response delays or PCM consistency. |
| 1011 | `WORKER_UNAVAILABLE`, `WORKER_FAILED` | Service unavailable before readiness or a compute failure after readiness. It can occur on any turn of a session. Release local resources, drop the interrupted clip and play the remaining audio on a new session. |
| 1011 | `RECOVERY_TIMEOUT`, `RECOVERY_FAILED` | Recovery ended. Stop the interrupted turn. |

Retain timestamp, receipt `id`, `turn`, last signal, close code and sanitized reason. Never log the authorization message. If the first message was sent but no receipt arrived, verify release before a new attempt. Never resend submitted input. Open a new session for the remaining audio and limit consecutive reopenings.

### 2.7 Optional recovery

Recovery is off by default. Keep `"readyAck":true` and add `"recovery":true` in the opening message. The receipt includes `sessionId`, `generation` and `rate`. The example rate illustrates the type only. The first acknowledgement is unchanged.

```json
{"id":"s1","sessionId":"s1","generation":1,"status":"OFFERED","rate":0.01}
```

After initial readiness, the service can reallocate once for an eligible compute failure while the client socket remains connected. The first segment is settled before the new segment. Do not rely on it for network loss, failed authentication or malformed input. An example recovery receipt follows.

```json
{
  "op":"recovering","id":"s2","sessionId":"s1","generation":2,
  "status":"QUEUED","rate":0.01,"mode":"AUDIO","lastTurn":1,
  "avatarId":"sha256:e565bd5f0ba324614749d2826c1b12eef5aa2d946fad8c73bfee4ea3d63620c6",
  "voiceId":null
}
```

1. Stop the old turn. Validate the original `sessionId`, a new segment `id`, `generation=2`, the same avatar, mode and rate. `lastTurn` records the last accepted turn number. Old audio is never replayed automatically.
2. Wait for plain `confirmReady` and reply with `{"op":"readyAck","generation":2,"phase":82}`. This is the confirmed starting tick and can be zero. Wait for plain `ready`. To abandon recovery, send `{"op":"cancelRecovery","generation":2}` and close the connection.
3. Choose a new turn number above both `lastTurn` and the local high-water mark. Use the acknowledged phase on the first new turn without deferred positioning, for example `{"op":"begin","turn":2,"input":"audio","phase":82}`. Submit only fresh input or close immediately.

In Python use `Session(recovery=True)`. Catch `TurnInterrupted`, call `await session.wait_recovered()` and start a fresh turn only after success. Use `await session.cancel_recovery()` to give up. Retain `session.id`, `session.segment_id` and `session.generation` for both segments.

### 2.8 Metering, idle time and concurrency

| Stage | Metering |
|---|---|
| `QUEUED`, `OFFERED`, awaiting initial acknowledgement | Live metering has not started. |
| The service accepts the session into `READY` | Metering runs in milliseconds. The service sends `ready` before committing acceptance. The service record determines the start time. |
| Waiting for input, idle between turns or sending only heartbeats after `READY` | Still metered. `end`, `cancel` and `idle` leave a persistent session open. |
| Session closed or reclaimed | Metering stops at the service-recorded end. A local disconnect or tap on Cancel is not the recorded end time. |

The current service shares **two live slots** across clients. `OFFERED` and `READY` occupy slots. Additional requests queue. Concurrent accepted sessions are metered independently against the same account balance. Reuse one session per avatar for consecutive turns and close it promptly.

For live sessions, each segment costs `rate × occupied milliseconds / 1000`. Keep both segment IDs on recovery. Production uses the accepted quote and measured source duration. Check `rate`, `durationMs`, `amount`, `settledMs` and `receiptId` on the job. `GET /v1/job-rates` quotes production. Do not use example numbers as live rates.

## Python SDK 0.9.5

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

### Certificate validation and switching avatars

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

### Export from an application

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

### Receive H.264 and PCM directly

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

## Preparing and playing the portrait

During preparation, silent audio drives the mouth model for the entire clip. Each 256×256 closed-mouth image is mapped through its mask and affine transform onto the full-resolution 24 fps source frame. Every new avatar plays forward and automatically returns in reverse (`loopMode="pingpong"`). N source frames give 2N−2 loop frames without duplicating either endpoint. The included movie has 1440 frames at 1280×720. Read it in file order. The return is already in the movie.

Use consumed audio samples as the clock. Each 25 Hz tick covers 1,920 samples at 48 kHz. Select movie frame `i = ((phase + sequence) * 24 // 25) % loopFrames` and mask `min(i, loopFrames - i)` for the forward and reverse loop. Pure silence plays the prepared movie unchanged. The first silent tick after speech retains the last smoothed mouth at 82/255, or at 204/255 when the next tick is already known to contain speech. Initial silence and all subsequent silent ticks display only the prepared frame.

## Mouth placement and synchronization

1. Resolve the avatar ID in `packs.json`. The sample uses `closed/`. Its `loop.mp4` is 1280×720, 24 fps, with 1,440 frames already ordered for forward and reverse playback.
2. Start `sequence` at zero for each turn. Decode the continuous H.264 stream to 256×256 RGB at 25 Hz. Each 40 ms slot holds 1,920 samples at 48 kHz. Start with SPS, PPS and IDR, then keep the reference pictures.
3. Measure `phase` in 25 Hz ticks. Use zero for the first export or reserve the next tick for continuous playback. Compute movie index `i = ((phase + sequence) * 24 // 25) % 1440`. For this ping-pong pack use mask index `r = min(i, 1440 - i)`. Frame 720 uses mask 720 and frame 721 uses mask 719. Read movie frame `i` in both directions. Use each package's own `loopFrames` and loop mode.
4. Parse the first 40 bytes of `closed/r.mask` as big-endian `>4i6f`. Four signed integers give rectangle origin `x,y` and size `w,h`. Six float32 values give the row-major 2×3 mouth-to-rectangle affine transform. The remaining `w*h` row-major uint8 values give opacity from 0 to 255. Invert the transform at local pixel center `(u+0.5,v+0.5)`, subtract 0.5, clamp and bilinearly sample the mouth. Blend at `(x+u,y+v)` using `alpha * weight / 65025`.
5. Quiet requires a normalized peak below 0.005 and RMS below 0.001 following silence or 0.0005 following speech. Start speech with weight 204. Continue at 255, smoothing with 194/255 current texture and 61/255 previous smoothed texture. A single silent slot holds the previous texture at 204. Longer silence uses 82 for one tick and then the closed-mouth movie.
6. Drive playback by consumed PCM samples. MP4 picture time is `sequence/25` seconds. Audio starts at sample `sequence*1920`. Keep `valid` samples per frame and zero-fill each remaining slot. Three seconds contain 144,000 valid samples. A 76-frame result lasts 3.04 seconds with 40 ms of final silence. Decode silent pictures to retain references.
