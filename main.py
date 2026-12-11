"""Deadlock Moments — интерфейс (PySide6). Логика захвата и распознавания — в core.py."""
import sys, os, time, threading, subprocess
from datetime import datetime
from pathlib import Path

import cv2

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QSize
from PySide6.QtGui import QFont, QImage, QPixmap, QIcon, QAction, QShortcut, QKeySequence, QColor
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QLineEdit, QSpinBox, QDoubleSpinBox, QGroupBox, QFormLayout, QTextEdit,
    QFileDialog, QMessageBox, QComboBox, QCheckBox, QTabWidget, QListWidget, QListWidgetItem,
    QListView, QAbstractItemView, QRadioButton, QButtonGroup, QProgressBar, QScrollArea,
    QMenu, QFrame, QSizePolicy,
)

import core
from core import (
    DATA_DIR, USER_TEMPLATES, LOG_PATH, EVENT_TITLES, EVENT_FOLDERS, IS_WIN,
    ScreenRecorder, EventDetector, load_config, save_config, list_windows, grab_source_frame,
    imread_u, imwrite_u, template_files, make_video_thumb, file_log,
)

RESTART_KEYS = ("fps", "quality", "buffer_seconds", "audio_enabled")
MEM_PER_FRAME_KB = {"Низкое": 60, "Среднее": 110, "Высокое": 250}   # ориентир для 1080p


# ----------------------------------------------------------------------------
# Вспомогательное
# ----------------------------------------------------------------------------
def open_path(path):
    path = str(path)
    try:
        if IS_WIN:
            os.startfile(path)  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as exc:
        file_log(f"open_path failed: {exc!r}")


def reveal_path(path):
    if IS_WIN:
        subprocess.Popen(["explorer", "/select,", os.path.normpath(str(path))])
    else:
        open_path(Path(path).parent)


def to_pixmap(frame_bgr):
    rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    return QPixmap.fromImage(QImage(rgb.data, w, h, w * 3, QImage.Format.Format_RGB888))


def fmt_duration(sec):
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


def fmt_size(num):
    return f"{num / 1048576:.1f} МБ" if num < 1073741824 else f"{num / 1073741824:.2f} ГБ"


def scrollable(widget):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(widget)
    return area


def hint(text):
    label = QLabel(text)
    label.setObjectName("hint")
    label.setWordWrap(True)
    return label


def select_roi(image):
    """Выделение фрагмента мышью; крупные скриншоты уменьшаются под экран, координаты пересчитываются."""
    h, w = image.shape[:2]
    k = min(1.0, 1600.0 / w, 900.0 / h)
    view = cv2.resize(image, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else image
    x, y, rw, rh = cv2.selectROI("Select HUD element - ENTER to confirm, ESC to cancel", view, showCrosshair=False, fromCenter=False)
    cv2.destroyAllWindows()
    x, y, rw, rh = int(x / k), int(y / k), int(rw / k), int(rh / k)
    return (x, y, rw, rh) if rw >= 8 and rh >= 8 else None


# ----------------------------------------------------------------------------
# Фоновая загрузка миниатюр
# ----------------------------------------------------------------------------
class ThumbWorker(QThread):
    ready = Signal(str, str, float)   # путь клипа, путь миниатюры, длительность

    def __init__(self, paths):
        super().__init__()
        self.paths = list(paths)
        self.cancelled = False

    def run(self):
        for p in self.paths:
            if self.cancelled:
                return
            try:
                thumb, dur = make_video_thumb(p)
                self.ready.emit(str(p), str(thumb) if thumb else "", float(dur))
            except Exception as exc:
                file_log(f"thumb failed {p}: {exc!r}")


# ----------------------------------------------------------------------------
# Вкладка «Галерея»
# ----------------------------------------------------------------------------
class GalleryTab(QWidget):
    ICON = QSize(240, 135)

    def __init__(self, get_output_dir, log):
        super().__init__()
        self.get_output_dir, self.log = get_output_dir, log
        self.clips = []            # (mtime, kind, path, size)
        self.items = {}            # str(path) -> item
        self.icons = {}            # str(path) -> QIcon
        self.durations = {}        # str(path) -> сек
        self.meta = {}             # str(path) -> (mtime, kind, size)
        self.worker = None

        top = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.addItem("Все клипы", "all")
        for kind in ("kill", "death", "manual"):
            self.filter.addItem({"kill": "Убийства", "death": "Смерти", "manual": "Вручную"}[kind], kind)
        self.filter.currentIndexChanged.connect(self.populate)
        refresh = QPushButton("Обновить")
        refresh.clicked.connect(self.refresh)
        folder = QPushButton("Открыть папку")
        folder.clicked.connect(lambda: self.open_folder())
        self.summary = QLabel("")
        self.summary.setObjectName("hint")
        top.addWidget(QLabel("Показать:"))
        top.addWidget(self.filter)
        top.addWidget(refresh)
        top.addWidget(folder)
        top.addStretch()
        top.addWidget(self.summary)

        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setResizeMode(QListView.ResizeMode.Adjust)
        self.list.setMovement(QListView.Movement.Static)
        self.list.setIconSize(self.ICON)
        self.list.setGridSize(QSize(262, 205))
        self.list.setWordWrap(True)
        self.list.setUniformItemSizes(True)
        self.list.setSpacing(4)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self.context_menu)
        self.list.itemDoubleClicked.connect(lambda item: open_path(item.data(Qt.ItemDataRole.UserRole)))
        sc = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.list)
        sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        sc.activated.connect(self.delete_selected)

        self.empty = QLabel("Клипов пока нет.\nОни появятся здесь после первого убийства, смерти или ручного сохранения.")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setObjectName("hint")

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.empty, 1)
        layout.addWidget(hint("Двойной щелчок — открыть в плеере по умолчанию. ПКМ — меню, Delete — удалить выбранные."))

    # --- данные
    def refresh(self):
        out = Path(self.get_output_dir())
        clips = []
        for kind, name in EVENT_FOLDERS.items():
            folder = out / name
            if folder.is_dir():
                for p in folder.glob("*.mp4"):
                    try:
                        st = p.stat()
                        clips.append((st.st_mtime, kind, p, st.st_size))
                    except OSError:
                        pass
        clips.sort(key=lambda c: c[0], reverse=True)
        self.clips = clips
        self.populate()

    def populate(self, *_):
        if self.worker:
            self.worker.cancelled = True
        want = self.filter.currentData()
        self.list.clear()
        self.items.clear()
        placeholder = QPixmap(self.ICON)
        placeholder.fill(QColor("#1b202b"))
        todo, shown, total = [], 0, 0
        for mtime, kind, path, size in self.clips:
            if want != "all" and kind != want:
                continue
            key = str(path)
            item = QListWidgetItem(self.icons.get(key, QIcon(placeholder)), self.item_text(mtime, kind, size, key))
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.meta[key] = (mtime, kind, size)
            item.setToolTip(key)
            self.list.addItem(item)
            self.items[key] = item
            shown += 1
            total += size
            if key not in self.icons:
                todo.append(path)
        self.empty.setVisible(shown == 0)
        self.list.setVisible(shown != 0)
        self.summary.setText(f"Клипов: {shown} · {fmt_size(total)}")
        if todo:
            self.worker = ThumbWorker(todo)
            self.worker.ready.connect(self.on_thumb)
            self.worker.start()

    def item_text(self, mtime, kind, size, key):
        dur = self.durations.get(key)
        parts = [EVENT_TITLES.get(kind, kind)]
        if dur:
            parts.append(fmt_duration(dur))
        parts.append(fmt_size(size))
        return f"{datetime.fromtimestamp(mtime):%d.%m.%Y %H:%M:%S}\n" + " · ".join(parts)

    def on_thumb(self, path, thumb, dur):
        self.durations[path] = dur
        item = self.items.get(path)
        pix = QPixmap(thumb) if thumb else QPixmap()
        if not pix.isNull():
            pix = pix.scaled(self.ICON, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.icons[path] = QIcon(pix)
        if item is not None:
            if path in self.icons:
                item.setIcon(self.icons[path])
            mtime, kind, size = self.meta[path]
            item.setText(self.item_text(mtime, kind, size, path))

    # --- действия
    def selected_paths(self):
        return [i.data(Qt.ItemDataRole.UserRole) for i in self.list.selectedItems()]

    def open_folder(self, path=None):
        target = Path(path) if path else Path(self.get_output_dir())
        target.mkdir(parents=True, exist_ok=True)
        open_path(target)

    def context_menu(self, pos):
        paths = self.selected_paths()
        if not paths:
            return
        menu = QMenu(self)
        a_open = QAction("Открыть", menu)
        a_show = QAction("Показать в папке", menu)
        a_copy = QAction("Копировать путь", menu)
        a_del = QAction(f"Удалить ({len(paths)})…", menu)
        a_open.triggered.connect(lambda: open_path(paths[0]))
        a_show.triggered.connect(lambda: reveal_path(paths[0]))
        a_copy.triggered.connect(lambda: QApplication.clipboard().setText("\n".join(paths)))
        a_del.triggered.connect(self.delete_selected)
        for a in (a_open, a_show, a_copy):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction(a_del)
        menu.exec(self.list.viewport().mapToGlobal(pos))

    def delete_selected(self):
        paths = self.selected_paths()
        if not paths:
            return
        text = f"Удалить выбранные клипы ({len(paths)}) без возможности восстановления?"
        if QMessageBox.question(self, "Удаление клипов", text) != QMessageBox.StandardButton.Yes:
            return
        failed = 0
        for p in paths:
            try:
                os.remove(p)
            except OSError as exc:
                failed += 1
                self.log(f"Не удалось удалить {p}: {exc}")
        if failed:
            QMessageBox.warning(self, "Удаление", f"Не удалось удалить файлов: {failed}. Возможно, они открыты в плеере.")
        self.refresh()


# ----------------------------------------------------------------------------
# Список шаблонов HUD
# ----------------------------------------------------------------------------
class TemplateList(QListWidget):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setIconSize(QSize(96, 72))
        self.setGridSize(QSize(112, 88))
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setMinimumHeight(110)

    def reload(self):
        self.clear()
        for path in template_files(self.kind):
            img = imread_u(path)
            if img is None:
                continue
            pix = to_pixmap(img).scaled(QSize(96, 72), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            item = QListWidgetItem(QIcon(pix), "")
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(f"{path.name}\n{img.shape[1]}×{img.shape[0]} px")
            self.addItem(item)


# ----------------------------------------------------------------------------
# Главное окно
# ----------------------------------------------------------------------------
class MainWindow(QMainWindow):
    log_signal = Signal(str)
    status_signal = Signal(str)
    scores_signal = Signal(float, float)
    event_signal = Signal(str, str)
    clip_signal = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Deadlock Moments")
        self.setMinimumSize(1020, 720)
        self.config = load_config()
        self.recorder = None
        self.detector = None
        self.pending = set()
        self.pending_lock = threading.Lock()
        self.counts = {"kill": 0, "death": 0, "manual": 0}
        self.run_snapshot = None
        self.roi_help_shown = False
        self.loading = True       # пока строится UI, изменения не сохраняем

        self.log_signal.connect(self.add_log)
        self.status_signal.connect(self.add_log)
        self.scores_signal.connect(self.on_scores)
        self.event_signal.connect(self.handle_event)
        self.clip_signal.connect(self.on_clip_saved)

        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(600)
        self.save_timer.timeout.connect(self.flush_settings)

        self.build_ui()
        self.apply_style()
        self.refresh_window_list()
        self.refresh_templates()
        self.loading = False
        self.settings_changed()

        self.tick_timer = QTimer(self)
        self.tick_timer.setInterval(250)
        self.tick_timer.timeout.connect(self.on_tick)
        self.tick_timer.start()
        QTimer.singleShot(200, self.gallery.refresh)
        self.add_log("Готово. OBS и Tesseract не требуются. Выберите источник на вкладке «Захват экрана» и нажмите «Запустить».")

    # ---------------------------------------------------------------- UI
    def build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setSpacing(10)

        header = QHBoxLayout()
        titlebox = QVBoxLayout()
        title = QLabel("DEADLOCK MOMENTS")
        title.setObjectName("title")
        subtitle = QLabel("Автоматическая запись игровых моментов — без OBS")
        subtitle.setObjectName("subtitle")
        titlebox.addWidget(title)
        titlebox.addWidget(subtitle)
        header.addLayout(titlebox)
        header.addStretch()
        self.status_label = QLabel("● Остановлено")
        self.status_label.setObjectName("status")
        self.manual_btn = QPushButton("Сохранить момент")
        self.manual_btn.setToolTip("Сохранить последние секунды из буфера прямо сейчас")
        self.manual_btn.setEnabled(False)
        self.manual_btn.clicked.connect(self.save_manual)
        self.start_btn = QPushButton("Запустить")
        self.start_btn.setObjectName("primary")
        self.start_btn.clicked.connect(self.toggle_run)
        header.addWidget(self.status_label)
        header.addSpacing(12)
        header.addWidget(self.manual_btn)
        header.addWidget(self.start_btn)
        layout.addLayout(header)

        self.build_widgets()
        self.tabs = QTabWidget()
        self.gallery = GalleryTab(lambda: self.output.text().strip() or self.config["output_dir"], self.add_log)
        self.tabs.addTab(self.build_dashboard_tab(), "Запись")
        self.tabs.addTab(self.gallery, "Галерея")
        self.tabs.addTab(scrollable(self.build_capture_tab()), "Захват экрана")
        self.tabs.addTab(scrollable(self.build_params_tab()), "Параметры захвата")
        self.tabs.addTab(scrollable(self.build_recognition_tab()), "Распознавание")
        self.tabs.addTab(self.build_log_tab(), "Журнал")
        self.tabs.currentChanged.connect(self.on_tab_changed)
        layout.addWidget(self.tabs, 1)

    def build_widgets(self):
        """Все поля настроек создаются один раз и раскладываются по вкладкам."""
        c = self.config

        def spin(lo, hi, val):
            w = QSpinBox()
            w.setRange(lo, hi)
            w.setValue(int(val))
            w.setKeyboardTracking(False)
            return w

        def dspin(lo, hi, val, step, dec):
            w = QDoubleSpinBox()
            w.setRange(lo, hi)
            w.setSingleStep(step)
            w.setDecimals(dec)
            w.setValue(float(val))
            w.setKeyboardTracking(False)
            return w

        # источник
        self.radio_game = QRadioButton("Окно игры Deadlock")
        self.radio_window = QRadioButton("Выбранное окно")
        self.radio_monitor = QRadioButton("Весь монитор")
        self.mode_group = QButtonGroup(self)
        for r in (self.radio_game, self.radio_window, self.radio_monitor):
            self.mode_group.addButton(r)
        {"game": self.radio_game, "window": self.radio_window, "monitor": self.radio_monitor}.get(c.get("capture_mode"), self.radio_game).setChecked(True)
        self.window_combo = QComboBox()
        self.window_combo.setMinimumWidth(320)
        self.refresh_windows_btn = QPushButton("Обновить список")
        self.refresh_windows_btn.clicked.connect(self.refresh_window_list)
        self.monitor_combo = QComboBox()
        self.fill_monitors()
        self.client_only = QCheckBox("Только область игры (без рамки и заголовка окна)")
        self.client_only.setChecked(bool(c.get("client_only", True)))
        self.check_btn = QPushButton("Проверить источник")
        self.check_btn.clicked.connect(self.check_source)
        self.check_preview = QLabel("Нажмите «Проверить источник», чтобы увидеть, что будет записано.")
        self.check_preview.setObjectName("preview")
        self.check_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.check_preview.setMinimumSize(480, 270)
        self.check_preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.check_info = QLabel("")
        self.check_info.setWordWrap(True)

        # параметры
        self.fps = QComboBox()
        self.fps.addItems(["15", "30", "45", "60"])
        self.fps.setCurrentText(str(c["fps"]))
        self.quality = QComboBox()
        self.quality.addItems(["Низкое", "Среднее", "Высокое"])
        self.quality.setCurrentText(c["quality"])
        self.buffer = spin(10, 90, c["buffer_seconds"])
        self.clip = spin(5, int(c["buffer_seconds"]), c["clip_seconds"])
        self.post = spin(0, 15, c["post_event_seconds"])
        self.audio_enabled = QCheckBox("Записывать системный звук (WASAPI loopback)")
        self.audio_enabled.setChecked(bool(c.get("audio_enabled", True)))
        self.show_preview = QCheckBox("Показывать живой предпросмотр на вкладке «Запись»")
        self.show_preview.setChecked(bool(c.get("show_preview", True)))
        self.output = QLineEdit(c["output_dir"])
        self.mem_label = QLabel("")
        self.mem_label.setWordWrap(True)
        self.restart_note = QLabel("⟳ Эти параметры применятся при следующем запуске записи.")
        self.restart_note.setObjectName("warn")
        self.restart_note.setVisible(False)

        # распознавание
        self.threshold = dspin(0.60, 0.99, c.get("template_threshold", 0.84), 0.01, 2)
        self.detect_scale = QComboBox()
        self.detect_scale.addItem("Точно (100%) — нагрузка выше", 1.0)
        self.detect_scale.addItem("Быстро (50%) — рекомендуется", 0.5)
        self.detect_scale.addItem("Очень быстро (35%) — мелкие значки хуже", 0.35)
        idx = min(range(3), key=lambda i: abs(self.detect_scale.itemData(i) - float(c.get("detect_scale", 0.5))))
        self.detect_scale.setCurrentIndex(idx)
        self.interval = dspin(0.1, 10, c["scan_interval"], 0.1, 1)
        self.cooldown = spin(1, 120, c["cooldown_seconds"])
        self.confirmations = spin(1, 5, c.get("event_confirmations", 2))
        self.roi_x = spin(0, 99, c.get("roi_x", 0))
        self.roi_y = spin(0, 99, c.get("roi_y", 0))
        self.roi_w = spin(1, 100, c.get("roi_w", 100))
        self.roi_h = spin(1, 100, c.get("roi_h", 100))
        self.kill_list, self.death_list = TemplateList("kill"), TemplateList("death")

        # любое изменение → автосохранение и применение «вживую»
        for w in (self.radio_game, self.radio_window, self.radio_monitor, self.client_only, self.audio_enabled, self.show_preview):
            w.toggled.connect(self.settings_changed)
        for w in (self.window_combo, self.monitor_combo, self.fps, self.quality, self.detect_scale):
            w.currentIndexChanged.connect(self.settings_changed)
        for w in (self.buffer, self.clip, self.post, self.cooldown, self.confirmations, self.roi_x, self.roi_y, self.roi_w, self.roi_h, self.threshold, self.interval):
            w.valueChanged.connect(self.settings_changed)
        self.output.textChanged.connect(self.settings_changed)

    def fill_monitors(self):
        self.monitor_combo.clear()
        try:
            import mss
            with mss.mss() as sct:
                for i, m in enumerate(sct.monitors[1:], start=1):
                    self.monitor_combo.addItem(f"Монитор {i} — {m['width']}×{m['height']}", i)
        except Exception:
            for i in range(1, 5):
                self.monitor_combo.addItem(f"Монитор {i}", i)
        idx = self.monitor_combo.findData(int(self.config.get("monitor", 1)))
        self.monitor_combo.setCurrentIndex(max(0, idx))

    # --- вкладка «Запись»
    def build_dashboard_tab(self):
        page = QWidget()
        lay = QHBoxLayout(page)
        self.preview = QLabel("Предпросмотр появится после запуска записи.")
        self.preview.setObjectName("preview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(520, 292)
        self.preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        lay.addWidget(self.preview, 1)

        side = QVBoxLayout()
        state = QGroupBox("Состояние")
        form = QFormLayout(state)
        self.v_source, self.v_fps, self.v_audio = QLabel("—"), QLabel("—"), QLabel("—")
        self.v_source.setWordWrap(True)
        self.buffer_bar = QProgressBar()
        self.buffer_bar.setFormat("%v / %m сек.")
        self.v_mem = QLabel("—")
        form.addRow("Источник", self.v_source)
        form.addRow("Частота кадров", self.v_fps)
        form.addRow("Буфер", self.buffer_bar)
        form.addRow("ОЗУ буфера", self.v_mem)
        form.addRow("Звук", self.v_audio)
        side.addWidget(state)

        rec = QGroupBox("Распознавание (текущее совпадение)")
        rl = QVBoxLayout(rec)
        self.kill_bar, self.death_bar = QProgressBar(), QProgressBar()
        for bar in (self.kill_bar, self.death_bar):
            bar.setRange(0, 100)
            bar.setProperty("hit", False)
        self.kill_label, self.death_label = QLabel("Убийство"), QLabel("Смерть")
        for w in (self.kill_label, self.kill_bar, self.death_label, self.death_bar):
            rl.addWidget(w)
        rl.addWidget(hint("Зелёная полоса — совпадение выше порога. Порог настраивается на вкладке «Распознавание»."))
        side.addWidget(rec)

        stats = QGroupBox("За эту сессию")
        sl = QHBoxLayout(stats)
        self.c_kill, self.c_death, self.c_manual = QLabel("0"), QLabel("0"), QLabel("0")
        for name, lbl in (("Убийства", self.c_kill), ("Смерти", self.c_death), ("Вручную", self.c_manual)):
            box = QVBoxLayout()
            lbl.setObjectName("counter")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cap = QLabel(name)
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cap.setObjectName("hint")
            box.addWidget(lbl)
            box.addWidget(cap)
            sl.addLayout(box)
        side.addWidget(stats)

        recent = QGroupBox("Последние клипы")
        rv = QVBoxLayout(recent)
        self.recent = QListWidget()
        self.recent.setMaximumHeight(110)
        self.recent.itemDoubleClicked.connect(lambda i: open_path(i.data(Qt.ItemDataRole.UserRole)))
        rv.addWidget(self.recent)
        side.addWidget(recent)
        side.addStretch()

        holder = QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(330)
        lay.addWidget(holder)
        return page

    # --- вкладка «Захват экрана»
    def build_capture_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        src = QGroupBox("Источник захвата")
        g = QGridLayout(src)
        g.addWidget(self.radio_game, 0, 0)
        g.addWidget(hint("Окно игры ищется автоматически по процессу deadlock.exe. Игра — в оконном или безрамочном режиме."), 0, 1, 1, 2)
        g.addWidget(self.radio_window, 1, 0)
        g.addWidget(self.window_combo, 1, 1)
        g.addWidget(self.refresh_windows_btn, 1, 2)
        g.addWidget(self.radio_monitor, 2, 0)
        g.addWidget(self.monitor_combo, 2, 1)
        g.addWidget(self.client_only, 3, 0, 1, 3)
        g.setColumnStretch(1, 1)
        lay.addWidget(src)

        check = QGroupBox("Проверка")
        cl = QVBoxLayout(check)
        row = QHBoxLayout()
        row.addWidget(self.check_btn)
        row.addWidget(self.check_info, 1)
        cl.addLayout(row)
        cl.addWidget(self.check_preview, 1)
        lay.addWidget(check, 1)
        lay.addWidget(hint("Захват идёт по прямоугольнику окна/монитора (как «Захват окна» в OBS), а не через DirectX. "
                           "Эксклюзивный полноэкранный режим может не захватываться — переключите игру в безрамочный режим."))
        return page

    # --- вкладка «Параметры захвата»
    def build_params_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)

        video = QGroupBox("Видео и звук")
        f = QFormLayout(video)
        f.addRow("Частота кадров (FPS)", self.fps)
        f.addRow("Качество / разрешение", self.quality)
        f.addRow(self.audio_enabled)
        lay.addWidget(video)

        buf = QGroupBox("Буфер и клипы")
        f = QFormLayout(buf)
        f.addRow("Размер кольцевого буфера (сек.)", self.buffer)
        f.addRow("Длительность клипа (сек.)", self.clip)
        f.addRow("Задержка после события (сек.)", self.post)
        f.addRow(self.mem_label)
        f.addRow(hint("Клип — это последние N секунд буфера на момент сохранения. После события приложение ждёт «задержку», "
                      "чтобы в ролик попало продолжение, затем сохраняет файл."))
        lay.addWidget(buf)

        out = QGroupBox("Папка сохранения")
        ol = QHBoxLayout(out)
        browse = QPushButton("Выбрать…")
        browse.clicked.connect(self.pick_output)
        openf = QPushButton("Открыть")
        openf.clicked.connect(lambda: self.gallery.open_folder())
        ol.addWidget(self.output, 1)
        ol.addWidget(browse)
        ol.addWidget(openf)
        lay.addWidget(out)

        ui = QGroupBox("Интерфейс")
        ul = QVBoxLayout(ui)
        ul.addWidget(self.show_preview)
        lay.addWidget(ui)
        lay.addWidget(self.restart_note)
        lay.addStretch()
        return page

    # --- вкладка «Распознавание»
    def build_recognition_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)

        tpl = QGroupBox("Шаблоны HUD")
        tl = QHBoxLayout(tpl)
        for kind, title, widget in (("kill", "Убийство", self.kill_list), ("death", "Смерть", self.death_list)):
            col = QVBoxLayout()
            col.addWidget(QLabel(f"<b>{title}</b>"))
            col.addWidget(widget)
            row = QHBoxLayout()
            b1, b2, b3 = QPushButton("Из файла…"), QPushButton("С экрана…"), QPushButton("Удалить")
            b1.clicked.connect(lambda _=False, k=kind: self.add_template_file(k))
            b2.clicked.connect(lambda _=False, k=kind: self.add_template_screen(k))
            b3.clicked.connect(lambda _=False, k=kind: self.delete_templates(k))
            for b in (b1, b2, b3):
                row.addWidget(b)
            col.addLayout(row)
            tl.addLayout(col)
        lay.addWidget(tpl)
        lay.addWidget(hint("Выделяйте рамкой только уникальную графику события (значок, эмблему, плашку) — без фона и постоянных элементов HUD. "
                           "Лучше 2–5 вариантов на каждый тип. «С экрана…»: окно свернётся, через 4 секунды будет снят кадр источника."))

        par = QGroupBox("Параметры поиска")
        f = QFormLayout(par)
        f.addRow("Порог совпадения", self.threshold)
        f.addRow("Скорость поиска", self.detect_scale)
        f.addRow("Интервал поиска (сек.)", self.interval)
        f.addRow("Подтверждений подряд", self.confirmations)
        f.addRow("Защита от повторов (сек.)", self.cooldown)
        roi = QHBoxLayout()
        for name, w in (("X", self.roi_x), ("Y", self.roi_y), ("Ширина", self.roi_w), ("Высота", self.roi_h)):
            roi.addWidget(QLabel(name))
            roi.addWidget(w)
        reset = QPushButton("Весь экран")
        reset.clicked.connect(self.reset_roi)
        roi.addWidget(reset)
        f.addRow("Область поиска HUD (% кадра)", roi)
        f.addRow(hint("Рамка области показывается на живом предпросмотре. Сужение области снижает нагрузку и ложные срабатывания. "
                      "Начните с порога 0.84: пропускает события — снижайте, ложные срабатывания — повышайте. Параметры применяются сразу."))
        lay.addWidget(par)
        lay.addStretch()
        return page

    # --- вкладка «Журнал»
    def build_log_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        row = QHBoxLayout()
        clear = QPushButton("Очистить")
        clear.clicked.connect(self.log_view.clear)
        data = QPushButton("Папка данных")
        data.clicked.connect(lambda: open_path(DATA_DIR))
        logf = QPushButton("Файл журнала")
        logf.clicked.connect(lambda: open_path(LOG_PATH) if LOG_PATH.exists() else None)
        for b in (clear, data, logf):
            row.addWidget(b)
        row.addStretch()
        lay.addLayout(row)
        lay.addWidget(self.log_view, 1)
        return page

    def apply_style(self):
        self.setStyleSheet("""
        QMainWindow,QWidget{background:#11141b;color:#e8ebf2;font-family:'Segoe UI';font-size:10pt}
        QScrollArea{background:transparent}
        QLabel#title{font-size:22pt;font-weight:800;letter-spacing:1px;color:#f3f5fa}
        QLabel#subtitle,QLabel#hint{color:#929bad;font-size:9pt}
        QLabel#status{font-weight:700;color:#929bad}
        QLabel#warn{color:#e6a45c;font-weight:600}
        QLabel#counter{font-size:20pt;font-weight:800;color:#f3f5fa}
        QLabel#preview{background:#0c0f15;border:1px solid #303747;border-radius:9px;color:#687184}
        QTabWidget::pane{border:1px solid #303747;border-radius:9px;top:-1px}
        QTabBar::tab{background:#1b202b;color:#929bad;padding:10px 18px;border:1px solid #303747;border-bottom:none;border-top-left-radius:8px;border-top-right-radius:8px;margin-right:3px;font-weight:650}
        QTabBar::tab:selected{background:#293142;color:#ffffff;border-bottom:2px solid #b63d48}
        QTabBar::tab:hover{color:#ffffff}
        QGroupBox{border:1px solid #303747;border-radius:9px;margin-top:12px;padding:14px 12px 10px 12px;font-weight:700}
        QGroupBox::title{subcontrol-origin:margin;left:12px;padding:0 5px;color:#cbd2df}
        QLineEdit,QSpinBox,QDoubleSpinBox,QComboBox{background:#1b202b;border:1px solid #394255;border-radius:6px;padding:6px;color:#f2f4f8}
        QComboBox QAbstractItemView{background:#1b202b;color:#f2f4f8;selection-background-color:#354158;border:1px solid #394255}
        QTextEdit{background:#0c0f15;border:1px solid #303747;border-radius:7px;padding:8px;color:#cbd2df}
        QListWidget{background:#0c0f15;border:1px solid #303747;border-radius:7px;padding:4px;color:#cbd2df}
        QListWidget::item{border-radius:8px;padding:4px}
        QListWidget::item:selected{background:#293142;border:1px solid #b63d48;color:#ffffff}
        QListWidget::item:hover{background:#1b202b}
        QPushButton{background:#293142;border:1px solid #3b465b;border-radius:7px;padding:8px 14px;font-weight:650}
        QPushButton:hover{background:#354158} QPushButton:disabled{color:#687184;background:#1b202b}
        QPushButton#primary{background:#b63d48;border-color:#d34d59;color:white;min-width:130px}
        QPushButton#primary:hover{background:#ca4a56}
        QPushButton#stop{background:#3b465b;border-color:#58657d;color:white;min-width:130px}
        QProgressBar{background:#0c0f15;border:1px solid #303747;border-radius:6px;text-align:center;color:#e8ebf2;min-height:16px}
        QProgressBar::chunk{background:#4a7bd0;border-radius:5px}
        QProgressBar[hit="true"]::chunk{background:#43c98b}
        QMenu{background:#1b202b;border:1px solid #394255;padding:4px}
        QMenu::item{padding:6px 18px} QMenu::item:selected{background:#354158}
        QToolTip{background:#1b202b;color:#e8ebf2;border:1px solid #394255}
        """)

    # ----------------------------------------------------------- настройки
    def settings_changed(self, *_):
        if self.loading:
            return
        self.clip.setMaximum(self.buffer.value())
        self.window_combo.setEnabled(self.radio_window.isChecked())
        self.refresh_windows_btn.setEnabled(self.radio_window.isChecked())
        self.monitor_combo.setEnabled(self.radio_monitor.isChecked())
        self.client_only.setEnabled(not self.radio_monitor.isChecked())
        est = self.buffer.value() * int(self.fps.currentText()) * MEM_PER_FRAME_KB.get(self.quality.currentText(), 250) / 1024
        self.mem_label.setText(f"Оценка памяти под буфер ≈ {est:.0f} МБ (для экрана 1080p; точное значение видно на вкладке «Запись»).")
        self.collect_config()
        if self.run_snapshot is not None:
            changed = any(self.config.get(k) != v for k, v in self.run_snapshot.items())
            self.restart_note.setVisible(changed)
        self.save_timer.start()

    def collect_config(self):
        mode = "game" if self.radio_game.isChecked() else "window" if self.radio_window.isChecked() else "monitor"
        self.config.update({
            "output_dir": self.output.text().strip() or self.config["output_dir"],
            "capture_mode": mode, "client_only": self.client_only.isChecked(),
            "monitor": int(self.monitor_combo.currentData() or 1),
            "fps": int(self.fps.currentText()), "quality": self.quality.currentText(),
            "buffer_seconds": self.buffer.value(), "clip_seconds": min(self.clip.value(), self.buffer.value()),
            "post_event_seconds": self.post.value(), "audio_enabled": self.audio_enabled.isChecked(),
            "show_preview": self.show_preview.isChecked(),
            "template_threshold": self.threshold.value(), "detect_scale": float(self.detect_scale.currentData()),
            "scan_interval": self.interval.value(), "cooldown_seconds": self.cooldown.value(),
            "event_confirmations": self.confirmations.value(),
            "roi_x": self.roi_x.value(), "roi_y": self.roi_y.value(), "roi_w": self.roi_w.value(), "roi_h": self.roi_h.value(),
        })
        data = self.window_combo.currentData()
        if data:
            self.config["target_window_title"], self.config["target_window_exe"] = data
        return self.config

    def flush_settings(self):
        try:
            save_config(self.config)
        except Exception as exc:
            self.add_log(f"Не удалось сохранить настройки: {exc}")

    def pick_output(self):
        folder = QFileDialog.getExistingDirectory(self, "Папка для клипов", self.output.text())
        if folder:
            self.output.setText(folder)

    def reset_roi(self):
        for w, v in ((self.roi_x, 0), (self.roi_y, 0), (self.roi_w, 100), (self.roi_h, 100)):
            w.setValue(v)

    # ------------------------------------------------------------- источник
    def refresh_window_list(self):
        prev = (self.config.get("target_window_title", ""), self.config.get("target_window_exe", ""))
        cur = self.window_combo.currentData()
        if cur:
            prev = cur
        self.window_combo.blockSignals(True)
        self.window_combo.clear()
        found = -1
        for w in list_windows():
            self.window_combo.addItem(w.label, (w.title, w.exe))
            if (w.title, w.exe) == prev:
                found = self.window_combo.count() - 1
        if prev[0] and found < 0:
            self.window_combo.insertItem(0, f"{prev[0]}   (не найдено — запущено ли окно?)", prev)
            found = 0
        if self.window_combo.count() == 0:
            self.window_combo.addItem("Окна не найдены")
        self.window_combo.setCurrentIndex(max(0, found))
        self.window_combo.blockSignals(False)
        self.settings_changed()

    def check_source(self):
        self.collect_config()
        try:
            frame, name = grab_source_frame(self.config)
        except Exception as exc:
            self.check_info.setText(f"<span style='color:#e6a45c'>Не удалось получить кадр: {exc}</span>")
            return
        h, w = frame.shape[:2]
        self.check_info.setText(f"Источник: {name} — {w}×{h}")
        pw = max(320, self.check_preview.width() - 4)
        ph = int(pw * h / w)
        if ph > self.check_preview.height() - 4:
            ph = max(180, self.check_preview.height() - 4)
            pw = int(ph * w / h)
        self.check_preview.setPixmap(to_pixmap(cv2.resize(frame, (pw, ph), interpolation=cv2.INTER_AREA)))

    def on_tab_changed(self, index):
        if self.tabs.widget(index) is self.gallery:
            self.gallery.refresh()
        elif self.tabs.tabText(index) == "Захват экрана" and self.radio_window.isChecked():
            self.refresh_window_list()

    # ------------------------------------------------------------ шаблоны
    def refresh_templates(self):
        self.kill_list.reload()
        self.death_list.reload()

    def add_template_file(self, kind):
        path, _ = QFileDialog.getOpenFileName(self, "Скриншот Deadlock", "", "Изображения (*.png *.jpg *.jpeg *.bmp)")
        if not path:
            return
        source = imread_u(path)
        if source is None:
            QMessageBox.warning(self, "Не удалось открыть", "Файл не является читаемым изображением.")
            return
        self.pick_and_save_template(kind, source)

    def add_template_screen(self, kind):
        self.add_log("Окно свернётся; через 4 секунды будет снят кадр источника. Переключитесь в игру и дождитесь появления значка.")
        self.showMinimized()
        QTimer.singleShot(4000, lambda: self._grab_for_template(kind))

    def _grab_for_template(self, kind):
        try:
            latest = self.recorder.latest if self.recorder else None
            source = latest[1].copy() if latest else grab_source_frame(self.config)[0]
        except Exception as exc:
            self.showNormal()
            QMessageBox.warning(self, "Снимок экрана", f"Не удалось получить кадр: {exc}")
            return
        self.pick_and_save_template(kind, source)

    def pick_and_save_template(self, kind, source):
        if not self.roi_help_shown:
            QMessageBox.information(self, "Выделение шаблона", "Выделите мышью уникальный элемент HUD.\nENTER — сохранить, ESC — отмена.")
            self.roi_help_shown = True
        self.hide()
        try:
            rect = select_roi(source)
        finally:
            self.showNormal()
            self.activateWindow()
        if not rect:
            self.add_log("Добавление шаблона отменено.")
            return
        x, y, w, h = rect
        crop = source[y:y + h, x:x + w]
        folder = USER_TEMPLATES / kind
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / f"{kind}_{datetime.now():%Y%m%d_%H%M%S_%f}.png"
        if not imwrite_u(out, crop):
            QMessageBox.warning(self, "Ошибка", "Не удалось сохранить шаблон.")
            return
        try:
            out.with_suffix(".h").write_text(str(source.shape[0]))   # высота кадра-источника
        except OSError:
            pass
        self.refresh_templates()
        if self.detector:
            self.detector.reload_templates()
        self.add_log(f"Добавлен шаблон «{EVENT_TITLES[kind]}»: {out.name}.")

    def delete_templates(self, kind):
        widget = self.kill_list if kind == "kill" else self.death_list
        items = widget.selectedItems()
        if not items:
            QMessageBox.information(self, "Удаление", "Выберите шаблоны в списке.")
            return
        if QMessageBox.question(self, "Удаление шаблонов", f"Удалить выбранные шаблоны ({len(items)})?") != QMessageBox.StandardButton.Yes:
            return
        for item in items:
            try:
                p = item.data(Qt.ItemDataRole.UserRole)
                os.remove(p)
                try:
                    os.remove(os.path.splitext(p)[0] + ".h")
                except OSError:
                    pass
            except OSError as exc:
                self.add_log(f"Не удалось удалить шаблон: {exc}")
        self.refresh_templates()
        if self.detector:
            self.detector.reload_templates()

    # ------------------------------------------------------------ запуск
    def toggle_run(self):
        if self.recorder:
            self.stop_detection()
        else:
            self.start_detection()

    def set_run_button(self, running):
        self.start_btn.setText("Остановить" if running else "Запустить")
        self.start_btn.setObjectName("stop" if running else "primary")
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)
        self.manual_btn.setEnabled(running)

    def start_detection(self):
        n_kill, n_death = len(template_files("kill")), len(template_files("death"))
        if not n_kill and not n_death:
            QMessageBox.warning(self, "Нужны шаблоны HUD", "Добавьте хотя бы один шаблон на вкладке «Распознавание».")
            self.tabs.setCurrentIndex(4)
            return
        try:
            Path(self.config["output_dir"]).mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            QMessageBox.critical(self, "Папка сохранения", f"Папка недоступна: {exc}")
            return
        try:
            self.collect_config()
            self.flush_settings()
            self.run_snapshot = {k: self.config.get(k) for k in RESTART_KEYS}
            self.restart_note.setVisible(False)
            self.recorder = ScreenRecorder(self.config, self.log_signal.emit)
            self.recorder.start()
            self.detector = EventDetector(self.config, self.recorder, self.event_signal.emit, self.status_signal.emit,
                                          self.scores_signal.emit)
            self.detector.start()
        except Exception as exc:
            QMessageBox.critical(self, "Не удалось запустить", str(exc))
            self.stop_detection()
            return
        if not n_kill or not n_death:
            self.add_log(f"Внимание: нет шаблонов для типа «{'убийство' if not n_kill else 'смерть'}» — он распознаваться не будет.")
        self.set_run_button(True)

    def stop_detection(self):
        if self.detector:
            self.detector.stop()
            self.detector = None
        if self.recorder:
            self.recorder.stop()
            self.recorder = None
        self.run_snapshot = None
        self.restart_note.setVisible(False)
        self.set_run_button(False)
        self.set_status("● Остановлено", "#929bad")
        self.preview.clear()
        self.preview.setText("Предпросмотр появится после запуска записи.")
        for bar in (self.kill_bar, self.death_bar):
            bar.setValue(0)

    # ------------------------------------------------------------ события
    def handle_event(self, kind, matched):
        with self.pending_lock:
            if kind in self.pending:
                return
            self.pending.add(kind)
        delay = int(self.config["post_event_seconds"])
        self.counts[kind] += 1
        self.add_log(f"Обнаружено: {EVENT_TITLES[kind]} ({matched}); сохраняю через {delay} сек.")
        threading.Thread(target=self._save_event, args=(kind, matched, delay), daemon=True).start()

    def save_manual(self):
        with self.pending_lock:
            if "manual" in self.pending:
                return
            self.pending.add("manual")
        self.counts["manual"] += 1
        threading.Thread(target=self._save_event, args=("manual", "manual", 0), daemon=True).start()

    def _save_event(self, kind, matched, delay):
        rec = self.recorder
        try:
            if delay:
                time.sleep(delay)
            if rec:
                path = rec.save_clip(kind, matched)
                if path:
                    self.clip_signal.emit(str(path), kind)
        except Exception as exc:
            self.log_signal.emit(f"Ошибка сохранения клипа: {exc}")
            file_log(f"save_clip error: {exc!r}")
        finally:
            with self.pending_lock:
                self.pending.discard(kind)

    def on_clip_saved(self, path, kind):
        item = QListWidgetItem(f"{datetime.now():%H:%M:%S}  {EVENT_TITLES.get(kind, kind)}  —  {Path(path).name}")
        item.setData(Qt.ItemDataRole.UserRole, path)
        self.recent.insertItem(0, item)
        while self.recent.count() > 8:
            self.recent.takeItem(self.recent.count() - 1)
        if self.tabs.currentWidget() is self.gallery:
            self.gallery.refresh()

    # ---------------------------------------------------- состояние / превью
    def set_status(self, text, color):
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color:{color};font-weight:700")

    def on_scores(self, kill, death):
        thr = self.threshold.value()
        for bar, label, name, val in ((self.kill_bar, self.kill_label, "Убийство", kill), (self.death_bar, self.death_label, "Смерть", death)):
            bar.setValue(int(max(0.0, min(1.0, val)) * 100))
            hit = val >= thr
            label.setText(f"{name}: {max(val, 0):.2f}  (порог {thr:.2f})")
            if bar.property("hit") != hit:
                bar.setProperty("hit", hit)
                bar.style().unpolish(bar)
                bar.style().polish(bar)

    def on_tick(self):
        rec = self.recorder
        if rec is None:
            return
        if rec.error:
            self.add_log(f"Запись остановлена из-за ошибки: {rec.error}")
            self.stop_detection()
            return
        if rec.state == "running":
            self.set_status("● Запись идёт", "#43c98b")
        elif rec.state == "waiting":
            self.set_status("● Ожидание окна…", "#e6a45c")
        self.v_source.setText(rec.source_name or "—")
        self.v_fps.setText(f"{rec.fps_real:.0f} из {self.config['fps']}")
        filled = rec.buffer_seconds_filled()
        self.buffer_bar.setMaximum(int(self.config["buffer_seconds"]))
        self.buffer_bar.setValue(int(min(filled, self.config["buffer_seconds"])))
        self.v_mem.setText(f"{rec.buffer_mb():.0f} МБ")
        self.v_audio.setText("записывается" if rec.audio_ok else ("отключён" if not self.config.get("audio_enabled") else "недоступен"))
        self.c_kill.setText(str(self.counts["kill"]))
        self.c_death.setText(str(self.counts["death"]))
        self.c_manual.setText(str(self.counts["manual"]))
        if self.tabs.currentIndex() == 0:
            self.update_preview(rec)

    def update_preview(self, rec):
        if not self.config.get("show_preview", True):
            self.preview.setText("Предпросмотр отключён в «Параметры захвата».")
            return
        latest = rec.latest
        if latest is None:
            self.preview.setText("Ожидание источника…")
            return
        frame = latest[1]
        h, w = frame.shape[:2]
        pw = max(320, self.preview.width() - 4)
        ph = int(pw * h / w)
        if ph > self.preview.height() - 4:
            ph = max(180, self.preview.height() - 4)
            pw = int(ph * w / h)
        small = cv2.resize(frame, (pw, ph), interpolation=cv2.INTER_AREA)
        c = self.config
        if (c["roi_x"], c["roi_y"], c["roi_w"], c["roi_h"]) != (0, 0, 100, 100):
            x0, y0 = int(pw * c["roi_x"] / 100), int(ph * c["roi_y"] / 100)
            x1, y1 = min(pw - 1, x0 + int(pw * c["roi_w"] / 100)), min(ph - 1, y0 + int(ph * c["roi_h"] / 100))
            cv2.rectangle(small, (x0, y0), (x1, y1), (92, 201, 67), 2)
        self.preview.setPixmap(to_pixmap(small))

    # ------------------------------------------------------------- журнал
    def add_log(self, msg):
        self.log_view.append(f"[{datetime.now():%H:%M:%S}] {msg}")
        file_log(msg)

    def closeEvent(self, event):
        self.tick_timer.stop()
        self.stop_detection()
        if self.gallery.worker:
            self.gallery.worker.cancelled = True
            self.gallery.worker.wait(1500)
        self.collect_config()
        self.flush_settings()
        event.accept()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        import selftest
        sys.exit(selftest.run())
    core.seed_templates()
    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 9))
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
