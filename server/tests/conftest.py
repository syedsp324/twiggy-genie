import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.db import Database
from app.main import create_app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Live:
    """A real server on an ephemeral port with an in-memory database."""

    def __init__(self):
        self.database = Database("sqlite://")
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.app = create_app(self.database, mcp_url=f"http://127.0.0.1:{self.port}/mcp")
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self):
        self.thread.start()
        for _ in range(100):
            try:
                if httpx.get(self.url + "/health", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=5)

    def token(self, diet="nonveg", allergens=(), city="Bengaluru", budget=500) -> str:
        r = httpx.post(self.url + "/api/eval/token",
                       json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget})
        assert r.status_code == 200, r.text
        return r.json()["token"]

    def client(self, token: str | None = None) -> httpx.Client:
        headers = {"authorization": f"Bearer {token}"} if token else {}
        return httpx.Client(base_url=self.url, headers=headers, timeout=20)


@pytest.fixture(scope="session")
def live():
    srv = Live()
    srv.start()
    yield srv
    srv.stop()
