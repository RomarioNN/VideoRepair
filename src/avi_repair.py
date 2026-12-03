from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


CHUNK_ID_RE = re.compile(rb"^[0-9]{2}[a-zA-Z]{2}$")


@dataclass
class AviDiagnosis:
    file_size: int
    is_riff_avi: bool = False
    declared_riff_size: int = 0
    has_hdrl: bool = False
    has_movi: bool = False
    has_idx1: bool = False
    movi_offset: Optional[int] = None
    movi_declared_size: int = 0
    idx1_offset: Optional[int] = None
    issues: list[str] = field(default_factory=list)


def inspect_avi(path: Path) -> AviDiagnosis:
    file_size = path.stat().st_size
    diag = AviDiagnosis(file_size=file_size)

    if file_size < 12:
        diag.issues.append("Файл слишком мал для заголовка RIFF/AVI")
        return diag

    with path.open("rb") as f:
        riff_hdr = f.read(12)
        magic, riff_size, form_type = struct.unpack("<4sI4s", riff_hdr)
        if magic != b"RIFF" or form_type != b"AVI ":
            diag.issues.append("Отсутствует сигнатура RIFF / AVI ")
            return diag

        diag.is_riff_avi = True
        diag.declared_riff_size = riff_size
        if riff_size + 8 != file_size:
            diag.issues.append(
                f"Несовпадение размера RIFF: в заголовке {riff_size + 8} Б, фактически {file_size} Б"
            )

        pos = 12
        while pos + 8 <= file_size:
            f.seek(pos)
            ch_hdr = f.read(8)
            if len(ch_hdr) < 8:
                break
            ckid, cksize = struct.unpack("<4sI", ch_hdr)
            padded = cksize + (cksize & 1)

            if ckid == b"LIST":
                if pos + 12 > file_size:
                    diag.issues.append(f"Обрезанный LIST-блок по смещению 0x{pos:X}")
                    break
                list_type = f.read(4)
                if list_type == b"hdrl":
                    diag.has_hdrl = True
                elif list_type == b"movi":
                    diag.has_movi = True
                    diag.movi_offset = pos
                    diag.movi_declared_size = cksize
                    if pos + 8 + cksize > file_size:
                        diag.issues.append("Блок медиаданных movi обрезан до конца файла")
            elif ckid == b"idx1":
                diag.has_idx1 = True
                diag.idx1_offset = pos
                if pos + 8 + cksize > file_size:
                    diag.issues.append("Индексная таблица idx1 повреждена или обрезана")

            if pos + 8 + padded > file_size:
                break
            pos += 8 + padded

    if not diag.has_hdrl:
        diag.issues.append("Отсутствует заголовок потоков hdrl")
    if not diag.has_movi:
        diag.issues.append("Отсутствует блок медиаданных movi")
    if not diag.has_idx1:
        diag.issues.append("Отсутствует индексная таблица idx1 (невозможна перемотка)")

    return diag


def rebuild_avi_index(
    src_path: Path,
    dst_path: Path,
    log_cb: Optional[Callable[[str], None]] = None,
) -> tuple[bool, int]:
    """
    Пересобирает размеры RIFF/movi и строит новый индекс idx1 для повреждённого AVI.
    Возвращает (успех, количество_проиндексированных_чанков).
    """
    diag = inspect_avi(src_path)
    if not diag.is_riff_avi or diag.movi_offset is None:
        return False, 0

    raw = bytearray(src_path.read_bytes())
    file_size = len(raw)
    movi_list_start = diag.movi_offset  # указывает на b"LIST"
    movi_data_start = movi_list_start + 12  # сразу после b"LIST" + size + b"movi"

    # Ограничиваем сканирование до idx1 (если есть) или конца файла
    scan_limit = file_size
    if diag.idx1_offset and diag.idx1_offset > movi_data_start:
        scan_limit = diag.idx1_offset

    idx_entries: list[tuple[bytes, int, int, int]] = []
    pos = movi_data_start
    last_valid_end = movi_data_start
    video_chunk_num = 0

    while pos + 8 <= scan_limit:
        ckid = bytes(raw[pos : pos + 4])
        cksize = struct.unpack_from("<I", raw, pos + 4)[0]

        if ckid == b"idx1":
            break

        if ckid == b"LIST":
            if pos + 12 > scan_limit:
                break
            sub_type = bytes(raw[pos + 8 : pos + 12])
            if sub_type == b"rec ":
                pos += 12
                last_valid_end = max(last_valid_end, pos)
                continue

        if not CHUNK_ID_RE.match(ckid) and ckid not in (b"JUNK", b"PAD "):
            # Попробуем пропустить битый байт или остановиться
            break

        padded = cksize + (cksize & 1)
        if pos + 8 + cksize > scan_limit:
            # Обрезанный последний чанк — отсекаем
            break

        if CHUNK_ID_RE.match(ckid):
            rel_offset = pos - (movi_list_start + 8)
            flags = 0x10  # AVIIF_KEYFRAME
            if ckid.endswith(b"dc"):
                # Помечаем ключевым первый кадр и периодически для совместимости с плеерами
                flags = 0x10 if video_chunk_num == 0 else 0x00
                video_chunk_num += 1
            idx_entries.append((ckid, flags, rel_offset, cksize))

        pos += 8 + padded
        last_valid_end = min(pos, scan_limit)

    if not idx_entries:
        return False, 0

    # Обрезаем мусор/старый idx1 после последнего валидного чанка movi
    repaired = raw[:last_valid_end]
    # Выравнивание на границу 2 байт
    if len(repaired) % 2 == 1:
        repaired.append(0)

    # Обновляем размер LIST movi (включая 4 байта b"movi")
    new_movi_size = len(repaired) - (movi_list_start + 8)
    struct.pack_into("<I", repaired, movi_list_start + 4, new_movi_size)

    # Строим новый idx1
    idx1_payload = bytearray()
    for ckid, flags, rel_offset, cksize in idx_entries:
        idx1_payload.extend(struct.pack("<4sIII", ckid, flags, rel_offset, cksize))

    repaired.extend(b"idx1")
    repaired.extend(struct.pack("<I", len(idx1_payload)))
    repaired.extend(idx1_payload)

    # Обновляем общий размер RIFF
    struct.pack_into("<I", repaired, 4, len(repaired) - 8)

    dst_path.write_bytes(repaired)
    if log_cb:
        log_cb(f"AVI индекс idx1 пересобран: {len(idx_entries)} чанков.")
    return True, len(idx_entries)
