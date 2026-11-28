"""分享链接单测:令牌存取(生成/复用/撤销/查询)与公开试玩端点(免鉴权 + 安全)。

公开端点安全要点:
- 链接凭据是 share_token(高熵随机),不携带 access_token;
- 无效令牌与不存在同 404(防枚举),限流超限 429;
- 仅返回产物 HTML + nosniff/no-referrer 安全头。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Request
from game_server.db.models import GameSession
from game_server.db.session_store import SqlAlchemyGameSessionStore
from game_server.deps import get_ctx, get_current_user
from game_server.errors import TooManyRequestsError
from game_server.main import create_app
from game_server.modules.game.router import _check_share_rate_limit
from httpx import ASGITransport, AsyncClient


# ── store 单测(fake session)────────────────────────────────────────
class FakeSession:
    def __init__(self, row: GameSession | None = None) -> None:
        self.row = row

    async def scalar(self, stmt: Any) -> GameSession | None:
        return self.row

    async def execute(self, stmt: Any) -> None:
        pass

    async def commit(self) -> None:
        pass


class FakeSessionFactory:
    def __init__(self, row: GameSession | None = None) -> None:
        self.session = FakeSession(row)

    def __call__(self) -> FakeSessionFactory:
        return self

    async def __aenter__(self) -> FakeSession:
        return self.session

    async def __aexit__(self, *exc: object) -> bool:
        return False


async def test_share_token_created_then_reused() -> None:
    row = GameSession(user_id=1, title="小游戏")
    store = SqlAlchemyGameSessionStore(FakeSessionFactory(row))  # type: ignore[arg-type]

    first = await store.get_or_create_share_token(1)
    assert len(first) >= 32  # token_urlsafe(24) → 32 字符,192 bit 熵,不可枚举
    second = await store.get_or_create_share_token(1)
    assert second == first  # 幂等:同一会话令牌稳定
    assert row.share_token == first


async def test_share_token_revoke_and_lookup() -> None:
    row = GameSession(user_id=1, title="小游戏", share_token="tok-abc")
    store = SqlAlchemyGameSessionStore(FakeSessionFactory(row))  # type: ignore[arg-type]

    found = await store.get_session_by_share_token("tok-abc")
    assert found is row
    await store.revoke_share_token(1)
    assert row.share_token is None  # 撤销后旧链接立即失效


# ── 路由集成(httpx + 依赖覆盖)──────────────────────────────────────
class FakeRedisPipe:
    def __init__(self, count: int) -> None:
        self._count = count

    def incr(self, key: str) -> FakeRedisPipe:
        return self

    def expire(self, key: str, ttl: int, nx: bool = False) -> FakeRedisPipe:
        return self

    async def execute(self) -> list[int | bool]:
        return [self._count, True]


class FakeRedis:
    def __init__(self, count: int) -> None:
        self._count = count

    @property
    def client(self) -> FakeRedis:
        # 对齐 RedisClient 封装:限流代码走 ctx.redis.client.pipeline()
        return self

    def pipeline(self) -> FakeRedisPipe:
        return FakeRedisPipe(self._count)


@pytest.fixture
def client(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    artifact_dir = tmp_path / "artifacts" / "run-1"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "index.html").write_text("<html>game</html>", encoding="utf-8")

    row = GameSession(
        id=9, user_id=1, title="小游戏", current_run_id="run-1", share_token="s-token-1"
    )
    ctx = SimpleNamespace(
        session_factory=FakeSessionFactory(row),
        settings=SimpleNamespace(
            game_artifact_dir=str(tmp_path / "artifacts"),
            game_share_rate_limit_per_min=60,
            service_name="game",
        ),
        redis=FakeRedis(count=1),
    )
    app = create_app()

    async def _fake_user(_: Request) -> int:
        return 1

    def _fake_ctx(_: Request) -> Any:
        return ctx

    app.dependency_overrides[get_current_user] = _fake_user
    app.dependency_overrides[get_ctx] = _fake_ctx
    return SimpleNamespace(
        client=AsyncClient(transport=ASGITransport(app=app), base_url="http://test"),
        row=row,
    )


async def test_create_share_returns_url_without_token(client: Any) -> None:
    resp = await client.client.post("/api/game/sessions/9/share")
    assert resp.status_code == 200
    url = resp.json()["shareUrl"]
    assert url == "/game/share/s-token-1/play"
    assert "access_token" not in url  # 分享链接绝不携带 access_token


async def test_public_play_by_share_token(client: Any) -> None:
    # 免鉴权:不带任何 Authorization 也能打开
    resp = await client.client.get("/api/game/share/s-token-1/play")
    assert resp.status_code == 200
    assert resp.text == "<html>game</html>"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"


async def test_invalid_share_token_404(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # 无效令牌:查询不中 → 404(与不存在同响应,防令牌枚举)
    async def fake_lookup(self: Any, token: str) -> GameSession | None:
        return None

    monkeypatch.setattr(SqlAlchemyGameSessionStore, "get_session_by_share_token", fake_lookup)
    resp = await client.client.get("/api/game/share/not-exist/play")
    assert resp.status_code == 404


async def test_revoked_share_404(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # 撤销分享 → 旧令牌查不到 → 链接立即失效(404)
    state = {"revoked": False}

    async def fake_revoke(self: Any, session_id: int) -> None:
        state["revoked"] = True

    async def fake_lookup(self: Any, token: str) -> GameSession | None:
        return None if state["revoked"] else client.row

    monkeypatch.setattr(SqlAlchemyGameSessionStore, "revoke_share_token", fake_revoke)
    monkeypatch.setattr(SqlAlchemyGameSessionStore, "get_session_by_share_token", fake_lookup)

    await client.client.delete("/api/game/sessions/9/share")
    assert state["revoked"]
    resp = await client.client.get("/api/game/share/s-token-1/play")
    assert resp.status_code == 404


async def test_rate_limit_over_limit_raises_429() -> None:
    fake_ctx = SimpleNamespace(
        settings=SimpleNamespace(game_share_rate_limit_per_min=60, service_name="game"),
        redis=FakeRedis(count=61),
    )
    with pytest.raises(TooManyRequestsError):
        await _check_share_rate_limit(fake_ctx, "1.2.3.4")  # type: ignore[arg-type]


async def test_rate_limit_within_limit_passes() -> None:
    fake_ctx = SimpleNamespace(
        settings=SimpleNamespace(game_share_rate_limit_per_min=60, service_name="game"),
        redis=FakeRedis(count=60),
    )
    # 不抛异常即通过
    await _check_share_rate_limit(fake_ctx, "1.2.3.4")  # type: ignore[arg-type]
