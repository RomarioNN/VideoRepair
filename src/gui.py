from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QFont, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from src import __version__
from src.ffmpeg_utils import find_binary
from src.repair_engine import (
    REPAIR_MODES,
    SUPPORTED_EXTENSIONS,
    diagnose_file,
    repair_file,
)


WIN11_DARK_QSS = """
QMainWindow, QWidget {
    background-color: #1c1f24;
    color: #f0f3f8;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 13px;
}
QFrame#Card {
    background-color: #252930;
    border: 1px solid #323842;
    border-radius: 10px;
}
QLabel#Title {
    font-size: 20px;
    font-weight: 700;
    color: #ffffff;
}
QLabel#Subtitle {
    font-size: 12px;
    color: #9aa4b2;
}
QPushButton {
    background-color: #2f3540;
    border: 1px solid #3d4552;
    border-radius: 6px;
    padding: 7px 14px;
    color: #f0f3f8;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #3a414e;
    border-color: #4d5768;
}
QPushButton:disabled {
    background-color: #23272e;
    color: #666e7a;
}
QPushButton#PrimaryBtn {
    background-color: #0067c0;
    border: 1px solid #1b7fd6;
    color: #ffffff;
}
QPushButton#PrimaryBtn:hover {
    background-color: #0f76ce;
}
QPushButton#PrimaryBtn:disabled {
    background-color: #1f3d58;
    color: #88a4bd;
}
QPushButton#DangerBtn {
    background-color: #9e2a2b;
    border: 1px solid #b83b3c;
    color: #ffffff;
}
QLineEdit, QComboBox {
    background-color: #1c1f24;
    border: 1px solid #383f4a;
    border-radius: 6px;
    padding: 6px 10px;
    color: #f0f3f8;
}
QTableWidget {
    background-color: #1c1f24;
    border: 1px solid #323842;
    border-radius: 8px;
    gridline-color: #2b3038;
    selection-background-color: #264f78;
}
QHeaderView::section {
    background-color: #252930;
    color: #c5cdd8;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #323842;
    font-weight: 600;
}
QTextEdit {
    background-color: #141619;
    border: 1px solid #2e333c;
    border-radius: 8px;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 12px;
    color: #d4dbe5;
    padding: 6px;
}
QProgressBar {
    background-color: #1c1f24;
    border: 1px solid #323842;
    border-radius: 6px;
    height: 18px;
    text-align: center;
    color: #ffffff;
}
QProgressBar::chunk {
    background-color: #0078d4;
    border-radius: 5px;
}
"""


class RepairWorker(QThread):
    log_signal = Signal(str)
    file_status_signal = Signal(int, str)
    progress_signal = Signal(int, int)
    finished_signal = Signal(int, int)

    def __init__(
        self,
        files: list[Path],
        output_dir: Optional[Path],
        mode: str,
        reference_path: Optional[Path],
    ) -> None:
        super().__init__()
        self.files = files
        self.output_dir = output_dir
        self.mode = mode
        self.reference_path = reference_path
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._cancelled

    def run(self) -> None:
        ok_count = 0
        total = len(self.files)
        for idx, src in enumerate(self.files):
            if self._cancelled:
                self.file_status_signal.emit(idx, "Отменено")
                continue

            self.file_status_signal.emit(idx, "Восстановление...")
            target_dir = self.output_dir if self.output_dir else (src.parent / "repaired")
            out_path = target_dir / f"{src.stem}_repaired{src.suffix.lower()}"

            self.log_signal.emit(f"\n=== [{idx + 1}/{total}] {src.name} ===")
            res = repair_file(
                source_path=src,
                output_path=out_path,
                mode=self.mode,
                reference_path=self.reference_path,
                log_cb=self.log_signal.emit,
                cancel_check=self.is_cancelled,
            )
            if res.success:
                ok_count += 1
                self.file_status_signal.emit(idx, "Готово")
                self.log_signal.emit(f"[OK] {res.message} -> {res.output_path}")
            else:
                self.file_status_signal.emit(idx, "Ошибка")
                self.log_signal.emit(f"[ОШИБКА] {res.message}")

            self.progress_signal.emit(idx + 1, total)

        self.finished_signal.emit(ok_count, total)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"VideoRepair Win11 v{__version__} — Восстановление MP4 и AVI")
        self.resize(980, 700)
        self.setAcceptDrops(True)

        icon_path = self._find_icon()
        if icon_path:
            self.setWindowIcon(QIcon(str(icon_path)))

        self.files: list[Path] = []
        self.worker: Optional[RepairWorker] = None

        self._build_ui()
        self._check_ffmpeg()

    def _find_icon(self) -> Optional[Path]:
        candidates = [
            Path(__file__).resolve().parent.parent / "assets" / "app.ico",
            Path(getattr(sys, "_MEIPASS", "")) / "assets" / "app.ico",
        ]
        for c in candidates:
            if c.is_file():
                return c
        return None

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Заголовок
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        lbl_title = QLabel("VideoRepair для Windows 11")
        lbl_title.setObjectName("Title")
        lbl_sub = QLabel(
            "Перетащите повреждённые MP4, MOV или AVI файлы в окно для диагностики и восстановления"
        )
        lbl_sub.setObjectName("Subtitle")
        title_box.addWidget(lbl_title)
        title_box.addWidget(lbl_sub)
        header.addLayout(title_box)
        header.addStretch()

        self.lbl_ffmpeg = QLabel("FFmpeg: проверка...")
        self.lbl_ffmpeg.setObjectName("Subtitle")
        header.addWidget(self.lbl_ffmpeg)
        root.addLayout(header)

        # Панель файлов
        card_files = QFrame()
        card_files.setObjectName("Card")
        v_files = QVBoxLayout(card_files)
        v_files.setContentsMargins(12, 12, 12, 12)
        v_files.setSpacing(8)

        btn_bar = QHBoxLayout()
        self.btn_add = QPushButton("Добавить файлы...")
        self.btn_add.clicked.connect(self.on_add_files)
        self.btn_clear = QPushButton("Очистить список")
        self.btn_clear.clicked.connect(self.on_clear)
        btn_bar.addWidget(self.btn_add)
        btn_bar.addWidget(self.btn_clear)
        btn_bar.addStretch()
        v_files.addLayout(btn_bar)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Файл", "Формат", "Диагностика", "Статус"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 230)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        v_files.addWidget(self.table)
        root.addWidget(card_files, stretch=3)

        # Настройки восстановления
        card_opts = QFrame()
        card_opts.setObjectName("Card")
        v_opts = QVBoxLayout(card_opts)
        v_opts.setContentsMargins(12, 12, 12, 12)
        v_opts.setSpacing(8)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Режим:"))
        self.combo_mode = QComboBox()
        for key, label in REPAIR_MODES.items():
            self.combo_mode.addItem(label, key)
        row1.addWidget(self.combo_mode, stretch=1)

        row1.addWidget(QLabel("Эталон MP4 (опц.):"))
        self.edit_ref = QLineEdit()
        self.edit_ref.setPlaceholderText("Рабочий файл с той же камеры (для MP4 без moov)")
        row1.addWidget(self.edit_ref, stretch=1)
        btn_ref = QPushButton("Выбрать...")
        btn_ref.clicked.connect(self.on_pick_ref)
        row1.addWidget(btn_ref)
        v_opts.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Папка сохранения:"))
        self.edit_out = QLineEdit()
        self.edit_out.setPlaceholderText("По умолчанию: папка repaired рядом с исходным файлом")
        row2.addWidget(self.edit_out, stretch=1)
        btn_out = QPushButton("Обзор...")
        btn_out.clicked.connect(self.on_pick_out)
        row2.addWidget(btn_out)
        v_opts.addLayout(row2)

        root.addWidget(card_opts)

        # Прогресс и кнопки запуска
        act_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setValue(0)
        act_row.addWidget(self.progress, stretch=1)

        self.btn_open_out = QPushButton("Открыть папку")
        self.btn_open_out.clicked.connect(self.on_open_output_dir)
        act_row.addWidget(self.btn_open_out)

        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setObjectName("DangerBtn")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.on_cancel)
        act_row.addWidget(self.btn_cancel)

        self.btn_start = QPushButton("Восстановить файлы")
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_start.clicked.connect(self.on_start)
        act_row.addWidget(self.btn_start)
        root.addLayout(act_row)

        # Лог
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(140)
        root.addWidget(self.log_box, stretch=2)

    def _check_ffmpeg(self) -> None:
        ff = find_binary("ffmpeg")
        if ff:
            self.lbl_ffmpeg.setText(f"FFmpeg найден: {Path(ff).name}")
        else:
            self.lbl_ffmpeg.setText("FFmpeg НЕ НАЙДЕН (поместите ffmpeg.exe в bin/)")
            self.lbl_ffmpeg.setStyleSheet("color: #f28b82;")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls()]
        self._add_paths([p for p in paths if p.is_file()])

    def on_add_files(self) -> None:
        selected, _ = QFileDialog.getOpenFileNames(
            self,
            "Выберите повреждённые видеофайлы",
            "",
            "Видео (*.mp4 *.avi *.mov *.m4v);;Все файлы (*.*)",
        )
        self._add_paths([Path(p) for p in selected])

    def _add_paths(self, paths: list[Path]) -> None:
        for p in paths:
            if p in self.files:
                continue
            if p.suffix.lower() not in SUPPORTED_EXTENSIONS:
                self.log_box.append(f"Пропущен неподдерживаемый формат: {p.name}")
                continue
            self.files.append(p)
            diag = diagnose_file(p)
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.table.setItem(row, 0, QTableWidgetItem(p.name))
            self.table.setItem(row, 1, QTableWidgetItem(diag.container.upper()))
            issue_text = "; ".join(diag.issues) if diag.issues else diag.ffprobe_summary
            self.table.setItem(row, 2, QTableWidgetItem(issue_text))
            self.table.setItem(row, 3, QTableWidgetItem("Ожидает"))

    def on_clear(self) -> None:
        self.files.clear()
        self.table.setRowCount(0)
        self.progress.setValue(0)

    def on_pick_ref(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите эталонный рабочий MP4", "", "MP4/MOV (*.mp4 *.mov *.m4v)"
        )
        if path:
            self.edit_ref.setText(path)

    def on_pick_out(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку для сохранения")
        if folder:
            self.edit_out.setText(folder)

    def on_open_output_dir(self) -> None:
        out_text = self.edit_out.text().strip()
        if out_text:
            target = Path(out_text)
        elif self.files:
            target = self.files[0].parent / "repaired"
        else:
            target = Path.home()
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)])

    def on_start(self) -> None:
        if not self.files:
            QMessageBox.information(self, "Нет файлов", "Добавьте хотя бы один MP4 или AVI файл.")
            return
        mode = self.combo_mode.currentData()
        ref = Path(self.edit_ref.text().strip()) if self.edit_ref.text().strip() else None
        out_dir = Path(self.edit_out.text().strip()) if self.edit_out.text().strip() else None

        self.progress.setMaximum(len(self.files))
        self.progress.setValue(0)
        self.btn_start.setEnabled(False)
        self.btn_add.setEnabled(False)
        self.btn_clear.setEnabled(False)
        self.btn_cancel.setEnabled(True)

        self.worker = RepairWorker(list(self.files), out_dir, mode, ref)
        self.worker.log_signal.connect(self.log_box.append)
        self.worker.file_status_signal.connect(self._update_status)
        self.worker.progress_signal.connect(self._update_progress)
        self.worker.finished_signal.connect(self._on_finished)
        self.worker.start()

    def on_cancel(self) -> None:
        if self.worker:
            self.worker.cancel()
            self.log_box.append("Запрос отмены...")

    def _update_status(self, row: int, status: str) -> None:
        self.table.setItem(row, 3, QTableWidgetItem(status))

    def _update_progress(self, done: int, total: int) -> None:
        self.progress.setMaximum(total)
        self.progress.setValue(done)

    def _on_finished(self, ok_count: int, total: int) -> None:
        self.btn_start.setEnabled(True)
        self.btn_add.setEnabled(True)
        self.btn_clear.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.log_box.append(f"\nЗавершено: успешно восстановлено {ok_count} из {total}.")
        QMessageBox.information(
            self,
            "Готово",
            f"Обработка завершена.\nУспешно восстановлено: {ok_count} из {total}.",
        )


def launch_gui() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(WIN11_DARK_QSS)
    app.setFont(QFont("Segoe UI", 10))
    win = MainWindow()
    win.show()
    return app.exec()
