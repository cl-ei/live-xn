import time
from dataclasses import dataclass, field

from fastapi import WebSocket


@dataclass
class Client:
    websocket: WebSocket
    viewer_id: str
    nickname: str
    role: str
    last_chat_at: float = field(default_factory=lambda: 0.0)


class RoomManager:
    def __init__(self) -> None:
        self._rooms: dict[str, dict[str, Client]] = {}
        self._history: dict[str, list[dict]] = {}

    def connect(self, room: str, connection_id: str, client: Client) -> None:
        self._rooms.setdefault(room, {})[connection_id] = client

    def disconnect(self, room: str, connection_id: str) -> None:
        clients = self._rooms.get(room)
        if not clients:
            return
        clients.pop(connection_id, None)
        if not clients:
            self._rooms.pop(room, None)

    def history(self, room: str) -> list[dict]:
        return list(self._history.get(room, []))

    def add_history(self, room: str, message: dict) -> None:
        messages = self._history.setdefault(room, [])
        messages.append(message)
        del messages[:-100]

    def viewers(self, room: str) -> list[dict]:
        clients = self._rooms.get(room, {})
        seen: dict[str, dict] = {}
        for client in clients.values():
            if client.role == "viewer" and client.viewer_id not in seen:
                seen[client.viewer_id] = {"viewer_id": client.viewer_id, "nickname": client.nickname}
        return list(seen.values())

    async def broadcast(self, room: str, payload: dict) -> None:
        clients = list(self._rooms.get(room, {}).values())
        for client in clients:
            try:
                await client.websocket.send_json(payload)
            except Exception:
                pass

    async def broadcast_presence(self, room: str) -> None:
        viewers = self.viewers(room)
        await self.broadcast(room, {"type": "presence", "count": len(viewers), "viewers": viewers})

    async def kick(self, room: str, viewer_id: str) -> int:
        clients = self._rooms.get(room, {})
        targets = [cid for cid, c in clients.items() if c.viewer_id == viewer_id]
        for cid in targets:
            client = clients.get(cid)
            if client is None:
                continue
            try:
                await client.websocket.send_json({"type": "kicked"})
                await client.websocket.close(code=4001)
            except Exception:
                pass
            self.disconnect(room, cid)
        await self.broadcast_presence(room)
        return len(targets)

    async def remove_viewer_everywhere(
        self, viewer_id: str, message_type: str = "account_deleted"
    ) -> list[str]:
        """账号注销/停用时断开该账号在所有直播间的观看连接，返回涉及房间名。"""
        rooms: list[str] = []
        for room, clients in list(self._rooms.items()):
            targets = [
                cid
                for cid, client in clients.items()
                if client.role == "viewer" and client.viewer_id == viewer_id
            ]
            if not targets:
                continue
            rooms.append(room)
            for cid in targets:
                client = clients.get(cid)
                if client is None:
                    continue
                try:
                    await client.websocket.send_json({"type": message_type})
                    await client.websocket.close(code=4004)
                except Exception:
                    pass
                self.disconnect(room, cid)
            await self.broadcast_presence(room)
        return rooms

    async def close_room(self, room: str, code: int = 4002) -> None:
        clients = self._rooms.pop(room, {})
        for client in clients.values():
            try:
                await client.websocket.send_json({"type": "stream_ended"})
                await client.websocket.close(code=code)
            except Exception:
                pass
        self._history.pop(room, None)
