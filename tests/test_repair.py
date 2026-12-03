from __future__ import annotations

import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from src.avi_repair import inspect_avi
from src.ffmpeg_utils import find_binary, run_ffprobe
from src.mp4_repair import inspect_mp4
from src.repair_engine import diagnose_file, repair_file


FFMPEG = find_binary("ffmpeg")


def _make_sample_mp4(path: Path) -> None:
    subprocess.run(
        [
            FFMPEG,
            "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
            "-t", "2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def _make_sample_avi(path: Path) -> None:
    subprocess.run(
        [
            FFMPEG,
            "-y",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
            "-t", "2",
            "-c:v", "mpeg4", "-q:v", "4",
            "-c:a", "mp3", "-b:a", "96k",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


@unittest.skipIf(not FFMPEG, "ffmpeg не установлен")
class TestVideoRepair(unittest.TestCase):
    def test_mp4_missing_moov_repair_with_reference(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            ref_mp4 = tmp_path / "reference.mp4"
            broken_mp4 = tmp_path / "broken_no_moov.mp4"
            repaired_mp4 = tmp_path / "repaired.mp4"

            _make_sample_mp4(ref_mp4)

            diag = inspect_mp4(ref_mp4)
            mdat_box = next(b for b in diag.boxes if b.box_type == "mdat")
            raw = bytearray(ref_mp4.read_bytes())
            broken_data = bytearray(raw[: mdat_box.offset + mdat_box.size])
            struct.pack_into(">I", broken_data, mdat_box.offset, 0)
            broken_mp4.write_bytes(broken_data)

            broken_probe = run_ffprobe(broken_mp4)
            self.assertIn("error", broken_probe)

            res = repair_file(broken_mp4, repaired_mp4, mode="auto", reference_path=ref_mp4)
            self.assertTrue(res.success, f"Ожидался успех, получено: {res.message}")
            self.assertTrue(repaired_mp4.exists())

            ok_probe = run_ffprobe(repaired_mp4)
            self.assertNotIn("error", ok_probe)
            self.assertTrue(any(s.get("codec_type") == "video" for s in ok_probe.get("streams", [])))

    def test_avi_missing_idx1_and_truncated_repair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            good_avi = tmp_path / "good.avi"
            broken_avi = tmp_path / "broken.avi"
            repaired_avi = tmp_path / "repaired.avi"

            _make_sample_avi(good_avi)
            diag = inspect_avi(good_avi)
            self.assertTrue(diag.is_riff_avi and diag.has_idx1 and diag.idx1_offset is not None)

            raw = bytearray(good_avi.read_bytes()[: diag.idx1_offset - 100])
            struct.pack_into("<I", raw, 4, 0xFFFFFFFF)
            broken_avi.write_bytes(raw)

            b_diag = diagnose_file(broken_avi)
            self.assertEqual(b_diag.container, "avi")
            self.assertGreaterEqual(len(b_diag.issues), 2)

            res = repair_file(broken_avi, repaired_avi, mode="auto")
            self.assertTrue(res.success, f"Ожидался успех, получено: {res.message}")
            self.assertTrue(repaired_avi.exists())

            fixed_diag = inspect_avi(repaired_avi)
            self.assertTrue(fixed_diag.has_idx1)
            ok_probe = run_ffprobe(repaired_avi)
            self.assertNotIn("error", ok_probe)
            self.assertGreaterEqual(len(ok_probe.get("streams", [])), 1)


if __name__ == "__main__":
    unittest.main()
