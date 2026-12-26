from datetime import timedelta

from livekit import api

from . import config

# 直播密码没有过期时间；媒体 token 给足够长的有效期，避免长场次中途失效
TOKEN_TTL = timedelta(days=7)


def make_token(identity: str, name: str, room: str, can_publish: bool) -> str:
    return (
        api.AccessToken(config.LIVEKIT_API_KEY, config.LIVEKIT_API_SECRET)
        .with_identity(identity)
        .with_name(name)
        .with_ttl(TOKEN_TTL)
        .with_grants(
            api.VideoGrants(
                room_join=True,
                room=room,
                can_publish=can_publish,
                can_subscribe=not can_publish,
                can_publish_data=True,
            )
        )
        .to_jwt()
    )


def _client() -> api.LiveKitAPI:
    return api.LiveKitAPI(config.LIVEKIT_URL, config.LIVEKIT_API_KEY, config.LIVEKIT_API_SECRET)


async def create_room(room: str) -> None:
    client = _client()
    try:
        await client.room.create_room(api.CreateRoomRequest(name=room))
    finally:
        await client.aclose()


async def ensure_room(room: str) -> None:
    try:
        await create_room(room)
    except Exception as exc:
        code = getattr(exc, "code", "")
        status = getattr(exc, "status", 0)
        message = str(exc).lower()
        if code == "already_exists" or status == 409 or "already exists" in message:
            return
        raise


async def delete_room(room: str) -> None:
    client = _client()
    try:
        await client.room.delete_room(api.DeleteRoomRequest(room=room))
    finally:
        await client.aclose()


async def remove_participant(room: str, identity: str) -> None:
    client = _client()
    try:
        await client.room.remove_participant(api.RoomParticipantIdentity(room=room, identity=identity))
    finally:
        await client.aclose()
