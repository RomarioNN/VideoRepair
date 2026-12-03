from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from src.avi_repair import inspect_avi, rebuild_avi_index
from src.ffmpeg_utils import run_ffmpeg, run_ffprobe
from src.mp4_repair import (
    extract_h264_from_mdat,
    extract_reference_config,
    inspect_mp4,
    patch_mp4_mdat_size,
)


SUPPORTED_EXTENSIONS = {".mp4", ".mov", ".m4v", ".avi"}

REPAIR_MODES = {
    "auto": "Автоматический (рекомендуется)",
    "remux": "Быстрый ремукс контейнера (без перекодирования)",
    "mp4_moov": "Восстановление MP4 без moov (эталон / H.264 сканер)",
    "avi_index": "Ремонт RIFF и индекса idx1 (AVI)",
    "deep_rescue": "Глубокое спасение (перекодирование битых кадров)",
}


@dataclass
class FileDiagnosis:
    path: Path
    container: str  # "mp4" | "avi" | "unknown"
    size_bytes: int
    issues: list[str]
    ffprobe_ok: bool
    ffprobe_summary: str


@dataclass
class RepairResult:
    source_path: Path
    output_path: Optional[Path]
    success: bool
    strategy_used: str
    message: str


def diagnose_file(path: Path) -> FileDiagnosis:
    ext = path.suffix.lower()
    size_bytes = path.stat().st_size if path.exists() else 0
    issues: list[str] = []
    container = "unknown"

    if ext in {".mp4", ".mov", ".m4v"}:
        container = "mp4"
        mp4_diag = inspect_mp4(path)
        issues.extend(mp4_diag.issues)
    elif ext == ".avi":
        container = "avi"
        avi_diag = inspect_avi(path)
        issues.extend(avi_diag.issues)
    else:
        # Определение по сигнатуре
        with path.open("rb") as f:
            head = f.read(16)
        if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
            container = "avi"
            issues.extend(inspect_avi(path).issues)
        elif b"ftyp" in head or b"mdat" in head or b"moov" in head:
            container = "mp4"
            issues.extend(inspect_mp4(path).issues)
        else:
            issues.append("Неизвестный формат контейнера")

    probe = run_ffprobe(path)
    ffprobe_ok = "error" not in probe and bool(probe.get("streams"))
    if ffprobe_ok:
        streams = probe.get("streams", [])
        codecs = [s.get("codec_name", "?") for s in streams]
        dur = probe.get("format", {}).get("duration", "?")
        ffprobe_summary = f"Потоки: {', '.join(codecs)}, длит.: {dur} с"
    else:
        ffprobe_summary = f"ffprobe: {probe.get('error', 'ошибка чтения')}"
        if not issues:
            issues.append("Повреждён заголовок или поток не читается ffprobe")

    return FileDiagnosis(
        path=path,
        container=container,
        size_bytes=size_bytes,
        issues=issues,
        ffprobe_ok=ffprobe_ok,
        ffprobe_summary=ffprobe_summary,
    )


def _verify_output(out_path: Path) -> tuple[bool, str]:
    if not out_path.exists() or out_path.stat().st_size < 256:
        return False, "Выходной файл пуст или не создан"
    probe = run_ffprobe(out_path)
    if "error" in probe or not probe.get("streams"):
        return False, f"Проверка ffprobe не пройдена: {probe.get('error', 'нет потоков')}"
    return True, "Проверка ffprobe пройдена"


def repair_file(
    source_path: Path,
    output_path: Path,
    mode: str = "auto",
    reference_path: Optional[Path] = None,
    log_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> RepairResult:
    def log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    diag = diagnose_file(source_path)
    log(f"Диагностика {source_path.name}: {diag.container.upper()}, проблем: {len(diag.issues)}")
    for iss in diag.issues:
        log(f"  • {iss}")

    chosen_mode = mode
    if mode == "auto":
        if diag.container == "avi":
            chosen_mode = "avi_index"
        elif diag.container == "mp4":
            mp4_diag = inspect_mp4(source_path)
            if not mp4_diag.has_moov and not mp4_diag.has_moof:
                chosen_mode = "mp4_moov"
            else:
                chosen_mode = "remux"
        else:
            chosen_mode = "remux"

    # 1. AVI ремонт индекса + ремукс
    if chosen_mode == "avi_index":
        log("Запуск восстановления индекса AVI (RIFF + idx1)...")
        with tempfile.TemporaryDirectory(prefix="vidfix_avi_") as tmpdir:
            tmp_avi = Path(tmpdir) / "indexed.avi"
            ok_idx, count = rebuild_avi_index(source_path, tmp_avi, log_cb=log)
            if ok_idx:
                ok_remux, msg = run_ffmpeg(
                    [
                        "-err_detect", "ignore_err",
                        "-fflags", "+genpts+igndts",
                        "-i", str(tmp_avi),
                        "-c", "copy",
                        str(output_path),
                    ],
                    log_cb=log,
                    cancel_check=cancel_check,
                )
                if ok_remux and _verify_output(output_path)[0]:
                    return RepairResult(
                        source_path,
                        output_path,
                        True,
                        "avi_index",
                        f"AVI восстановлен (переиндексировано {count} чанков).",
                    )
                # Если ffmpeg не смог скопировать, но бинарный idx1 сработал
                if _verify_output(tmp_avi)[0]:
                    shutil.copy2(tmp_avi, output_path)
                    return RepairResult(
                        source_path,
                        output_path,
                        True,
                        "avi_index_raw",
                        f"AVI индекс idx1 восстановлен напрямую ({count} чанков).",
                    )
            if mode == "auto":
                log("Прямой ремонт AVI не прошёл, пробуем глубокое перекодирование...")
                chosen_mode = "deep_rescue"
            else:
                return RepairResult(
                    source_path, None, False, "avi_index", "Не удалось восстановить индекс AVI."
                )

    # 2. MP4 восстановление без moov
    if chosen_mode == "mp4_moov":
        log("Запуск восстановления MP4 без атома moov...")
        with tempfile.TemporaryDirectory(prefix="vidfix_mp4_") as tmpdir:
            tmp_dir = Path(tmpdir)
            ref_cfg = None
            if reference_path and reference_path.exists():
                ref_cfg = extract_reference_config(reference_path)
                if ref_cfg:
                    log(
                        f"Извлечены параметры эталона: SPS={len(ref_cfg.sps_list)}, "
                        f"PPS={len(ref_cfg.pps_list)}, FPS={ref_cfg.fps}"
                    )
                else:
                    log("Предупреждение: не удалось извлечь avcC из эталонного файла.")

            # Сначала пробуем починить mdat size, если moov всё же где-то есть
            patched_mp4 = tmp_dir / "patched.mp4"
            if patch_mp4_mdat_size(source_path, patched_mp4):
                ok_p, _ = run_ffmpeg(
                    [
                        "-err_detect", "ignore_err",
                        "-fflags", "+genpts+igndts",
                        "-i", str(patched_mp4),
                        "-c", "copy",
                        "-movflags", "+faststart",
                        str(output_path),
                    ],
                    log_cb=log,
                    cancel_check=cancel_check,
                )
                if ok_p and _verify_output(output_path)[0]:
                    return RepairResult(
                        source_path,
                        output_path,
                        True,
                        "mp4_mdat_patch",
                        "MP4 восстановлен после исправления размера mdat.",
                    )

            # Извлечение H.264 потока из mdat
            raw_h264 = tmp_dir / "recovered.h264"
            ok_ext, frames = extract_h264_from_mdat(
                source_path, raw_h264, ref_cfg=ref_cfg, log_cb=log
            )
            if ok_ext:
                fps = str(ref_cfg.fps) if ref_cfg else "30"
                ok_mux, msg = run_ffmpeg(
                    [
                        "-r", fps,
                        "-i", str(raw_h264),
                        "-c:v", "copy",
                        "-movflags", "+faststart",
                        str(output_path),
                    ],
                    log_cb=log,
                    cancel_check=cancel_check,
                )
                if ok_mux and _verify_output(output_path)[0]:
                    return RepairResult(
                        source_path,
                        output_path,
                        True,
                        "mp4_moov_h264",
                        f"MP4 восстановлен из mdat (извлечено кадров: {frames}, без перекодирования).",
                    )

            if mode == "auto":
                log("Переход к быстрому ремуксу / глубокому спасению...")
                chosen_mode = "remux"
            else:
                return RepairResult(
                    source_path,
                    None,
                    False,
                    "mp4_moov",
                    "Не удалось извлечь видеопоток. Попробуйте указать эталонный рабочий MP4.",
                )

    # 3. Быстрый ремукс
    if chosen_mode == "remux":
        log("Запуск быстрого ремукса через ffmpeg...")
        extra = ["-movflags", "+faststart"] if output_path.suffix.lower() in {".mp4", ".mov", ".m4v"} else []
        ok_remux, msg = run_ffmpeg(
            [
                "-err_detect", "ignore_err",
                "-fflags", "+genpts+igndts",
                "-i", str(source_path),
                "-c", "copy",
                *extra,
                str(output_path),
            ],
            log_cb=log,
            cancel_check=cancel_check,
        )
        if ok_remux and _verify_output(output_path)[0]:
            return RepairResult(
                source_path, output_path, True, "remux", "Контейнер успешно пересобран (без потери качества)."
            )
        if mode == "auto":
            log("Быстрый ремукс не удался, запуск глубокого перекодирования...")
            chosen_mode = "deep_rescue"
        else:
            return RepairResult(source_path, None, False, "remux", msg)

    # 4. Глубокое спасение (перекодирование с подавлением ошибок)
    if chosen_mode == "deep_rescue":
        log("Запуск глубокого спасения (перекодирование с игнорированием битых кадров)...")
        if output_path.suffix.lower() == ".avi":
            codec_args = ["-c:v", "mpeg4", "-q:v", "3", "-c:a", "mp3", "-b:a", "192k"]
        else:
            codec_args = ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]

        ok_deep, msg = run_ffmpeg(
            [
                "-err_detect", "ignore_err",
                "-ec", "favor_inter+deblock",
                "-fflags", "+genpts+igndts+discardcorrupt",
                "-i", str(source_path),
                *codec_args,
                str(output_path),
            ],
            log_cb=log,
            cancel_check=cancel_check,
        )
        if ok_deep and _verify_output(output_path)[0]:
            return RepairResult(
                source_path, output_path, True, "deep_rescue", "Файл спасён через глубокое перекодирование."
            )
        return RepairResult(source_path, None, False, "deep_rescue", msg)

    return RepairResult(source_path, None, False, mode, "Неизвестный режим восстановления.")
