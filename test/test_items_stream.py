import asyncio
import json
import os

import httpx
import pytest

# behaviour.app imports the pipeline and Shotgun client at module load time.
# These values are required for collection; the unit tests never call Shotgun.
os.environ.setdefault("sg_server_url", "http://shotgun.invalid")
os.environ.setdefault("sg_script_name", "test")
os.environ.setdefault("sg_api_key", "test")

from behaviour import app as behaviour_app


def _event(vendor: str, timestamp: str, rel_path: str) -> dict:
    return {
        "rel_path": rel_path,
        "vendors": [vendor],
        "event_type": "updated",
        "checksum": f"checksum-{timestamp}",
        "timestamp": timestamp,
    }


async def _get_stream(
    *,
    vendor: str,
    token: str,
) -> httpx.Response:
    transport = httpx.ASGITransport(app=behaviour_app.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        return await client.get(
            "/items/stream",
            params={"vendor": vendor, "token": token},
        )


@pytest.fixture(autouse=True)
def reset_stream_state(monkeypatch):
    monkeypatch.setattr(behaviour_app, "stream_queue", asyncio.Queue())
    behaviour_app.vendor_sse.clear()
    yield
    behaviour_app.vendor_sse.clear()


def test_items_stream_emits_only_the_authenticated_vendors_events(monkeypatch):
    vendor = "tj_oct"
    unrelated_event = _event("another_vendor", "1760000001", "unrelated.ma")
    expected_event = _event(vendor, "1760000002", "shot/asset.ma")
    behaviour_app.stream_queue.put_nowait(unrelated_event)
    behaviour_app.stream_queue.put_nowait(expected_event)

    disconnect_calls = 0

    async def stop_after_matching_event(_request):
        nonlocal disconnect_calls
        disconnect_calls += 1
        return disconnect_calls >= 3

    monkeypatch.setattr(
        behaviour_app.Request,
        "is_disconnected",
        stop_after_matching_event,
    )

    response = asyncio.run(
        _get_stream(
            vendor=vendor,
            token=behaviour_app.create_token(vendor),
        )
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert vendor not in behaviour_app.vendor_sse
    assert "unrelated.ma" not in response.text
    assert "event: item_update" in response.text
    assert "id: 1760000002" in response.text

    data_lines = [
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert [json.loads(line) for line in data_lines] == [expected_event]


def test_items_stream_rejects_a_token_issued_for_another_vendor():
    response = asyncio.run(
        _get_stream(
            vendor="tj_oct",
            token=behaviour_app.create_token("another_vendor"),
        )
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "token does not match vendor"}


def test_items_stream_rejects_a_second_connection_for_the_same_vendor():
    vendor = "tj_oct"
    behaviour_app.vendor_sse.add(vendor)

    response = asyncio.run(
        _get_stream(
            vendor=vendor,
            token=behaviour_app.create_token(vendor),
        )
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": (
            "vendor already has an active SSE connection, please contact "
            "support if you need multiple connections"
        )
    }


@pytest.mark.integration
def test_items_stream_against_live_service():
    base_url = os.getenv("BEHAVIOUR_TEST_BASE_URL")
    vendor = os.getenv("BEHAVIOUR_TEST_VENDOR")
    password = os.getenv("BEHAVIOUR_TEST_PASSWORD")
    missing = [
        name
        for name, value in (
            ("BEHAVIOUR_TEST_BASE_URL", base_url),
            ("BEHAVIOUR_TEST_VENDOR", vendor),
            ("BEHAVIOUR_TEST_PASSWORD", password),
        )
        if not value
    ]
    if missing:
        pytest.skip(f"missing live-service environment variables: {', '.join(missing)}")

    async def assert_live_stream() -> None:
        timeout = httpx.Timeout(25.0, connect=5.0)
        async with httpx.AsyncClient(base_url=base_url, timeout=timeout) as client:
            auth_response = await client.post(
                "/auth/token",
                json={"vendor": vendor, "passwd": password},
            )
            assert auth_response.status_code == 200, auth_response.text
            token = auth_response.json()["access_token"]

            async with client.stream(
                "GET",
                "/items/stream",
                params={"vendor": vendor, "token": token},
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")

                async for line in response.aiter_lines():
                    if line:
                        assert line == ": ping" or line.startswith(
                            ("event:", "data:", "id:")
                        )
                        break

    asyncio.run(assert_live_stream())
