from pathlib import Path
import hashlib
import json
import os
import time
import uuid
import urllib.request
import urllib.error

from _sdk_tls import TLS_CONTEXT

from sdk_defaults import API_KEY
import re
import tempfile

BASE_URL = "https://demo.tokenlum.cn"


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Unexpected redirect", headers, fp)


_client = urllib.request.build_opener(Direct, urllib.request.HTTPSHandler(context=TLS_CONTEXT))


def _authorization():
    if not API_KEY:
        raise ValueError("Set AVATAR_API_KEY before making API requests.")
    return f"Bearer {API_KEY}"


def _url(path):
    if not re.fullmatch(r"/v1/[a-zA-Z0-9_:/?&=-]+", path) or "//" in path:
        raise ValueError("Invalid API path")
    return BASE_URL + path


def request_job_rates():
    return request("GET", "/v1/job-rates")


def request(method, path, body=None, idempotency_key=None):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    headers = {"Authorization": _authorization(), "Content-Type": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    req = urllib.request.Request(_url(path), data=data, headers=headers, method=method)
    with _client.open(req, timeout=120) as response:
        return json.loads(response.read())


def download(path, destination, metadata=None):
    """Atomically publish only a complete download with matching size and hash."""
    target = Path(destination)
    headers = {"Authorization": _authorization()}
    req = urllib.request.Request(_url(path), headers=headers, method="GET")
    digest = hashlib.sha256()
    temp = None
    try:
        with _client.open(req, timeout=300) as response, tempfile.NamedTemporaryFile(
                dir=target.parent, prefix="avatar-", suffix=".part", delete=False) as output:
            temp = Path(output.name)
            while block := response.read(1024 * 1024):
                output.write(block)
                digest.update(block)
            size = output.tell()
            declared = response.headers.get("Content-Length")
            if not size or (declared and int(declared) != size):
                raise IOError("Incomplete download")
        if metadata and (size != metadata["bytes"] or digest.hexdigest() != metadata["sha256"]):
            raise IOError("Avatar package integrity mismatch")
        os.replace(temp, target)
        return target
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def list_avatars():
    return request("GET", "/v1/avatars")


def download_avatar_zip(avatar_id, destination, metadata=None):
    return download(f"/v1/avatars/{avatar_id}/zip", destination, metadata)


def download_avatar_aar(avatar_id, destination, metadata=None):
    return download(f"/v1/avatars/{avatar_id}/aar", destination, metadata)


def create_job(kind, path, name, price_version, loop_mode="pingpong", *, idempotency_key=None):
    if kind != "AVATAR":
        raise ValueError("Expected an avatar job")
    if loop_mode != "pingpong":
        raise ValueError("Only pingpong is supported for new avatars")
    source = Path(path)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    payload = {"kind": kind, "name": name, "bytes": source.stat().st_size,
               "sha256": digest, "priceVersion": price_version}
    payload["loopMode"] = "pingpong"
    return request("POST", "/v1/jobs", payload, idempotency_key or str(uuid.uuid4()))


def upload_job(job, path):
    source = Path(path)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    job = request("POST", f"/v1/jobs/{job['id']}/resume", {"sha256": digest})
    with source.open("rb") as stream:
        while job["received"] < job["bytes"]:
            offset = job["received"]
            stream.seek(offset)
            block = stream.read(196608)
            if not block:
                raise IOError("Source file changed")
            job = request("POST", f"/v1/jobs/{job['id']}/chunk",
                          {"offset": offset, "base64": __import__('base64').b64encode(block).decode()})
            if job["received"] != offset + len(block):
                raise IOError("Unexpected upload offset")
    return request("POST", f"/v1/jobs/{job['id']}/submit", {})


def wait_job(job_id):
    for _ in range(120):
        job = request("GET", f"/v1/jobs/{job_id}")
        if job["state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return job
        time.sleep(5)
    raise TimeoutError(job_id)
