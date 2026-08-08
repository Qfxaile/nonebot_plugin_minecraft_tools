from __future__ import annotations

import asyncio
import contextlib
import json
import struct
from collections.abc import Awaitable, Callable
from typing import TypeVar


SERVERDATA_RESPONSE_VALUE = 0
SERVERDATA_EXECCOMMAND = 2
SERVERDATA_AUTH_RESPONSE = 2
SERVERDATA_AUTH = 3
SERVERDATA_RESPONSE_MARKER = 100

AUTH_REQUEST_ID = 1
COMMAND_REQUEST_ID = 2
MIN_PACKET_LENGTH = 10
MAX_PACKET_LENGTH = 4 * 1024 * 1024
MAX_COMMAND_RESPONSE_BYTES = 1024 * 1024

OpenConnection = Callable[
    [str, int],
    Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]],
]
T = TypeVar("T")


class RconError(Exception):
    """RCON 操作失败。"""


class RconAuthenticationError(RconError):
    """RCON 密码验证失败。"""


class RconProtocolError(RconError):
    """RCON 数据包不符合协议。"""


class RconCommandResultUnknownError(RconError):
    """命令可能已经发送，但无法确认服务端执行结果。"""


ConnectingCallback = Callable[[str, int, bool], None]
ConnectedCallback = Callable[[str, int, bool], None]
RetryCallback = Callable[[int, RconError], None]


def encode_packet(request_id: int, packet_type: int, body: str) -> bytes:
    """编码一个 Minecraft RCON 数据包。"""

    body_bytes = body.encode("utf-8")
    packet_length = 4 + 4 + len(body_bytes) + 2
    return (
        struct.pack("<iii", packet_length, request_id, packet_type)
        + body_bytes
        + b"\x00\x00"
    )


async def read_packet(
    reader: asyncio.StreamReader,
) -> tuple[int, int, str]:
    """读取一个完整数据包，自动处理 TCP 层的分段到达。"""

    length_data = await reader.readexactly(4)
    (packet_length,) = struct.unpack("<i", length_data)
    if not MIN_PACKET_LENGTH <= packet_length <= MAX_PACKET_LENGTH:
        raise RconProtocolError(f"非法的 RCON 数据包长度: {packet_length}")

    try:
        payload = await reader.readexactly(packet_length)
    except asyncio.IncompleteReadError as exc:
        raise RconProtocolError("RCON 数据包正文被截断") from exc
    if payload[-2:] != b"\x00\x00":
        raise RconProtocolError("RCON 数据包缺少结束标记")

    request_id, packet_type = struct.unpack("<ii", payload[:8])
    body = payload[8:-2].decode("utf-8", errors="replace")
    return request_id, packet_type, body


class RconClient:
    """复用单个已鉴权连接的最小异步 RCON 客户端。"""

    def __init__(
        self,
        host: str,
        port: int,
        password: str,
        *,
        timeout: float,
        open_connection: OpenConnection = asyncio.open_connection,
        on_connecting: ConnectingCallback | None = None,
        on_connected: ConnectedCallback | None = None,
        on_retry: RetryCallback | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self._password = password
        self.timeout = timeout
        self._open_connection = open_connection
        self._on_connecting = on_connecting
        self._on_connected = on_connected
        self._on_retry = on_retry
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self._next_request_id = 1
        self._connection_attempts = 0

    async def list_players(self) -> str:
        """复用已鉴权连接执行唯一允许的 `list` 命令。"""

        async with self._lock:
            return await self._run_with_retry(
                lambda: self._execute_command("list")
            )

    async def broadcast_chat(self, message: str) -> None:
        """通过固定的 `tellraw @a` 将纯文本广播到在线玩家。"""

        component = json.dumps(
            {"text": message},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        command = f"tellraw @a {component}"
        async with self._lock:
            await self._run_with_retry(
                lambda: self._execute_command(command)
            )

    async def execute_command(self, command: str) -> str:
        """最多发送一次管理员命令并返回服务端原始响应。"""

        if not command.strip():
            raise ValueError("Minecraft 管理员命令不能为空")

        async with self._lock:
            try:
                return await asyncio.wait_for(
                    self._execute_command(command),
                    timeout=self.timeout,
                )
            except RconAuthenticationError:
                await self._disconnect()
                raise
            except asyncio.TimeoutError as exc:
                await self._disconnect()
                raise RconCommandResultUnknownError(
                    "RCON 管理员命令执行结果未知"
                ) from exc
            except (
                ConnectionError,
                OSError,
                asyncio.IncompleteReadError,
                RconProtocolError,
            ) as exc:
                await self._disconnect()
                raise RconCommandResultUnknownError(
                    "RCON 管理员命令执行结果未知"
                ) from exc

    async def close(self) -> None:
        """关闭当前持久连接；未连接时可安全重复调用。"""

        async with self._lock:
            await self._disconnect()

    async def _run_with_retry(
        self,
        operation: Callable[[], Awaitable[T]],
    ) -> T:
        """执行一次 RCON 操作，连接类错误至多立即重试一次。"""

        for attempt in range(2):
            try:
                return await asyncio.wait_for(
                    operation(),
                    timeout=self.timeout,
                )
            except RconAuthenticationError:
                await self._disconnect()
                raise
            except asyncio.TimeoutError as exc:
                error = RconError("RCON 操作超时")
                error.__cause__ = exc
            except (ConnectionError, OSError, asyncio.IncompleteReadError) as exc:
                error = RconError("RCON 连接中断")
                error.__cause__ = exc
            except RconError as exc:
                error = exc

            if attempt == 0 and self._on_retry is not None:
                self._on_retry(attempt + 1, error)
            await self._disconnect()
            if attempt == 1:
                raise error

        raise RuntimeError("无法到达的 RCON 重试分支")

    async def _execute_command(self, command: str) -> str:
        """通过私有入口发送一条 RCON 命令并读取完整响应。"""

        await self._ensure_connected()
        assert self._reader is not None
        assert self._writer is not None
        request_id = self._take_request_id()
        marker_id = self._take_request_id()
        self._writer.write(
            encode_packet(request_id, SERVERDATA_EXECCOMMAND, command)
        )
        await self._writer.drain()
        first_response = await read_packet(self._reader)
        # 发送非命令控制包作为响应边界；服务端按接收顺序处理数据包，
        # 必须先读取首个命令响应，避免 Minecraft 将连续发送的两个包
        # 在同一次 TCP 读取中当成一个非法包并主动断开连接。
        self._writer.write(
            encode_packet(marker_id, SERVERDATA_RESPONSE_MARKER, "")
        )
        await self._writer.drain()
        return await self._read_command_response(
            self._reader,
            request_id,
            marker_id,
            first_response,
        )

    async def _ensure_connected(self) -> None:
        reader = self._reader
        writer = self._writer
        if (
            reader is not None
            and writer is not None
            and not reader.at_eof()
            and not writer.is_closing()
        ):
            return

        if reader is not None or writer is not None:
            await self._disconnect()

        reconnecting = self._connection_attempts > 0
        if self._on_connecting is not None:
            self._on_connecting(self.host, self.port, reconnecting)
        self._connection_attempts += 1
        reader, writer = await self._open_connection(self.host, self.port)
        self._reader = reader
        self._writer = writer
        auth_id = self._take_request_id()
        try:
            writer.write(encode_packet(auth_id, SERVERDATA_AUTH, self._password))
            await writer.drain()
            response_id, auth_type, _ = await read_packet(reader)
            if response_id == -1:
                raise RconAuthenticationError("RCON 密码验证失败")
            if response_id != auth_id or auth_type != SERVERDATA_AUTH_RESPONSE:
                raise RconProtocolError("RCON 鉴权响应不匹配")
        except Exception:
            await self._disconnect()
            raise
        if self._on_connected is not None:
            self._on_connected(self.host, self.port, reconnecting)

    async def _disconnect(self) -> None:
        writer = self._writer
        self._reader = None
        self._writer = None
        if writer is None:
            return
        with contextlib.suppress(Exception):
            writer.close()
            await writer.wait_closed()

    def _take_request_id(self) -> int:
        request_id = self._next_request_id
        self._next_request_id = 1 if request_id >= 2_147_483_647 else request_id + 1
        return request_id

    async def _read_command_response(
        self,
        reader: asyncio.StreamReader,
        request_id: int,
        marker_id: int,
        first_response: tuple[int, int, str],
    ) -> str:
        """合并同一命令在边界标记之前的全部响应包。"""

        response_parts: list[str] = []
        response_size = 0
        response_id, response_type, response = first_response
        while True:
            if response_id == marker_id:
                if response_type != SERVERDATA_RESPONSE_VALUE:
                    raise RconProtocolError("RCON 响应结束标记类型不匹配")
                if not response_parts:
                    raise RconProtocolError("RCON 命令未返回响应数据")
                return "".join(response_parts)
            if response_id != request_id:
                raise RconProtocolError("RCON 命令响应编号不匹配")
            if response_type != SERVERDATA_RESPONSE_VALUE:
                raise RconProtocolError("RCON 命令响应类型不匹配")
            response_size += len(response.encode("utf-8"))
            if response_size > MAX_COMMAND_RESPONSE_BYTES:
                raise RconProtocolError("RCON 命令响应超过大小限制")
            response_parts.append(response)
            response_id, response_type, response = await read_packet(reader)
