from __future__ import annotations

import ctypes
import inspect
import json
import logging
import math
import threading
import time
from typing import Any, Literal

from core.config import AppSettings, ConfigManager
from core.platform import is_macos, is_windows

PET_SIZE_SCALES: dict[str, float] = {"sm": 0.85, "md": 1.0, "lg": 1.18}
logger = logging.getLogger(__name__)


def companion_dimensions(mode: str, size: str = "md", expanded_mode: str = "collapsed") -> tuple[int, int]:
    if mode == "floating":
        return 364, 428
    scale = max(PET_SIZE_SCALES.get(size, 1.0), 0.96)
    return min(520, round(476 * scale)), min(560, round(524 * scale))


def companion_pet_box(size: str = "md") -> tuple[int, int]:
    scale = PET_SIZE_SCALES.get(size, 1.0)
    return round(176 * scale), round(198 * scale)


def _is_macos_cmd_q() -> bool:
    if not is_macos():
        return False
    try:
        import AppKit

        event = AppKit.NSApp.currentEvent()
        return bool(
            event is not None and event.type() == AppKit.NSEventTypeKeyDown
            and event.modifierFlags() & (1 << 20) and event.charactersIgnoringModifiers().lower() == "q"
        )
    except Exception:
        return False


def _bottom_fix_point(
    webview_module: Any, anchor_side: Literal["left", "right"],
    anchor_vertical: Literal["bottom", "top"] = "bottom",
) -> Any:
    window_module = getattr(webview_module, "window", None)
    fix_point = getattr(window_module, "FixPoint", None)
    if fix_point is None:
        try:
            from webview.window import FixPoint as fix_point
        except ImportError:
            return None
    vertical = getattr(fix_point, "NORTH" if anchor_vertical == "top" else "SOUTH", None)
    side = getattr(fix_point, "WEST" if anchor_side == "left" else "EAST", None)
    return vertical | side if vertical is not None and side is not None else None


def _safe_call(window: Any, method: str, *args: Any) -> None:
    try:
        if callable(action := getattr(window, method, None)):
            action(*args)
    except Exception:
        logger.debug("Desktop window %s failed", method, exc_info=True)


def _win32_user32() -> Any:
    return ctypes.windll.user32 if is_windows() else None


def _win32_gdi32() -> Any:
    return ctypes.windll.gdi32 if is_windows() else None


def _win32_dwmapi() -> Any:
    return ctypes.windll.dwmapi if is_windows() else None


class _Win32Margins(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


def _win32_hwnd(native: Any) -> ctypes.c_void_p | None:
    if not is_windows() or is_macos():
        return None
    handle = getattr(native, "Handle", None)
    if handle is None:
        return None
    to_int = getattr(handle, "ToInt64", None) or getattr(handle, "ToInt32", None)
    try:
        raw = to_int() if callable(to_int) else int(handle)
        if not isinstance(raw, int) or isinstance(raw, bool) or not raw:
            return None
        return ctypes.c_void_p(raw)
    except (TypeError, ValueError):
        return None


def _on_win32_main(native: Any, action: Any) -> bool:
    begin_invoke = getattr(native, "BeginInvoke", None)
    if getattr(native, "InvokeRequired", False) and callable(begin_invoke):
        try:
            try:
                from System import Action
            except ImportError:
                begin_invoke(action)
            else:
                begin_invoke(Action(action))
            return True
        except Exception:
            logger.debug("WinForms BeginInvoke failed", exc_info=True)
            return False
    action()
    return True


def _win32_cursor_pos() -> tuple[int, int] | None:
    if not is_windows():
        return None
    from ctypes.wintypes import POINT

    point = POINT()
    if _win32_user32().GetCursorPos(ctypes.byref(point)):
        return point.x, point.y
    return None


def _win32_primary_button_down() -> bool:
    if not is_windows():
        return False
    user32 = _win32_user32()
    button = 0x02 if user32.GetSystemMetrics(23) else 0x01
    return bool(user32.GetAsyncKeyState(button) & 0x8000)


def _win32_virtual_screen_rect(scale: float) -> tuple[int, int, int, int] | None:
    if not is_windows():
        return None
    metrics = _win32_user32().GetSystemMetrics
    x, y, w, h = (metrics(index) for index in (76, 77, 78, 79))
    if w > 0 and h > 0:
        return round(x / scale), round(y / scale), round((x + w) / scale), round((y + h) / scale)
    return None


class _Win32MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("rcMonitor", ctypes.c_long * 4),
        ("rcWork", ctypes.c_long * 4),
        ("dwFlags", ctypes.c_uint),
    ]


def _win32_monitor_rect_for_point(px: int, py: int, scale: float) -> tuple[int, int, int, int] | None:
    if not is_windows() or is_macos():
        return None
    try:
        from ctypes.wintypes import POINT

        user32 = _win32_user32()
        hmon = user32.MonitorFromPoint(POINT(int(px), int(py)), 2)
        if not isinstance(hmon, int) or not hmon:
            return None
        info = _Win32MonitorInfo()
        info.cbSize = ctypes.sizeof(_Win32MonitorInfo)
        if not user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(info)):
            return None
        left, top, right, bottom = info.rcMonitor
        if right > left and bottom > top:
            return round(left / scale), round(top / scale), round(right / scale), round(bottom / scale)
    except Exception:
        pass
    return None


def _win32_primary_screen_size(scale: float) -> tuple[int, int] | None:
    if not is_windows():
        return None
    metrics = _win32_user32().GetSystemMetrics
    w, h = metrics(0), metrics(1)
    if w > 0 and h > 0:
        return round(w / scale), round(h / scale)
    return None


class DesktopShellController:
    _cocoa_tray_target_class: Any = None

    def __init__(self, webview: Any, config_manager: ConfigManager | None = None) -> None:
        self.main_window: Any = None
        self.companion_window: Any = None
        self.main_api = MainWindowJsApi(self)
        self.companion_api = CompanionWindowJsApi(self)
        self._webview = webview
        self._config = config_manager if config_manager is not None else ConfigManager()
        self._lock = threading.RLock()
        self._main_hidden = False
        self._companion_visible = False
        self._quitting = False
        self._expanded_mode = "collapsed"
        self._anchor_side: Literal["left", "right"] = "right"
        self._anchor_vertical: Literal["bottom", "top"] = "bottom"
        self._work_top: int = 0
        self._drag_origin: tuple[int, int] | None = None
        self._native_drag_token: int = 0
        self._bounds = [1200, 620, *companion_dimensions("pet")]
        self._screen_size = (1440, 900)
        self._companion_layout = ("pet", "md")
        self._hit_rects: list[tuple[float, float, float, float]] = []
        self._hit_region_specs: list[tuple[float, float, float, float, float, float]] = []
        self._tray_icon: Any = None
        self._tray_menu: Any = None
        self._tray_toggle: Any = None
        self._tray_target: Any = None
        self._click_timer: Any = None
        self._click_window: Any = None
        self._click_webview: Any = None
        self._hover_state: tuple[float, float] | None = None
        self._outside_monitor: Any = None

    def create_windows(self, base_url: str) -> tuple[Any, Any]:
        settings = self._config.load()
        try:
            screens = getattr(self._webview, "screens", None)
            if screens:
                self._screen_size = int(screens[0].width), int(screens[0].height)
        except Exception:
            logger.debug("Could not read desktop screen size", exc_info=True)
        self._work_top = self._read_macos_work_top()
        sw, sh = self._screen_size
        w, h = companion_dimensions(settings.companion_mode, settings.pet_size)
        self._companion_layout = (settings.companion_mode, settings.pet_size)
        x, y = max(16, sw - w - 28), max(24, sh - h - 76)
        self._bounds = [x, y, w, h]
        self.main_window = self._webview.create_window(
            "SanityCheck", base_url, width=1380, height=880, min_size=(1024, 680), js_api=self.main_api,
        )
        self.companion_window = self._webview.create_window(
            "SanityCheck Companion", f"{base_url}/companion", width=w, height=h, x=x, y=y,
            min_size=(120, 64), resizable=False, hidden=True, frameless=True, easy_drag=False, shadow=False,
            on_top=settings.companion_on_top, transparent=not is_windows(), background_color="#000000",
            js_api=self.companion_api,
        )
        if (events := getattr(self.main_window, "events", None)) is not None:
            events.closing += self.on_main_closing
            if (is_windows() or is_macos()) and hasattr(events, "shown"):
                events.shown += self._refresh_tray
        if (events := getattr(self.companion_window, "events", None)) is not None:
            events.closing += self.on_companion_closing
            if getattr(getattr(self._webview, "guilib", None), "renderer", None) == "gtkwebkit2":
                events.before_show += self._prepare_gtk_companion
            elif is_windows():
                if hasattr(events, "before_show"):
                    events.before_show += self._before_show_win32_companion
                if hasattr(events, "shown"):
                    events.shown += self._prepare_win32_companion
        return self.main_window, self.companion_window

    def _before_show_win32_companion(self) -> None:
        if not is_windows() or self.companion_window is None:
            return
        native = getattr(self.companion_window, "native", None)
        if native is None:
            return
        try:
            want_taskbar = not self._config.load().companion_hide_taskbar
            if hasattr(native, "ShowInTaskbar") and getattr(native, "ShowInTaskbar", None) != want_taskbar:
                native.ShowInTaskbar = want_taskbar
        except Exception:
            logger.debug("Could not configure WinForms companion taskbar visibility before show", exc_info=True)

    def _win32_hit_region_snapshot(self) -> tuple[list[tuple[float, float, float, float, float, float]], tuple[int, int]]:
        with self._lock:
            return list(self._hit_region_specs), (self._bounds[2], self._bounds[3])

    def _prepare_win32_companion_on_ui(
        self, native: Any, want_taskbar: bool, *,
        specs: list[tuple[float, float, float, float, float, float]] | None = None,
        bounds_size: tuple[int, int] | None = None,
    ) -> None:
        try:
            if hasattr(native, "ShowInTaskbar") and getattr(native, "ShowInTaskbar", None) != want_taskbar:
                native.ShowInTaskbar = want_taskbar
        except Exception:
            logger.debug("Could not update WinForms companion taskbar visibility", exc_info=True)
        hwnd = _win32_hwnd(native)
        if hwnd is None:
            return
        try:
            import System.Windows.Forms as WinForms
            from System.Drawing import Color

            native.FormBorderStyle = getattr(WinForms.FormBorderStyle, "None")
            native.BackColor = Color.Black
            browser = getattr(native, "browser", None)
            webview = getattr(browser, "webview", None)
            if webview is not None:
                webview.DefaultBackgroundColor = Color.Transparent
                controller = self._win32_webview_controller(webview)
                if hasattr(controller, "DefaultBackgroundColor"):
                    controller.DefaultBackgroundColor = Color.Transparent
        except Exception:
            logger.debug("Could not configure WinForms surface colors", exc_info=True)
        try:
            dwmapi = _win32_dwmapi()
            no_round = ctypes.c_uint(1)
            no_border = ctypes.c_uint(0xFFFFFFFE)
            dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(no_round), ctypes.sizeof(no_round))
            dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(no_border), ctypes.sizeof(no_border))
            margins = _Win32Margins(-1, -1, -1, -1)
            dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
        except Exception:
            logger.debug("Could not extend DWM frame into companion window", exc_info=True)
        self._sync_win32_hit_region_on_ui(native, specs=specs, bounds_size=bounds_size)
        _safe_call(native, "Invalidate")
        _safe_call(getattr(getattr(native, "browser", None), "webview", None), "Invalidate")

    def _prepare_win32_companion(self, settings: AppSettings | None = None) -> None:
        if not is_windows() or self.companion_window is None:
            return
        native = getattr(self.companion_window, "native", None)
        if _win32_hwnd(native) is None:
            return
        want_taskbar = not (settings if settings is not None else self._config.load()).companion_hide_taskbar
        specs, bounds_size = self._win32_hit_region_snapshot()
        _on_win32_main(
            native,
            lambda: self._prepare_win32_companion_on_ui(native, want_taskbar, specs=specs, bounds_size=bounds_size),
        )

    @staticmethod
    def _win32_webview_controller(webview: Any) -> Any:
        if not is_windows() or webview is None:
            return None
        try:
            core = getattr(webview, "CoreWebView2", None)
            for source in (webview, core):
                for name in ("CoreWebView2Controller", "Controller"):
                    if (controller := getattr(source, name, None)) is not None:
                        return controller
                if callable(getattr(source, "NotifyParentWindowPositionChanged", None)):
                    return source
            if callable(getattr(webview, "GetType", None)):
                from System.Reflection import BindingFlags

                flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic
                prop = webview.GetType().GetProperty("CoreWebView2Controller", flags)
                if prop is not None:
                    return prop.GetValue(webview)
                field = webview.GetType().GetField("_coreWebView2Controller", flags)
                if field is not None:
                    return field.GetValue(webview)
        except Exception:
            logger.debug("Could not access WebView2 controller", exc_info=True)
        return None

    def _notify_win32_position_changed_on_ui(self, native: Any) -> None:
        if not is_windows():
            return
        try:
            webview = getattr(getattr(native, "browser", None), "webview", None)
            _safe_call(self._win32_webview_controller(webview), "NotifyParentWindowPositionChanged")
        except Exception:
            logger.debug("Could not notify WebView2 of companion movement", exc_info=True)

    def _notify_win32_position_changed(self, native: Any) -> None:
        if not is_windows():
            return
        _on_win32_main(native, lambda: self._notify_win32_position_changed_on_ui(native))

    def _apply_win32_hit_region_on_ui(
        self, native: Any, rects: list[tuple[float, float, float, float, float, float]],
        scale: float, max_w: int, max_h: int,
    ) -> None:
        hwnd = _win32_hwnd(native)
        if hwnd is None:
            return
        gdi32 = _win32_gdi32()
        user32 = _win32_user32()
        if not rects:
            try:
                user32.SetWindowRgn(hwnd, ctypes.c_void_p(0), True)
            except Exception:
                logger.debug("Could not clear Win32 hit region", exc_info=True)
            return
        combined = None
        try:
            for x, y, w, h, radius, pad in rects:
                left = max(0, round((x - pad) * scale))
                top = max(0, round((y - pad) * scale))
                right = min(max_w, round((x + w + pad) * scale))
                bottom = min(max_h, round((y + h + pad) * scale))
                if right <= left or bottom <= top:
                    continue
                if radius > 0 and hasattr(gdi32, "CreateRoundRectRgn"):
                    diam = max(2, round(radius * 2 * scale))
                    part = gdi32.CreateRoundRectRgn(left, top, right, bottom, diam, diam)
                else:
                    part = gdi32.CreateRectRgn(left, top, right, bottom)
                if not part:
                    continue
                if combined is None:
                    combined = part
                else:
                    gdi32.CombineRgn(combined, combined, part, 2)
                    gdi32.DeleteObject(part)
            if combined is not None:
                if not user32.SetWindowRgn(hwnd, combined, True):
                    gdi32.DeleteObject(combined)
        except Exception:
            if combined is not None:
                try:
                    gdi32.DeleteObject(combined)
                except Exception:
                    pass
            logger.debug("Could not update Win32 hit region", exc_info=True)

    def _sync_win32_hit_region_on_ui(
        self, native: Any, *,
        specs: list[tuple[float, float, float, float, float, float]] | None = None,
        bounds_size: tuple[int, int] | None = None,
        clear: bool = False,
    ) -> None:
        hwnd = _win32_hwnd(native)
        if hwnd is None:
            return
        if clear:
            self._apply_win32_hit_region_on_ui(native, [], 1.0, 1, 1)
            return
        # Never acquire self._lock on the WinForms UI thread (avoids AB-BA deadlock with Control.Invoke).
        resolved_specs = list(self._hit_region_specs) if specs is None else specs
        resolved_bounds = (self._bounds[2], self._bounds[3]) if bounds_size is None else bounds_size
        scale = self._win32_window_scale(native, hwnd)
        client_size = getattr(native, "ClientSize", None)
        max_w, max_h = (max(1, round(value * scale)) for value in resolved_bounds)
        for size in (native, client_size):
            width, height = getattr(size, "Width", None), getattr(size, "Height", None)
            if type(width) is int and width > 0:
                max_w = width
            if type(height) is int and height > 0:
                max_h = height
        self._apply_win32_hit_region_on_ui(native, resolved_specs, scale, max_w, max_h)

    def _sync_win32_hit_region(self, *, clear: bool = False) -> None:
        if not is_windows() or self.companion_window is None:
            return
        native = getattr(self.companion_window, "native", None)
        if _win32_hwnd(native) is None:
            return
        specs, bounds_size = ([], (1, 1)) if clear else self._win32_hit_region_snapshot()
        _on_win32_main(
            native,
            lambda: self._sync_win32_hit_region_on_ui(native, specs=specs, bounds_size=bounds_size, clear=clear),
        )

    def _prepare_gtk_companion(self) -> None:
        # GTK fixes a non-resizable window's initial size as its minimum.
        window = self.companion_window.native
        window.set_size_request(*self.companion_window.min_size)
        window.set_default_size(*self._bounds[2:])
        # GTK's child-window startup calls show_all even when hidden=True.
        window.set_no_show_all(True)
        for child in window.get_children():
            child.show_all()

    def _show_native_companion(self) -> None:
        if getattr(getattr(self._webview, "guilib", None), "renderer", None) == "gtkwebkit2":
            # before_show suppresses the startup show_all, but GTK must still realize the webview.
            from gi.repository import GLib

            window = self.companion_window
            if not window.events.shown.wait(5):
                raise RuntimeError("Companion GTK window did not initialize")

            def show() -> None:
                window.native.set_no_show_all(False)
                window.native.show_all()

            GLib.idle_add(show)
        else:
            self.companion_window.show()

    def _on_native_close(self, action: Any, *args: Any) -> None:
        if getattr(self._webview, "guilib", None) is not None:
            # Native closing callbacks can run on the GUI thread. A child may still be initializing,
            # and window calls that wait for the GUI thread cannot be made from that callback.
            threading.Thread(target=action, args=args, daemon=True, name="SanityCheck window transition").start()
        else:
            action(*args)

    def on_main_closing(self) -> bool:
        # An explicit quit can invoke this callback while a backend is closing the other window.
        if self._quitting:
            return True
        settings = self._config.load()
        cmd_q = _is_macos_cmd_q()
        if self._main_hidden or settings.companion_mode == "off" or cmd_q:
            self._quitting = True
            self._stop_macos_click_through()
            self._dispose_tray()
            self._on_native_close(_safe_call, self.companion_window, "destroy")
            return True
        self._on_native_close(self.show_companion, True)
        return False

    def on_companion_closing(self) -> bool:
        if not self._quitting:
            self._quitting = True
            self._stop_macos_click_through()
            self._dispose_tray()
            self._on_native_close(_safe_call, self.main_window, "destroy")
        return True

    def _apply_on_top(self, settings: AppSettings, *, showing: bool = False) -> None:
        window = self.companion_window
        renderer = getattr(getattr(self._webview, "guilib", None), "renderer", "")
        # pywebview's Qt set_on_top calls show(). Apply a deferred change when the companion opens.
        if window is None or (renderer.startswith("qt") and not (self._companion_visible or showing)):
            return
        try:
            if window.on_top != settings.companion_on_top:
                window.on_top = settings.companion_on_top
        except Exception:
            logger.debug("Could not update companion window level", exc_info=True)

    def _notify_companion_shown(self) -> None:
        _safe_call(
            self.companion_window, "evaluate_js",
            'window.dispatchEvent(new CustomEvent("sanity:companion-shown"))',
        )

    def log_companion_event(self, event: str, detail: Any = None) -> None:
        try:
            logger.info("Companion %s: %s", event, detail)
        except Exception:
            pass

    def show_companion(self, hide_main: bool = True) -> dict[str, Any]:
        with self._lock:
            self._work_top = self._read_macos_work_top()
            settings = self._config.load()
            if self._quitting or self.companion_window is None:
                return {"ok": False, "reason": "companion_unavailable", **self.status()}
            if settings.companion_mode == "off":
                return {"ok": False, "reason": "companion_disabled", **self.status()}
            if not self._companion_visible:
                self._expanded_mode = "collapsed"
            was_visible = self._companion_visible
            self._companion_visible = True
            main_window = self.main_window if hide_main else None
        self._apply_on_top(settings, showing=True)
        self._start_macos_click_through()
        try:
            self._show_native_companion()
        except Exception:
            with self._lock:
                self._companion_visible = was_visible
            if not was_visible:
                self._stop_macos_click_through()
            raise
        if main_window is not None:
            main_window.hide()
            with self._lock:
                self._main_hidden = True
        self._sync_bar_visibility(settings)
        self._refresh_tray(settings)
        self.log_companion_event("shown", {"mode": settings.companion_mode})
        self._on_native_close(self._notify_companion_shown)
        return {"ok": True, **self.status()}

    def hide_companion(self) -> dict[str, Any]:
        with self._lock:
            if self._quitting or self.companion_window is None:
                return {"ok": False, **self.status()}
            companion_window = self.companion_window
            self._companion_visible = False
            self._expanded_mode = "collapsed"
            self._native_drag_token += 1
            self._drag_origin = None
        self._stop_macos_click_through()
        companion_window.hide()
        self._refresh_tray()
        self._sync_bar_visibility()
        self.log_companion_event("hidden")
        self._on_native_close(self._notify_companion_hidden)
        if self._main_hidden and self._tray_icon is None:
            result = self.open_main_window(hide_companion=False)
            return {**result, "fallback_main": True, "tray_available": False}
        return {"ok": True, "tray_available": self._tray_icon is not None, **self.status()}

    def open_main_window(self, hide_companion: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._quitting or self.main_window is None:
                return {"ok": False, **self.status()}
            main_window = self.main_window
            companion_window = self.companion_window if hide_companion else None
            if hide_companion:
                self._native_drag_token += 1
                if companion_window is not None:
                    self._companion_visible = False
                    self._expanded_mode = "collapsed"
                    self._drag_origin = None
        if is_macos():
            self._sync_macos_dock_visibility(hide_dock=False, activate_main=False)
        main_window.show()
        if is_macos() and getattr(self._webview, "guilib", None) is not None:
            try:
                from PyObjCTools import AppHelper

                AppHelper.callAfter(_safe_call, main_window, "restore")
            except Exception:
                logger.debug("Could not restore Cocoa window", exc_info=True)
        else:
            _safe_call(main_window, "restore")
        with self._lock:
            self._main_hidden = False
        if companion_window is not None:
            self._stop_macos_click_through()
            companion_window.hide()
        if is_macos():
            self._sync_macos_dock_visibility(hide_dock=False, activate_main=True)
        self._refresh_tray()
        if hide_companion:
            self._on_native_close(self._notify_companion_hidden)
        self.log_companion_event("main_opened", {"companion_hidden": hide_companion})
        return {"ok": True, **self.status()}

    def _notify_companion_hidden(self) -> None:
        if not self._companion_visible:
            _safe_call(
                self.companion_window, "evaluate_js",
                'window.dispatchEvent(new CustomEvent("sanity:companion-hidden"))',
            )

    def _tray_toggle_companion(self) -> None:
        if self._companion_visible:
            self.hide_companion()
        else:
            self.show_companion(hide_main=not self._main_hidden)

    def _refresh_tray(self, settings: AppSettings | None = None) -> None:
        if self._quitting or not (is_windows() or is_macos()):
            return
        mode = (settings if settings is not None else self._config.load()).companion_mode
        if is_windows():
            native = getattr(self.main_window, "native", None)
            if _win32_hwnd(native) is None:
                native = getattr(self.companion_window, "native", None)
            if _win32_hwnd(native) is not None:
                _on_win32_main(native, lambda: self._update_win32_tray(mode))
        elif is_macos():
            self._on_cocoa_main(lambda: self._update_cocoa_tray(mode))

    def _tray_toggle_label(self, mode: str) -> str:
        action = "隐藏" if self._companion_visible else "显示"
        return action + ("悬浮窗" if mode == "floating" else "桌宠")

    def _update_win32_tray(self, mode: str) -> None:
        if not is_windows() or self._quitting:
            return
        try:
            import System.Windows.Forms as WinForms
            from System.Drawing import SystemIcons

            if self._tray_icon is None:
                last_click = -math.inf

                def activate(_sender: Any, event: Any) -> None:
                    nonlocal last_click
                    now = time.monotonic()
                    if event.Button != WinForms.MouseButtons.Left:
                        return
                    if (now - last_click) * 1000 <= WinForms.SystemInformation.DoubleClickTime:
                        return
                    last_click = now
                    if self._companion_visible:
                        self._on_native_close(self.open_main_window)
                    elif self._config.load().companion_mode == "off":
                        self._on_native_close(self.open_main_window, False)
                    else:
                        self._on_native_close(self.show_companion, not self._main_hidden)

                self._tray_menu = WinForms.ContextMenuStrip()
                self._tray_toggle = self._tray_menu.Items.Add(self._tray_toggle_label(mode))
                self._tray_toggle.Click += lambda *_: self._on_native_close(self._tray_toggle_companion)
                main_item = self._tray_menu.Items.Add("打开主面板")
                main_item.Click += lambda *_: self._on_native_close(self.open_main_window)
                self._tray_menu.Items.Add(WinForms.ToolStripSeparator())
                quit_item = self._tray_menu.Items.Add("退出 SanityCheck")
                quit_item.Click += lambda *_: self._on_native_close(self.quit_app)
                self._tray_icon = WinForms.NotifyIcon()
                app_icon = getattr(getattr(self.main_window, "native", None), "Icon", None)
                self._tray_icon.Icon = app_icon if app_icon is not None else SystemIcons.Application
                self._tray_icon.Text = "SanityCheck"
                self._tray_icon.ContextMenuStrip = self._tray_menu
                self._tray_icon.MouseClick += activate
                self._tray_icon.MouseDoubleClick += activate
            self._tray_toggle.Text = self._tray_toggle_label(mode)
            self._tray_toggle.Enabled = mode != "off"
            self._tray_icon.Visible = True
        except Exception:
            logger.debug("Could not update WinForms tray icon", exc_info=True)
            self._dispose_tray()

    def _update_cocoa_tray(self, mode: str) -> None:
        if not is_macos() or self._quitting:
            return
        try:
            import AppKit
            import objc
            from Foundation import NSObject

            if self._tray_icon is None:
                if DesktopShellController._cocoa_tray_target_class is None:
                    class SanityCheckTrayTarget(NSObject):
                        @objc.IBAction
                        def toggleCompanion_(self, _sender: Any) -> None:
                            self.controller._on_native_close(self.controller._tray_toggle_companion)

                        @objc.IBAction
                        def openMain_(self, _sender: Any) -> None:
                            self.controller._on_native_close(self.controller.open_main_window)

                        @objc.IBAction
                        def quitApp_(self, _sender: Any) -> None:
                            self.controller._on_native_close(self.controller.quit_app)

                    DesktopShellController._cocoa_tray_target_class = SanityCheckTrayTarget
                self._tray_target = DesktopShellController._cocoa_tray_target_class.alloc().init()
                self._tray_target.controller = self
                self._tray_menu = AppKit.NSMenu.alloc().initWithTitle_("SanityCheck")
                self._tray_menu.setAutoenablesItems_(False)
                self._tray_toggle = self._tray_menu.addItemWithTitle_action_keyEquivalent_(
                    self._tray_toggle_label(mode), "toggleCompanion:", "",
                )
                self._tray_toggle.setTarget_(self._tray_target)
                main_item = self._tray_menu.addItemWithTitle_action_keyEquivalent_("打开主面板", "openMain:", "")
                main_item.setTarget_(self._tray_target)
                self._tray_menu.addItem_(AppKit.NSMenuItem.separatorItem())
                quit_item = self._tray_menu.addItemWithTitle_action_keyEquivalent_("退出 SanityCheck", "quitApp:", "")
                quit_item.setTarget_(self._tray_target)
                self._tray_icon = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
                self._tray_icon.button().setTitle_("SC")
                self._tray_icon.button().setToolTip_("SanityCheck")
                self._tray_icon.setMenu_(self._tray_menu)
            self._tray_toggle.setTitle_(self._tray_toggle_label(mode))
            self._tray_toggle.setEnabled_(mode != "off")
        except Exception:
            logger.debug("Could not update Cocoa status item", exc_info=True)
            self._dispose_tray()

    def _dispose_tray(self) -> None:
        if is_windows():
            native = getattr(self.main_window, "native", None)

            def dispose() -> None:
                icon, menu = self._tray_icon, self._tray_menu
                self._tray_icon = self._tray_menu = self._tray_toggle = None
                if icon is not None:
                    try:
                        icon.Visible = False
                    except Exception:
                        logger.debug("Could not hide WinForms tray icon", exc_info=True)
                    finally:
                        _safe_call(icon, "Dispose")
                _safe_call(menu, "Dispose")

            if native is not None:
                _on_win32_main(native, dispose)
        elif is_macos():
            def dispose() -> None:
                import AppKit

                if self._tray_icon is not None:
                    AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(self._tray_icon)
                self._tray_icon = self._tray_menu = self._tray_toggle = self._tray_target = None

            self._on_cocoa_main(dispose)

    def _sync_macos_dock_visibility(self, *, hide_dock: bool, activate_main: bool = False) -> None:
        if not is_macos():
            return

        def apply() -> None:
            if self._quitting:
                return
            try:
                import AppKit
                from webview.platforms.cocoa import BrowserView

                app = AppKit.NSApplication.sharedApplication()
                if app is None:
                    app = getattr(AppKit, "NSApp", None)
                if app is None:
                    return
                policy = (
                    getattr(AppKit, "NSApplicationActivationPolicyAccessory", 1)
                    if hide_dock
                    else getattr(AppKit, "NSApplicationActivationPolicyRegular", 0)
                )
                getter = getattr(app, "activationPolicy", None)
                current = getter() if callable(getter) else None
                if current != policy:
                    _safe_call(app, "setActivationPolicy_", policy)
                if hide_dock and self._companion_visible and self.companion_window is not None:
                    uid = getattr(self.companion_window, "uid", None)
                    browser = BrowserView.instances.get(uid) if uid is not None else None
                    window = getattr(self.companion_window, "native", None) or (browser.window if browser else None)
                    if window is not None:
                        _safe_call(window, "setHidesOnDeactivate_", False)
                        _safe_call(window, "orderFrontRegardless")
                elif not hide_dock and activate_main:
                    _safe_call(app, "activateIgnoringOtherApps_", True)
                    if self.main_window is not None:
                        uid = getattr(self.main_window, "uid", None)
                        browser = BrowserView.instances.get(uid) if uid is not None else None
                        window = getattr(self.main_window, "native", None) or (browser.window if browser else None)
                        if window is not None:
                            _safe_call(window, "makeKeyAndOrderFront_", None)
            except Exception:
                logger.debug("Could not update macOS Dock visibility", exc_info=True)

        self._on_cocoa_main(apply)

    def _sync_bar_visibility(self, settings: AppSettings | None = None, *, activate_main: bool = False) -> None:
        current = settings if settings is not None else self._config.load()
        if is_macos():
            with self._lock:
                hide_dock = bool(
                    current.companion_hide_taskbar
                    and self._main_hidden
                    and not self._quitting
                    and (self._companion_visible or self._tray_icon is not None)
                )
            self._sync_macos_dock_visibility(hide_dock=hide_dock, activate_main=activate_main)
        elif is_windows():
            self._prepare_win32_companion(current)

    def _on_cocoa_main(self, action: Any) -> None:
        if not is_macos() or getattr(getattr(self._webview, "guilib", None), "renderer", None) != "wkwebview":
            return
        try:
            from PyObjCTools import AppHelper

            if threading.current_thread() is threading.main_thread():
                action()
            else:
                AppHelper.callAfter(action)
        except Exception:
            logger.debug("Could not dispatch Cocoa companion update", exc_info=True)

    def _start_macos_click_through(self) -> None:
        def start() -> None:
            if self._click_timer is not None or not self._companion_visible or self._quitting:
                return
            try:
                import AppKit
                from Foundation import NSRunLoop, NSRunLoopCommonModes, NSTimer
                from webview.platforms.cocoa import BrowserView

                browser = BrowserView.instances.get(self.companion_window.uid)
                if browser is None:
                    return
                window = getattr(self.companion_window, "native", None) or browser.window
                _safe_call(window, "setStyleMask_", getattr(AppKit, "NSWindowStyleMaskBorderless", 0))
                _safe_call(window, "setAnimationBehavior_", getattr(AppKit, "NSWindowAnimationBehaviorNone", 2))
                _safe_call(window, "setHidesOnDeactivate_", False)
                window.setOpaque_(False)
                window.setHasShadow_(False)
                _safe_call(window, "setAcceptsMouseMovedEvents_", True)
                window.setBackgroundColor_(AppKit.NSColor.clearColor())
                for key, value in (("drawsBackground", False), ("drawsTransparentBackground", True)):
                    _safe_call(browser.webview, "setValue_forKey_", value, key)
                self._click_window = window
                timer = NSTimer.timerWithTimeInterval_repeats_block_(1 / 30, True, self._sync_macos_click_through)
                NSRunLoop.mainRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)
                self._click_timer = timer
                self._click_webview = browser.webview
                self._hover_state = None
                self._sync_macos_click_through()
                self._outside_monitor = AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
                    AppKit.NSEventMaskLeftMouseDown | AppKit.NSEventMaskRightMouseDown, self._on_macos_global_click,
                )
            except Exception:
                logger.debug("Could not start Cocoa companion click-through", exc_info=True)

        self._on_cocoa_main(start)

    def _on_macos_global_click(self, _event: Any = None) -> None:
        if not is_macos() or not self._lock.acquire(blocking=False):
            return
        try:
            visible = self._companion_visible and not self._quitting
            expanded = self._expanded_mode != "collapsed"
            rects = list(self._hit_rects)
        finally:
            self._lock.release()
        window = self._click_window
        if not visible or not expanded or window is None:
            return
        try:
            from AppKit import NSEvent

            point, frame = NSEvent.mouseLocation(), window.frame()
            lx = point.x - frame.origin.x
            ly = frame.origin.y + frame.size.height - point.y
            if not any(x - 6 <= lx <= x + w + 6 and y - 6 <= ly <= y + h + 6 for x, y, w, h in rects):
                self._on_native_close(
                    _safe_call, self.companion_window, "evaluate_js",
                    'window.dispatchEvent(new CustomEvent("sanity:outside-click"))',
                )
        except Exception:
            logger.debug("Could not dispatch Cocoa companion outside click", exc_info=True)

    def _stop_macos_click_through(self) -> None:
        def stop() -> None:
            timer, self._click_timer = self._click_timer, None
            window, self._click_window = self._click_window, None
            webview, self._click_webview = self._click_webview, None
            if not self._quitting and webview is not None:
                self._dispatch_macos_hover(webview, False)
            else:
                self._hover_state = None
            monitor, self._outside_monitor = self._outside_monitor, None
            if monitor is not None:
                try:
                    from AppKit import NSEvent

                    NSEvent.removeMonitor_(monitor)
                except Exception:
                    logger.debug("Could not remove Cocoa companion outside monitor", exc_info=True)
            if timer is not None:
                _safe_call(timer, "invalidate")
            if window is not None:
                try:
                    if not window.ignoresMouseEvents():
                        window.setIgnoresMouseEvents_(True)
                except Exception:
                    logger.debug("Could not reset Cocoa companion click-through", exc_info=True)

        self._on_cocoa_main(stop)

    @staticmethod
    def _is_macos_point_occluded(appkit: Any, window: Any, point: Any) -> bool:
        try:
            my_number = window.windowNumber
            top_number = appkit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_
            ordered_numbers = appkit.NSWindow.windowNumbersWithOptions_
            if not all(callable(method) for method in (my_number, top_number, ordered_numbers)):
                return False
            my_num = my_number()
            top_num = top_number(point, 0)
            if any(not isinstance(num, int) or isinstance(num, bool) or num <= 0 for num in (my_num, top_num)):
                return False
            if top_num == my_num:
                return False
            for number in ordered_numbers(getattr(appkit, "NSWindowNumberListAllApplications", 1)):
                if number == my_num:
                    return False
                if number == top_num:
                    return True
        except Exception:
            return False
        return False

    def _dispatch_macos_hover(self, webview: Any, active: bool, lx: float = 0.0, ly: float = 0.0) -> None:
        if not active:
            if self._hover_state is None:
                return
            self._hover_state = None
            script = 'window.dispatchEvent(new CustomEvent("sanity:native-hover",{detail:{active:false}}))'
        else:
            if self._hover_state is not None:
                last_x, last_y = self._hover_state
                if abs(lx - last_x) < 0.75 and abs(ly - last_y) < 0.75:
                    return
            self._hover_state = (lx, ly)
            script = f'window.dispatchEvent(new CustomEvent("sanity:native-hover",{{detail:{{active:true,x:{lx:.1f},y:{ly:.1f}}}}}))'
        try:
            eval_fn = getattr(webview, "evaluateJavaScript_completionHandler_", None)
            if callable(eval_fn):
                eval_fn(script, None)
        except Exception:
            logger.debug("Could not dispatch Cocoa companion hover", exc_info=True)

    def _sync_macos_click_through(self, _timer: Any = None) -> None:
        window = self._click_window
        webview = self._click_webview
        if not is_macos() or window is None:
            return
        # Calls from pywebview's bridge can be waiting for the GUI thread while holding this lock.
        if not self._lock.acquire(blocking=False):
            return
        try:
            visible = self._companion_visible and not self._quitting
            rects = self._hit_rects
        finally:
            self._lock.release()
        try:
            import AppKit

            NSEvent = AppKit.NSEvent
            ignores = True
            p = None
            lx = ly = 0.0
            if visible:
                if NSEvent.pressedMouseButtons():
                    return
                p, frame = NSEvent.mouseLocation(), window.frame()
                lx = p.x - frame.origin.x
                ly = frame.origin.y + frame.size.height - p.y
                if 0 <= lx < frame.size.width and 0 <= ly < frame.size.height:
                    ignores = not any(
                        x - 6 <= lx <= x + w + 6 and y - 6 <= ly <= y + h + 6
                        for x, y, w, h, *_ in rects
                    )
            if bool(window.ignoresMouseEvents()) != ignores:
                window.setIgnoresMouseEvents_(ignores)
            hover_active = visible and not ignores and not self._is_macos_point_occluded(AppKit, window, p)
            self._dispatch_macos_hover(webview, hover_active, lx, ly)
        except Exception:
            logger.debug("Could not update Cocoa companion click-through", exc_info=True)

    def set_hit_rects(self, rects: list[list[float]] | None) -> dict[str, Any]:
        valid_rects: list[tuple[float, float, float, float]] = []
        valid_specs: list[tuple[float, float, float, float, float, float]] = []
        if isinstance(rects, list):
            for rect in rects:
                if not isinstance(rect, (list, tuple)) or len(rect) not in (4, 5, 6):
                    continue
                if not all(type(value) in (int, float) for value in rect):
                    continue
                try:
                    x, y, w, h, *style = map(float, rect)
                except OverflowError:
                    continue
                radius = style[0] if style else 0.0
                pad = style[1] if len(style) == 2 else 24.0
                if all(math.isfinite(value) for value in (x, y, w, h, radius, pad)) and (
                    w > 0 and h > 0 and radius >= 0 and pad >= 0
                ):
                    valid_rects.append((x, y, w, h))
                    valid_specs.append((x, y, w, h, radius, pad))
        with self._lock:
            self._hit_rects = valid_rects
            self._hit_region_specs = valid_specs
        self._on_cocoa_main(self._sync_macos_click_through)
        self._sync_win32_hit_region()
        return {"ok": True, "count": len(valid_rects)}

    def _window_scale(self) -> float:
        # EdgeChromium reports WinForms bounds in physical pixels, but move() takes logical coordinates.
        native = getattr(self.companion_window, "native", None)
        scale = getattr(native, "scale_factor", 1)
        return scale if isinstance(scale, (int, float)) and scale > 0 else 1

    def _win32_window_scale(self, native: Any, hwnd: Any) -> float:
        if is_windows():
            try:
                get_dpi = getattr(_win32_user32(), "GetDpiForWindow", None)
                if callable(get_dpi) and (dpi := get_dpi(hwnd)) >= 96:
                    return dpi / 96.0
            except Exception:
                logger.debug("Could not read Win32 companion DPI", exc_info=True)
        return self._window_scale()

    def _move_companion_window(self, nx: int, ny: int) -> None:
        if is_windows():
            native = getattr(self.companion_window, "native", None)
            hwnd = _win32_hwnd(native)
            if hwnd is not None:
                scale = self._win32_window_scale(native, hwnd)
                px, py = round(nx * scale), round(ny * scale)

                def move() -> None:
                    try:
                        _win32_user32().SetWindowPos(
                            hwnd, ctypes.c_void_p(0), int(px), int(py), 0, 0, 0x0001 | 0x0004 | 0x0010,
                        )
                    except Exception:
                        logger.debug("Win32 SetWindowPos failed", exc_info=True)
                    self._notify_win32_position_changed_on_ui(native)

                _on_win32_main(native, move)
                return
        self.companion_window.move(nx, ny)

    def _live_bounds(self, scale: float) -> list[int]:
        bounds = self._bounds.copy()
        events = getattr(self.companion_window, "events", None)
        shown = getattr(events, "shown", None)
        if shown is not None and not shown.is_set():
            return bounds
        for index, name in enumerate(("x", "y", "width", "height")):
            value = getattr(self.companion_window, name, None)
            if isinstance(value, (int, float)) and math.isfinite(value):
                bounds[index] = round(value / scale)
        return bounds

    def _read_macos_work_top(self) -> int:
        if not is_macos() or getattr(getattr(self._webview, "guilib", None), "renderer", None) != "wkwebview":
            return 0
        try:
            import AppKit

            screen = AppKit.NSScreen.screens()[0]
            sf, vf = screen.frame(), screen.visibleFrame()
            return max(0, round(sf.size.height - (vf.origin.y + vf.size.height)))
        except Exception:
            logger.debug("Could not read macOS work area", exc_info=True)
            return 0

    def _desktop_bounds(self, scale: float) -> tuple[int, int, int, int]:
        if is_windows() and getattr(getattr(self.companion_window, "native", None), "Handle", None) is not None:
            primary_size = _win32_primary_screen_size(scale)
            if primary_size is not None:
                self._screen_size = primary_size
            virtual_bounds = _win32_virtual_screen_rect(scale)
            if virtual_bounds is not None:
                return virtual_bounds
        try:
            screens = getattr(self._webview, "screens", None)
            if screens:
                rects = []
                for screen in screens:
                    x, y = getattr(screen, "x", 0), getattr(screen, "y", 0)
                    rects.append((x, y, x + screen.width, y + screen.height))
                left, top, right, bottom = zip(*rects)
                return (round(min(left) / scale), round(min(top) / scale),
                        round(max(right) / scale), round(max(bottom) / scale))
        except Exception:
            logger.debug("Could not read desktop bounds", exc_info=True)
        return (0, 0, *self._screen_size)

    def _clamp_position(
        self, x: int, y: int, w: int, h: int, bounds: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int]:
        left, top, right, bottom = bounds or (0, 0, *self._screen_size)
        work_top = self._work_top if top == 0 else top
        return max(left + 8, min(x, right - w - 8)), max(top + 8, work_top, min(y, bottom - h - 8))

    def _drag_clamp_position(
        self, x: int, y: int, w: int, h: int, bounds: tuple[int, int, int, int] | None = None,
    ) -> tuple[int, int]:
        if self._companion_layout[0] != "pet" or self._expanded_mode != "collapsed":
            return self._clamp_position(x, y, w, h, bounds)
        left, top, right, bottom = bounds or (0, 0, *self._screen_size)
        work_top = self._work_top if top == 0 else top
        pw, ph = companion_pet_box(self._companion_layout[1])
        ox = 0 if self._anchor_side == "left" else max(0, w - pw)
        oy = 0 if self._anchor_vertical == "top" else max(0, h - ph)
        clamped_x = max(left - ox, min(x, right - ox - pw))
        min_y, max_y = work_top - oy, bottom - oy - ph
        if is_windows() and bounds is not None and _win32_hwnd(getattr(self.companion_window, "native", None)) is not None:
            scale = self._window_scale()
            mon = _win32_monitor_rect_for_point(
                round((clamped_x + ox + pw / 2) * scale),
                round((y + oy + ph / 2) * scale),
                scale,
            )
            if mon is not None:
                min_y, max_y = max(work_top, mon[1]) - oy, min(bottom, mon[3]) - oy - ph
        return clamped_x, max(min_y, min(y, max_y))

    def get_companion_bounds(self) -> dict[str, Any]:
        with self._lock:
            self._work_top = self._read_macos_work_top()
            scale = self._window_scale()
            x, y, w, h = self._live_bounds(scale)
            left, top, right, bottom = self._desktop_bounds(scale)
            sw, sh = self._screen_size
            return {
                "ok": True, "x": x, "y": y, "width": w, "height": h,
                "screen_width": sw, "screen_height": sh, "work_top": self._work_top,
                "desktop_min_x": left, "desktop_min_y": top,
                "desktop_max_x": right, "desktop_max_y": bottom,
            }

    def move_companion_to(
        self, x: float, y: float, allow_flush_edge: bool = True,
        anchor_side: Literal["left", "right"] | None = None,
        anchor_vertical: Literal["bottom", "top"] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._quitting or self.companion_window is None:
                return {"ok": False}
            if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (x, y)):
                return {"ok": False}
            if anchor_side in ("left", "right"):
                self._anchor_side = anchor_side
            if anchor_vertical in ("bottom", "top"):
                self._anchor_vertical = anchor_vertical
            scale = self._window_scale()
            live_x, live_y, w, h = self._live_bounds(scale)
            left, top, right, bottom = self._desktop_bounds(scale) if is_windows() else (0, 0, *self._screen_size)
            sw, sh = self._screen_size
            margin = 0 if allow_flush_edge else 8
            work_top = self._work_top if top == 0 else top
            nx = round(max(left + margin, min(x, right - w - margin)))
            ny = round(max(work_top + margin, min(y, bottom - h - margin)))
            if (nx, ny) != (live_x, live_y):
                self._move_companion_window(nx, ny)
            self._bounds = [nx, ny, w, h]
            edge = None
            if allow_flush_edge:
                if nx <= left + 2:
                    edge = self._anchor_side = "left"
                elif nx >= right - w - 2:
                    edge = self._anchor_side = "right"
                elif ny <= work_top + 2:
                    edge = self._anchor_vertical = "top"
                elif ny >= bottom - h - 2:
                    edge = self._anchor_vertical = "bottom"
            return {
                "ok": True, "x": nx, "y": ny, "edge": edge,
                "screen_width": sw, "screen_height": sh, "work_top": self._work_top,
            }

    def _resize(
        self, settings: AppSettings, mode: str, width: int | None, height: int | None,
        anchor_side: Literal["left", "right"] = "right",
        anchor_vertical: Literal["bottom", "top"] = "bottom",
    ) -> dict[str, Any]:
        w, h = companion_dimensions(settings.companion_mode, settings.pet_size, mode)
        w = max(120, min(int(width), 520)) if width is not None else w
        h = max(64, min(int(height), 580)) if height is not None else h
        window = self.companion_window
        native = getattr(window, "native", None)
        hwnd = _win32_hwnd(native) if is_windows() else None
        scale = self._win32_window_scale(native, hwnd) if hwnd is not None else self._window_scale()
        x, y, old_w, old_h = self._live_bounds(scale)
        anchor_x = x if anchor_side == "left" else x + old_w - w
        anchor_y = y if anchor_vertical == "top" else y + old_h - h
        bounds = self._desktop_bounds(scale) if is_windows() else (0, 0, *self._screen_size)
        nx, ny = self._clamp_position(anchor_x, anchor_y, w, h, bounds)
        if settings.companion_mode == "pet":
            left, top, right, bottom = bounds
            work_top = self._work_top if top == 0 else top
            if anchor_side == "left" and x == left:
                nx = left
            elif anchor_side == "right" and x == max(left, right - old_w):
                nx = max(left, right - w)
            if y == work_top:
                ny = work_top
            elif y == max(work_top, bottom - old_h):
                ny = max(work_top, bottom - h)
        if hwnd is not None and (w, h) != (old_w, old_h):
            self._bounds = [nx, ny, w, h]
            want_taskbar = not settings.companion_hide_taskbar
            specs = list(self._hit_region_specs)
            bounds_size = (w, h)

            def resize_win32() -> None:
                self._sync_win32_hit_region_on_ui(native, clear=True)
                try:
                    _win32_user32().SetWindowPos(
                        hwnd, ctypes.c_void_p(0), round(nx * scale), round(ny * scale),
                        round(w * scale), round(h * scale), 0x0004 | 0x0010 | 0x0020,
                    )
                except Exception:
                    logger.debug("Could not resize Win32 companion", exc_info=True)
                finally:
                    self._prepare_win32_companion_on_ui(native, want_taskbar, specs=specs, bounds_size=bounds_size)
                    self._notify_win32_position_changed_on_ui(native)

            _on_win32_main(native, resize_win32)
        elif window is not None and (w, h) != (old_w, old_h):
            fix_point = _bottom_fix_point(self._webview, anchor_side, anchor_vertical)
            try:
                inspect.signature(window.resize).bind(w, h, fix_point=fix_point)
            except (TypeError, ValueError):
                fix_point = None
            args = (round(w * scale), round(h * scale))
            if fix_point is None:
                window.resize(*args)
            else:
                window.resize(*args, fix_point=fix_point)
            renderer = getattr(getattr(self._webview, "guilib", None), "renderer", None)
            # Window managers may adjust GTK gravity independently. Use the computed position there.
            if (nx, ny) != (anchor_x, anchor_y) or (fix_point is None and anchor_vertical == "top") or (
                (nx, ny) != (x, y) and (fix_point is None or renderer == "gtkwebkit2")
            ):
                self._move_companion_window(nx, ny)
        elif window is not None and (nx, ny) != (x, y):
            self._move_companion_window(nx, ny)
        self._bounds = [nx, ny, w, h]
        self._expanded_mode = mode
        self._anchor_side = anchor_side
        self._anchor_vertical = anchor_vertical
        return {"ok": True, "mode": mode, "width": w, "height": h, "x": nx, "y": ny}

    def set_companion_expanded(
        self, mode: str = "collapsed", width: int | None = None, height: int | None = None,
        anchor_side: Literal["left", "right"] = "right",
        anchor_vertical: Literal["bottom", "top"] = "bottom",
    ) -> dict[str, Any]:
        mode = mode if mode in ("collapsed", "result", "chat") else "collapsed"
        with self._lock:
            if self._quitting:
                return {"ok": False, **self.status()}
            if width is not None or height is not None:
                return self._resize(self._config.load(), mode, width, height, anchor_side, anchor_vertical)
            self._expanded_mode, self._anchor_side = mode, anchor_side
            self._anchor_vertical = anchor_vertical
            scale = self._window_scale()
            x, y, w, h = self._live_bounds(scale)
            left, top, right, bottom = self._desktop_bounds(scale) if is_windows() else (0, 0, *self._screen_size)
            nx = min(max(left, x), max(left, right - w))
            work_top = self._work_top if top == 0 else top
            ny = max(work_top, min(y, bottom - h))
            if self.companion_window is not None and (nx, ny) != (x, y):
                self._move_companion_window(nx, ny)
            self._bounds = [nx, ny, w, h]
            return {"ok": True, "mode": mode, "width": w, "height": h, "x": nx, "y": ny}

    def begin_drag(
        self, anchor_side: Literal["left", "right"] | None = None,
        anchor_vertical: Literal["bottom", "top"] | None = None,
        defer_threshold: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if self._quitting or not self._companion_visible:
                return {"ok": False}
            if anchor_side in ("left", "right"):
                self._anchor_side = anchor_side
            if anchor_vertical in ("bottom", "top"):
                self._anchor_vertical = anchor_vertical
            scale = self._window_scale()
            self._bounds = self._live_bounds(scale)
            x, y, w, h = self._bounds
            self._drag_origin = (x, y)
            self._native_drag_token += 1
            native = getattr(self.companion_window, "native", None)
            cursor = None
            if is_windows() and getattr(native, "Handle", None) is not None and _win32_primary_button_down():
                cursor = _win32_cursor_pos()
                if cursor is not None:
                    threading.Thread(
                        target=self._run_windows_native_drag,
                        args=(self._native_drag_token, x, y, *cursor, scale, w, h, defer_threshold),
                        daemon=True,
                    ).start()
            return {"ok": True, "x": x, "y": y, "native_drag": cursor is not None}

    def _run_windows_native_drag(
        self, token: int, x: int, y: int, cx: int, cy: int, scale: float, w: int, h: int,
        defer_threshold: bool,
    ) -> None:
        started = not defer_threshold
        nx, ny = x, y
        last_dx = last_dy = max_distance = peak_speed = 0.0
        last_time = time.monotonic()
        notify_start = started
        while token == self._native_drag_token and not self._quitting:
            cursor = _win32_cursor_pos()
            down = _win32_primary_button_down()
            if cursor is not None:
                dx, dy = (cursor[0] - cx) / scale, (cursor[1] - cy) / scale
                now = time.monotonic()
                distance = math.hypot(dx, dy)
                max_distance = max(max_distance, distance)
                peak_speed = max(peak_speed, math.hypot(dx - last_dx, dy - last_dy) / max(0.008, now - last_time))
                last_dx, last_dy, last_time = dx, dy, now
                if not started and distance >= 5.0:
                    started = notify_start = True
                if started:
                    with self._lock:
                        if token != self._native_drag_token or self._quitting:
                            return
                        nx, ny = self._drag_clamp_position(x + round(dx), y + round(dy), w, h,
                                                          self._desktop_bounds(scale))
                        if [nx, ny] != self._bounds[:2]:
                            self._move_companion_window(nx, ny)
                            self._bounds[:2] = [nx, ny]
            if notify_start and token == self._native_drag_token:
                _safe_call(self.companion_window, "evaluate_js",
                           'window.dispatchEvent(new CustomEvent("sanity:native-drag-start"))')
                notify_start = False
            if not down:
                break
            time.sleep(0.01)

        with self._lock:
            if token != self._native_drag_token or self._quitting:
                return
            self._drag_origin = None
        detail = {"dragged": started}
        if started:
            detail.update(x=nx, y=ny, maxDistance=max_distance, peakSpeed=peak_speed)
        _safe_call(self.companion_window, "evaluate_js",
                   f'window.dispatchEvent(new CustomEvent("sanity:native-drag-end", {{detail: {json.dumps(detail)}}}))')

    def drag_to_offset(self, dx: float, dy: float) -> dict[str, Any]:
        with self._lock:
            if self._quitting or self._drag_origin is None or self.companion_window is None:
                return {"ok": False}
            if not all(isinstance(offset, (int, float)) and math.isfinite(offset) for offset in (dx, dy)):
                return {"ok": False}
            x, y = self._drag_origin
            bounds = None if is_macos() else self._desktop_bounds(self._window_scale())
            nx, ny = self._drag_clamp_position(x + round(dx), y + round(dy), *self._bounds[2:], bounds)
            if [nx, ny] != self._bounds[:2]:
                self._move_companion_window(nx, ny)
                self._bounds[:2] = [nx, ny]
            return {"ok": True, "x": nx, "y": ny}

    def end_drag(self) -> dict[str, Any]:
        with self._lock:
            self._native_drag_token += 1
            self._drag_origin = None
            return {"ok": True}

    def on_config_updated(self, settings: AppSettings) -> None:
        with self._lock:
            if self._quitting:
                return
            self._apply_on_top(settings)
            if self._companion_visible:
                if settings.companion_mode == "off":
                    self.open_main_window(hide_companion=True)
            layout = (settings.companion_mode, settings.pet_size)
            if settings.companion_mode != "off" and layout != self._companion_layout and self.companion_window is not None:
                self._resize(settings, self._expanded_mode, None, None, self._anchor_side, self._anchor_vertical)
                self._companion_layout = layout
        self._sync_bar_visibility(settings)
        self._refresh_tray(settings)

    def _wake_macos_app(self) -> None:
        if not is_macos():
            return
        try:
            import AppKit

            if self._quitting:
                _safe_call(AppKit.NSApp, "stop_", None)
            event = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                AppKit.NSEventTypeApplicationDefined, AppKit.NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0,
            )
            AppKit.NSApp.postEvent_atStart_(event, True)
        except Exception:
            logger.debug("Could not post Cocoa wakeup event", exc_info=True)

    def _destroy_windows(self) -> None:
        self._dispose_tray()
        _safe_call(self.companion_window, "destroy")
        _safe_call(self.main_window, "destroy")
        self._on_cocoa_main(self._wake_macos_app)

    def quit_app(self) -> dict[str, Any]:
        with self._lock:
            if self._quitting:
                return {"ok": True, "quitting": True}
            self._quitting = True
            self._native_drag_token += 1
            self._companion_visible = False
            self._stop_macos_click_through()
        self._dispose_tray()
        if getattr(self._webview, "guilib", None) is not None:
            # Hide immediately, then defer destroy briefly so any in-flight pywebview
            # js_bridge_call evaluate_js completes before WKWebView/NSApp tears down.
            _safe_call(self.companion_window, "hide")
            _safe_call(self.main_window, "hide")
            timer = threading.Timer(0.15, self._destroy_windows)
            timer.daemon = True
            timer.start()
        else:
            self._destroy_windows()
        return {"ok": True, "quitting": True}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "desktop_mode": True, "main_visible": not self._main_hidden,
                "companion_visible": self._companion_visible, "expanded_mode": self._expanded_mode,
                "platform": "windows" if is_windows() else ("macos" if is_macos() else "other"),
            }


class MainWindowJsApi:
    def __init__(self, controller: DesktopShellController) -> None:
        self._controller = controller

    def get_desktop_status(self) -> dict[str, Any]:
        return self._controller.status()

    def get_reduce_transparency(self) -> bool:
        guilib = getattr(self._controller._webview, "guilib", None)
        if not is_macos() or getattr(guilib, "renderer", None) != "wkwebview":
            return False
        try:
            from AppKit import NSWorkspace

            return bool(NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceTransparency())
        except Exception:
            return False

    def show_companion(self) -> dict[str, Any]:
        return self._controller.show_companion()

    def hide_companion(self) -> dict[str, Any]:
        return self._controller.hide_companion()

    def open_main_window(self) -> dict[str, Any]:
        return self._controller.open_main_window()

    def quit_app(self) -> dict[str, Any]:
        return self._controller.quit_app()


class CompanionWindowJsApi(MainWindowJsApi):
    def log_companion_event(self, event: str, detail: Any = None) -> None:
        self._controller.log_companion_event(event, detail)

    def set_hit_rects(self, rects: list[list[float]] | None) -> dict[str, Any]:
        return self._controller.set_hit_rects(rects)

    def set_companion_expanded(
        self, mode: str = "collapsed", width: int | None = None, height: int | None = None,
        anchor_side: Literal["left", "right"] = "right",
        anchor_vertical: Literal["bottom", "top"] = "bottom",
    ) -> dict[str, Any]:
        with self._controller._lock:
            if not self._controller.status()["companion_visible"]:
                return {"ok": False, "reason": "companion_hidden"}
            return self._controller.set_companion_expanded(mode, width, height, anchor_side, anchor_vertical)

    def get_companion_bounds(self) -> dict[str, Any]:
        return self._controller.get_companion_bounds()

    def move_companion_to(
        self, x: float, y: float, allow_flush_edge: bool = True,
        anchor_side: Literal["left", "right"] | None = None,
        anchor_vertical: Literal["bottom", "top"] | None = None,
    ) -> dict[str, Any]:
        return self._controller.move_companion_to(x, y, allow_flush_edge, anchor_side, anchor_vertical)

    def begin_drag(
        self, anchor_side: Literal["left", "right"] | None = None,
        anchor_vertical: Literal["bottom", "top"] | None = None,
        defer_threshold: bool = False,
    ) -> dict[str, Any]:
        return self._controller.begin_drag(anchor_side, anchor_vertical, defer_threshold)

    def drag_to_offset(self, dx: float, dy: float) -> dict[str, Any]:
        return self._controller.drag_to_offset(dx, dy)

    def end_drag(self) -> dict[str, Any]:
        return self._controller.end_drag()
