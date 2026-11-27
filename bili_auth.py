import json
import re
from urllib.parse import urlsplit

import segno

from video_import import VideoImportError, _download, bilibili_client


QR_API = "https://passport.bilibili.com/x/passport-login/web/qrcode/"
QR_KEY = re.compile(r"[A-Za-z0-9_-]{16,128}")
SESSION_VALUE = re.compile(r"[A-Za-z0-9%._~+:/=,-]{1,1024}")


def session_value(value: str | None) -> str | None:
    return value if value and SESSION_VALUE.fullmatch(value) else None


def _qr_data(client, method: str, params: dict | None = None) -> dict:
    raw = _download(client, QR_API + method, step="连接 B 站扫码服务", params=params)
    try:
        payload = json.loads(raw)
        if payload["code"] == 0 and isinstance(payload["data"], dict):
            return payload["data"]
    except (ValueError, TypeError, KeyError):
        pass
    raise VideoImportError(502, "B 站扫码服务暂未返回有效数据。")


def start_login() -> dict:
    with bilibili_client() as client:
        data = _qr_data(client, "generate")
    key = data.get("qrcode_key")
    url = data.get("url")
    if isinstance(key, str) and QR_KEY.fullmatch(key) and isinstance(url, str) and len(url) <= 512:
        try:
            target = urlsplit(url)
        except ValueError as exc:
            raise VideoImportError(502, "B 站未返回有效的登录二维码。") from exc
        if target.scheme == "https" and target.netloc in ("account.bilibili.com", "passport.bilibili.com"):
            return {"key": key, "image": segno.make_qr(url).png_data_uri(scale=5)}
    raise VideoImportError(502, "B 站未返回有效的登录二维码。")


def poll_login(key: str) -> tuple[str, str | None]:
    with bilibili_client() as client:
        data = _qr_data(client, "poll", {"qrcode_key": key})
        if data.get("code") == 0:
            cookie = session_value(client.cookies.get("SESSDATA", domain=".bilibili.com"))
            if cookie is None:
                raise VideoImportError(502, "扫码已确认，但 B 站未返回登录凭据。请重新扫码。")
            return "ready", cookie
    status = {86101: "waiting", 86090: "scanned", 86038: "expired"}.get(data.get("code"))
    if status is None:
        raise VideoImportError(502, "B 站扫码状态暂时不可用。请重新扫码。")
    return status, None
