"""Show the live dashboard in a dedicated Windows browser window."""

import ctypes
import os
import shutil
import subprocess
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlencode


class DesktopDashboard:
    def __init__(self, url):
        self.url = url
        self.app_url = f"{url}?{urlencode({'desktopWarning': url})}"
        self.process = None

    def show(self):
        try:
            if self._show_window():
                return
            if webbrowser.open(self.app_url, new=1) and self._wait_for_window():
                return
        except OSError as exc:
            print(f"Could not show the desktop dashboard: {exc}", flush=True)
            return
        print("Could not confirm that the desktop dashboard was brought forward.", flush=True)

    def _show_window(self):
        if self._raise_window():
            return True

        browser = shutil.which("msedge") or shutil.which("chrome")
        if browser is None:
            for directory in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
                root = os.environ.get(directory)
                if not root:
                    continue
                for relative in ("Microsoft/Edge/Application/msedge.exe",
                                 "Google/Chrome/Application/chrome.exe"):
                    candidate = Path(root) / relative
                    if candidate.is_file():
                        browser = candidate
                        break
                if browser:
                    break
        if browser is None:
            return False

        local_app_data = os.environ.get("LOCALAPPDATA")
        if not local_app_data:
            return False
        profile = Path(local_app_data) / "CO2Dashboard" / "BrowserProfile"
        self.process = subprocess.Popen([
            browser, f"--user-data-dir={profile}", "--no-first-run",
            "--start-maximized", f"--app={self.app_url}",
        ])
        return self._wait_for_window()

    def _wait_for_window(self):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self._raise_window():
                return True
            time.sleep(0.15)
        return False

    def _raise_window(self):
        user32 = ctypes.windll.user32
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        target = None
        launched_window = None
        browser_pid = self.process.pid if self.process and self.process.poll() is None else None

        @callback_type
        def find_window(hwnd, _):
            nonlocal target, launched_window
            handle = wintypes.HWND(hwnd)
            if user32.IsWindowVisible(handle):
                class_name = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(handle, class_name, len(class_name))
                title = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(handle, title, len(title))
                if f"CO₂ Desktop Dashboard ({self.url})" in title.value:
                    target = handle
                    return False
                if browser_pid is not None and class_name.value == "Chrome_WidgetWin_1":
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
                    if pid.value == browser_pid and "CO₂ Ventilation Assistant" in title.value:
                        launched_window = handle
            return True

        user32.EnumWindows(find_window, wintypes.LPARAM(0))
        target = target or launched_window
        if target is None:
            return False
        sw_maximize = 3
        hwnd_topmost = wintypes.HWND(-1)
        swp_show_without_activation = 0x0003 | 0x0010 | 0x0040
        user32.ShowWindowAsync(target, sw_maximize)
        raised = user32.SetWindowPos(target, hwnd_topmost, 0, 0, 0, 0, swp_show_without_activation)
        if not raised:
            return False
        # Restoring is asynchronous. Give the existing window time before opening another.
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            if user32.IsWindowVisible(target) and not user32.IsIconic(target):
                return True
            time.sleep(0.05)
        return False
