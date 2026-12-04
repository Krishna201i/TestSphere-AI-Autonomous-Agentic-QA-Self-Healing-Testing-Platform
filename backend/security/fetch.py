"""GET a page whose size the other side decides, keeping only the first part.

Pages, scan targets and probed files come from outside: neither memory nor
parsing time may grow with whatever a site chooses to send.  The limit holds
for the *decoded* body: the body is decompressed here, chunk by chunk, with
zlib's ``max_length``, so a compression bomb (6 KB of zstd is 200 MB) never
expands past it.  Only gzip and deflate are offered and accepted: their
decoders can be bounded with the standard library.
"""

from __future__ import annotations

import zlib
from typing import Any

import httpx

MAX_BODY_BYTES = 2_000_000
ACCEPT_ENCODING = "gzip, deflate"
_WBITS = {"gzip": 16 + zlib.MAX_WBITS, "x-gzip": 16 + zlib.MAX_WBITS, "deflate": zlib.MAX_WBITS}


async def get_capped(client: httpx.AsyncClient, url: str, *, limit: int = MAX_BODY_BYTES,
                     **kwargs: Any) -> httpx.Response:
    """Like ``client.get(url, **kwargs)``, but reads at most *limit* decoded bytes
    of the body; the rest is never downloaded.  A body at *limit* was cut off.

    Raises ``httpx.DecodingError`` for a body it cannot decode safely (an
    encoding it did not offer, or corrupt data), like ``client.get`` does."""
    headers = httpx.Headers({"Accept-Encoding": ACCEPT_ENCODING})
    headers.update(kwargs.pop("headers", None) or {})  # case-insensitive: a caller's own value wins
    async with client.stream("GET", url, headers=headers, **kwargs) as res:
        body = await _read_decoded(res, limit)
    # The body is decoded now: drop the encoding and length it was sent with
    kept = [(k, v) for k, v in res.headers.raw if k.lower() not in (b"content-encoding", b"content-length")]
    return httpx.Response(res.status_code, headers=kept, content=body, request=res.request,
                          history=res.history, extensions=res.extensions)


async def _read_decoded(res: httpx.Response, limit: int) -> bytes:
    # Refused before anything else, whatever the transport: which decoders httpx has
    # depends on the packages installed (zstandard, brotli), never on this policy
    encoding = res.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("", "identity") and encoding not in _WBITS:
        raise httpx.DecodingError(f"Unsupported Content-Encoding {encoding!r} (only {ACCEPT_ENCODING} are accepted)",
                                  request=res.request)
    if res.is_stream_consumed:  # a transport that hands over a body already in memory (a mock): nothing to bound
        return res.content[:limit]
    decoder = zlib.decompressobj(_WBITS[encoding]) if encoding in _WBITS else None
    chunks: list[bytes] = []
    size = 0
    async for raw in res.aiter_raw():
        if decoder is None:
            data = raw[: limit - size]
        else:
            try:
                data = decoder.decompress(raw, limit - size)
            except zlib.error as exc:
                if encoding != "deflate" or chunks:
                    raise httpx.DecodingError(f"Corrupt {encoding} body: {exc}", request=res.request) from exc
                # Some servers send raw deflate without the zlib header (browsers accept it too)
                decoder = zlib.decompressobj(-zlib.MAX_WBITS)
                try:
                    data = decoder.decompress(raw, limit - size)
                except zlib.error as again:
                    raise httpx.DecodingError(f"Corrupt deflate body: {again}", request=res.request) from again
        chunks.append(data)
        size += len(data)
        if size >= limit:
            break
    return b"".join(chunks)
