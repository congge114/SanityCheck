from __future__ import annotations

import asyncio
import base64
import subprocess
from xml.sax.saxutils import escape

from core.platform import get_subprocess_creation_kwargs, is_macos, is_windows


def _applescript_string(value: str) -> str:
    return (value.replace("\\", "\\\\").replace('"', '\\"')
            .replace("\r", "\\r").replace("\n", "\\n"))


async def send_notification(title: str, message: str, enabled: bool = True) -> bool:
    if not enabled:
        return False

    proc: asyncio.subprocess.Process | None = None
    try:
        if is_macos():
            script = (
                f'display notification "{_applescript_string(message)}" '
                f'with title "{_applescript_string(title)}"'
            )
            command = ["osascript", "-e", script]
        elif is_windows():
            xml = (
                '<toast><visual><binding template="ToastGeneric">'
                f"<text>{escape(title)}</text><text>{escape(message)}</text>"
                "</binding></visual></toast>"
            )
            encoded_xml = base64.b64encode(xml.encode("utf-8")).decode("ascii")
            script = (
                "$ErrorActionPreference='Stop';"
                "[Windows.UI.Notifications.ToastNotificationManager,"
                "Windows.UI.Notifications,ContentType=WindowsRuntime] | Out-Null;"
                "$doc=[Windows.Data.Xml.Dom.XmlDocument,"
                "Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]::new();"
                "$doc.LoadXml([Text.Encoding]::UTF8.GetString("
                f"[Convert]::FromBase64String('{encoded_xml}')));"
                "$toast=[Windows.UI.Notifications.ToastNotification,"
                "Windows.UI.Notifications,ContentType=WindowsRuntime]::new($doc);"
                "[Windows.UI.Notifications.ToastNotificationManager]::"
                "CreateToastNotifier('Microsoft.Windows.PowerShell').Show($toast)"
            )
            command = ["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                       "-Command", script]
        else:
            return False

        async with asyncio.timeout(3):
            proc = await asyncio.create_subprocess_exec(
                *command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                **get_subprocess_creation_kwargs(),
            )
            return await proc.wait() == 0
    except Exception:
        return False
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
