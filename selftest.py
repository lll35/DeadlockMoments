"""Самопроверка: DeadlockMoments.exe --selftest [--out файл.txt]
Работает без игры и без окна. Код возврата 0 — всё нужное работает, 1 — есть критичная ошибка."""
import sys, os, platform, tempfile, time, traceback
from pathlib import Path

RESULTS = []   # (статус, название, детали)


def check(name, critical=True):
    def deco(fn):
        t = time.perf_counter()
        try:
            detail = fn() or ""
            RESULTS.append(("PASS", name, f"{detail} ({time.perf_counter() - t:.1f} с)".strip()))
        except Exception as exc:
            status = "FAIL" if critical else "WARN"
            RESULTS.append((status, name, f"{type(exc).__name__}: {exc}"))
            if os.environ.get("SELFTEST_TRACE"):
                traceback.print_exc()
        return fn
    return deco


def run(argv=None):
    argv = argv if argv is not None else sys.argv
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else None
    import core
    if not core.IS_WIN:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")   # на Windows — настоящая платформа Qt
    on_ci = bool(os.environ.get("CI"))

    @check("Система")
    def _():
        ver = platform.version()
        if core.IS_WIN:
            build = int(ver.split(".")[-1]) if ver.split(".")[-1].isdigit() else 0
            if sys.getwindowsversion().major < 10:
                raise RuntimeError(f"Нужна Windows 10 или 11, найдена {platform.platform()}")
            return f"{platform.platform()} (сборка {build}), Python {platform.python_version()}, {platform.machine()}"
        return f"НЕ Windows: {platform.platform()} — часть проверок ограничена"

    @check("Библиотеки: numpy, OpenCV")
    def _():
        import numpy, cv2
        return f"numpy {numpy.__version__}, opencv {cv2.__version__}"

    @check("Захват экрана (mss)", critical=not on_ci)
    def _():
        import mss
        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[1])
        return f"монитор 1: {shot.width}×{shot.height}"

    @check("Список окон Windows", critical=False)
    def _():
        return f"найдено окон: {len(core.list_windows())}"

    @check("Кодирование MP4 (libx264 + AAC) и чтение клипа")
    def _():
        import av, numpy as np, cv2
        from fractions import Fraction
        path = Path(tempfile.gettempdir()) / "dm_selftest.mp4"
        c = av.open(str(path), "w")
        v = c.add_stream("libx264", rate=30)
        v.width, v.height, v.pix_fmt = 640, 360, "yuv420p"
        v.options = {"preset": "veryfast", "crf": "24"}
        a = c.add_stream("aac", rate=48000)
        a.layout = "stereo"
        for i in range(45):
            img = np.full((360, 640, 3), (i * 5 % 255, 80, 160), np.uint8)
            f = av.VideoFrame.from_ndarray(img, format="bgr24")
            f.pts, f.time_base = i, Fraction(1, 30)
            for p in v.encode(f):
                c.mux(p)
        for p in v.encode():
            c.mux(p)
        tone = (np.sin(np.arange(48000 * 1.5) * 0.05) * 0.2).astype(np.float32)
        pcm = np.column_stack((tone, tone))
        for off in range(0, len(pcm) - 1023, 1024):
            af = av.AudioFrame.from_ndarray(np.ascontiguousarray(pcm[off:off + 1024].T), format="fltp", layout="stereo")
            af.sample_rate, af.pts, af.time_base = 48000, off, Fraction(1, 48000)
            for p in a.encode(af):
                c.mux(p)
        for p in a.encode():
            c.mux(p)
        c.close()
        cap = cv2.VideoCapture(str(path))
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        ok, _ = cap.read()
        cap.release()
        size = path.stat().st_size
        path.unlink(missing_ok=True)
        if not ok or frames < 30:
            raise RuntimeError(f"клип не читается обратно (кадров: {frames})")
        return f"кадров {frames}, {size // 1024} КБ"

    @check("Системный звук (soundcard)", critical=False)
    def _():
        import soundcard as sc
        spk = sc.default_speaker()
        if spk is None:
            raise RuntimeError("нет устройства вывода звука — видео будет без звука")
        return f"устройство: {spk.name}"

    @check("Папка данных доступна для записи")
    def _():
        core.DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe = core.DATA_DIR / ".write_test"
        probe.write_text("ok")
        probe.unlink()
        return str(core.DATA_DIR)

    @check("Шаблоны HUD найдены")
    def _():
        core.seed_templates()
        k, d = len(core.template_files("kill")), len(core.template_files("death"))
        if not k or not d:
            raise RuntimeError(f"убийство={k}, смерть={d} — стартовые шаблоны не упакованы в сборку")
        return f"убийство={k}, смерть={d}"

    @check("Детектор находит события на тестовых кадрах")
    def _():
        import cv2, numpy as np
        class Rec: latest = None
        det = core.EventDetector(dict(core.DEFAULT_CONFIG), Rec(), lambda *a: None, lambda *a: None)
        det.frame_h = 1080
        det.reload_templates()
        bg = np.full((1080, 1920, 3), (45, 55, 60), np.uint8)
        empty = det.best_scores(bg)
        d = core.imread_u(core.USER_TEMPLATES / "death" / "deadlock_respawn_label.png")
        f = bg.copy(); f[700:700 + d.shape[0], 800:800 + d.shape[1]] = d
        hit = det.best_scores(f)
        if hit["death"][0] < 0.9 or empty["death"][0] >= 0.5:
            raise RuntimeError(f"смерть: на кадре {hit['death'][0]:.2f}, на пустом {empty['death'][0]:.2f}")
        return f"смерть {hit['death'][0]:.2f} (пустой кадр {max(empty['death'][0], 0):.2f})"

    @check("Интерфейс (Qt) создаётся")
    def _():
        from PySide6.QtWidgets import QApplication
        main = sys.modules.get("__main__")
        if not hasattr(main, "MainWindow"):   # в собранном exe окно живёт в __main__
            import main
        app = QApplication.instance() or QApplication([])
        win = main.MainWindow()
        n = win.tabs.count()
        win.tick_timer.stop()
        win.close()
        return f"вкладок: {n}"

    lines = [f"Deadlock Moments — самопроверка {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    lines += [f"[{s}] {n}: {d}" for s, n, d in RESULTS]
    fails = sum(1 for s, _, _ in RESULTS if s == "FAIL")
    warns = sum(1 for s, _, _ in RESULTS if s == "WARN")
    lines.append(f"ИТОГ: {'ОШИБКИ' if fails else 'OK'} (критичных: {fails}, предупреждений: {warns})")
    text = "\n".join(lines)
    try:
        target = out or (core.DATA_DIR / "selftest.txt")
        target.write_text(text, encoding="utf-8")
    except Exception:
        pass
    if sys.stdout:   # у --windowed сборки консоли нет
        print(text)
    return 1 if fails else 0
