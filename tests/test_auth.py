import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from hermes_mcp.auth import BearerAuthMiddleware, FailureLimiter

from .conftest import TOKEN


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_client(limiter=None, client_ip="100.64.0.9"):
    inner = Starlette(routes=[Route("/mcp", lambda r: PlainTextResponse("ok"), methods=["GET", "POST"])])
    app = BearerAuthMiddleware(inner, TOKEN, limiter)
    return TestClient(app, client=(client_ip, 5555))


def test_valid_token_passes():
    r = make_client().get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and r.text == "ok"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": TOKEN},
        {"Authorization": f"bearer {TOKEN}"},          # scheme is case-sensitive here: exact match only
        {"Authorization": f"Bearer {TOKEN} "},
        {"Authorization": f"Bearer {TOKEN[:-1]}"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Basic {TOKEN}"},
        {"X-Token": TOKEN},
    ],
)
def test_bad_or_missing_token_is_401(headers):
    r = make_client().get("/mcp", headers=headers)
    assert r.status_code == 401
    assert TOKEN not in r.text
    assert r.headers["www-authenticate"].startswith("Bearer")


def test_token_in_query_string_is_not_accepted():
    assert make_client().get(f"/mcp?token={TOKEN}").status_code == 401


def test_rate_limit_locks_out_after_failures_then_recovers():
    clock = FakeClock()
    limiter = FailureLimiter(per_client=5, window=300, lockout=900, clock=clock)
    c = make_client(limiter)
    for _ in range(5):
        assert c.get("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
    # Locked: even the correct token is refused during lockout.
    r = c.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    clock.t += 901
    assert c.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_rate_limit_is_per_client():
    clock = FakeClock()
    limiter = FailureLimiter(per_client=3, global_limit=100, clock=clock)
    bad = make_client(limiter, "100.64.0.66")
    for _ in range(3):
        bad.get("/mcp")
    assert bad.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 429
    good = make_client(limiter, "100.64.0.7")
    assert good.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_global_limit_trips_across_clients():
    clock = FakeClock()
    limiter = FailureLimiter(per_client=100, global_limit=10, clock=clock)
    for i in range(10):
        make_client(limiter, f"100.64.1.{i}").get("/mcp")
    assert make_client(limiter, "100.64.2.1").get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 429


def test_failures_outside_window_are_forgotten():
    clock = FakeClock()
    limiter = FailureLimiter(per_client=3, window=60, clock=clock)
    c = make_client(limiter)
    for _ in range(2):
        c.get("/mcp")
    clock.t += 120
    for _ in range(2):
        c.get("/mcp")
    assert c.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def _allowlisted_client(client_ip, limiter=None):
    import ipaddress

    inner = Starlette(routes=[Route("/mcp", lambda r: PlainTextResponse("ok"), methods=["GET", "POST"])])
    app = BearerAuthMiddleware(inner, TOKEN, limiter, allowed_clients=[ipaddress.ip_network("100.64.0.9/32")])
    return TestClient(app, client=(client_ip, 5555))


def test_allowlisted_client_passes():
    r = _allowlisted_client("100.64.0.9").get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200


def test_client_outside_allowlist_is_refused_even_with_token():
    r = _allowlisted_client("100.64.0.10").get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 403


def test_client_outside_allowlist_cannot_trigger_global_lockout():
    limiter = FailureLimiter(per_client=1000, global_limit=3)
    attacker = _allowlisted_client("100.64.0.66", limiter)
    for _ in range(10):
        assert attacker.get("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 403
    agent = _allowlisted_client("100.64.0.9", limiter)
    assert agent.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
