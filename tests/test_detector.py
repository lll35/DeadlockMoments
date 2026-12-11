"""Синтетическая проверка детектора (без игры и без GUI): python tests/test_detector.py
Реальные матчи этим не заменить — тест ловит регрессии и грубые ошибки (масштаб, шум, повторы)."""
import sys, time, random
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cv2
import numpy as np
import core

RNG = np.random.default_rng(7)
random.seed(7)
DEATH = core.imread_u(core.USER_TEMPLATES / "death" / "deadlock_respawn_label.png")
KILL_LABEL = core.imread_u(core.USER_TEMPLATES / "kill" / "deadlock_kill_label.png")
KILL_FULL = core.imread_u(core.USER_TEMPLATES / "kill" / "deadlock_kill_emblem.png")


def background(h, w):
    """Сцена с «шумом игры»: градиенты, тёмные блоки, красные полосы здоровья, белый текст."""
    base = np.zeros((h, w, 3), np.float32)
    base += np.linspace(20, 90, h)[:, None, None] * RNG.uniform(0.6, 1.4, 3)
    base += RNG.normal(0, 12, (h // 8, w // 8, 3)).repeat(8, 0).repeat(8, 1)[:h, :w]
    img = np.clip(base, 0, 255).astype(np.uint8)
    for _ in range(14):  # красные объекты (ХП, частицы) — главный источник ложных срабатываний
        x, y = random.randrange(w - 200), random.randrange(h - 60)
        cv2.rectangle(img, (x, y), (x + random.randrange(40, 380), y + random.randrange(8, 40)),
                      (random.randrange(0, 60), random.randrange(0, 70), random.randrange(150, 255)), -1)
    for _ in range(8):
        cv2.putText(img, random.choice(["HP 450", "Souls 1203", "Mid Boss", "Trooper", "12:45"]),
                    (random.randrange(w - 250), random.randrange(40, h - 20)),
                    cv2.FONT_HERSHEY_SIMPLEX, h / 900 * random.uniform(0.8, 1.6), (240, 240, 240), 2, cv2.LINE_AA)
    return img


def degrade(img):
    img = cv2.GaussianBlur(img, (0, 0), random.uniform(0.3, 0.9))
    noise = RNG.normal(0, 3, img.shape)
    img = np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, random.choice([60, 75, 90])])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def paste(frame, tpl, rel, jitter):
    s = rel * jitter
    t = cv2.resize(tpl, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA)
    h, w = frame.shape[:2]
    x, y = random.randrange(0, w - t.shape[1]), random.randrange(0, h - t.shape[0])
    t = np.clip(t.astype(np.float32) * random.uniform(0.85, 1.1), 0, 255).astype(np.uint8)
    frame[y:y + t.shape[0], x:x + t.shape[1]] = t
    return x, y


def add_timer(frame, x, y, tpl, rel):  # цифры таймера справа от «До возрождения:»
    cv2.putText(frame, str(random.randrange(3, 60)), (x + int(tpl.shape[1] * rel) + 6, y + int(tpl.shape[0] * rel * 0.75)),
                cv2.FONT_HERSHEY_SIMPLEX, rel * 1.1, (255, 255, 255), 3, cv2.LINE_AA)


def kill_popup(frame, rel, jitter):
    """Красное свечение + портрет + плашка «УБИЙСТВО» + случайное число душ."""
    h, w = frame.shape[:2]
    cx, cy = random.randrange(150, w - 150), random.randrange(150, h - 150)
    glow = np.zeros((h, w), np.float32)
    cv2.circle(glow, (cx, cy), int(70 * rel), 1.0, -1)
    glow = cv2.GaussianBlur(glow, (0, 0), 25 * rel)[..., None]
    frame[:] = np.clip(frame * (1 - glow) + np.array([20, 20, 230]) * glow, 0, 255).astype(np.uint8)
    cv2.ellipse(frame, (cx, cy - int(10 * rel)), (int(22 * rel), int(40 * rel)), 0, 0, 360, (15, 10, 60), -1)
    s = rel * jitter
    t = cv2.resize(KILL_LABEL, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA)
    x, y = cx - t.shape[1] // 2, cy - t.shape[0] // 2
    frame[y:y + t.shape[0], x:x + t.shape[1]] = t
    cv2.putText(frame, str(random.randrange(100, 999)), (cx - int(20 * rel), cy + int(38 * rel)),
                cv2.FONT_HERSHEY_SIMPLEX, rel * 0.9, (200, 255, 120), 2, cv2.LINE_AA)


class Rec:  # заглушка рекордера
    latest = None


def make_detector(h):
    det = core.EventDetector(dict(core.DEFAULT_CONFIG), Rec(), lambda *a: None, lambda *a: None)
    det.frame_h = h
    det.reload_templates()
    return det


def run_positive_negative():
    thr = core.DEFAULT_CONFIG["template_threshold"]
    rows = []
    for h, w in ((720, 1280), (1080, 1920), (1440, 2560)):
        rel = h / 1080
        det = make_detector(h)
        tp_d = tp_k = fp = n = 0
        times = []
        trials = 25
        for i in range(trials):
            # смерть
            f = background(h, w)
            x, y = paste(f, DEATH, rel, random.uniform(0.93, 1.07))
            add_timer(f, x, y, DEATH, rel)
            t0 = time.perf_counter(); sc = det.best_scores(degrade(f)); times.append(time.perf_counter() - t0)
            tp_d += sc["death"][0] >= thr
            # убийство
            f = background(h, w)
            kill_popup(f, rel, random.uniform(0.93, 1.07))
            sc = det.best_scores(degrade(f))
            tp_k += sc["kill"][0] >= thr
            # пустой кадр
            f = background(h, w)
            t0 = time.perf_counter(); sc = det.best_scores(degrade(f)); times.append(time.perf_counter() - t0)
            fp += (sc["death"][0] >= thr) + (sc["kill"][0] >= thr)
            n += 1
        rows.append((f"{w}x{h}", tp_d, tp_k, fp, n, np.mean(times) * 1000, np.max(times) * 1000))
    print(f"{'кадр':>10} {'смерть':>8} {'убийство':>9} {'ложные':>7} {'мс/кадр ср.':>12} {'макс.':>7}")
    ok = True
    for name, d, k, fp, n, avg, mx in rows:
        print(f"{name:>10} {d:>5}/{n:<2} {k:>6}/{n:<2} {fp:>7} {avg:>12.1f} {mx:>7.1f}")
        ok &= (d >= n * 0.9 and k >= n * 0.9 and fp == 0)
    return ok


def run_state_machine():
    """Один клип на одну смерть, даже если счёт «мигает»; два убийства с паузой — два клипа."""
    det = core.EventDetector(dict(core.DEFAULT_CONFIG), Rec(), lambda *a: None, lambda *a: None)
    cfg = dict(core.DEFAULT_CONFIG)
    events, t = [], 1000.0
    def tick(kill, death):
        nonlocal t
        f = det._decide({"kill": (kill, "k"), "death": (death, "d")}, cfg, t)
        if f:
            events.append((round(t - 1000, 1), f[0]))
        t += cfg["scan_interval"]
    for _ in range(4): tick(0.1, 0.1)
    for i in range(60):                       # 30 секунд плашки смерти с миганием
        tick(0.1, 0.55 if i % 9 == 4 else 0.93)
    for _ in range(10): tick(0.1, 0.1)        # плашка исчезла
    for _ in range(6): tick(0.9, 0.1)         # убийство 1
    for _ in range(30): tick(0.1, 0.1)
    for _ in range(6): tick(0.9, 0.1)         # убийство 2 (через 15 с)
    for _ in range(3): tick(0.1, 0.1)
    tick(0.95, 0.1)                           # одиночный всплеск (1 скан) — не событие
    tick(0.1, 0.1)
    print("события:", events)
    kinds = [k for _, k in events]
    return kinds == ["death", "kill", "kill"]


if __name__ == "__main__":
    print("== Синтетические кадры ==")
    a = run_positive_negative()
    print("== Логика повторов ==")
    b = run_state_machine()
    print("ИТОГ:", "OK" if a and b else "ПРОВАЛ", f"(кадры={a}, повторы={b})")
    sys.exit(0 if a and b else 1)
