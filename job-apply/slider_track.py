# -*- coding: utf-8 -*-
"""拟人滑块拖动轨迹（给 51job 阿里云滑块「按住滑块，拖动到最右边」用）。

背景：2026-12-28 起 51job 换成阿里云访问验证（aliyunCaptcha 2.0 滑块）。用平滑的
ease-out 曲线把滑块拖到最右端，服务端判定仍是 `VerifyCode=F001`（风控拦截：轨迹被判机器）。
F001 的含义与轨迹形态特征来自公开资料（kangleyao/slider-captcha-lab《轨迹形态理论》、
jackspeng/aliyun-slider-solve 等）：真人拖动不是平滑曲线，而是

    起步前先接近 → 慢逼近 → 谷底犹豫（看缺口）→ 末端甩鞭（高速冲过去）→ 收尾/回拉

具体特征（本文件按这些公开特征自写实现，未拷贝第三方代码）：
  - 前段（约 45~60% 帧）只走 15~30% 距离（慢逼近）；峰值速度出现在行程 ~75% 处且很高
    （4000~12000 px/s），不是一起步就冲；
  - 中段 40~110ms 的停顿（犹豫，看缺口）；时间间隔 65% 在 3.5~6.5ms、带 70~220ms 长尾，
    下限约 1.2ms；
  - dx 量化到 ~0.5px 网格、~4% 完全静止帧、1~3 次小幅反向微调；
  - y 轴单向缓漂（向上为主，避免向下漂出组件）+ 少量振荡；
  - 末端可能拖过头再回拉几像素；落点只偏正（对「拖到最右」就是多拖几像素让组件钳在右端）。

用法：
    track = make_human_track(total_dx)          # [(dx, dy, dt_ms), ...] 累计 dx == total_dx
    human_drag(c, x1, y1, total_dx, rng)        # 用 CDP 按时间调度把轨迹发出去
"""

from __future__ import annotations

import math
import random
import time


def _quantize_and_fix(track: list[list[float]], total: float, rng) -> list[tuple[float, float, float]]:
    """把 dx 量化到 ~0.5px 网格（真实鼠标的取样噪声），再按比例校正总位移。"""
    grid = rng.uniform(0.42, 0.58)
    q = []
    for dx, dy, dt in track:
        v = round(dx / grid) * grid
        if v > 0.5 and rng.random() < 0.35:
            v += rng.choice((-1, 1)) * grid
        q.append(v)
    # 残差按帧位移占比分摊（大帧吃大头），保证 sum == total
    q_sum = sum(q)
    if abs(q_sum) > 0.01:
        k = total / q_sum
        q = [v * k if abs(v) > 0.05 else v for v in q]
    diff = total - sum(q)
    if abs(diff) > 1e-9:
        pos = [i for i, v in enumerate(q) if v >= 1.0]
        if pos:
            w = sum(q[i] for i in pos)
            for i in pos:
                q[i] += diff * q[i] / w
        else:
            q[-1] += diff
    return [(q[i], track[i][1], track[i][2]) for i in range(len(track))]


def make_human_track(total_dx: float, rng=None) -> list[tuple[float, float, float]]:
    """生成拟人拖动轨迹 [(dx, dy, dt_ms)]，累计 dx == total_dx（误差 < 1e-6）。"""
    rng = rng or random
    total = float(total_dx)

    # ---- 1. 各阶段帧数与距离预算 ----
    front_n = rng.randint(28, 52)                       # 慢逼近
    valley_n = rng.randint(3, 6)                        # 谷底犹豫
    flick_n = rng.randint(16, 28)                       # 末端甩鞭
    coast_n = rng.randint(5, 10)                        # 收尾滑行
    long_tail = rng.random() < 0.65 and (front_n + valley_n + flick_n + coast_n) > 40
    back_n = 0
    back_total = 0.0
    if rng.random() < 0.55:
        back_n = rng.randint(6, 13)                     # 末端回拉（拖过头再拖回来一点）
        back_total = rng.uniform(3.0, 12.0)
        if back_total >= total * 0.25:
            back_n, back_total = 0, 0.0

    main_total = total + back_total                     # 主段要多走 back_total，回拉后正好落在 total
    front_budget = main_total * rng.uniform(0.15, 0.30)
    valley_share = rng.uniform(0.02, 0.05)
    flick_share = rng.uniform(0.86, 0.94)
    rest = main_total - front_budget
    valley_dx = rest * valley_share
    flick_dx = rest * flick_share
    coast_dx = rest - valley_dx - flick_dx

    track: list[list[float]] = []

    # ---- 2. 前段：慢逼近（dt 偏大、dx 小且不均匀）----
    fw = []
    for j in range(front_n):
        u = j / max(1, front_n - 1)
        # 手在找滑块：时快时慢
        w = 0.5 + rng.random() + (0.6 if 0.35 < u < 0.65 else 0.0) * rng.random()
        fw.append(w)
    ws = sum(fw)
    for j in range(front_n):
        dx = front_budget * fw[j] / ws
        r = rng.random()
        if r < 0.55:
            dt = rng.uniform(4.0, 12.0)
        elif r < 0.85:
            dt = rng.uniform(12.0, 35.0)
        else:
            dt = rng.uniform(35.0, 90.0)
        track.append([dx, 0.0, dt])

    # ---- 3. 谷底：微位移 + 大间隔（看缺口）----
    for _ in range(valley_n):
        track.append([valley_dx / valley_n, 0.0, rng.uniform(40.0, 110.0)])

    # ---- 4. 甩鞭：窄驼峰，峰值帧集中大量位移，dt 2.5~6.5ms（峰值速度 4000~12000 px/s）----
    pk = rng.uniform(0.35, 0.60)
    sigma = rng.uniform(0.07, 0.11)
    fshape = []
    for j in range(flick_n):
        ph = j / max(1, flick_n - 1)
        fshape.append(0.05 + math.exp(-((ph - pk) ** 2) / (2 * sigma ** 2)))
    fs = sum(fshape)
    for s in fshape:
        track.append([flick_dx * s / fs, 0.0, rng.uniform(2.5, 6.5)])

    # ---- 5. 收尾：中速滑行 ----
    for _ in range(coast_n):
        track.append([coast_dx / coast_n, 0.0, rng.uniform(6.0, 16.0)])

    # ---- 6. 末端回拉：最后 back_n 帧 dx 为负（先让主段补足 back_total）----
    if back_n:
        weights = [1.0 + math.sin(math.pi * (k + 1) / back_n) for k in range(back_n)]
        wsum = sum(weights)
        backs = [back_total * w / wsum for w in weights]
        for k in range(back_n):
            dt = rng.uniform(40.0, 140.0) if k == 0 else rng.uniform(3.5, 10.0)
            track.append([-backs[k], 0.0, dt])

    n = len(track)

    # ---- 7. 零位移帧（真人 ~4% 帧完全静止）：把 dx 摊到右邻 ----
    for _ in range(max(1, int(n * rng.uniform(0.03, 0.07)))):
        zi = rng.randint(2, n - 3)
        dx = track[zi][0]
        if dx > 0.05:
            track[zi][0] = 0.0
            track[zi + 1][0] += dx

    # ---- 8. 中途反向微调（对位置的手感）：回拉一点再补回 ----
    for _ in range(rng.randint(1, 3)):
        ri = rng.randint(int(n * 0.25), max(int(n * 0.25) + 2, int(n * 0.78)))
        if ri + 3 >= n:
            continue
        pull = rng.uniform(0.8, 2.2)
        track[ri][0] -= pull * 0.6
        track[ri + 1][0] -= pull * 0.4
        track[ri + 2][0] += pull

    # ---- 9. 中途犹豫停顿：给某一帧叠加 60~160ms ----
    rp = rng.random()
    n_pauses = 0 if rp < 0.40 else (1 if rp < 0.80 else 2)
    for _ in range(n_pauses):
        pi = rng.randint(int(n * 0.40), max(int(n * 0.40) + 1, int(n * 0.85)) - 1)
        pi = min(pi, n - 2)
        track[pi][2] += rng.uniform(60.0, 160.0)

    # ---- 10. 时间间隔长尾：少量帧 dt 拉到 70~220ms（真实输入采样抖动）----
    if long_tail:
        for _ in range(rng.randint(1, 3)):
            ti = rng.randint(2, n - 2)
            track[ti][2] += rng.uniform(30.0, 90.0)

    # ---- 11. 量化 + 总位移校正 ----
    q = _quantize_and_fix(track, total, rng)

    # ---- 12. y 轴：单向缓漂（75% 向上，避免向下漂出组件）+ 轻微振荡 + 小抖动 ----
    if rng.random() < 0.75:
        y_drift = -rng.uniform(28.0, 80.0)
    else:
        y_drift = rng.uniform(8.0, 22.0)
    y_amp = rng.uniform(3.0, 8.0)
    cycles = rng.uniform(0.5, 1.1)
    out = []
    for i, (dx, dy, dt) in enumerate(q):
        u = (i + 1) / len(q)
        y = y_drift * u + y_amp * (math.sin(math.pi * u) ** 1.7) * math.sin(2 * math.pi * cycles * u)
        out.append((dx, y, dt))
    # dy 转成逐帧增量
    res = []
    prev_y = 0.0
    for dx, y, dt in out:
        res.append((dx, y - prev_y, dt))
        prev_y = y
    # 最后再校正一次总位移（量化/往返误差）
    diff = total - sum(t[0] for t in res)
    if abs(diff) > 1e-6:
        imax = max(range(len(res)), key=lambda i: res[i][0])
        dx, dy, dt = res[imax]
        res[imax] = (dx + diff, dy, dt)
    return res


def _ev(c, typ: str, x: float, y: float, buttons: int) -> None:
    params = {"type": typ, "x": x, "y": y, "pointerType": "mouse", "button": "left", "buttons": buttons}
    if typ in ("mousePressed", "mouseReleased"):
        params["clickCount"] = 1
    c.cmd("Input.dispatchMouseEvent", params)


def human_drag(c, x1: float, y1: float, total_dx: float, rng=None) -> dict:
    """按拟人轨迹把鼠标从 (x1, y1) 拖到右侧 total_dx 像素处（CDP 事件按时间调度）。

    返回统计信息（事件数、时长）供日志/调试。
    """
    rng = rng or random
    track = make_human_track(total_dx, rng)

    # 接近：先出现在滑块左下方/左上方，停一下，再分几步移到滑块上
    try:
        ax = x1 - rng.uniform(60.0, 120.0)
        ay = y1 + rng.uniform(-18.0, 18.0)
        _ev(c, "mouseMoved", ax, ay, 0)
        time.sleep(rng.uniform(0.20, 0.40))
        steps = rng.randint(5, 8)
        for s in range(1, steps + 1):
            t = s / steps
            _ev(c, "mouseMoved", ax + (x1 - ax) * t, ay + (y1 - ay) * t, 0)
            time.sleep(rng.uniform(0.012, 0.030))
        time.sleep(rng.uniform(0.25, 0.50))
    except Exception:  # noqa: BLE001
        pass

    _ev(c, "mousePressed", x1, y1, 1)
    time.sleep(rng.uniform(0.05, 0.11))

    t0 = time.perf_counter()
    sched = 0.0
    cx = cy = 0.0
    for dx, dy, dt_ms in track:
        sched += dt_ms
        cx += dx
        cy += dy
        _ev(c, "mouseMoved", x1 + cx, y1 + cy, 1)
        el = (time.perf_counter() - t0) * 1000.0
        if sched > el:
            time.sleep((sched - el) / 1000.0)

    time.sleep(rng.uniform(0.010, 0.040))
    _ev(c, "mouseReleased", x1 + cx, y1 + cy, 0)
    return {"events": len(track), "ms": round(sched), "dx": round(cx, 1), "dy": round(cy, 1)}
