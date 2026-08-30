"""PawPaste - an animated Windows context-menu file courier.

Explorer shell verbs send commands to one transparent Tk overlay.  Copies are
staged under a hidden name and revealed only after the drop animation and the
complete file operation have both finished.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import winsound
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import tkinter as tk
from ctypes import wintypes
from PIL import Image, ImageTk

import win32api
import win32con
import win32gui
from win32com.shell import shell, shellcon


APP_NAME = "PawPaste"
TRANSPARENT = "#010203"
WINDOW_WIDTH = 300
WINDOW_HEIGHT = 255
POLL_MS = 16
WAITING_FPS = 20
MOVING_FPS = 30
REACTION_FPS = 24
ARRIVAL_RUN_SECONDS = 1.0
MOVE_SPEED_PX_PER_SECOND = 420.0
MIN_MOVE_SECONDS = 1.25
MAX_MOVE_SECONDS = 4.0
AWAKE_AT_HOME_SECONDS = 3.0
CRY_TIMEOUT_SECONDS = 10
IPC_HOST = "127.0.0.1"
IPC_PORT = 47837

VK_V = 0x56
VK_Q = 0x51
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_RBUTTON = 0x02


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def ease_in_out(t: float) -> float:
    return -(math.cos(math.pi * clamp(t, 0.0, 1.0)) - 1.0) / 2.0


def shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def safe_cursor_position() -> list[int]:
    class Point(ctypes.Structure):
        _fields_ = (("x", wintypes.LONG), ("y", wintypes.LONG))

    point = Point()
    try:
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return [int(point.x), int(point.y)]
    except Exception:
        pass
    try:
        return list(win32api.GetCursorPos())
    except Exception:
        return [
            win32api.GetSystemMetrics(win32con.SM_CXSCREEN) // 2,
            win32api.GetSystemMetrics(win32con.SM_CYSCREEN) // 2,
        ]


def selected_item_anchor(source: str) -> Optional[list[int]]:
    """Return the bottom-center of the selected Explorer item via UI Automation."""
    try:
        hwnd = int(ctypes.windll.user32.GetForegroundWindow())
        if not hwnd:
            return None
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        helper = base / "tools" / "get-selected-item-anchor.ps1"
        if not helper.is_file():
            return None
        completed = subprocess.run(
            [
                "PowerShell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(helper),
                "-WindowHandle",
                str(hwnd),
                "-ExpectedName",
                Path(source).name,
            ],
            capture_output=True,
            text=True,
            timeout=1.8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0 or not completed.stdout.strip():
            return None
        x_value, y_value = completed.stdout.strip().splitlines()[-1].split(",")
        return [int(x_value), int(y_value)]
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


@dataclass(frozen=True)
class ClipboardPayload:
    files: tuple[str, ...]
    is_cut: bool = False

    @property
    def title(self) -> str:
        if len(self.files) > 1:
            return f"{len(self.files)} 个文件"
        return shorten(Path(self.files[0]).name, 18)

    @property
    def extension(self) -> str:
        if len(self.files) > 1:
            return str(len(self.files))
        path = Path(self.files[0])
        if path.is_dir():
            return "DIR"
        suffix = path.suffix.lstrip(".").upper()
        return shorten(suffix or "FILE", 5)


def resolve_desktop_path() -> str:
    """Resolve redirected desktops, including common OneDrive setups."""
    candidates: list[str] = []
    try:
        candidates.append(str(shell.SHGetKnownFolderPath(shellcon.FOLDERID_Desktop, 0)))
    except Exception:
        pass
    for environment_name in ("OneDriveConsumer", "OneDrive"):
        base = os.environ.get(environment_name)
        if base:
            candidates.append(os.path.join(base, "Desktop"))
    user_profile = os.environ.get("USERPROFILE", os.path.expanduser("~"))
    candidates.append(os.path.join(user_profile, "Desktop"))
    for candidate in candidates:
        expanded = os.path.abspath(os.path.expandvars(candidate))
        if os.path.isdir(expanded):
            return expanded
    return os.path.abspath(candidates[-1])


class LocalCommandServer:
    """Receives Explorer context-menu commands over localhost UDP."""

    def __init__(self, inbox: queue.Queue[dict]) -> None:
        self.inbox = inbox
        self.closed = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((IPC_HOST, IPC_PORT))
        self.sock.settimeout(0.3)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while not self.closed.is_set():
            try:
                data, address = self.sock.recvfrom(16384)
                command = json.loads(data.decode("utf-8"))
                if command.get("action") in {"copy", "paste"}:
                    self.inbox.put({"kind": "command", "command": command})
                    self.sock.sendto(b"pawpaste-ok", address)
            except socket.timeout:
                continue
            except (OSError, ValueError, UnicodeError):
                continue

    def close(self) -> None:
        self.closed.set()
        try:
            self.sock.close()
        except OSError:
            pass


def send_ipc_command(command: dict, timeout: float = 0.65) -> bool:
    payload = json.dumps(command, ensure_ascii=False).encode("utf-8")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(timeout)
        try:
            client.sendto(payload, (IPC_HOST, IPC_PORT))
            response, _ = client.recvfrom(64)
            return response == b"pawpaste-ok"
        except OSError:
            return False


def unique_copy_target(source: Path, destination: Path) -> Path:
    target = destination / source.name
    if not target.exists():
        return target
    stem = source.stem if source.is_file() else source.name
    suffix = source.suffix if source.is_file() else ""
    candidate = destination / f"{stem} - 副本{suffix}"
    index = 2
    while candidate.exists():
        candidate = destination / f"{stem} - 副本 ({index}){suffix}"
        index += 1
    return candidate


def perform_staged_copy(source_value: str, destination_value: str) -> str:
    """Copy invisibly to a temporary target, then reveal with one rename."""
    source = Path(source_value).resolve()
    destination = Path(destination_value).resolve()
    if not source.exists():
        raise FileNotFoundError(f"找不到要搬运的文件：{source.name}")
    if not destination.is_dir():
        raise NotADirectoryError(f"目标文件夹不存在：{destination}")
    if source.is_dir():
        try:
            if os.path.commonpath((str(source), str(destination))) == str(source):
                raise ValueError("不能把文件夹粘贴到它自己里面")
        except ValueError as exc:
            if str(exc) == "不能把文件夹粘贴到它自己里面":
                raise

    final_path = unique_copy_target(source, destination)
    temporary = destination / f".pawpaste-{uuid.uuid4().hex}.part"
    try:
        if source.is_dir():
            temporary.mkdir()
            win32api.SetFileAttributes(str(temporary), win32con.FILE_ATTRIBUTE_HIDDEN)
            shutil.copytree(source, temporary, dirs_exist_ok=True)
        else:
            temporary.touch(exist_ok=False)
            win32api.SetFileAttributes(
                str(temporary),
                win32con.FILE_ATTRIBUTE_HIDDEN | win32con.FILE_ATTRIBUTE_TEMPORARY,
            )
            # CREATE_ALWAYS cannot reopen an existing hidden file on Windows.
            # Write through its existing handle so it stays hidden throughout.
            with source.open("rb") as source_stream, temporary.open("r+b") as target_stream:
                shutil.copyfileobj(source_stream, target_stream, length=1024 * 1024)
                target_stream.truncate()
            shutil.copystat(source, temporary)
            win32api.SetFileAttributes(
                str(temporary),
                win32con.FILE_ATTRIBUTE_HIDDEN | win32con.FILE_ATTRIBUTE_TEMPORARY,
            )
        os.replace(temporary, final_path)
        # Make the final item visible only after the complete copy is present.
        final_attributes = (
            win32con.FILE_ATTRIBUTE_DIRECTORY
            if final_path.is_dir()
            else win32con.FILE_ATTRIBUTE_ARCHIVE
        )
        win32api.SetFileAttributes(str(final_path), final_attributes)
        return str(final_path)
    except Exception:
        if temporary.exists():
            if temporary.is_dir():
                shutil.rmtree(temporary, ignore_errors=True)
            else:
                try:
                    temporary.unlink()
                except OSError:
                    pass
        raise


class BananaOverlay:
    """All-scene banana-cat animation driven by explicit shell commands."""

    def __init__(self, root: tk.Tk, event_callback) -> None:
        self.root = root
        self.event_callback = event_callback
        self.root.title(APP_NAME)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT)
        try:
            self.root.wm_attributes("-transparentcolor", TRANSPARENT)
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(
            root,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            bg=TRANSPARENT,
            highlightthickness=0,
        )
        self.canvas.pack()
        (
            self.front_frames_left,
            self.front_frames_right,
            self.idle_frames,
            self.crying_frames_left,
            self.crying_frames_right,
            self.kiss_frames,
            self.vomit_frames,
        ) = self._load_assets()
        if (
            not self.front_frames_left
            or not self.idle_frames
            or not self.crying_frames_left
            or not self.kiss_frames
            or not self.vomit_frames
        ):
            raise RuntimeError("香蕉猫素材不完整")

        self.screen_w = root.winfo_screenwidth()
        self.screen_h = root.winfo_screenheight()
        self.virtual_left = win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
        self.virtual_top = win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
        self.virtual_right = self.virtual_left + win32api.GetSystemMetrics(
            win32con.SM_CXVIRTUALSCREEN
        )
        self.virtual_bottom = self.virtual_top + win32api.GetSystemMetrics(
            win32con.SM_CYVIRTUALSCREEN
        )
        self.home = (
            self.screen_w - WINDOW_WIDTH - 26,
            self.screen_h - WINDOW_HEIGHT - 48,
        )
        self.x = round(self.screen_w / 2 - WINDOW_WIDTH / 2)
        self.y = round(self.screen_h / 2 - WINDOW_HEIGHT / 2)
        self.move_start = (self.x, self.y)
        self.move_end = self.home
        self.move_duration = self._duration_between(self.move_start, self.move_end)
        self.facing_right = self.move_end[0] >= self.move_start[0]
        self.mode = "intro"
        self.mode_started = time.monotonic()
        self.payload: Optional[ClipboardPayload] = None
        self.crying = False
        self.notice_text = ""
        self.reaction_resume_mode: Optional[str] = None
        self.runaway_reaction: Optional[str] = None
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        audio_root = base / "assets" / "banana_cat" / "audio"
        self.audio_paths = {
            "sleep": audio_root / "sleep.wav",
            "crying": audio_root / "crying.wav",
            "kiss": audio_root / "kiss.wav",
            "vomit": audio_root / "vomit.wav",
        }
        self.audio_key: Optional[str] = None
        self._set_geometry(self.x, self.y)
        self.root.update_idletasks()
        self._make_click_through()
        self._redraw()

    @property
    def is_parked(self) -> bool:
        return self.mode in {
            "waiting_empty", "waiting_hold", "parked_empty", "parked_hold",
        }

    @staticmethod
    def _duration_between(start: Sequence[int], end: Sequence[int]) -> float:
        distance = math.hypot(end[0] - start[0], end[1] - start[1])
        return clamp(
            distance / MOVE_SPEED_PX_PER_SECOND,
            MIN_MOVE_SECONDS,
            MAX_MOVE_SECONDS,
        )

    def _load_assets(self):
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        asset_root = base / "assets" / "banana_cat"
        left_frames: list[ImageTk.PhotoImage] = []
        right_frames: list[ImageTk.PhotoImage] = []
        for path in sorted((asset_root / "front").glob("front_*.png")):
            with Image.open(path) as image:
                rgba = image.convert("RGBA")
                left_frames.append(ImageTk.PhotoImage(rgba, master=self.root))
                right_frames.append(
                    ImageTk.PhotoImage(
                        rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                        master=self.root,
                    )
                )
        idle_frames: list[ImageTk.PhotoImage] = []
        for path in sorted((asset_root / "idle").glob("idle_*.png")):
            with Image.open(path) as image:
                idle_frames.append(
                    ImageTk.PhotoImage(image.convert("RGBA"), master=self.root)
                )
        crying_left: list[ImageTk.PhotoImage] = []
        crying_right: list[ImageTk.PhotoImage] = []
        for path in sorted((asset_root / "crying").glob("crying_*.png")):
            with Image.open(path) as image:
                rgba = image.convert("RGBA")
                crying_left.append(ImageTk.PhotoImage(rgba, master=self.root))
                crying_right.append(
                    ImageTk.PhotoImage(
                        rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
                        master=self.root,
                    )
                )
        reaction_frames: dict[str, list[ImageTk.PhotoImage]] = {}
        for state in ("kiss", "vomit"):
            frames: list[ImageTk.PhotoImage] = []
            for path in sorted((asset_root / state).glob(f"{state}_*.png")):
                with Image.open(path) as image:
                    frames.append(ImageTk.PhotoImage(image.convert("RGBA"), master=self.root))
            reaction_frames[state] = frames
        # Trim the long lead-in/out while retaining the complete kiss gesture.
        kiss = reaction_frames["kiss"][60:221]
        return left_frames, right_frames, idle_frames, crying_left, crying_right, kiss, reaction_frames["vomit"]

    def _make_click_through(self) -> None:
        child = int(self.root.winfo_id())
        hwnd = int(win32gui.GetParent(child) or child)
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        style |= (
            win32con.WS_EX_TOOLWINDOW
            | win32con.WS_EX_LAYERED
            | win32con.WS_EX_TRANSPARENT
            | win32con.WS_EX_NOACTIVATE
        )
        win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, style)
        win32gui.SetLayeredWindowAttributes(
            hwnd, win32api.RGB(1, 2, 3), 0, win32con.LWA_COLORKEY
        )

    def _set_geometry(self, x: int, y: int) -> None:
        if x >= 0 and y >= 0:
            self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}+{x}+{y}")
            return
        # Tk interprets negative geometry coordinates as offsets from the
        # right/bottom edge.  Runaway needs literal off-screen coordinates.
        self.root.update_idletasks()
        child = int(self.root.winfo_id())
        hwnd = int(win32gui.GetParent(child) or child)
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            int(x),
            int(y),
            WINDOW_WIDTH,
            WINDOW_HEIGHT,
            win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
        )

    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        self.mode_started = time.monotonic()
        self._sync_audio()

    def _sync_audio(self) -> None:
        loop = False
        if self.mode == "kiss":
            key = "kiss"
        elif self.mode == "vomit" or (
            self.mode == "runaway" and self.runaway_reaction == "vomit"
        ):
            key, loop = "vomit", True
        elif self.crying:
            key, loop = "crying", True
        elif self.mode in {"parked_empty", "parked_hold"}:
            key, loop = "sleep", True
        else:
            key = None
        if key == self.audio_key:
            return
        self.audio_key = key
        try:
            if key is None:
                winsound.PlaySound(None, winsound.SND_ASYNC)
                return
            path = self.audio_paths[key]
            if not path.is_file():
                return
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            if loop:
                flags |= winsound.SND_LOOP
            winsound.PlaySound(str(path), flags)
        except RuntimeError:
            self.audio_key = None

    def stop_audio(self) -> None:
        self.audio_key = None
        try:
            winsound.PlaySound(None, winsound.SND_ASYNC)
        except RuntimeError:
            pass

    def _cursor_target(self, cursor: Sequence[int]) -> tuple[int, int]:
        x = round(cursor[0] - WINDOW_WIDTH / 2)
        y = round(cursor[1] - WINDOW_HEIGHT + 7)
        return (
            round(clamp(x, self.virtual_left, self.virtual_right - WINDOW_WIDTH)),
            round(clamp(y, self.virtual_top, self.virtual_bottom - WINDOW_HEIGHT)),
        )

    def approach_copy(self, source: str, cursor: Sequence[int]) -> None:
        self.payload = ClipboardPayload((source,))
        self.move_start = (self.x, self.y)
        self.move_end = self._cursor_target(cursor)
        self.move_duration = self._duration_between(self.move_start, self.move_end)
        self.facing_right = self.move_end[0] >= self.move_start[0]
        self._set_mode("approach_copy")

    def approach_paste(self, cursor: Sequence[int]) -> None:
        self.move_start = (self.x, self.y)
        self.move_end = self._cursor_target(cursor)
        self.move_duration = self._duration_between(self.move_start, self.move_end)
        self.facing_right = self.move_end[0] >= self.move_start[0]
        self._set_mode("approach_paste")

    def show_notice(self, text: str) -> None:
        self.notice_text = shorten(text, 24)
        self._set_mode("notice_hold" if self.payload else "notice_empty")

    def set_crying(self, crying: bool) -> None:
        self.crying = crying
        if crying:
            self.runaway_reaction = None
        self._sync_audio()

    def give_chicken(self) -> None:
        self.reaction_resume_mode = self.mode
        self.crying = False
        self.runaway_reaction = None
        self._set_mode("kiss")

    def give_durian(self) -> None:
        self.crying = False
        self.runaway_reaction = "vomit"
        self._set_mode("vomit")

    def paste_completed(self, success: bool, message: str = "") -> None:
        if success:
            self.payload = None
            self._set_mode("delivered")
        else:
            self.notice_text = shorten(message or "放置失败", 24)
            self._set_mode("paste_error")

    def _begin_return(self, holding: bool) -> None:
        self.move_start = (self.x, self.y)
        self.move_end = self.home
        self.move_duration = self._duration_between(self.move_start, self.move_end)
        self.facing_right = self.move_end[0] >= self.move_start[0]
        self._set_mode("return_hold" if holding else "return_empty")

    def run_away(self) -> None:
        self.move_start = (self.x, self.y)
        self.move_end = (self.virtual_left - WINDOW_WIDTH - 40, self.y)
        self.move_duration = self._duration_between(self.move_start, self.move_end)
        self.facing_right = False
        self._set_mode("runaway")

    def _advance_move(self, elapsed: float) -> bool:
        progress = clamp(elapsed / self.move_duration, 0.0, 1.0)
        eased = ease_in_out(progress)
        self.x = round(self.move_start[0] + (self.move_end[0] - self.move_start[0]) * eased)
        self.y = round(self.move_start[1] + (self.move_end[1] - self.move_start[1]) * eased)
        bounce = round(abs(math.sin(progress * math.pi * 8)) * 5)
        self._set_geometry(self.x, self.y - bounce)
        return elapsed >= self.move_duration + ARRIVAL_RUN_SECONDS

    def tick(self) -> None:
        elapsed = time.monotonic() - self.mode_started
        if self.mode in {
            "intro", "approach_copy", "approach_paste", "return_hold", "return_empty",
            "runaway",
        }:
            finished = self._advance_move(elapsed)
            if finished:
                self.x, self.y = self.move_end
                self._set_geometry(self.x, self.y)
                if self.mode == "intro":
                    self._set_mode("waiting_empty")
                    self.event_callback("idle")
                elif self.mode == "approach_copy":
                    self._set_mode("pickup")
                elif self.mode == "approach_paste":
                    self._set_mode("dropping")
                elif self.mode == "return_hold":
                    self._set_mode("waiting_hold")
                    self.event_callback("idle")
                elif self.mode == "return_empty":
                    self._set_mode("waiting_empty")
                    self.event_callback("idle")
                elif self.mode == "runaway":
                    self.event_callback("quit")
                    return
        elif self.mode == "pickup" and elapsed >= 0.65:
            self._begin_return(holding=True)
        elif self.mode == "dropping" and elapsed >= 0.65:
            self._set_mode("placing")
            self.event_callback("paste_now")
        elif self.mode == "delivered" and elapsed >= 0.65:
            self._begin_return(holding=False)
        elif self.mode == "paste_error" and elapsed >= 1.5:
            self._begin_return(holding=True)
        elif self.mode in {"notice_empty", "notice_hold"} and elapsed >= 1.5:
            self._set_mode("parked_hold" if self.payload else "parked_empty")
            self.event_callback("idle")
        elif self.mode in {"waiting_empty", "waiting_hold"} and elapsed >= AWAKE_AT_HOME_SECONDS:
            self._set_mode("parked_hold" if self.payload else "parked_empty")
        elif self.mode == "kiss" and elapsed >= len(self.kiss_frames) / REACTION_FPS:
            resume = self.reaction_resume_mode
            self.reaction_resume_mode = None
            if resume in {
                "intro", "approach_copy", "approach_paste", "return_hold", "return_empty"
            }:
                self.move_start = (self.x, self.y)
                self.move_duration = self._duration_between(self.move_start, self.move_end)
                self._set_mode(resume)
            elif resume in {"pickup", "dropping", "placing", "delivered", "paste_error"}:
                self._set_mode(resume)
            else:
                self._set_mode("waiting_hold" if self.payload else "waiting_empty")
                self.event_callback("idle")
        elif self.mode == "vomit" and elapsed >= len(self.vomit_frames) / REACTION_FPS:
            self.run_away()
        self._redraw()

    def _bubble(self, text: str) -> None:
        visual_units = sum(2 if ord(char) > 255 else 1 for char in text)
        width = round(clamp(visual_units * 7.2 + 32, 108, 244))
        left = round((WINDOW_WIDTH - width) / 2)
        right = left + width
        # The keyed video frames contain substantial transparent space above
        # the visible head.  Position against the visible subject, not the
        # 210x190 asset canvas bounds.
        top, bottom, radius = 80, 117, 12
        points = (
            left + radius, top, right - radius, top,
            right, top + radius, right, bottom - radius,
            right - radius, bottom, left + radius, bottom,
            left, bottom - radius, left, top + radius,
        )
        self.canvas.create_polygon(
            points,
            smooth=True,
            splinesteps=24,
            fill="#FFF9E9",
            outline="#D7C8A6",
            width=2,
        )
        self.canvas.create_polygon(
            140, bottom - 1, 157, bottom - 1, 148, 130,
            fill="#FFF9E9", outline="#D7C8A6", width=2,
        )
        self.canvas.create_line(141, bottom, 156, bottom, fill="#FFF9E9", width=3)
        self.canvas.create_text(
            150, 98, text=text, fill="#4A3A2A",
            font=("Microsoft YaHei UI", 10, "bold"),
        )

    def _file_card(self, x: float, y: float, delivered: bool = False) -> None:
        if not self.payload and not delivered:
            return
        title = shorten(self.payload.title, 11) if self.payload else "已放好"
        extension = self.payload.extension if self.payload else "OK"
        self.canvas.create_rectangle(x + 2, y + 3, x + 58, y + 37, fill="#B8AA91", outline="")
        self.canvas.create_rectangle(
            x, y, x + 55, y + 34, fill="#FFFFFF", outline="#4C443B", width=2
        )
        self.canvas.create_polygon(
            x + 43, y, x + 55, y + 12, x + 43, y + 12,
            fill="#DDEBFF", outline="#4C443B",
        )
        self.canvas.create_rectangle(
            x + 5, y + 5, x + 29, y + 18, fill="#5A9AF8", outline=""
        )
        self.canvas.create_text(
            x + 17, y + 11, text=extension, fill="white",
            font=("Segoe UI", 6, "bold"),
        )
        self.canvas.create_text(
            x + 27, y + 27, text=shorten(title, 8), fill="#3E3A35",
            font=("Microsoft YaHei UI", 6),
        )

    def _hand_card_position(self) -> tuple[int, int]:
        # Keep the card below the paw so it looks carried instead of floating
        # in front of the cat's arm.  A little overlap with the body makes the
        # grip read more naturally on both mirrored directions.
        return (87, 218) if self.facing_right else (158, 218)

    def _draw_zzz(self, elapsed: float) -> None:
        for index, letter in enumerate(("z", "z", "Z")):
            progress = (elapsed * 0.24 + index / 3) % 1.0
            x = 198 + round(progress * 28)
            y = 181 - round(progress * 78)
            size = 9 + round(progress * 8)
            colors = ("#AFA7FF", "#8D82EC", "#6C5DD3")
            self.canvas.create_text(
                x,
                y,
                text=letter,
                fill=colors[min(2, int(progress * 3))],
                font=("Segoe UI", size, "bold"),
            )

    def _redraw(self) -> None:
        self.canvas.delete("all")
        elapsed = time.monotonic() - self.mode_started
        idle_modes = {"parked_empty", "parked_hold"}
        sleeping = self.mode in idle_modes and not self.crying
        moving_modes = {
            "intro", "approach_copy", "approach_paste", "return_hold",
            "return_empty", "runaway",
        }
        vomiting = self.mode == "vomit" or (
            self.mode == "runaway" and self.runaway_reaction == "vomit"
        )
        if vomiting:
            sprite_x = 45 + round(
                math.sin(elapsed * 31.0) * 3 + math.sin(elapsed * 17.0) * 2
            )
            sprite_y = 62 + round(math.sin(elapsed * 25.0) * 2)
        else:
            sprite_x, sprite_y = 45, 62
        if self.mode in {"kiss", "vomit"}:
            frames = self.kiss_frames if self.mode == "kiss" else self.vomit_frames
            index = min(int(elapsed * REACTION_FPS), len(frames) - 1)
            self.canvas.create_image(
                sprite_x, sprite_y, image=frames[index], anchor=tk.NW
            )
        elif sleeping:
            index = int(time.monotonic() * WAITING_FPS) % len(self.idle_frames)
            self.canvas.create_image(
                sprite_x, sprite_y, image=self.idle_frames[index], anchor=tk.NW
            )
        else:
            if self.mode == "runaway" and self.runaway_reaction == "vomit":
                frames = self.vomit_frames
            elif self.crying:
                frames = (
                    self.crying_frames_right
                    if self.facing_right and self.mode not in idle_modes
                    else self.crying_frames_left
                )
            elif self.mode in moving_modes:
                frames = self.front_frames_right if self.facing_right else self.front_frames_left
            else:
                frames = (
                    self.front_frames_right
                    if self.facing_right
                    else self.front_frames_left
                )
            index = int(time.monotonic() * MOVING_FPS) % len(frames)
            self.canvas.create_image(
                sprite_x, sprite_y, image=frames[index], anchor=tk.NW
            )

        if self.mode == "kiss":
            self._bubble("鸡胸肉！最喜欢你了～")
        elif self.mode == "vomit":
            self._bubble("榴莲？！呕…")
        elif self.crying and self.mode in idle_modes:
            self._bubble("呜呜…还要搬吗？")
        elif self.mode == "runaway":
            self._bubble(
                "榴莲？！我要吐着走了…"
                if self.runaway_reaction == "vomit"
                else "没人理我，我走了…"
            )
        elif self.crying and self.mode in {"approach_copy", "pickup"}:
            self._bubble("万恶的资本家…")
        elif self.crying and self.mode in {
            "approach_paste", "dropping", "placing"
        }:
            self._bubble("呜呜…送过去…")
        elif self.mode == "intro":
            self._bubble("香蕉猫来上班啦！")
        elif self.mode == "approach_copy":
            self._bubble("我来拿！")
        elif self.mode == "pickup":
            self._bubble("拿稳了！")
        elif self.mode in {"return_hold", "parked_hold"}:
            self._bubble("文件由我保管！")
        elif self.mode in {"waiting_empty", "waiting_hold"}:
            self._bubble("先喘口气…")
        elif self.mode == "approach_paste":
            self._bubble("送到这里！")
        elif self.mode in {"dropping", "placing"}:
            self._bubble("正在放下…")
        elif self.mode == "delivered":
            self._bubble("放好啦！")
        elif self.mode in {"paste_error", "notice_empty", "notice_hold"}:
            self._bubble(self.notice_text)

        holding_modes = {
            "return_hold", "parked_hold", "approach_paste", "dropping", "placing",
            "paste_error", "notice_hold", "waiting_hold", "runaway",
        }
        if self.mode == "pickup":
            progress = clamp(elapsed / 0.65, 0.0, 1.0)
            hand_x, hand_y = self._hand_card_position()
            self._file_card(
                122 + (hand_x - 122) * ease_in_out(progress),
                218 + (hand_y - 218) * ease_in_out(progress),
            )
        elif self.mode == "dropping":
            progress = clamp(elapsed / 0.65, 0.0, 1.0)
            hand_x, hand_y = self._hand_card_position()
            self._file_card(
                hand_x + (122 - hand_x) * ease_in_out(progress),
                hand_y + (218 - hand_y) * ease_in_out(progress),
            )
        elif self.mode in holding_modes:
            if self.mode == "placing":
                self._file_card(122, 218)
            elif sleeping:
                self._file_card(225, 218)
            else:
                self._file_card(*self._hand_card_position())
        if sleeping:
            self._draw_zzz(elapsed)


class PawPasteApp:
    def __init__(
        self,
        root: tk.Tk,
        initial_command: Optional[dict] = None,
    ) -> None:
        self.root = root
        self.inbox: queue.Queue[dict] = queue.Queue()
        self.server = LocalCommandServer(self.inbox)
        self.overlay = BananaOverlay(root, self._on_overlay_event)
        self.pending_commands: list[dict] = []
        self.source: Optional[str] = None
        self.destination: Optional[str] = None
        self.transport_count = 0
        self.copy_running = False
        self.soothe_window: Optional[tk.Toplevel] = None
        self.soothe_label: Optional[tk.Label] = None
        self.cry_deadline = 0.0
        self.cry_exit_started = False
        self.exit_after_copy = False
        self.food_prompt_pending = False
        self._quit_was_down = False
        self._right_was_down = False
        self.last_right_click: Optional[list[int]] = None
        self.last_right_click_at = 0.0

        if initial_command:
            self.pending_commands.append(initial_command)
        root.after(POLL_MS, self._tick)

    @staticmethod
    def _pressed(vk: int) -> bool:
        return bool(win32api.GetAsyncKeyState(vk) & 0x8000)

    def _on_overlay_event(self, event: str) -> None:
        if event == "quit":
            if self.copy_running:
                self.exit_after_copy = True
                self._hide_soothe_prompt()
                self.root.withdraw()
            else:
                self.quit()
            return
        if event == "paste_now":
            self._start_copy_worker()
            return
        if event == "idle":
            if (
                self.food_prompt_pending
                and self.overlay.crying
                and self.overlay.mode in {"waiting_empty", "waiting_hold", "parked_empty", "parked_hold"}
            ):
                self.food_prompt_pending = False
                self._show_soothe_prompt()
            self._process_next_command()

    def _handle_command(self, command: dict) -> None:
        action = command.get("action")
        cursor = command.get("cursor") or safe_cursor_position()
        selected_anchor = command.get("selected_anchor")
        if selected_anchor:
            cursor = selected_anchor
        elif (
            self.last_right_click is not None
            and time.monotonic() - self.last_right_click_at <= 15.0
        ):
            # The shell command starts after the context menu selection, when
            # the cursor is over the menu item.  Use the position captured on
            # the original right-button press so the cat visits the actual item.
            cursor = self.last_right_click
        if action == "copy":
            source = os.path.abspath(str(command.get("source", "")))
            if not os.path.exists(source):
                self.overlay.show_notice("找不到这个文件")
                return
            self.transport_count += 1
            if self.transport_count >= 3 and not self.overlay.crying:
                self.overlay.set_crying(True)
                self.food_prompt_pending = True
            self.source = source
            self.overlay.approach_copy(source, cursor)
        elif action == "paste":
            if not self.source:
                self.overlay.show_notice("先用搬运喵拿起文件")
                return
            destination = os.path.abspath(str(command.get("destination", "")))
            if not os.path.isdir(destination):
                self.overlay.show_notice("目标文件夹不存在")
                return
            self.destination = destination
            self.overlay.approach_paste(cursor)

    def _show_soothe_prompt(self) -> None:
        if self.soothe_window is not None:
            try:
                if self.soothe_window.winfo_exists():
                    return
            except tk.TclError:
                pass
        self.cry_deadline = time.monotonic() + CRY_TIMEOUT_SECONDS
        self.cry_exit_started = False
        window = tk.Toplevel(self.root)
        self.soothe_window = window
        window.title("给香蕉猫吃什么？")
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.configure(bg="#FFF4D6", highlightbackground="#E5A43A", highlightthickness=2)
        prompt_x = min(
            self.overlay.screen_w - 298,
            max(8, self.overlay.home[0] + 2),
        )
        prompt_y = max(8, self.overlay.home[1] - 76)
        window.geometry(f"290x80+{prompt_x}+{prompt_y}")
        self.soothe_label = tk.Label(
            window,
            text="给哭哭的香蕉猫吃点什么？",
            bg="#FFF4D6",
            fg="#5A4025",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.soothe_label.pack(pady=(5, 2))
        actions = tk.Frame(window, bg="#FFF4D6")
        actions.pack()
        pet_button = tk.Button(
            actions,
            text="摸摸",
            command=self.pet_cat,
            bg="#F6B8C8",
            fg="#46331F",
            activebackground="#FFD6E0",
            relief=tk.FLAT,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=9,
            pady=2,
        )
        pet_button.pack(side=tk.LEFT, padx=(0, 5))
        chicken_button = tk.Button(
            actions,
            text="给鸡胸肉",
            command=self.give_chicken,
            bg="#FFD166",
            fg="#46331F",
            activebackground="#FFE29A",
            relief=tk.FLAT,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=9,
            pady=2,
        )
        chicken_button.pack(side=tk.LEFT, padx=(0, 5))
        durian_button = tk.Button(
            actions,
            text="给榴莲",
            command=self.give_durian,
            bg="#B7D96C",
            fg="#46331F",
            activebackground="#D5E99E",
            relief=tk.FLAT,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=9,
            pady=2,
        )
        durian_button.pack(side=tk.LEFT)
        self._update_soothe_prompt()

    def _update_soothe_prompt(self) -> None:
        if not self.overlay.crying or self.cry_exit_started:
            return
        remaining = max(0, math.ceil(self.cry_deadline - time.monotonic()))
        if self.soothe_label is not None:
            try:
                self.soothe_label.configure(text="给哭哭的香蕉猫吃点什么？")
            except tk.TclError:
                return
        if remaining <= 0:
            self._begin_cry_exit()
            return
        self.root.after(250, self._update_soothe_prompt)

    def _hide_soothe_prompt(self) -> None:
        if self.soothe_window is not None:
            try:
                self.soothe_window.destroy()
            except tk.TclError:
                pass
        self.soothe_window = None
        self.soothe_label = None

    def pet_cat(self) -> None:
        if not self.overlay.crying or self.cry_exit_started:
            return
        self.transport_count = 0
        self.food_prompt_pending = False
        self.overlay.set_crying(False)
        self._hide_soothe_prompt()
        if self.overlay.mode == "parked_hold":
            self.overlay._set_mode("waiting_hold")
        elif self.overlay.mode == "parked_empty":
            self.overlay._set_mode("waiting_empty")

    def give_chicken(self) -> None:
        if not self.overlay.crying or self.cry_exit_started:
            return
        self.transport_count = 0
        self.food_prompt_pending = False
        self._hide_soothe_prompt()
        self.overlay.give_chicken()

    def give_durian(self) -> None:
        if not self.overlay.crying or self.cry_exit_started:
            return
        self.cry_exit_started = True
        self.food_prompt_pending = False
        self.pending_commands.clear()
        self._hide_soothe_prompt()
        self.overlay.give_durian()

    def _begin_cry_exit(self) -> None:
        self.cry_exit_started = True
        self.food_prompt_pending = False
        self.pending_commands.clear()
        self._hide_soothe_prompt()
        self.overlay.run_away()

    def _process_next_command(self) -> None:
        if self.overlay.is_parked and self.pending_commands:
            self._handle_command(self.pending_commands.pop(0))

    def _start_copy_worker(self) -> None:
        if self.copy_running or not self.source or not self.destination:
            self.overlay.paste_completed(False, "没有可放置的文件")
            return
        self.copy_running = True
        source, destination = self.source, self.destination

        def worker() -> None:
            try:
                final_path = perform_staged_copy(source, destination)
                self.inbox.put(
                    {"kind": "paste_result", "success": True, "path": final_path}
                )
            except Exception as exc:
                self.inbox.put(
                    {"kind": "paste_result", "success": False, "error": str(exc)}
                )

        threading.Thread(target=worker, daemon=True).start()

    def _drain_inbox(self) -> None:
        while True:
            try:
                item = self.inbox.get_nowait()
            except queue.Empty:
                return
            if item.get("kind") == "command":
                self.pending_commands.append(item["command"])
            elif item.get("kind") == "paste_result":
                self.copy_running = False
                if item.get("success"):
                    self.source = None
                    self.destination = None
                    self.overlay.paste_completed(True)
                else:
                    self.overlay.paste_completed(False, item.get("error", "复制失败"))
                if self.exit_after_copy:
                    self.quit()
                    return

    def _tick(self) -> None:
        quit_down = (
            self._pressed(VK_CONTROL)
            and self._pressed(VK_MENU)
            and self._pressed(VK_Q)
        )
        if quit_down and not self._quit_was_down:
            self.quit()
            return
        self._quit_was_down = quit_down
        right_state = win32api.GetAsyncKeyState(VK_RBUTTON)
        right_down = bool(right_state & 0x8000)
        if (right_down and not self._right_was_down) or (right_state & 0x0001):
            self.last_right_click = safe_cursor_position()
            self.last_right_click_at = time.monotonic()
        self._right_was_down = right_down
        self._drain_inbox()
        self.overlay.tick()
        self._process_next_command()
        self.root.after(POLL_MS, self._tick)

    def quit(self) -> None:
        self._hide_soothe_prompt()
        self.server.close()
        self.overlay.stop_audio()
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def acquire_single_instance() -> object:
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateMutexW(None, False, "Local\\PawPastePrototypeMutex")
    if not handle or kernel32.GetLastError() == 183:
        raise RuntimeError("PawPaste 已经在运行。")
    return handle


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PawPaste Windows 文件复制动画")
    parser.add_argument("--shell-copy", metavar="PATH", help=argparse.SUPPRESS)
    parser.add_argument("--shell-paste", metavar="FOLDER", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    initial_command: Optional[dict] = None
    if args.shell_copy or args.shell_paste is not None:
        cursor = safe_cursor_position()
        if args.shell_copy:
            initial_command = {
                "action": "copy",
                "source": os.path.abspath(args.shell_copy),
                "cursor": cursor,
            }
            anchor = selected_item_anchor(args.shell_copy)
            if anchor:
                initial_command["selected_anchor"] = anchor
        else:
            destination = args.shell_paste or resolve_desktop_path()
            if (
                not os.path.isdir(destination)
                and Path(destination).name.casefold() == "desktop"
            ):
                destination = resolve_desktop_path()
            initial_command = {
                "action": "paste",
                "destination": os.path.abspath(destination),
                "cursor": cursor,
            }
        if send_ipc_command(initial_command):
            return 0

    try:
        mutex = acquire_single_instance()
    except RuntimeError as exc:
        if initial_command:
            # Another instance may hold the mutex while its command socket is
            # still starting.  Retry quietly for Explorer context-menu calls.
            for _ in range(8):
                time.sleep(0.15)
                if send_ipc_command(initial_command, timeout=0.25):
                    return 0
            return 1
        ctypes.windll.user32.MessageBoxW(None, str(exc), APP_NAME, 0x40)
        return 0

    root = tk.Tk()
    app = PawPasteApp(
        root,
        initial_command=initial_command,
    )
    root.protocol("WM_DELETE_WINDOW", app.quit)
    root.mainloop()
    ctypes.windll.kernel32.CloseHandle(mutex)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
