"""验证录制会话与真实工单的数据库隔离。"""

import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from kaiji.web import create_app


def test_recorded_conversation(tmp_path):
    live_database = tmp_path / "tickets.sqlite"
    database = tmp_path / "replay-tickets.sqlite"
    with TestClient(create_app(support_database=live_database), base_url="http://localhost") as client:
        assert client.get("/support").status_code == 200
        with client.websocket_connect("ws://localhost/api/support/replay", headers={"origin": "http://localhost"}) as ws:
            for status in ("needs_version", "completed", "invalid_draft", "rejected", "awaiting_confirmation"):
                assert ws.receive_json()["prompt"]
                ws.send_text("next")
                reply = ws.receive_json()
                assert reply["status"] == status
                if status == "completed":
                    assert "connect(" in reply["sources"][0]["text"]
            assert not database.exists()
            for _ in range(2):
                ws.send_text("/confirm")
                assert ws.receive_json() == {"status": "created", "ticket_id": 1}
            with closing(sqlite3.connect(database)) as db:
                assert db.execute("select count(*) from tickets").fetchone() == (1,)
            assert not live_database.exists()
