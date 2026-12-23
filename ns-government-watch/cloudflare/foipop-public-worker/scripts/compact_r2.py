"""Dependency-free R2 S3 transport: conditional create and full byte readback.

Credentials must be supplied through the host credential helper. Never use an
unconditional Wrangler object put, or mistake ETag/multipart MD5 for SHA-256.

Release-wide object work runs on a bounded thread pool (`upload_objects`,
`verify_objects`). Concurrency changes only how many objects are in flight: every
object still gets the same put-if-absent and full byte readback, one at a time.
"""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import datetime
import hashlib
import hmac
import http.client
import os
import random
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

from compact_import import digest


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError("refusing credential-bearing redirect")


DEFAULT_CONCURRENCY = 16
MAX_CONCURRENCY = 64
DEFAULT_ATTEMPTS = 6
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def transient(error):
    """Throttling, server errors and dropped connections are retried; a collision,
    404/412, auth failure or redirect never is."""
    if isinstance(error, HTTPError):
        return error.code in RETRY_STATUS
    return isinstance(error, (URLError, ConnectionError, TimeoutError, http.client.HTTPException))


def backoff(attempt, error, cap=30.0):
    """Full-jitter exponential backoff that honours a numeric Retry-After (capped)."""
    retry_after = getattr(error, "headers", None) and error.headers.get("Retry-After")
    if retry_after and str(retry_after).isdigit():
        return min(float(retry_after), 60.0)
    return random.uniform(0, min(cap, 0.5 * 2 ** attempt))


class R2:
    def __init__(self, account, bucket, *, origin=None, attempts=DEFAULT_ATTEMPTS, sleep=time.sleep):
        self.origin = origin or f"https://{account}.r2.cloudflarestorage.com"
        self.bucket = bucket
        self.access = os.environ["R2_ACCESS_KEY_ID"]
        self.secret = os.environ["R2_SECRET_ACCESS_KEY"]
        self.opener = build_opener(NoRedirect())
        self.attempts, self.sleep = attempts, sleep
        self.retries = 0  # observed retry count, for the phase summary

    def retrying(self, operation):
        """Run operation, retrying transient failures politely. Each try re-signs the
        request. A retried conditional PUT that already landed answers 412 and is then
        byte-verified, so a resend can never overwrite."""
        attempts = getattr(self, "attempts", DEFAULT_ATTEMPTS)
        for attempt in range(attempts):
            try:
                return operation()
            except Exception as error:  # noqa: BLE001 - classified below
                if not transient(error) or attempt == attempts - 1:
                    raise
                self.retries = getattr(self, "retries", 0) + 1
                getattr(self, "sleep", time.sleep)(backoff(attempt, error))

    def request(self, method, key, body=b"", headers=None):
        path = "/" + quote(self.bucket, safe="") + "/" + quote(key, safe="/~")
        now = datetime.datetime.now(datetime.timezone.utc)
        date, timestamp = now.strftime("%Y%m%d"), now.strftime("%Y%m%dT%H%M%SZ")
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        headers.update({"host": urlsplit(self.origin).netloc, "x-amz-date": timestamp, "x-amz-content-sha256": digest(body)})
        if os.environ.get("R2_SESSION_TOKEN"):
            headers["x-amz-security-token"] = os.environ["R2_SESSION_TOKEN"]
        names = ";".join(sorted(headers))
        canonical_headers = "".join(f"{k}:{' '.join(headers[k].split())}\n" for k in sorted(headers))
        canonical_request = f"{method}\n{path}\n\n{canonical_headers}\n{names}\n{digest(body)}"
        scope = f"{date}/auto/s3/aws4_request"
        sign_key = ("AWS4" + self.secret).encode()
        for part in (date, "auto", "s3", "aws4_request"):
            sign_key = hmac.new(sign_key, part.encode(), hashlib.sha256).digest()
        signature = hmac.new(sign_key, f"AWS4-HMAC-SHA256\n{timestamp}\n{scope}\n{digest(canonical_request.encode())}".encode(), hashlib.sha256).hexdigest()
        headers["authorization"] = f"AWS4-HMAC-SHA256 Credential={self.access}/{scope}, SignedHeaders={names}, Signature={signature}"
        return self.opener.open(Request(self.origin + path, data=body if method == "PUT" else None, method=method, headers=headers), timeout=90)

    def verify(self, key, descriptor):
        return self.retrying(lambda: self._verify_once(key, descriptor))

    def _verify_once(self, key, descriptor):
        try:
            response = self.request("GET", key)
        except HTTPError as exc:
            if exc.code == 404:
                return False
            raise
        with response:
            expected_encoding = descriptor.get("content_encoding", "identity")
            if (response.headers.get("Content-Type") != descriptor["content_type"] or
                    response.headers.get("Content-Encoding", "identity") != expected_encoding or
                    response.headers.get("x-amz-meta-sha256") != descriptor["sha256"]):
                raise ValueError("R2 immutable object metadata collision")
            sha, size = hashlib.sha256(), 0
            while part := response.read(1024 * 1024):
                size += len(part)
                if size > descriptor["byte_size"]:
                    raise ValueError("R2 object larger than descriptor")
                sha.update(part)
            if size != descriptor["byte_size"] or sha.hexdigest() != descriptor["sha256"]:
                raise ValueError("R2 immutable object byte collision")
        return True

    def put_absent(self, key, path, descriptor):
        if self.verify(key, descriptor):
            return "exact-existing"
        data = path.read_bytes()
        if len(data) != descriptor["byte_size"] or digest(data) != descriptor["sha256"]:
            raise ValueError("local R2 input drift")
        headers = {"if-none-match": "*", "content-type": descriptor["content_type"], "x-amz-meta-sha256": descriptor["sha256"]}
        if descriptor.get("content_encoding", "identity") != "identity":
            headers["content-encoding"] = descriptor["content_encoding"]
        def put():
            with self.request("PUT", key, data, headers):
                pass
        try:
            # 429/5xx/dropped connection: resend the SAME conditional PUT. If the first
            # one landed, the resend answers 412 and the readback below proves the bytes.
            self.retrying(put)
        except HTTPError as exc:
            if exc.code != 412:
                raise
        if not self.verify(key, descriptor):
            raise ValueError("R2 put did not survive checksum readback")
        return "created-or-raced-exact"


def pooled(operation, items, workers, *, label, progress_every=250):
    """Yield (item, result) as a bounded pool completes operation(item). The first
    failure cancels every queued item and is re-raised; nothing is skipped silently."""
    if not 1 <= workers <= MAX_CONCURRENCY:
        raise ValueError(f"R2 concurrency must be 1..{MAX_CONCURRENCY}")
    items = list(items)
    started, done = time.monotonic(), 0
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="r2") as pool:
        pending = {pool.submit(operation, item): item for item in items}
        try:
            while pending:
                finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    item = pending.pop(future)
                    result = future.result()  # raises the first failure
                    done += 1
                    if done % progress_every == 0 or done == len(items):
                        print(f"{label}: {done}/{len(items)} objects in {time.monotonic() - started:.0f}s",
                              file=sys.stderr, flush=True)
                    yield item, result
        finally:
            for future in pending:
                future.cancel()


def upload_objects(r2, objects, *, workers=DEFAULT_CONCURRENCY, record=None):
    """Put-if-absent every content object concurrently, then the release controls
    (manifest, sentinel) serially and LAST, only after every content object is proven.
    `record(key, descriptor, result)` runs on the calling thread for each object."""
    objects = list(objects)
    content = [item for item in objects if "/objects/sha256/" in item[0]]
    controls = [item for item in objects if "/objects/sha256/" not in item[0]]
    for (key, _, descriptor), result in pooled(lambda item: r2.put_absent(*item), content, workers, label="upload"):
        if record:
            record(key, descriptor, result)
    for key, local, descriptor in controls:
        result = r2.put_absent(key, local, descriptor)
        if record:
            record(key, descriptor, result)


def verify_objects(r2, objects, *, workers=DEFAULT_CONCURRENCY, message="missing R2 object"):
    """Full byte readback of every object (content type, encoding, sha256 metadata,
    size and SHA-256 of the bytes); stops at the first missing or corrupt object."""
    for (key, _, _), present in pooled(lambda item: r2.verify(item[0], item[2]), objects, workers, label="verify"):
        if not present:
            raise ValueError(f"{message}: {key}")
