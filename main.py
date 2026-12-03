from __future__ import annotations

import argparse
import ctypes
import sys
from pathlib import Path

from src.repair_engine import REPAIR_MODES, diagnose_file, repair_file


def _init_windows_dpi() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "VideoRepairWin11.MediaRecovery.1.0"
        )
    except Exception:
        pass


def run_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="VideoRepairWin11",
        description="Восстановление повреждённых MP4 и AVI файлов",
    )
    parser.add_argument("--cli", action="store_true", help="Запуск в консольном режиме")
    parser.add_argument("input", type=Path, help="Путь к повреждённому файлу")
    parser.add_argument("-o", "--output", type=Path, help="Путь для сохранения результата")
    parser.add_argument(
        "-m",
        "--mode",
        choices=list(REPAIR_MODES.keys()),
        default="auto",
        help="Режим восстановления",
    )
    parser.add_argument("-r", "--ref", type=Path, help="Эталонный рабочий MP4 (опционально)")
    parser.add_argument("--diagnose-only", action="store_true", help="Только диагностика")

    args = parser.parse_args(argv)
    if not args.input.exists():
        print(f"Файл не найден: {args.input}", file=sys.stderr)
        return 2

    if args.diagnose_only:
        diag = diagnose_file(args.input)
        print(f"Формат: {diag.container}")
        print(f"Размер: {diag.size_bytes} Б")
        print(f"ffprobe: {diag.ffprobe_summary}")
        for iss in diag.issues:
            print(f" - {iss}")
        return 0

    out_path = args.output or (args.input.parent / f"{args.input.stem}_repaired{args.input.suffix}")
    res = repair_file(
        source_path=args.input,
        output_path=out_path,
        mode=args.mode,
        reference_path=args.ref,
        log_cb=print,
    )
    if res.success:
        print(f"УСПЕХ ({res.strategy_used}): {res.output_path}")
        return 0
    print(f"ОШИБКА: {res.message}", file=sys.stderr)
    return 1


def main() -> int:
    _init_windows_dpi()
    if "--cli" in sys.argv:
        cli_args = [a for a in sys.argv[1:] if a != "--cli"]
        return run_cli(cli_args)

    from src.gui import launch_gui

    return launch_gui()


if __name__ == "__main__":
    sys.exit(main())
