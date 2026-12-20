"""WebSocket protocol ``livedesk.v1`` between a browser client and an agent session.

Handshake: the client's **first** message must be ``hello`` naming ``livedesk.v1``,
within 5 s. The server replies ``welcome``. A wrong protocol closes with 4406; no
hello closes with 4408.

Every message is one JSON object with a ``type``. Client messages are validated
strictly: unknown fields are rejected, sizes are bounded (16 KiB per message), and
text fields are capped. An invalid message gets an ``error`` reply and does not end
the connection. More than 20 invalid messages close it (4400).

Client → server: ``hello``, ``instruct``, ``approve``, ``estop``, ``reset``,
``mode``, ``stop``, ``frames`` (screenshot stream rate, 0–2 fps), ``ping``.
Server → client: ``welcome``, ``event`` (one bus event), ``state`` (snapshot,
every 0.5 s), ``frame`` (JPEG, base64), ``gap`` (events dropped because the client
was slow), ``error``, ``pong``, ``closed``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

PROTOCOL = "livedesk.v1"
MAX_MESSAGE_BYTES = 16 * 1024
MAX_INVALID = 20
HELLO_TIMEOUT_S = 5.0

CLOSE_BAD_PROTOCOL = 4406
CLOSE_NO_HELLO = 4408
CLOSE_TOO_MANY_ERRORS = 4400
CLOSE_UNAUTHORISED = 4401
CLOSE_SESSION_ENDED = 4410


class _Msg(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Hello(_Msg):
    type: Literal["hello"]
    protocol: str = Field(max_length=32)


class Instruct(_Msg):
    type: Literal["instruct"]
    text: str = Field(min_length=1, max_length=500)


class Approve(_Msg):
    type: Literal["approve"]
    action_id: str = Field(min_length=1, max_length=64)
    approved: bool


class EStop(_Msg):
    type: Literal["estop"]


class Reset(_Msg):
    type: Literal["reset"]


class Mode(_Msg):
    type: Literal["mode"]
    mode: str = Field(max_length=32)


class Stop(_Msg):
    type: Literal["stop"]


class Frames(_Msg):
    type: Literal["frames"]
    fps: float = Field(ge=0, le=2)


class Ping(_Msg):
    type: Literal["ping"]
    nonce: str = Field(default="", max_length=64)


ClientMessage = Annotated[
    Hello | Instruct | Approve | EStop | Reset | Mode | Stop | Frames | Ping,
    Field(discriminator="type"),
]
CLIENT_MESSAGE: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)


def parse_client(raw: str | bytes) -> ClientMessage:
    """Raises ValueError (pydantic ValidationError is one) for anything invalid."""
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ValueError(f"message larger than {MAX_MESSAGE_BYTES} bytes")
    return CLIENT_MESSAGE.validate_json(raw)
