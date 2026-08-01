import threading
import time

import pytest
import requests

from pohi_connector.http import Client, FetchError, Pacer, check_robots


class FakeResponse:
    def __init__(self, status_code=200, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.encoding = "utf-8"
        self.url = "https://example.test/"

    @property
    def ok(self):
        return self.status_code < 400

    def close(self):
        pass


def test_pacer_spaces_requests_out():
    pacer = Pacer(0.05)
    started = time.monotonic()
    for _ in range(4):
        pacer.wait()
    assert time.monotonic() - started >= 0.15


def test_pacer_spaces_requests_across_threads():
    """Concurrency must raise throughput of the pipeline, not of the site."""
    pacer = Pacer(0.05)
    stamps: list[float] = []
    lock = threading.Lock()

    def worker():
        pacer.wait()
        with lock:
            stamps.append(time.monotonic())

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    stamps.sort()
    assert stamps[-1] - stamps[0] >= 0.2, "workers fired in a burst instead of being paced"


def test_zero_delay_does_not_sleep():
    started = time.monotonic()
    pacer = Pacer(0.0)
    for _ in range(100):
        pacer.wait()
    assert time.monotonic() - started < 0.05


def _client(monkeypatch, responses):
    client = Client("test-agent", delay=0.0, max_retries=3)
    calls = {"n": 0}

    def fake_request(method, url, **kwargs):
        index = calls["n"]
        calls["n"] += 1
        outcome = responses[min(index, len(responses) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(client.session, "request", fake_request)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    return client, calls


def test_retries_transient_server_errors_then_succeeds(monkeypatch):
    client, calls = _client(monkeypatch, [FakeResponse(503), FakeResponse(503), FakeResponse(200, "ok")])
    assert client.get_html("https://example.test/") == "ok"
    assert calls["n"] == 3


def test_retries_connection_errors(monkeypatch):
    client, calls = _client(monkeypatch, [requests.ConnectionError("boom"), FakeResponse(200, "ok")])
    assert client.get_html("https://example.test/") == "ok"
    assert calls["n"] == 2


def test_gives_up_after_max_retries(monkeypatch):
    client, calls = _client(monkeypatch, [FakeResponse(503)])
    with pytest.raises(FetchError, match="Gave up"):
        client.get_html("https://example.test/")
    assert calls["n"] == 4  # the initial attempt plus three retries


def test_does_not_retry_a_client_error(monkeypatch):
    """A 404 is an answer, not a hiccup -- retrying it just wastes the site's time."""
    client, calls = _client(monkeypatch, [FakeResponse(404)])
    with pytest.raises(FetchError, match="404"):
        client.get_html("https://example.test/")
    assert calls["n"] == 1


def test_retry_after_header_is_honoured(monkeypatch):
    client, _ = _client(monkeypatch, [FakeResponse(429, headers={"Retry-After": "7"})])
    assert client._backoff(0, FakeResponse(429, headers={"Retry-After": "7"})) == 7.0


def test_retry_after_is_capped(monkeypatch):
    client, _ = _client(monkeypatch, [FakeResponse(429)])
    assert client._backoff(0, FakeResponse(429, headers={"Retry-After": "99999"})) == 120.0


def test_malformed_retry_after_falls_back_to_exponential(monkeypatch):
    client, _ = _client(monkeypatch, [FakeResponse(429)])
    wait = client._backoff(2, FakeResponse(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}))
    assert 4.0 <= wait <= 4.5


class _RobotsClient(Client):
    def __init__(self, body, status=200):
        super().__init__("test-agent", delay=0.0)
        self._body = body
        self._status = status

    def get(self, url, **kwargs):
        return FakeResponse(self._status, self._body)


def test_robots_disallow_is_reported():
    client = _RobotsClient("User-agent: *\nDisallow: /evidence\n")
    reason = check_robots(client, "https://example.test", "/evidence/all-evidence", "test-agent")
    assert reason is not None and "disallows" in reason


def test_robots_allow_returns_none():
    client = _RobotsClient("User-agent: *\nDisallow: /admin\n")
    assert check_robots(client, "https://example.test", "/evidence/all-evidence", "test-agent") is None


def test_missing_robots_is_permission_granted():
    client = _RobotsClient("", status=404)
    assert check_robots(client, "https://example.test", "/evidence/all-evidence", "test-agent") is None


def test_crawl_delay_slows_the_pacer_down():
    client = _RobotsClient("User-agent: *\nCrawl-delay: 5\n")
    check_robots(client, "https://example.test", "/evidence/all-evidence", "test-agent")
    assert client.pacer.delay == 5.0


def test_crawl_delay_never_speeds_the_pacer_up():
    client = _RobotsClient("User-agent: *\nCrawl-delay: 0.1\n")
    client.pacer.delay = 2.0
    check_robots(client, "https://example.test", "/evidence/all-evidence", "test-agent")
    assert client.pacer.delay == 2.0
