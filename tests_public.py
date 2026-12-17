"""No installed agents, Windows credentials, or external endpoints are used."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend_server import BenchBackendState, create_app
import provider_presets as pp


@pytest.fixture
def vault(monkeypatch):
    import win32cred as windows
    import pywintypes
    records = {}

    def read(target, kind):
        if target not in records:
            raise pywintypes.error(1168, "CredRead", "missing")
        return records[target]

    def delete(target, kind, flags):
        read(target, kind)
        del records[target]

    def write(record, flags):
        records[record["TargetName"]] = record

    monkeypatch.setattr(windows, "CredRead", read)
    monkeypatch.setattr(windows, "CredWrite", write)
    monkeypatch.setattr(windows, "CredDelete", delete)
    return records


@pytest.mark.parametrize("name", ["go", "d1", "custom"])
@pytest.mark.parametrize("protocol", ["openai", "responses", "anthropic"])
def test_each_profile(vault, name, protocol):
    data = dict(provider=name, protocol=protocol, endpoint="https://sample.invalid/v1")
    key = "dummy-not-a-real-credential"
    save = pp.custom_settings(dict(data, action="save", apiKey=key), live=True)
    assert save == dict(endpoint=data["endpoint"], hasKey=True, saved=True)
    assert pp.custom_settings(dict(data, action="load"), live=True) == save
    assert pp.resolve(dict(data, useSavedKey=True), live=True)["apiKey"] == key
    assert pp.resolve(dict(data, apiKey="temporary"), live=True)["apiKey"] == "temporary"
    assert pp.resolve(dict(data, useSavedKey=True), live=False)["apiKey"] == ""
    for url in ("https://sample.invalid/other", "https://other.invalid/v1"):
        with pytest.raises(ValueError):
            pp.resolve(dict(data, endpoint=url, useSavedKey=True), live=True)
    for _ in range(2):
        reset = pp.custom_settings(dict(data, action="reset"), live=True)
        assert not reset["hasKey"] and not reset["saved"]
        assert reset["endpoint"] == pp.DEFAULTS[pp.profile(data)]
        assert not vault


def test_no_implicit_key_sharing(vault):
    go = dict(provider="go", endpoint="https://same.invalid/v1")
    pp.custom_settings(dict(go, apiKey="dummy", action="save"), live=True)
    assert not pp.resolve(go, live=True)["apiKey"]
    for change in ({"provider": "d1"}, {"provider": "custom"}, {"protocol": "anthropic"}):
        with pytest.raises(ValueError):
            pp.resolve(dict(go, useSavedKey=True, **change), live=True)
    pp.custom_settings(dict(go, provider="d1", action="reset"), live=True)
    assert len(vault) == 1


def test_loopback_boundary(monkeypatch):
    def refuse(**kwargs):
        pytest.fail("offline mode accessed a vault")
    monkeypatch.setattr(pp, "custom_vault", refuse)
    state = BenchBackendState(is_capture=True)
    try:
        with TestClient(create_app(state), base_url="http://127.0.0.1:60123") as client:
            assert client.get("/api/bootstrap").headers["cache-control"] == "no-store"
            assert client.get("/api/hub/catalog").status_code == 404
            for headers in ({"Host": "unexpected.invalid"}, {"Origin": "https://example.invalid"},
                            {"Sec-Fetch-Site": "cross-site"}):
                assert client.get("/api/bootstrap", headers=headers).status_code == 403
                with pytest.raises(WebSocketDisconnect):
                    with client.websocket_connect("/ws", headers=headers):
                        pytest.fail("unexpected connection")
            for provider in ("go", "d1"):
                for action in ("save", "reset", "load"):
                    reply = client.post("/api/fingerprint/custom", headers={"X-Bench-Fingerprint":"1"},
                                        json=dict(provider=provider, action=action,
                                                  apiKey="dummy-offline", endpoint="https://test.invalid/v1"))
                    assert reply.status_code == 200
                    assert not reply.json()["saved"] and "dummy-offline" not in reply.text
    finally:
        state.stop()


@pytest.mark.parametrize("provider", ["go", "d1"])
def test_loopback_model_list(provider, vault, monkeypatch):
    """Exercise the UI API, mock vault, URL joining and actual localhost HTTP together."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    import urllib.request

    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    seen = []

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"small-test-model"}]}')

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Fixture) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        state = BenchBackendState()
        # Simulate enabling HTTP only, without starting discovery on the host.
        state.use_live_host = True
        data = dict(provider=provider, endpoint=f"http://127.0.0.1:{server.server_port}/v1")
        try:
            with TestClient(create_app(state), headers={"X-Bench-Fingerprint": "1"}) as client:
                save = client.post("/api/fingerprint/custom",
                                   json=dict(data, action="save", apiKey="dummy-" + provider))
                assert save.json()["hasKey"] and "dummy-" not in save.text
                result = client.post("/api/fingerprint/models", json=dict(data, useSavedKey=True))
                assert result.json()["models"] == ["small-test-model"]
                assert seen == [("/v1/models", "Bearer dummy-" + provider)]
                assert "dummy-" not in result.text
        finally:
            state.use_live_host = False
            state.stop()
            server.shutdown()
            worker.join(timeout=2)
