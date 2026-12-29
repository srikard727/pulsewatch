"""Deterministic probe tests: no network, DNS, broker, or database required."""
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import httpx
import pytest

from main import probe

URL = "https://example.com/health"
REAL_CLIENT = httpx.Client


@pytest.mark.parametrize(
    "outcomes,retries,status,error,attempts",
    [
        ([200], 2, 200, None, 1),
        ([204], 0, 204, None, 1),
        ([500], 0, 500, "Unexpected HTTP status", 1),
        ([302], 0, 302, "Unexpected HTTP status", 1),
        ([httpx.ReadTimeout], 0, None, "ReadTimeout", 1),
        ([httpx.ConnectError], 0, None, "ConnectError", 1),
        ([503, 200], 2, 200, None, 2),
        ([httpx.ReadTimeout, 200], 1, 200, None, 2),
        ([500, 503, 502], 2, 502, "Unexpected HTTP status", 3),
        ([500, httpx.ReadTimeout], 1, None, "ReadTimeout", 2),
        ([httpx.ConnectTimeout], 0, None, "ConnectTimeout", 1),
        ([httpx.ConnectTimeout, 200], 2, 200, None, 2),
        ([httpx.ReadTimeout, httpx.ReadTimeout, httpx.ConnectTimeout], 2, None, "ConnectTimeout", 3),
        ([httpx.ConnectError, httpx.ConnectError, 204], 2, 204, None, 3),
        ([httpx.ReadTimeout, 503], 1, 503, "Unexpected HTTP status", 2),
    ],
)
def test_probe_outcomes(outcomes, retries, status, error, attempts):
    requests = []

    def handler(request):
        requests.append(request)
        outcome = outcomes[len(requests) - 1]
        if isinstance(outcome, type) and issubclass(outcome, httpx.HTTPError):
            raise outcome("simulated failure", request=request)
        return httpx.Response(outcome, headers={"Location": URL})

    def client_factory(**kwargs):
        assert kwargs["timeout"] == 5
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return REAL_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    # Simulate distinct attempt durations without patching HTTPX's global clock.
    clock = SimpleNamespace(
        monotonic=Mock(side_effect=[0, 0.125, 2, 2.25, 4, 4.375]),
        sleep=Mock(),
    )
    with (
        patch("main.validate_target") as validate,
        patch("main.httpx.Client", side_effect=client_factory),
        patch("main.time", clock),
    ):
        result = probe(URL, retries)

    assert result["status"] == status
    assert result["error"] == error
    assert result["latency_ms"] == 125 * attempts
    assert len(requests) == attempts
    assert validate.call_args_list == [call(URL)] * attempts
    assert clock.sleep.call_args_list == [call(1)] * (attempts - 1)
    assert clock.monotonic.call_count == 2 * attempts
    assert all(r.method == "GET" and str(r.url) == URL for r in requests)


@pytest.mark.parametrize("retries", [0, 2])
def test_rejected_target_never_opens_http_client(retries):
    with (
        patch("main.validate_target", side_effect=ValueError) as validate,
        patch("main.httpx.Client") as client,
        patch("main.time.sleep") as sleep,
    ):
        result = probe(URL, retries)
    client.assert_not_called()
    assert validate.call_args_list == [call(URL)] * (retries + 1)
    assert sleep.call_args_list == [call(1)] * retries
    assert result["status"] is None
    assert result["error"] == "ValueError"
