from __future__ import annotations

import shutil
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


CONTAINER_BOXES = {
    b"moov",
    b"trak",
    b"mdia",
    b"minf",
    b"stbl",
    b"edts",
    b"dinf",
    b"udta",
}

KNOWN_TOP_BOXES = {
    b"ftyp",
    b"free",
    b"skip",
    b"wide",
    b"mdat",
    b"moov",
    b"moof",
    b"mfra",
    b"meta",
    b"uuid",
    b"pdin",
}


@dataclass
class Mp4Box:
    box_type: str
    offset: int
    size: int
    header_size: int
    truncated: bool = False


@dataclass
class Mp4Diagnosis:
    file_size: int
    boxes: list[Mp4Box] = field(default_factory=list)
    has_ftyp: bool = False
    has_moov: bool = False
    has_mdat: bool = False
    has_moof: bool = False
    mdat_offset: Optional[int] = None
    mdat_header_size: int = 8
    mdat_size: int = 0
    issues: list[str] = field(default_factory=list)


@dataclass
class ReferenceConfig:
    codec: str = "h264"
    nal_length_size: int = 4
    sps_list: list[bytes] = field(default_factory=list)
    pps_list: list[bytes] = field(default_factory=list)
    fps: float = 30.0
    width: int = 0
    height: int = 0


def inspect_mp4(path: Path) -> Mp4Diagnosis:
    file_size = path.stat().st_size
    diag = Mp4Diagnosis(file_size=file_size)

    with path.open("rb") as f:
        pos = 0
        while pos + 8 <= file_size:
            f.seek(pos)
            header = f.read(8)
            if len(header) < 8:
                break
            size32, btype_raw = struct.unpack(">I4s", header)
            try:
                btype = btype_raw.decode("ascii")
            except UnicodeDecodeError:
                diag.issues.append(f"Некорректный заголовок атома по смещению 0x{pos:X}")
                break

            if btype_raw not in KNOWN_TOP_BOXES and not all(32 <= b <= 126 for b in btype_raw):
                diag.issues.append(f"Повреждённая структура атомов по смещению 0x{pos:X}")
                break

            header_size = 8
            box_size = size32
            truncated = False

            if size32 == 1:
                ext = f.read(8)
                if len(ext) < 8:
                    diag.issues.append(f"Обрезанный 64-битный атом {btype}")
                    break
                box_size = struct.unpack(">Q", ext)[0]
                header_size = 16
            elif size32 == 0:
                box_size = file_size - pos
                if btype == "mdat":
                    diag.issues.append("Атом mdat имеет нулевой размер (незавершённая запись)")

            if box_size < header_size:
                diag.issues.append(f"Некорректный размер атома {btype}: {box_size}")
                break

            if pos + box_size > file_size:
                truncated = True
                diag.issues.append(
                    f"Атом {btype} обрезан (ожидалось {box_size} Б, доступно {file_size - pos} Б)"
                )
                box_size = file_size - pos

            diag.boxes.append(
                Mp4Box(
                    box_type=btype,
                    offset=pos,
                    size=box_size,
                    header_size=header_size,
                    truncated=truncated,
                )
            )
            if btype == "ftyp":
                diag.has_ftyp = True
            elif btype == "moov":
                diag.has_moov = True
            elif btype == "mdat":
                diag.has_mdat = True
                diag.mdat_offset = pos
                diag.mdat_header_size = header_size
                diag.mdat_size = box_size
            elif btype == "moof":
                diag.has_moof = True

            pos += box_size
            if truncated:
                break

    if not diag.has_ftyp:
        diag.issues.append("Отсутствует заголовок ftyp")
    if not diag.has_moov and not diag.has_moof:
        diag.issues.append("Отсутствует индексный атом moov (файл не финализирован)")
    if not diag.has_mdat:
        diag.issues.append("Не найден контейнер медиаданных mdat")

    return diag


def _find_boxes_recursive(data: bytes, start: int, end: int, target: bytes) -> list[bytes]:
    results: list[bytes] = []
    pos = start
    while pos + 8 <= end:
        size32, btype = struct.unpack_from(">I4s", data, pos)
        header_size = 8
        box_size = size32
        if size32 == 1 and pos + 16 <= end:
            box_size = struct.unpack_from(">Q", data, pos + 8)[0]
            header_size = 16
        elif size32 == 0:
            box_size = end - pos
        if box_size < header_size or pos + box_size > end:
            break
        payload_start = pos + header_size
        payload_end = pos + box_size
        if btype == target:
            results.append(data[payload_start:payload_end])
        elif btype in CONTAINER_BOXES:
            results.extend(_find_boxes_recursive(data, payload_start, payload_end, target))
        elif btype == b"stsd" and payload_start + 8 <= payload_end:
            # stsd: version/flags (4) + entry_count (4) + sample entries
            entry_pos = payload_start + 8
            while entry_pos + 8 <= payload_end:
                esize, etype = struct.unpack_from(">I4s", data, entry_pos)
                if esize < 8 or entry_pos + esize > payload_end:
                    break
                # avc1/hev1/hvc1 visual sample entry has 78 bytes of fixed header after 8-byte box header
                if etype in (b"avc1", b"avc3", b"hvc1", b"hev1") and esize > 86:
                    results.extend(
                        _find_boxes_recursive(data, entry_pos + 86, entry_pos + esize, target)
                    )
                entry_pos += esize
        pos += box_size
    return results


def extract_reference_config(ref_path: Path) -> Optional[ReferenceConfig]:
    """Извлекает SPS/PPS (avcC) и частоту кадров из эталонного рабочего MP4."""
    diag = inspect_mp4(ref_path)
    moov_box = next((b for b in diag.boxes if b.box_type == "moov"), None)
    if not moov_box:
        return None

    with ref_path.open("rb") as f:
        f.seek(moov_box.offset + moov_box.header_size)
        moov_data = f.read(moov_box.size - moov_box.header_size)

    cfg = ReferenceConfig()
    avcc_list = _find_boxes_recursive(moov_data, 0, len(moov_data), b"avcC")
    if avcc_list:
        avcc = avcc_list[0]
        if len(avcc) >= 7:
            cfg.nal_length_size = (avcc[4] & 0x03) + 1
            num_sps = avcc[5] & 0x1F
            idx = 6
            for _ in range(num_sps):
                if idx + 2 > len(avcc):
                    break
                sps_len = struct.unpack_from(">H", avcc, idx)[0]
                idx += 2
                if idx + sps_len <= len(avcc):
                    cfg.sps_list.append(avcc[idx : idx + sps_len])
                idx += sps_len
            if idx < len(avcc):
                num_pps = avcc[idx]
                idx += 1
                for _ in range(num_pps):
                    if idx + 2 > len(avcc):
                        break
                    pps_len = struct.unpack_from(">H", avcc, idx)[0]
                    idx += 2
                    if idx + pps_len <= len(avcc):
                        cfg.pps_list.append(avcc[idx : idx + pps_len])
                    idx += pps_len

    # Оцениваем FPS по первому видео-mdhd и stts
    traks = _find_boxes_recursive(moov_data, 0, len(moov_data), b"trak")
    for trak in traks:
        if not _find_boxes_recursive(trak, 0, len(trak), b"avcC"):
            continue
        mdhd_list = _find_boxes_recursive(trak, 0, len(trak), b"mdhd")
        stts_list = _find_boxes_recursive(trak, 0, len(trak), b"stts")
        if mdhd_list and stts_list:
            mdhd = mdhd_list[0]
            stts = stts_list[0]
            version = mdhd[0]
            timescale = (
                struct.unpack_from(">I", mdhd, 20)[0]
                if version == 1 and len(mdhd) >= 24
                else struct.unpack_from(">I", mdhd, 12)[0]
                if len(mdhd) >= 16
                else 0
            )
            if len(stts) >= 16:
                entry_count = struct.unpack_from(">I", stts, 4)[0]
                if entry_count >= 1:
                    sample_delta = struct.unpack_from(">I", stts, 12)[0]
                    if timescale > 0 and sample_delta > 0:
                        fps = timescale / sample_delta
                        if 5.0 <= fps <= 240.0:
                            cfg.fps = round(fps, 3)
        break

    return cfg if cfg.sps_list else None


def patch_mp4_mdat_size(src_path: Path, dst_path: Path) -> bool:
    """Копирует файл и исправляет размер атома mdat, если он равен 0 или выходит за EOF."""
    diag = inspect_mp4(src_path)
    if diag.mdat_offset is None or diag.mdat_header_size != 8:
        return False
    shutil.copy2(src_path, dst_path)
    actual_size = diag.file_size - diag.mdat_offset
    if diag.has_moov:
        moov_box = next((b for b in diag.boxes if b.box_type == "moov"), None)
        if moov_box and moov_box.offset > diag.mdat_offset:
            actual_size = moov_box.offset - diag.mdat_offset
    with dst_path.open("r+b") as f:
        f.seek(diag.mdat_offset)
        f.write(struct.pack(">I", actual_size))
    return True


def extract_h264_from_mdat(
    broken_path: Path,
    out_h264_path: Path,
    ref_cfg: Optional[ReferenceConfig] = None,
    log_cb: Optional[Callable[[str], None]] = None,
) -> tuple[bool, int]:
    """
    Извлекает поток H.264 (Annex-B) из повреждённого MP4 (mdat или сырой дамп).
    Поддерживает AVCC (с эталонным SPS/PPS или без) и Annex-B.
    Возвращает (успех, количество_найденных_кадров).
    """
    diag = inspect_mp4(broken_path)
    start_offset = 0
    end_offset = diag.file_size
    if diag.mdat_offset is not None:
        start_offset = diag.mdat_offset + diag.mdat_header_size
        end_offset = min(diag.file_size, diag.mdat_offset + diag.mdat_size)
        if end_offset <= start_offset:
            end_offset = diag.file_size

    data = broken_path.read_bytes()[start_offset:end_offset]
    if not data:
        return False, 0

    nal_len_size = ref_cfg.nal_length_size if ref_cfg else 4
    start_code = b"\x00\x00\x00\x01"
    frames_found = 0
    wrote_sps = False

    chunks: list[bytes] = []
    if ref_cfg and ref_cfg.sps_list:
        for sps in ref_cfg.sps_list:
            chunks.append(start_code + sps)
        for pps in ref_cfg.pps_list:
            chunks.append(start_code + pps)
        wrote_sps = True

    # Сначала пробуем парсить как AVCC (length-prefixed NAL units)
    pos = 0
    n = len(data)
    valid_nal_types = {1, 2, 3, 4, 5, 6, 7, 8, 9}
    avcc_chunks: list[bytes] = []
    avcc_frames = 0

    while pos + nal_len_size < n:
        if nal_len_size == 4:
            nal_size = struct.unpack_from(">I", data, pos)[0]
        elif nal_len_size == 2:
            nal_size = struct.unpack_from(">H", data, pos)[0]
        else:
            nal_size = data[pos]

        if 1 <= nal_size <= (n - pos - nal_len_size) and nal_size < 16 * 1024 * 1024:
            nal_first = data[pos + nal_len_size]
            forbidden_zero = (nal_first >> 7) & 1
            nal_type = nal_first & 0x1F
            if forbidden_zero == 0 and nal_type in valid_nal_types:
                nal_bytes = data[pos + nal_len_size : pos + nal_len_size + nal_size]
                if nal_type == 7:
                    wrote_sps = True
                if nal_type in (1, 5):
                    avcc_frames += 1
                avcc_chunks.append(start_code + nal_bytes)
                pos += nal_len_size + nal_size
                continue
        pos += 1

    # Если AVCC дал достаточно кадров — сохраняем
    if avcc_frames >= 1 and (wrote_sps or (ref_cfg and ref_cfg.sps_list)):
        out_h264_path.write_bytes(b"".join(chunks + avcc_chunks))
        if log_cb:
            log_cb(f"Извлечено H.264 кадров (AVCC): {avcc_frames}")
        return True, avcc_frames

    # Запасной вариант: поиск Annex-B стартовых кодов 00 00 00 01
    annex_positions: list[int] = []
    idx = 0
    while True:
        found = data.find(start_code, idx)
        if found == -1:
            break
        annex_positions.append(found)
        idx = found + 4

    if len(annex_positions) >= 2:
        annex_out: list[bytes] = list(chunks)
        for i, p in enumerate(annex_positions):
            nxt = annex_positions[i + 1] if i + 1 < len(annex_positions) else n
            nal = data[p + 4 : nxt]
            if nal and ((nal[0] >> 7) & 1) == 0 and (nal[0] & 0x1F) in valid_nal_types:
                if (nal[0] & 0x1F) in (1, 5):
                    frames_found += 1
                annex_out.append(start_code + nal)
        if frames_found > 0:
            out_h264_path.write_bytes(b"".join(annex_out))
            if log_cb:
                log_cb(f"Извлечено H.264 кадров (Annex-B): {frames_found}")
            return True, frames_found

    return False, 0
