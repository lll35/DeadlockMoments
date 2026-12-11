"""Ядро Deadlock Moments: конфиг, поиск окон, захват экрана, запись клипов, детектор HUD."""
import sys, os, re, json, time, threading, shutil, ctypes
from fractions import Fraction
from pathlib import Path
from datetime import datetime
from collections import deque

import numpy as np
import cv2

try:
    from ctypes import wintypes
except Exception:  # pragma: no cover
    wintypes = None

APP_VERSION = "3.0.0"
IS_WIN = os.name == "nt"
IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp")
EVENT_KINDS = ("kill", "death")
EVENT_TITLES = {"kill": "Убийство", "death": "Смерть", "manual": "Вручную"}
EVENT_FOLDERS = {"kill": "Kills", "death": "Deaths", "manual": "Manual"}

# ----------------------------------------------------------------------------
# Пути и конфиг
# ----------------------------------------------------------------------------
APP_DIR = Path(__file__).resolve().parent
FROZEN = getattr(sys, "frozen", False)
DATA_DIR = (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DeadlockMoments") if FROZEN else APP_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
USER_TEMPLATES = DATA_DIR / "assets" / "templates"
THUMB_DIR = DATA_DIR / "thumbs"
CONFIG_PATH = DATA_DIR / "config.json"
LOG_PATH = DATA_DIR / "app.log"


def seed_templates():
    """Копирует стартовые шаблоны в пользовательскую папку, не затирая свои."""
    for kind in EVENT_KINDS:
        src_dir = BUNDLE_DIR / "assets" / "templates" / kind
        dst_dir = USER_TEMPLATES / kind
        dst_dir.mkdir(parents=True, exist_ok=True)
        if src_dir.exists():
            for src in src_dir.iterdir():
                dst = dst_dir / src.name
                if src.is_file() and not dst.exists():
                    shutil.copy2(src, dst)


DEFAULT_CONFIG = {
    "output_dir": str(Path.home() / "Videos" / "Deadlock Moments"),
    # источник захвата
    "capture_mode": "game", "target_window_title": "", "target_window_exe": "",
    "client_only": True, "monitor": 1,
    # параметры захвата
    "fps": 30, "quality": "Высокое", "buffer_seconds": 35, "clip_seconds": 35,
    "post_event_seconds": 3, "audio_enabled": True, "audio_samplerate": 48000,
    "show_preview": True,
    # распознавание
    "scan_interval": 0.5, "cooldown_seconds": 10, "template_threshold": 0.84, "detect_scale": 0.5,
    "template_scales": [0.85, 0.92, 1.0, 1.08, 1.16], "event_confirmations": 2,
    "template_ref_height": 1080,
    "roi_x": 0, "roi_y": 0, "roi_w": 100, "roi_h": 100,
}
QUALITY_SCALE = {"Низкое": 0.60, "Среднее": 0.80, "Высокое": 1.0}
QUALITY_JPEG = {"Низкое": 55, "Среднее": 75, "Высокое": 88}
QUALITY_CRF = {"Низкое": 28, "Среднее": 24, "Высокое": 20}


def load_config():
    cfg = DEFAULT_CONFIG.copy()
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except Exception:
        try:  # битый файл не теряем молча
            shutil.copy2(CONFIG_PATH, CONFIG_PATH.with_suffix(".broken.json"))
        except Exception:
            pass
    cfg["output_dir"] = os.path.expandvars(str(cfg["output_dir"]))
    # clip не может быть длиннее буфера
    cfg["clip_seconds"] = min(int(cfg["clip_seconds"]), int(cfg["buffer_seconds"]))
    return cfg


def save_config(config):
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)  # атомарная запись


def _patch_numpy_fromstring():
    """soundcard 0.4.3 читает звук через numpy.fromstring(байты); в numpy 2.x этот режим удалён → возвращаем совместимо."""
    if getattr(np.fromstring, "_dm_patched", False):
        return
    original = np.fromstring

    def fromstring(string, dtype=float, count=-1, sep="", **kw):
        if sep == "" and isinstance(string, (bytes, bytearray, memoryview)):
            return np.frombuffer(string, dtype=dtype, count=count).copy()
        return original(string, dtype=dtype, count=count, sep=sep, **kw)

    fromstring._dm_patched = True
    np.fromstring = fromstring


_log_lock = threading.Lock()


def file_log(msg):
    try:
        with _log_lock:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > 1_000_000:
                LOG_PATH.replace(LOG_PATH.with_suffix(".old.log"))
            with LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except Exception:
        pass


def clean_name(value):
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", value).strip("_")[:40] or "event"


def imread_u(path, flags=cv2.IMREAD_COLOR):
    """cv2.imread не читает пути с кириллицей на Windows — читаем байты сами."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        return cv2.imdecode(data, flags) if data.size else None
    except Exception:
        return None


def imwrite_u(path, image, params=None):
    ext = Path(path).suffix or ".png"
    ok, buf = cv2.imencode(ext, image, params or [])
    if ok:
        buf.tofile(str(path))
    return bool(ok)


def make_video_thumb(path):
    """Миниатюра клипа (кэш на диске). Возвращает (путь_к_jpg | None, длительность_сек)."""
    import hashlib
    path = Path(path)
    st = path.stat()
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    for f in THUMB_DIR.glob(key + "_*.jpg"):
        try:
            return f, int(f.stem.split("_")[1]) / 10.0
        except Exception:
            pass
    cap = cv2.VideoCapture(str(path))
    try:
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        dur = frames / fps if frames > 0 else 0.0
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(max(0, frames) * 0.65))  # момент события ближе к концу клипа
        ok, frame = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
    finally:
        cap.release()
    if not ok:
        return None, dur
    k = 320.0 / frame.shape[1]
    frame = cv2.resize(frame, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    out = THUMB_DIR / f"{key}_{int(dur * 10)}.jpg"
    imwrite_u(out, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return out, dur


def template_files(kind):
    folder = USER_TEMPLATES / kind
    if not folder.exists():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix.lower() in IMG_EXT)


def template_ref_height(path, default=1080):
    """Высота кадра, с которого снят шаблон (файл рядом: имя.h). Нужна, чтобы шаблон работал при другом разрешении."""
    try:
        v = int(Path(path).with_suffix(".h").read_text().strip())
        return v if 240 <= v <= 4320 else default
    except Exception:
        return default


# ----------------------------------------------------------------------------
# Окна Windows
# ----------------------------------------------------------------------------
class WinInfo:
    __slots__ = ("hwnd", "title", "exe")

    def __init__(self, hwnd, title, exe):
        self.hwnd, self.title, self.exe = hwnd, title, exe

    @property
    def label(self):
        return f"{self.title}   [{self.exe}]" if self.exe else self.title


_API_READY = False


def _init_winapi():
    """Явные сигнатуры WinAPI: по умолчанию ctypes считает всё int (32 бита) и портит 64-битные HANDLE/HWND."""
    global _API_READY
    if _API_READY or not IS_WIN:
        return
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    W, D, B, H, P = wintypes, wintypes.DWORD, wintypes.BOOL, wintypes.HWND, ctypes.POINTER
    for fn, args, res in (
        (u.IsWindow, [H], B), (u.IsIconic, [H], B), (u.IsWindowVisible, [H], B),
        (u.GetWindowTextLengthW, [H], ctypes.c_int),
        (u.GetWindowTextW, [H, W.LPWSTR, ctypes.c_int], ctypes.c_int),
        (u.GetWindowThreadProcessId, [H, P(D)], D),
        (u.GetWindowRect, [H, P(W.RECT)], B), (u.GetClientRect, [H, P(W.RECT)], B),
        (u.ClientToScreen, [H, P(W.POINT)], B),
        (k.OpenProcess, [D, B, D], W.HANDLE), (k.CloseHandle, [W.HANDLE], B),
        (k.QueryFullProcessImageNameW, [W.HANDLE, D, W.LPWSTR, P(D)], B),
    ):
        fn.argtypes, fn.restype = args, res
    _API_READY = True


def _exe_name(pid):
    _init_winapi()
    if not IS_WIN:
        return ""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    finally:
        k32.CloseHandle(h)
    return ""


def list_windows():
    """Видимые окна верхнего уровня (кроме самого приложения)."""
    if not IS_WIN:
        return []
    _init_winapi()
    user32 = ctypes.windll.user32
    own_pid = os.getpid()
    results = []
    cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [cb_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own_pid:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        rect = wintypes.RECT()
        if title and user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            if rect.right - rect.left > 80 and rect.bottom - rect.top > 80:
                results.append(WinInfo(int(hwnd), title, _exe_name(pid.value)))
        return True

    user32.EnumWindows(cb_type(callback), 0)
    return sorted(results, key=lambda w: w.title.lower())


def find_target_window(config):
    """Находит окно по настройкам. Возвращает WinInfo или бросает RuntimeError."""
    windows = list_windows()
    mode = config.get("capture_mode", "game")
    if mode == "game":
        for w in windows:
            if w.exe == "deadlock.exe":
                return w
        for w in windows:  # запасной вариант: заголовок ровно «Deadlock»
            if w.title.lower() == "deadlock":
                return w
        raise RuntimeError("Окно Deadlock не найдено. Запустите игру в оконном/безрамочном режиме или выберите другой источник.")
    title, exe = config.get("target_window_title", ""), config.get("target_window_exe", "")
    for w in windows:
        if w.title == title and (not exe or w.exe == exe):
            return w
    for w in windows:
        if w.title == title:
            return w
    raise RuntimeError("Выбранное окно не найдено. Обновите список окон и выберите его снова.")


class CaptureSource:
    """Определяет прямоугольник захвата. Окно ищется один раз и дальше отслеживается по HWND."""

    def __init__(self, config, monitors):
        self.config, self.monitors = config, monitors
        self.win = None
        self.name = ""
        self._key = None

    def _client_rect(self, hwnd):
        _init_winapi()
        user32 = ctypes.windll.user32
        rect = wintypes.RECT()
        if self.config.get("client_only", True) and user32.GetClientRect(hwnd, ctypes.byref(rect)):
            pt = wintypes.POINT(0, 0)
            user32.ClientToScreen(hwnd, ctypes.byref(pt))
            if rect.right - rect.left > 80 and rect.bottom - rect.top > 80:
                return pt.x, pt.y, pt.x + rect.right, pt.y + rect.bottom
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise RuntimeError("Не удалось получить границы окна.")
        return rect.left, rect.top, rect.right, rect.bottom

    def bbox(self):
        mode = self.config.get("capture_mode", "game")
        if mode == "monitor":
            idx = int(self.config.get("monitor", 1))
            if idx < 1 or idx >= len(self.monitors):
                idx = 1
            self.name = f"монитор {idx}"
            return dict(self.monitors[idx])
        _init_winapi()
        user32 = ctypes.windll.user32
        key = (mode, self.config.get("target_window_title", ""), self.config.get("target_window_exe", ""))
        if key != self._key:
            self._key, self.win = key, None
        if self.win is None or not user32.IsWindow(self.win.hwnd):
            self.win = find_target_window(self.config)
        if user32.IsIconic(self.win.hwnd):
            raise RuntimeError(f"Окно свёрнуто: {self.win.title}")
        left, top, right, bottom = self._client_rect(self.win.hwnd)
        v = self.monitors[0]
        left, top = max(left, v["left"]), max(top, v["top"])
        right, bottom = min(right, v["left"] + v["width"]), min(bottom, v["top"] + v["height"])
        if right - left < 80 or bottom - top < 80:
            raise RuntimeError("Окно слишком маленькое или за пределами рабочего стола.")
        self.name = f"окно «{self.win.title}»"
        return {"left": left, "top": top, "width": right - left, "height": bottom - top}

    def reset(self):
        self.win = None


def grab_source_frame(config):
    """Один кадр выбранного источника (для создания шаблонов и проверки)."""
    import mss
    with mss.mss() as sct:
        src = CaptureSource(config, sct.monitors)
        return cv2.cvtColor(np.asarray(sct.grab(src.bbox())), cv2.COLOR_BGRA2BGR), src.name


# ----------------------------------------------------------------------------
# Запись: кольцевой буфер в ОЗУ
# ----------------------------------------------------------------------------
class ScreenRecorder:
    """Один поток захвата для всего приложения: кадры идут и в буфер, и детектору (latest)."""

    def __init__(self, config, log):
        self.config, self.log = config, log
        self.frames = deque()          # (monotonic_ts, jpeg_bytes)
        self.lock = threading.Lock()
        self.running = False
        self.thread = None
        self.error = None
        self.state = "stopped"          # stopped | running | waiting
        self.latest = None              # (ts, BGR-кадр полного размера) — для детектора и превью
        self.fps_real = 0.0
        self.source_name = ""
        self.audio_chunks = deque()
        self.audio_thread = None
        self.audio_running = False
        self.audio_ok = False
        self.frame_bytes = 0

    # --- управление
    def start(self):
        if self.running:
            return
        self.running, self.error, self.state = True, None, "running"
        self.thread = threading.Thread(target=self._capture_loop, daemon=True, name="capture")
        self.thread.start()
        if self.config.get("audio_enabled", True):
            self.audio_running = True
            self.audio_thread = threading.Thread(target=self._audio_loop, daemon=True, name="audio")
            self.audio_thread.start()

    def stop(self):
        self.running = False
        self.audio_running = False
        for t in (self.thread, self.audio_thread):
            if t and t.is_alive():
                t.join(timeout=4)
        self.state = "stopped"
        self.latest = None

    def buffer_seconds_filled(self):
        with self.lock:
            if len(self.frames) < 2:
                return 0.0
            return self.frames[-1][0] - self.frames[0][0]

    def buffer_mb(self):
        return self.frame_bytes / 1048576

    # --- звук
    def _audio_loop(self):
        rate = int(self.config.get("audio_samplerate", 48000))
        try:
            _patch_numpy_fromstring()
            import soundcard as sc
            speaker = sc.default_speaker()
            if speaker is None:
                raise RuntimeError("Windows не сообщил устройство вывода звука.")
            loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            self.log(f"Системный звук: {speaker.name}")
            self.audio_ok = True
            keep = int(self.config["buffer_seconds"]) + 5
            with loopback.recorder(samplerate=rate, blocksize=1024) as rec:
                while self.audio_running:
                    chunk = rec.record(numframes=1024)
                    stamp = time.monotonic() - len(chunk) / rate
                    chunk = np.asarray(chunk, dtype=np.float32)
                    if chunk.ndim == 1:
                        chunk = np.column_stack((chunk, chunk))
                    elif chunk.shape[1] == 1:
                        chunk = np.repeat(chunk, 2, axis=1)
                    elif chunk.shape[1] > 2:
                        chunk = chunk[:, :2]
                    with self.lock:
                        self.audio_chunks.append((stamp, chunk))
                        cutoff = time.monotonic() - keep
                        while self.audio_chunks and self.audio_chunks[0][0] < cutoff:
                            self.audio_chunks.popleft()
        except Exception as exc:
            self.audio_ok = False
            self.log(f"Звук недоступен: {exc}. Видео пишется без звука.")
            self.audio_running = False

    # --- видео
    def _capture_loop(self):
        import mss
        fps = max(1, int(self.config["fps"]))
        max_frames = max(fps, int(self.config["buffer_seconds"]) * fps)
        interval = 1.0 / fps
        quality = self.config.get("quality", "Высокое")
        scale = QUALITY_SCALE.get(quality, 1.0)
        jpeg_params = [int(cv2.IMWRITE_JPEG_QUALITY), QUALITY_JPEG.get(quality, 88)]
        try:
            with mss.mss() as sct:
                source = CaptureSource(self.config, sct.monitors)
                bbox, last_state, count, t_fps = None, "", 0, time.perf_counter()
                black_run, black_warned = 0, False
                next_tick = time.perf_counter()
                while self.running:
                    try:
                        bbox = source.bbox()
                        if self.state != "running":
                            self.state = "running"
                        if source.name != last_state:
                            last_state = source.name
                            self.source_name = source.name
                            self.log(f"Источник захвата: {source.name}; {fps} FPS, буфер {self.config['buffer_seconds']} сек.")
                    except RuntimeError as exc:
                        # окно закрыто/свёрнуто — не умираем, ждём возвращения
                        if self.state != "waiting":
                            self.log(f"Ожидание источника: {exc}")
                        self.state, self.latest = "waiting", None
                        source.reset()
                        time.sleep(1.0)
                        next_tick = time.perf_counter()
                        continue
                    shot = np.asarray(sct.grab(bbox))
                    frame = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
                    if count % 15 == 0:   # проверка раз в полсекунды, не на каждом кадре
                        black_run = black_run + 1 if frame[::16, ::16].max() < 6 else 0
                        if black_run == 6 and not black_warned:
                            black_warned = True
                            self.log("Кадр полностью чёрный: игра, вероятно, в эксклюзивном полноэкранном режиме. "
                                     "Включите в Deadlock режим «Окно без рамки» (borderless) — иначе распознавание не заработает.")
                    ts = time.monotonic()
                    self.latest = (ts, frame)
                    small = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale != 1.0 else frame
                    ok, encoded = cv2.imencode(".jpg", small, jpeg_params)  # вне блокировки
                    if ok:
                        with self.lock:
                            self.frames.append((ts, encoded))
                            self.frame_bytes += encoded.nbytes
                            while len(self.frames) > max_frames:
                                self.frame_bytes -= self.frames.popleft()[1].nbytes
                    count += 1
                    now = time.perf_counter()
                    if now - t_fps >= 1.0:
                        self.fps_real, count, t_fps = count / (now - t_fps), 0, now
                    # ровный темп без накопления дрейфа
                    next_tick += interval
                    delay = next_tick - time.perf_counter()
                    if delay > 0:
                        time.sleep(delay)
                    elif delay < -1.0:
                        next_tick = time.perf_counter()
        except Exception as exc:
            self.error = str(exc)
            self.state = "stopped"
            self.running = False
            self.log(f"Ошибка захвата экрана: {exc}")

    # --- сохранение клипа
    def save_clip(self, event_type, matched):
        import av
        with self.lock:
            frames = list(self.frames)           # только ссылки на JPEG-байты
            audio = list(self.audio_chunks)
        duration = min(int(self.config["clip_seconds"]), int(self.config["buffer_seconds"]))
        end_time = time.monotonic()
        cutoff = end_time - duration
        selected = [(ts, enc) for ts, enc in frames if ts >= cutoff]
        if len(selected) < 2:
            self.log("Буфер пока пуст — клип не сохранён.")
            return None
        first = cv2.imdecode(selected[0][1], cv2.IMREAD_COLOR)
        if first is None:
            self.log("Не удалось прочитать кадры буфера.")
            return None
        w, h = first.shape[1] // 2 * 2, first.shape[0] // 2 * 2   # yuv420p требует чётных размеров
        folder = Path(self.config["output_dir"]) / EVENT_FOLDERS.get(event_type, "Other")
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = folder / f"{stamp}_{event_type}_{clean_name(matched)}.mp4"
        fps = max(1, int(self.config["fps"]))
        rate = int(self.config.get("audio_samplerate", 48000))
        quality = self.config.get("quality", "Высокое")
        t0 = selected[0][0]
        container = av.open(str(path), mode="w")
        try:
            video = container.add_stream("libx264", rate=fps)
            video.width, video.height, video.pix_fmt = w, h, "yuv420p"
            video.options = {"preset": "veryfast", "crf": str(QUALITY_CRF.get(quality, 20))}
            audio_stream = None
            if audio:
                audio_stream = container.add_stream("aac", rate=rate)
                audio_stream.layout = "stereo"
            last_pts = -1
            for ts, enc in selected:
                pts = int(round((ts - t0) * fps))       # реальное время, а не номер кадра
                if pts <= last_pts:
                    continue
                frame = first if enc is selected[0][1] else cv2.imdecode(enc, cv2.IMREAD_COLOR)  # по одному кадру
                if frame is None:
                    continue
                if frame.shape[1] != w or frame.shape[0] != h:
                    frame = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
                vf = av.VideoFrame.from_ndarray(frame, format="bgr24")
                vf.pts, vf.time_base = pts, Fraction(1, fps)
                last_pts = pts
                for packet in video.encode(vf):
                    container.mux(packet)
            for packet in video.encode():
                container.mux(packet)
            if audio_stream is not None:
                pieces = []
                for ts, chunk in audio:                  # звук выровнен по первому кадру видео
                    a = max(0, int((t0 - ts) * rate))
                    b = min(len(chunk), int((end_time - ts) * rate))
                    if b > a:
                        pieces.append((ts + a / rate, chunk[a:b]))
                if pieces:
                    pieces.sort(key=lambda x: x[0])
                    pcm = np.concatenate([p[1] for p in pieces], axis=0)
                    for off in range(0, len(pcm), 1024):
                        block = pcm[off:off + 1024]
                        if len(block) < 1024:
                            block = np.pad(block, ((0, 1024 - len(block)), (0, 0)))
                        af = av.AudioFrame.from_ndarray(np.ascontiguousarray(block.T), format="fltp", layout="stereo")
                        af.sample_rate, af.pts, af.time_base = rate, off, Fraction(1, rate)
                        for packet in audio_stream.encode(af):
                            container.mux(packet)
                    for packet in audio_stream.encode():
                        container.mux(packet)
        except Exception:
            container.close()
            try:
                path.unlink()
            except Exception:
                pass
            raise
        container.close()
        self.log(f"Клип сохранён: {path.name}")
        return path


# ----------------------------------------------------------------------------
# Детектор HUD v3: цветовые кандидаты + проверка шаблоном + гистерезис
# ----------------------------------------------------------------------------
def red_mask(bgr):
    """Насыщенный красный (плашки «Убийство» / «До возрождения»). Не зависит от языка и цифр."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    return (((h <= 12) | (h >= 168)) & (s >= 110) & (v >= 70)).astype(np.uint8) * 255


class _Tpl:
    __slots__ = ("name", "gray", "scales", "red_frac", "coarse_q", "full", "half")

    def __init__(self, name, gray, scales, red_frac, rel):
        self.name, self.gray, self.red_frac = name, gray, red_frac
        self.scales = [s * rel for s in scales]
        # мелкие шаблоны (плашка 14 px высотой) нельзя уменьшать — теряется текст
        self.coarse_q = 0.5 if min(gray.shape[:2]) * 0.5 * min(self.scales) >= 12 else 1.0
        self.full, self.half = {}, {}

    def at(self, s, q=1.0):
        """Шаблон в масштабе s (и дополнительно уменьшенный в q раз), слегка размытый — устойчивее к шагу масштаба."""
        cache = self.full if q == 1.0 else self.half
        key = round(s, 4)
        img = cache.get(key)
        if img is None:
            k = s * q
            w, h = int(round(self.gray.shape[1] * k)), int(round(self.gray.shape[0] * k))
            if w < 6 or h < 6:
                return None
            img = cv2.resize(self.gray, (w, h), interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
            img = cv2.GaussianBlur(img, (0, 0), 0.8)
            if len(cache) > 64:
                cache.clear()
            cache[key] = img
        return img


def scale_list(cfg):
    """Шаги по 5 % (HUD зависит от настройки масштаба интерфейса в игре); границы берутся из конфига, но не уже 0.8–1.25."""
    raw = [float(s) for s in cfg.get("template_scales", [1.0])] or [1.0]
    lo, hi = min(min(raw), 0.8), max(max(raw), 1.25)
    n = int(np.ceil(np.log(hi / lo) / np.log(1.05))) + 1
    return [float(x) for x in np.geomspace(lo, hi, n)]


class EventDetector:
    """Как работает (в отличие от прежнего «матча по всему кадру»):

    1. На уменьшенном кадре ищутся красные области (HUD-плашки красные у обоих событий).
       Нет красного — нет и событий, кадр стоит почти 0 мс.
    2. Вокруг каждой области (в полном разрешении) шаблон ищется в нескольких масштабах.
       Шаблон сравнивается по яркости, поэтому смена цифр/фона не мешает.
    3. Результат штрафуется, если под совпадением нет красной плашки (белый текст в другом месте).
    4. Гистерезис: событие один раз «на подъёме», пока плашка на экране — повторов нет
       (раньше полоска «До возрождения» могла дать несколько клипов за одну смерть).
    """

    RELEASE_DROP = 0.06      # событие «закончилось», когда счёт упал ниже порог−это
    MAX_CANDIDATES = 6

    def __init__(self, config, recorder, on_event, on_status, on_scores=None):
        self.config, self.recorder = config, recorder
        self.on_event, self.on_status, self.on_scores = on_event, on_status, on_scores
        self.running = False
        self.thread = None
        self.last_event = {k: 0.0 for k in EVENT_KINDS}
        self.candidates = {k: 0 for k in EVENT_KINDS}
        self.active = {k: False for k in EVENT_KINDS}   # событие уже засчитано и плашка ещё видна
        self.misses = {k: 0 for k in EVENT_KINDS}
        self.templates = {k: [] for k in EVENT_KINDS}
        self._scales_key = None
        self.ds = 0.5
        self.frame_h = 1080
        self.last_info = {}

    # --- жизненный цикл
    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True, name="detector")
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=3)

    # --- шаблоны
    def reload_templates(self):
        scales = scale_list(self.config)
        self.ds = min(1.0, max(0.25, float(self.config.get("detect_scale", 0.5))))
        self._scales_key = (tuple(float(s) for s in self.config.get("template_scales", [1.0])), self.ds, self.frame_h)
        default_ref = int(self.config.get("template_ref_height", 1080))
        counts, new = {}, {k: [] for k in EVENT_KINDS}
        for kind in EVENT_KINDS:
            for path in template_files(kind):
                bgr = imread_u(path, cv2.IMREAD_COLOR)
                if bgr is None or bgr.shape[0] < 8 or bgr.shape[1] < 8:
                    continue
                rel = self.frame_h / float(template_ref_height(path, default_ref))
                new[kind].append(_Tpl(path.stem, cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), scales,
                                      float((red_mask(bgr) > 0).mean()), rel))
            counts[kind] = len(new[kind])
        self.templates = new   # атомарная подмена
        return counts

    # --- распознавание одного кадра
    def _roi(self, frame):
        h, w = frame.shape[:2]
        c = self.config
        x0 = int(w * float(c.get("roi_x", 0)) / 100)
        y0 = int(h * float(c.get("roi_y", 0)) / 100)
        x1 = min(w, x0 + max(1, int(w * float(c.get("roi_w", 100)) / 100)))
        y1 = min(h, y0 + max(1, int(h * float(c.get("roi_h", 100)) / 100)))
        return frame[y0:y1, x0:x1]

    def _regions(self, roi, pad, min_w, min_h, want=None):
        """Красные области (в координатах roi, полное разрешение), в которых шаблон вообще может поместиться."""
        ds = self.ds
        small = cv2.resize(roi, None, fx=ds, fy=ds, interpolation=cv2.INTER_AREA) if ds < 1.0 else roi
        mask = red_mask(small)
        k = max(3, int(round(9 * ds))) | 1
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        comps = []
        for i in range(1, n):
            x, y, w, h, area = (int(v) for v in stats[i])
            if w / ds >= min_w and h / ds >= min_h and area >= 12:   # мелкие красные полоски/частицы отбрасываем
                comps.append((area, x, y, w, h))
        if want:   # сначала области, по размеру похожие на шаблон; огромные красные пятна — в конец
            tw0, th0, tw1, th1 = want
            def dist(cm):
                _a, _x, _y, w, h = cm
                w, h = w / ds, h / ds
                return (max(0.0, np.log(w / tw1), np.log(tw0 / w)) + max(0.0, np.log(h / th1), np.log(th0 / h)))
            by_size = sorted(comps, key=lambda cm: (round(dist(cm), 1), -cm[0]))
            by_area = sorted(comps, reverse=True)          # у «Убийства» красная область — большое свечение вокруг плашки
            half = (self.MAX_CANDIDATES + 1) // 2
            comps = by_size[:half] + [cm for cm in by_area[:half] if cm not in by_size[:half]]
        else:
            comps.sort(reverse=True)
        H, W = roi.shape[:2]
        rects = []
        for _a, x, y, w, h in comps[: self.MAX_CANDIDATES]:
            r = [max(0, int(x / ds) - pad), max(0, int(y / ds) - pad), min(W, int((x + w) / ds) + pad), min(H, int((y + h) / ds) + pad)]
            for o in rects:   # пересекающиеся области объединяем — шаблон не ищем дважды в одном месте
                if r[0] < o[2] and o[0] < r[2] and r[1] < o[3] and o[1] < r[3]:
                    o[0], o[1], o[2], o[3] = min(o[0], r[0]), min(o[1], r[1]), max(o[2], r[2]), max(o[3], r[3])
                    break
            else:
                rects.append(r)
        return [tuple(r) for r in rects if r[2] - r[0] >= 8 and r[3] - r[1] >= 8]

    @staticmethod
    def _ncc(img, tpl):
        if tpl is None or tpl.shape[0] > img.shape[0] or tpl.shape[1] > img.shape[1]:
            return -1.0, (0, 0)
        res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(res)
        return (float(mx) if np.isfinite(mx) else -1.0), loc

    def _match(self, crop_gray, crop_red, tpl):
        """Грубый поиск по масштабам (на уменьшенной копии) → точная доводка в полном разрешении."""
        q = tpl.coarse_q
        blur = cv2.GaussianBlur(crop_gray, (0, 0), 0.8)
        coarse = cv2.resize(blur, None, fx=q, fy=q, interpolation=cv2.INTER_AREA) if q != 1.0 else blur
        best_s, best_loc, best_c = None, (0, 0), -1.0
        for s in tpl.scales:
            sc, loc = self._ncc(coarse, tpl.at(s, q))
            if sc > best_c:
                best_s, best_loc, best_c = s, loc, sc
        if best_s is None or best_c < 0.35:          # явно не то — не тратим время на доводку
            return max(best_c, 0.0), None
        cx, cy = int(best_loc[0] / q), int(best_loc[1] / q)
        best, info = -1.0, None
        for k in (0.97, 1.0, 1.03):
            s = best_s * k
            t = tpl.at(s)
            if t is None:
                continue
            m = int(4 / q) + 2
            x0, y0 = max(0, cx - m), max(0, cy - m)
            win = blur[y0:y0 + t.shape[0] + 2 * m, x0:x0 + t.shape[1] + 2 * m]
            sc, loc = self._ncc(win, t)
            if sc <= best:
                continue
            lx, ly = x0 + loc[0], y0 + loc[1]
            patch = crop_red[ly:ly + t.shape[0], lx:lx + t.shape[1]]
            frac = float((patch > 0).mean()) if patch.size else 0.0
            need = tpl.red_frac * 0.5     # под совпадением должна быть красная плашка, как в шаблоне
            score = sc * (1.0 if frac >= need else 0.6 + 0.4 * (frac / need if need else 1.0))
            if score > best:
                best, info = score, (round(s, 3), (lx, ly), round(frac, 2))
        return best, info

    def best_scores(self, roi_bgr):
        """{kind: (score, template_name)}; score −1, если шаблонов/красных областей нет."""
        out = {k: (-1.0, "") for k in EVENT_KINDS}
        self.last_info = {}
        if roi_bgr is None or roi_bgr.size == 0:
            return out
        gray = None
        for kind in EVENT_KINDS:
            tpls = self.templates[kind]
            if not tpls:
                continue
            pad = int(max(max(t.gray.shape[:2]) * max(t.scales) for t in tpls)) + 4
            min_w = min(t.gray.shape[1] * min(t.scales) for t in tpls) * 0.6
            min_h = min(t.gray.shape[0] * min(t.scales) for t in tpls) * 0.5
            want = (min(t.gray.shape[1] * min(t.scales) for t in tpls), min(t.gray.shape[0] * min(t.scales) for t in tpls),
                    max(t.gray.shape[1] * max(t.scales) for t in tpls), max(t.gray.shape[0] * max(t.scales) for t in tpls))
            rects = self._regions(roi_bgr, pad, min_w, min_h, want)
            if not rects:
                out[kind] = (0.0, "")
                continue
            if gray is None:
                gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
            best, name = 0.0, ""
            for x0, y0, x1, y1 in rects:
                cg, cr = gray[y0:y1, x0:x1], red_mask(roi_bgr[y0:y1, x0:x1])
                for tpl in tpls:
                    sc, info = self._match(cg, cr, tpl)
                    if info is not None and sc > best:
                        best, name = sc, tpl.name
                        self.last_info[kind] = {"scale": info[0], "xy": (x0 + info[1][0], y0 + info[1][1]), "red": info[2]}
            out[kind] = (best, name)
        return out

    # --- цикл
    def _decide(self, scores, cfg, now):
        threshold = float(cfg.get("template_threshold", 0.84))
        release_at = threshold - self.RELEASE_DROP
        release_scans = max(2, int(round(2.0 / max(0.1, float(cfg.get("scan_interval", 0.5))))))
        need = max(1, int(cfg.get("event_confirmations", 2)))
        found = sorted(((k, s, n) for k, (s, n) in scores.items() if s >= threshold), key=lambda x: -x[1])
        kind = name = None
        score = 0.0
        if found and (len(found) == 1 or found[0][1] - found[1][1] >= 0.035):
            kind, score, name = found[0]
        fired = None
        for k in EVENT_KINDS:
            if self.active[k]:
                # плашка «держится», пока счёт не упадёт под порог отпускания несколько сканов подряд
                self.misses[k] = 0 if scores[k][0] >= release_at else self.misses[k] + 1
                if self.misses[k] >= release_scans:
                    self.active[k], self.misses[k], self.candidates[k] = False, 0, 0
                continue
            if k == kind:
                self.candidates[k] += 1
                if self.candidates[k] >= need:
                    self.candidates[k] = 0
                    if now - self.last_event[k] >= int(cfg.get("cooldown_seconds", 10)):
                        self.last_event[k] = now
                        fired = (k, f"{name}_{score:.2f}")
                    self.active[k], self.misses[k] = True, 0
            else:
                self.candidates[k] = 0
        return fired

    def _run(self):
        counts = self.reload_templates()
        if not counts["kill"] and not counts["death"]:
            self.on_status("Нет шаблонов HUD — добавьте хотя бы один на вкладке «Распознавание».")
            return
        self.on_status(f"Детектор запущен: шаблоны убийств={counts['kill']}, смертей={counts['death']}")
        last_ts = 0.0
        try:
            while self.running:
                started = time.perf_counter()
                cfg = self.config
                latest = self.recorder.latest
                if latest is None or latest[0] == last_ts:
                    time.sleep(0.05)
                    continue
                last_ts, frame = latest
                key = (tuple(float(s) for s in cfg.get("template_scales", [1.0])),
                       min(1.0, max(0.25, float(cfg.get("detect_scale", 0.5)))), frame.shape[0])
                if key != self._scales_key:
                    self.frame_h = frame.shape[0]
                    self.reload_templates()
                roi = self._roi(frame)
                scores = self.best_scores(roi) if roi.size else {k: (-1.0, "") for k in EVENT_KINDS}
                if self.on_scores:
                    self.on_scores(scores["kill"][0], scores["death"][0])
                fired = self._decide(scores, cfg, time.monotonic())
                if fired:
                    k, label = fired
                    file_log(f"detect {k}: {label} {self.last_info.get(k)}")
                    self.on_event(k, label)
                time.sleep(max(0.08, float(cfg.get("scan_interval", 0.5)) - (time.perf_counter() - started)))
        except Exception as exc:
            self.on_status(f"Ошибка детектора: {exc}")
            file_log(f"detector error: {exc!r}")
        self.on_status("Распознавание остановлено")
