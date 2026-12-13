"""Webhook & desktop alert dispatcher for Antigravity Pro Hub.

Supports Feishu/Lark, DingTalk, WeCom, Telegram Bot API, ServerChan, and generic JSON webhooks.
Zero third-party dependencies (uses urllib.request).
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any


def detect_webhook_type(url: str, configured_type: str = "auto") -> str:
    t = (configured_type or "auto").strip().lower()
    if t and t != "auto":
        return t
    u = (url or "").lower()
    if "open.feishu.cn" in u or "open.larksuite.com" in u:
        return "feishu"
    if "oapi.dingtalk.com" in u:
        return "dingtalk"
    if "qyapi.weixin.qq.com" in u:
        return "wecom"
    if "api.telegram.org" in u:
        return "telegram"
    if "sctapi.ftqq.com" in u or "push.ft07.com" in u:
        return "serverchan"
    return "generic"


def build_webhook_request(
    url: str,
    title: str,
    message: str,
    level: str = "warning",
    webhook_type: str = "auto",
    telegram_chat_id: str = "",
) -> tuple[str, bytes, dict[str, str]]:
    """Build (final_url, body_bytes, headers) for the target webhook provider."""
    kind = detect_webhook_type(url, webhook_type)
    full_text = f"[{title}]\n{message}"

    if kind == "feishu":
        payload = {"msg_type": "text", "content": {"text": full_text}}
        return url, json.dumps(payload, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"}

    if kind == "dingtalk":
        payload = {"msgtype": "text", "text": {"content": full_text}}
        return url, json.dumps(payload, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"}

    if kind == "wecom":
        payload = {"msgtype": "text", "text": {"content": full_text}}
        return url, json.dumps(payload, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"}

    if kind == "telegram":
        payload: dict[str, Any] = {"text": full_text}
        if telegram_chat_id:
            payload["chat_id"] = telegram_chat_id
        return url, json.dumps(payload, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"}

    if kind == "serverchan":
        form = urllib.parse.urlencode({"title": title, "desp": message}).encode("utf-8")
        return url, form, {"Content-Type": "application/x-www-form-urlencoded"}

    payload = {
        "source": "AntigravityProHub",
        "level": level,
        "title": title,
        "message": message,
    }
    return url, json.dumps(payload, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"}


def send_webhook_alert(
    settings: dict[str, Any],
    title: str,
    message: str,
    level: str = "warning",
    timeout: int = 12,
) -> dict[str, Any]:
    """Send an alert to the configured webhook URL. Returns {ok, skipped, status_code, error}."""
    url = str(settings.get("alert_webhook_url") or "").strip()
    if not url:
        return {"ok": True, "skipped": True, "reason": "No webhook URL configured"}

    kind = str(settings.get("alert_webhook_type") or "auto")
    tg_chat = str(settings.get("alert_telegram_chat_id") or "").strip()

    final_url, body, headers = build_webhook_request(
        url=url,
        title=title,
        message=message,
        level=level,
        webhook_type=kind,
        telegram_chat_id=tg_chat,
    )
    req = urllib.request.Request(final_url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_text = resp.read().decode("utf-8", errors="replace")[:300]
            return {"ok": 200 <= resp.status < 300, "status_code": resp.status, "response": resp_text}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
