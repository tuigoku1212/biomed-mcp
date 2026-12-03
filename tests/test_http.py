import httpx
import pytest

from biomed_mcp import _http
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError

URL = "https://api.example.org/records"


async def fetch(**kwargs):
    async with _http.new_client(5.0) as client:
        return await _http.get(client, URL, source="Example", **kwargs)


async def test_sends_identifying_user_agent(respx_mock):
    route = respx_mock.get(URL).respond(json={})

    await fetch()

    assert route.calls.last.request.headers["User-Agent"].startswith("biomed-mcp/")


async def test_retries_transient_failures_then_succeeds(respx_mock):
    route = respx_mock.get(URL).mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )

    response = await fetch()

    assert route.call_count == 3
    assert _http.json_body(response, "Example") == {"ok": True}


async def test_gives_up_after_bounded_retries(respx_mock):
    route = respx_mock.get(URL).respond(503)

    with pytest.raises(UpstreamError, match=r"^\[Example\] The service returned HTTP 503"):
        await fetch()
    assert route.call_count == _http.MAX_RETRIES + 1


async def test_reports_persistent_rate_limiting(respx_mock):
    respx_mock.get(URL).respond(429)

    with pytest.raises(UpstreamError, match="Rate limit exceeded"):
        await fetch()


@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (httpx.ReadTimeout("slow"), "No response within 5 s"),
        (httpx.ConnectError("refused"), r"Could not reach the service \(ConnectError\)"),
    ],
)
async def test_network_failures_become_upstream_errors(respx_mock, exc, message):
    respx_mock.get(URL).mock(side_effect=exc)

    with pytest.raises(UpstreamError, match=message):
        await fetch()


async def test_not_found_uses_the_callers_message(respx_mock):
    respx_mock.get(URL).respond(404)

    with pytest.raises(NotFoundError, match="No record 42"):
        await fetch(not_found="No record 42.")


@pytest.mark.parametrize(
    ("kwargs", "detail"),
    [
        ({"json": {"messages": ["bad field 'foo'"]}}, "bad field 'foo'"),
        ({"json": {"error": {"code": "BAD_REQUEST", "message": "Syntax error"}}}, "Syntax error"),
        ({"json": {"error": "Invalid query"}}, "Invalid query"),
        ({"text": "Invalid value in parameter `x`"}, "Invalid value in parameter `x`"),
    ],
)
async def test_bad_request_includes_upstream_reason(respx_mock, kwargs, detail):
    respx_mock.get(URL).respond(400, **kwargs)

    with pytest.raises(InvalidInputError) as info:
        await fetch()
    assert detail in str(info.value)


async def test_bad_request_hides_html_error_pages(respx_mock):
    respx_mock.get(URL).respond(400, html="<html><body>Bad Request</body></html>")

    with pytest.raises(InvalidInputError) as info:
        await fetch()
    assert "<html" not in str(info.value)


async def test_errors_never_echo_query_parameters(respx_mock):
    respx_mock.get(URL).respond(500)

    with pytest.raises(UpstreamError) as info:
        await fetch(params={"api_key": "super-secret"})
    assert "super-secret" not in str(info.value)


async def test_awaits_the_rate_limiter_before_every_attempt(respx_mock):
    class CountingLimiter:
        calls = 0

        async def acquire(self):
            self.calls += 1

    limiter = CountingLimiter()
    respx_mock.get(URL).mock(side_effect=[httpx.Response(502), httpx.Response(200, json={})])

    await fetch(limiter=limiter)

    assert limiter.calls == 2


def test_json_body_rejects_non_json():
    response = httpx.Response(200, text="<html>maintenance</html>")

    with pytest.raises(UpstreamError, match="not valid JSON"):
        _http.json_body(response, "Example")
