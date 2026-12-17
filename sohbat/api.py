from __future__ import annotations

from typing import Any

import aiohttp


class TelegramAPIError(RuntimeError):
    def __init__(self, method: str, description: str, error_code: int | None = None, parameters: dict[str, Any] | None = None):
        super().__init__(f"Telegram {method} failed: {description}")
        self.method = method
        self.description = description
        self.error_code = error_code
        self.parameters = parameters or {}


class TelegramAPI:
    def __init__(self, token: str, session: aiohttp.ClientSession):
        self._token = token
        self._session = session

    async def call(self, method: str, **params: Any) -> Any:
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        try:
            async with self._session.post(url, json=params) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise TelegramAPIError(method, f"network error: {exc}") from exc
        if not isinstance(payload, dict) or not payload.get("ok"):
            description = str(payload.get("description", "Invalid Telegram response")) if isinstance(payload, dict) else "Invalid Telegram response"
            error_code = payload.get("error_code") if isinstance(payload, dict) else None
            parameters = payload.get("parameters") if isinstance(payload, dict) else None
            raise TelegramAPIError(method, description, error_code, parameters)
        return payload.get("result")

    async def call_multipart(self, method: str, fields: dict[str, str], file_field: str, file_name: str, content: bytes, content_type: str) -> Any:
        form = aiohttp.FormData()
        for key, value in fields.items():
            form.add_field(key, value)
        form.add_field(file_field, content, filename=file_name, content_type=content_type)
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        try:
            async with self._session.post(url, data=form) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise TelegramAPIError(method, f"network error: {exc}") from exc
        if not isinstance(payload, dict) or not payload.get("ok"):
            description = str(payload.get("description", "Invalid Telegram response")) if isinstance(payload, dict) else "Invalid Telegram response"
            error_code = payload.get("error_code") if isinstance(payload, dict) else None
            parameters = payload.get("parameters") if isinstance(payload, dict) else None
            raise TelegramAPIError(method, description, error_code, parameters)
        return payload.get("result")

    async def download_file(self, file_path: str, max_bytes: int = 10 * 1024 * 1024) -> bytes:
        url = f"https://api.telegram.org/file/bot{self._token}/{file_path}"
        try:
            async with self._session.get(url) as response:
                response.raise_for_status()
                if response.content_length and response.content_length > max_bytes:
                    raise TelegramAPIError("getFile", "File is larger than the allowed size")
                # StreamReader.read(n) may return fewer than n bytes even when
                # the response has not ended. Read every chunk so media is not
                # silently relayed with only the first part of the file.
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.content.iter_chunked(64 * 1024):
                    total += len(chunk)
                    if total > max_bytes:
                        raise TelegramAPIError("getFile", "File is larger than the allowed size")
                    chunks.append(chunk)
                content = b"".join(chunks)
                if response.content_length is not None and len(content) != response.content_length:
                    raise TelegramAPIError("getFile", "Downloaded file is incomplete")
        except TelegramAPIError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise TelegramAPIError("getFile", f"download error: {exc}") from exc
        if len(content) > max_bytes:
            raise TelegramAPIError("getFile", "File is larger than the allowed size")
        return content

    async def get_me(self) -> dict[str, Any]:
        return await self.call("getMe")
