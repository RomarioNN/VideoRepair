from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional


def _creation_flags() -> int:
    if sys.platform == "win32":
        return subprocess.CREATE_NO_WINDOW
    return 0


def find_binary(name: str) -> Optional[str]:
    """Ищет ffmpeg / ffprobe рядом с exe, в _MEIPASS, в bin/ или в PATH."""
    exe_name = f"{name}.exe" if sys.platform == "win32" else name
    candidates: list[Path] = []

    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "bin" / exe_name)
            candidates.append(Path(meipass) / exe_name)
        candidates.append(Path(sys.executable).parent / "bin" / exe_name)
        candidates.append(Path(sys.executable).parent / exe_name)

    project_root = Path(__file__).resolve().parent.parent
    candidates.append(project_root / "bin" / exe_name)
    candidates.append(project_root / exe_name)

    for cand in candidates:
        if cand.is_file():
            return str(cand)

    found = shutil.which(name) or shutil.which(exe_name)
    return found


def run_ffprobe(file_path: Path) -> dict:
    """Возвращает JSON-информацию о медиафайле через ffprobe или словарь с ошибкой."""
    ffprobe = find_binary("ffprobe")
    if not ffprobe:
        return {"error": "ffprobe не найден"}

    cmd = [
        ffprobe,
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-of", "json",
        str(file_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=_creation_flags(),
        )
        if proc.returncode != 0:
            return {"error": proc.stderr.strip() or f"Код возврата {proc.returncode}"}
        data = json.loads(proc.stdout or "{}")
        return data
    except Exception as exc:
        return {"error": str(exc)}


def run_ffmpeg(
    args: list[str],
    log_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    timeout: int = 3600,
) -> tuple[bool, str]:
    """Запускает ffmpeg с потоковым чтением stderr и поддержкой отмены."""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        return False, "Не найден исполняемый файл ffmpeg.exe. Поместите его в папку bin/ или установите в PATH."

    cmd = [ffmpeg, "-y", "-hide_banner", *args]
    if log_cb:
        log_cb(f"> {' '.join(cmd)}")

    env = os.environ.copy()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=_creation_flags(),
    )

    stderr_lines: list[str] = []
    assert proc.stderr is not None
    try:
        for line in proc.stderr:
            if cancel_check and cancel_check():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return False, "Операция отменена пользователем."
            line_s = line.rstrip()
            if line_s:
                stderr_lines.append(line_s)
                if log_cb and (
                    "frame=" in line_s
                    or "error" in line_s.lower()
                    or "warning" in line_s.lower()
                    or "muxing" in line_s.lower()
                ):
                    log_cb(line_s)
        proc.wait(timeout=timeout)
    except Exception as exc:
        proc.kill()
        return False, f"Ошибка выполнения ffmpeg: {exc}"
    finally:
        if proc.stderr:
            proc.stderr.close()

    if proc.returncode == 0:
        return True, "Успешно"
    tail = "\n".join(stderr_lines[-8:])
    return False, f"ffmpeg завершился с кодом {proc.returncode}:\n{tail}"
