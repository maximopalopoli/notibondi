"""Reading a response body with a size limit.

client.get() reads the whole body into memory before anyone looks at it, so a
server that sends gigabytes (a bug on its side, a gzip bomb, a proxy in the
way) takes the whole app down with an OOM kill. Streaming it and counting
stops at the limit instead, and the caller turns that into its usual error.
"""

import httpx2


class ResponseTooLarge(Exception):
    """The body went over the limit; what was read is thrown away."""


async def read_limited(resp: httpx2.Response, max_bytes: int) -> bytes:
    """The body of a streamed response, or ResponseTooLarge past max_bytes.

    Counts the bytes after decompression: those are the ones that take
    memory, and a small gzip can open into a huge body.
    """
    # Only to fail before downloading. It can be missing (chunked), and with
    # gzip it's the compressed size, so the count below is what protects us
    length = resp.headers.get("content-length", "")
    if length.isdigit() and int(length) > max_bytes:
        raise ResponseTooLarge(f"response is {length} bytes, over {max_bytes}")

    body = bytearray()
    async for chunk in resp.aiter_bytes():
        body += chunk
        if len(body) > max_bytes:
            raise ResponseTooLarge(f"response over {max_bytes} bytes")
    return bytes(body)
