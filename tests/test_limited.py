import gzip

import httpx2
import pytest

from notibondi.limited import ResponseTooLarge, read_limited

LIMIT = 1000


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def read(response: httpx2.Response, max_bytes: int = LIMIT) -> bytes:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda req: response))
    async with client, client.stream("GET", "https://upstream.test/") as resp:
        return await read_limited(resp, max_bytes)


def chunked(*chunks: bytes) -> httpx2.Response:
    """A body with no Content-Length, as a chunked response comes."""

    async def body():
        for chunk in chunks:
            yield chunk

    return httpx2.Response(200, content=body())


@pytest.mark.anyio
async def test_a_body_up_to_the_limit_comes_whole():
    assert await read(httpx2.Response(200, content=b"x" * LIMIT)) == b"x" * LIMIT


@pytest.mark.anyio
async def test_a_content_length_over_the_limit_fails_before_reading():
    with pytest.raises(ResponseTooLarge, match="1001 bytes"):
        await read(httpx2.Response(200, content=b"x" * (LIMIT + 1)))


@pytest.mark.anyio
async def test_without_content_length_it_counts_and_stops():
    response = chunked(b"x" * 600, b"x" * 600, b"never read")

    with pytest.raises(ResponseTooLarge, match="over 1000 bytes"):
        await read(response)


@pytest.mark.anyio
async def test_chunks_that_add_up_to_the_limit_come_whole():
    assert await read(chunked(b"a" * 500, b"b" * 500)) == b"a" * 500 + b"b" * 500


@pytest.mark.anyio
async def test_it_counts_the_bytes_after_gzip():
    # A gzip bomb: ~1 KB on the wire, 100 KB in memory
    bomb = gzip.compress(b"0" * 100_000)
    assert len(bomb) < LIMIT
    response = httpx2.Response(200, content=bomb, headers={"content-encoding": "gzip"})

    with pytest.raises(ResponseTooLarge):
        await read(response)
