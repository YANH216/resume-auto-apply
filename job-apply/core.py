# -*- coding: utf-8 -*-
"""公共工具：常驻 Chrome 窗口 + 轻量 CDP 连接。

- 每个平台固定一个调试端口和一个资料目录（profiles/<platform>）。
- 脚本启动时：如果这个窗口已经开着就直接接管，没有才打开；用完只断开连接、不关窗口。
- Chrome 以普通方式启动（不带自动化标记），只做导航/读 DOM/执行 JS/截图 等基础指令，
  不启用会被站点检测的调试域（否则猎聘等站点会把页面清成 about:blank）。
"""

from __future__ import annotations

import base64
import json
import os
import random
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE_DIR = ROOT / "profiles"
DATA_DIR = ROOT / "data"
RECON_DIR = DATA_DIR / "recon"
SCREEN_DIR = DATA_DIR / "screenshots"
LOCK_DIR = DATA_DIR / ".locks"
APPLICATIONS_FILE = DATA_DIR / "applications.json"


def find_chrome() -> Path:
    """定位 Chrome 可执行文件：环境变量 CHROME_EXE → 常见安装路径 → PATH 里的 chrome/msedge。"""
    env = os.environ.get("CHROME_EXE")
    if env and Path(env).exists():
        return Path(env)
    cands = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ]
    for p in cands:
        try:
            if str(p) and p.exists():
                return p
        except OSError:
            continue
    for name in ("chrome", "google-chrome", "chromium", "msedge"):
        w = shutil.which(name)
        if w:
            return Path(w)
    return cands[0]


CHROME_EXE = find_chrome()

SHARED_PORT = 9333
SHARED_PROFILE = PROFILE_DIR / "liepin"  # 所有平台共用的常驻 Chrome 窗口（已登录猎聘的资料目录）
PLATFORM_PORTS = {"liepin": SHARED_PORT, "boss": SHARED_PORT, "zhaopin": SHARED_PORT, "job51": SHARED_PORT}
PLATFORM_DOMAINS = {
    "liepin": "liepin.com",
    "boss": "zhipin.com",
    "zhaopin": "zhaopin.com",
    "job51": "51job.com",
}

for _d in (PROFILE_DIR, DATA_DIR, RECON_DIR, SCREEN_DIR, LOCK_DIR):
    _d.mkdir(parents=True, exist_ok=True)


@contextmanager
def file_lock(name: str, timeout: float = 20.0):
    """跨进程文件锁（Windows 用 msvcrt.locking，其他系统用 fcntl.flock）。

    用于四个平台并行投递时保护共享文件（applications.json / skill_health.json 等）的读改写，
    避免两个进程同时读旧内容再保存 → 丢掉对方的更新。
    """
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = LOCK_DIR / (name if name.endswith(".lock") else name + ".lock")
    f = open(path, "a+b")
    locked = False
    try:
        f.seek(0, os.SEEK_END)
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        deadline = time.time() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.time() >= deadline:
                    raise TimeoutError(f"等待文件锁超时：{path.name}")
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except Exception:  # noqa: BLE001
                pass
        try:
            f.close()
        except Exception:  # noqa: BLE001
            pass


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Chrome:
    """常驻 Chrome 的轻量控制句柄。close() 只断开连接，quit() 才真正关窗口。"""

    def __init__(self, platform: str, start_url: str | None = None):
        self.platform = platform
        self.port = SHARED_PORT
        self.proc = None
        self.attached = False
        self._msg_id = 0

        if self._port_alive():
            self.attached = True
        else:
            args = [
                str(CHROME_EXE),
                f"--remote-debugging-port={self.port}",
                f"--user-data-dir={SHARED_PROFILE}",
                "--no-first-run",
                "--no-default-browser-check",
                "--start-maximized",
            ]
            if start_url and start_url != "about:blank":
                args.append(start_url)
            self.proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            self._wait_port()

        self._connect_page(start_url)

        if start_url and start_url != "about:blank":
            cur = self.url()
            if cur != start_url and not cur.startswith(start_url.rstrip("/")):
                self.goto(start_url, wait=1.5)

    # ---------- 连接 ----------
    def _get_json(self, path: str):
        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}{path}", timeout=3
        ) as r:
            return json.loads(r.read().decode("utf-8"))

    def _port_alive(self) -> bool:
        try:
            self._get_json("/json/version")
            return True
        except Exception:  # noqa: BLE001
            return False

    def _wait_port(self, timeout: float = 20.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._port_alive():
                return
            time.sleep(0.4)
        raise RuntimeError("Chrome 调试端口未就绪（可能 Chrome 启动失败）")

    def _new_tab(self, url: str):
        """用浏览器级 CDP 新开一个标签页，返回 /json/list 里的 target 信息。"""
        import websocket

        browser_ws = self._get_json("/json/version").get("webSocketDebuggerUrl")
        w = websocket.create_connection(browser_ws, timeout=10)
        tid = None
        try:
            w.send(json.dumps({"id": 1, "method": "Target.createTarget", "params": {"url": url}}))
            deadline = time.time() + 10
            while time.time() < deadline:
                msg = json.loads(w.recv())
                if msg.get("id") == 1:
                    tid = (msg.get("result") or {}).get("targetId")
                    break
        finally:
            w.close()
        time.sleep(1.0)
        pages = [t for t in self._get_json("/json/list") if t.get("type") == "page"]
        for p in pages:
            if p.get("id") == tid:
                return p
        return pages[0] if pages else None

    def _connect_page(self, start_url: str | None = None) -> None:
        import websocket

        domain = PLATFORM_DOMAINS.get(self.platform, "")
        pages = [t for t in self._get_json("/json/list") if t.get("type") == "page"]
        target = next((p for p in pages if domain and domain in (p.get("url") or "")), None)
        if target is None and start_url and start_url != "about:blank":
            target = self._new_tab(start_url)  # 本平台还没有标签页 → 新开一个
        if target is None:
            target = next((p for p in pages if (p.get("url") or "").startswith("http")), None)
        if target is None:
            target = pages[0] if pages else self._new_tab("about:blank")
        if target is None:
            raise RuntimeError("没有可用的页面标签")
        self.ws = websocket.create_connection(
            target["webSocketDebuggerUrl"], timeout=30
        )

    # ---------- 基础指令 ----------
    def _reconnect(self, attempts: int = 2, delay: float = 0.6) -> bool:
        """websocket 断开/超时后尝试重新接管同一个平台标签页（不关 Chrome）。"""
        for _ in range(max(1, attempts)):
            try:
                self.close()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(delay)
            try:
                self._connect_page(None)
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def cmd(self, method: str, params: dict | None = None, timeout: float = 30):
        """发一条 CDP 指令；连接类异常时自动重连并重试一次（Input.* 不重试，避免重复点击/输入）。"""
        attempts = 1 if method.startswith("Input.") or method in ("Browser.close",) else 2
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                self._msg_id = getattr(self, "_msg_id", 0) + 1
                mid = self._msg_id
                self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
                deadline = time.time() + timeout
                while time.time() < deadline:
                    try:
                        raw = self.ws.recv()
                    except Exception as exc:  # websocket 超时/断开 → 连接类异常
                        raise ConnectionError(f"CDP 连接异常（{method}）: {type(exc).__name__}: {exc}") from exc
                    if not raw:
                        raise ConnectionError(f"CDP 连接已关闭（{method}）")
                    msg = json.loads(raw)
                    if msg.get("id") != mid:
                        continue  # 事件或其他消息，忽略
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method} 失败: {msg['error']}")
                    return msg.get("result", {})
                raise TimeoutError(f"CDP {method} 超时")
            except RuntimeError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise
                if not self._reconnect():
                    raise
                # 重连成功 → 重试一次
        if last_exc:
            raise last_exc
        raise RuntimeError(f"CDP {method} 失败")

    def js(self, expression: str):
        """在页面里执行 JS 并返回值。"""
        res = self.cmd(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
                "userGesture": True,
            },
        )
        if res.get("exceptionDetails"):
            raise RuntimeError("JS 异常: " + str(res["exceptionDetails"].get("text")))
        return res.get("result", {}).get("value")

    def mouse_click(self, x: float, y: float) -> None:
        """在页面坐标 (x, y) 处模拟一次真实鼠标点击。"""
        self.cmd("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        for kind in ("mousePressed", "mouseReleased"):
            self.cmd(
                "Input.dispatchMouseEvent",
                {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1},
            )

    def mouse_drag(self, x1: float, y1: float, x2: float, y2: float, steps: int = 30, step_delay: float = 0.03) -> None:
        """按住鼠标从 (x1,y1) 拖到 (x2,y2)（模拟真人拖动，比如滑块验证）。"""
        self.cmd("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x1, "y": y1})
        self.cmd("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x1, "y": y1, "button": "left", "buttons": 1, "clickCount": 1})
        for i in range(1, steps + 1):
            t = i / steps
            tt = 1 - (1 - t) ** 2  # 先快后慢
            x = x1 + (x2 - x1) * tt
            y = y1 + (y2 - y1) * tt + random.uniform(-1.5, 1.5)
            self.cmd("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "left", "buttons": 1})
            time.sleep(step_delay)
        self.cmd("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x2, "y": y2, "button": "left", "buttons": 0, "clickCount": 1})

    def click_text(self, text: str, exact: bool = True) -> bool:
        """点击页面上文字匹配的第一个可见元素（用真实鼠标事件）。"""
        expr = """
        (() => {
          const want = __TEXT__;
          const exact = __EXACT__;
          const els = [...document.querySelectorAll('a, button, [role=button], span, div, li')];
          for (const el of els) {
            const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
            if (!(exact ? t === want : t.includes(want))) continue;
            const r = el.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) continue;
            return {x: r.x + r.width / 2, y: r.y + r.height / 2};
          }
          return null;
        })()
        """
        expr = expr.replace("__TEXT__", json.dumps(text, ensure_ascii=False)).replace(
            "__EXACT__", "true" if exact else "false"
        )
        pos = self.js(expr)
        if not pos:
            return False
        self.mouse_click(pos["x"], pos["y"])
        return True

    def goto(self, url: str, wait: float = 2.0, timeout: float = 40.0) -> None:
        self.cmd("Page.navigate", {"url": url})
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.5)
            try:
                if self.js("document.readyState") == "complete":
                    break
            except Exception:  # noqa: BLE001
                continue
        time.sleep(wait)

    # ---------- 读取 ----------
    def url(self) -> str:
        try:
            return self.js("location.href") or ""
        except Exception:  # noqa: BLE001
            return ""

    def title(self) -> str:
        try:
            return self.js("document.title") or ""
        except Exception:  # noqa: BLE001
            return ""

    def body_text(self) -> str:
        try:
            return self.js("document.body ? document.body.innerText : ''") or ""
        except Exception:  # noqa: BLE001
            return ""

    def screenshot(self, path: Path) -> None:
        res = self.cmd(
            "Page.captureScreenshot",
            {"format": "png", "captureBeyondViewport": True},
            timeout=60,
        )
        Path(path).write_bytes(base64.b64decode(res["data"]))

    def wait_for(self, expression: str, timeout: float = 20.0, interval: float = 0.8) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.js(expression):
                    return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(interval)
        return False

    def alive(self) -> bool:
        return self._port_alive()

    # ---------- 结束 ----------
    def close(self) -> None:
        """只断开连接，Chrome 窗口保持打开，下次脚本直接复用。"""
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    def quit(self) -> None:
        """真正关闭这个 Chrome 窗口（让 cookie 落盘）。"""
        try:
            import websocket

            browser_ws = self._get_json("/json/version").get("webSocketDebuggerUrl")
            if browser_ws:
                w = websocket.create_connection(browser_ws, timeout=10)
                w.send(json.dumps({"id": 1, "method": "Browser.close"}))
                w.close()
        except Exception:  # noqa: BLE001
            pass
        self.close()
        if self.proc is not None:
            try:
                self.proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass


def human_pause(a: float = 0.8, b: float = 2.0) -> None:
    time.sleep(random.uniform(a, b))


# ---------------------------------------------------------------- 四平台窗口平铺（展示用）

def tile_platform_windows(order=("liepin", "boss", "zhaopin", "job51"), cols: int = 2) -> dict:
    """把四个平台的页面分别放进独立的 Chrome 窗口，并在屏幕上按 2x2 平铺（展示用）。

    - 仍然是同一个 Chrome 进程 / 同一个资料目录（profiles/liepin，四个平台登录态共享；端口 9333）。
    - 同一窗口里有多个平台标签页时：保留排在前面的平台，其余平台用当前 URL 新开窗口后关掉旧标签页。
    - 用 CDP Browser.getWindowForTarget / Browser.setWindowBounds 排列窗口；屏幕可用区域取页面里的
      screen.availWidth / screen.availHeight（DIP）。
    返回 {platform: "ok" | "错误说明"}。
    """
    import websocket

    result: dict = {}
    base = f"http://127.0.0.1:{SHARED_PORT}"
    try:
        ver = json.loads(urllib.request.urlopen(f"{base}/json/version", timeout=4).read())
        lst = json.loads(urllib.request.urlopen(f"{base}/json/list", timeout=4).read())
    except Exception as exc:  # noqa: BLE001
        return {"_error": f"Chrome 调试端口不可用: {exc}"}
    pages = [t for t in lst if t.get("type") == "page"]
    ws = websocket.create_connection(ver["webSocketDebuggerUrl"], timeout=15)
    st = {"id": 0}

    def call(method: str, params: dict | None = None):
        st["id"] += 1
        mid = st["id"]
        ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + 15
        while time.time() < deadline:
            msg = json.loads(ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error'].get('message', msg['error'])}")
                return msg.get("result") or {}
        raise TimeoutError(method)

    try:
        # 1) 每个平台当前的页签
        tp: dict = {}
        for p in pages:
            u = p.get("url") or ""
            for pf in order:
                dom = PLATFORM_DOMAINS.get(pf, "")
                if dom and dom in u and pf not in tp:
                    tp[pf] = p
        win_of: dict = {}
        for pf in order:
            if pf not in tp:
                result[pf] = "无页面（未打开）"
                continue
            try:
                win_of[pf] = call("Browser.getWindowForTarget", {"targetId": tp[pf]["id"]}).get("windowId")
            except Exception as exc:  # noqa: BLE001
                result[pf] = f"读取窗口失败: {exc}"

        # 2) 一个窗口只留一个平台：同一窗口里排后面的平台挪到新窗口（用当前 URL 打开新窗口后关掉旧页签）
        by_win: dict = {}
        for pf in order:
            if win_of.get(pf) is not None:
                by_win.setdefault(win_of[pf], []).append(pf)
        for wid, pfs in by_win.items():
            for pf in pfs[1:]:
                try:
                    url = tp[pf].get("url") or ""
                    nt = call("Target.createTarget", {"url": url, "newWindow": True}).get("targetId")
                    new_wid = None
                    for _ in range(30):
                        time.sleep(0.3)
                        try:
                            new_wid = call("Browser.getWindowForTarget", {"targetId": nt}).get("windowId")
                        except Exception:  # noqa: BLE001
                            new_wid = None
                        if new_wid and new_wid != wid:
                            break
                    if not new_wid or new_wid == wid:
                        result[pf] = "新窗口创建失败"
                        continue
                    try:
                        call("Target.closeTarget", {"targetId": tp[pf]["id"]})
                    except Exception:  # noqa: BLE001
                        pass
                    win_of[pf] = new_wid
                except Exception as exc:  # noqa: BLE001
                    result[pf] = f"挪到新窗口失败: {exc}"

        # 3) 屏幕可用区域（DIP 像素）
        aw = ah = 0
        probe = next((pf for pf in order if pf in tp), None)
        if probe:
            try:
                ch = Chrome(probe)
                try:
                    scr = ch.js("({w: screen.availWidth, h: screen.availHeight})") or {}
                finally:
                    ch.close()
                aw, ah = int(scr.get("w") or 0), int(scr.get("h") or 0)
            except Exception:  # noqa: BLE001
                aw = ah = 0

        # 4) 2x2 平铺：按 order 顺序从左到右、从上到下
        positioned = [pf for pf in order if win_of.get(pf) is not None]
        if aw and ah and positioned:
            rows = max(1, (len(positioned) + cols - 1) // cols)
            cell_w, cell_h = aw // cols, ah // rows
            for i, pf in enumerate(positioned):
                wid = win_of[pf]
                col, row = i % cols, i // cols
                try:
                    cur = call("Browser.getWindowBounds", {"windowId": wid}).get("bounds") or {}
                    if cur.get("windowState") != "normal":
                        call("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "normal"}})
                        time.sleep(0.25)
                    call("Browser.setWindowBounds", {
                        "windowId": wid,
                        "bounds": {"left": col * cell_w, "top": row * cell_h, "width": cell_w, "height": cell_h},
                    })
                    result.setdefault(pf, "ok")
                except Exception as exc:  # noqa: BLE001
                    result[pf] = f"设置窗口位置失败: {exc}"
        else:
            for pf in positioned:
                result.setdefault(pf, "ok")
    finally:
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
    return result


def load_applications() -> dict:
    if APPLICATIONS_FILE.exists():
        return json.loads(APPLICATIONS_FILE.read_text(encoding="utf-8"))
    return {"applied": {}, "log": []}


def atomic_write_json(path: Path, data, indent: int = 2) -> None:
    """原子写 JSON：写临时文件后 os.replace，避免写一半被中断留下坏 JSON。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    os.replace(tmp, p)


_LOG_DROP_KEYS = ("detail_head", "jd_text", "detail_text", "card_text", "raw_expectations")
MAX_APP_LOG = 1200  # applications.json 里 log 最多保留的条数（更早的丢弃）


def slim_log_entry(entry) -> dict:
    """精简投递日志条目：去掉 detail_head 等大字段并截断超长字符串，避免 applications.json 无限膨胀。"""
    if not isinstance(entry, dict):
        return {"value": str(entry)[:300]}
    out: dict = {}
    for k, v in entry.items():
        if k in _LOG_DROP_KEYS:
            continue
        if isinstance(v, str) and len(v) > 400:
            v = v[:400] + "…"
        elif isinstance(v, (list, tuple)) and len(v) > 30:
            v = list(v[:30])
        out[k] = v
    return out


def daily_submitted_count(platform: str, day: str | None = None) -> int:
    """某个平台在指定日期（默认今天，本地时间）已真实投递的数量。"""
    day = day or datetime.now().strftime("%Y-%m-%d")
    try:
        apps = load_applications()
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for k, v in (apps.get("applied") or {}).items():
        if not str(k).startswith(platform + ":") or not isinstance(v, dict):
            continue
        if v.get("status") != "submitted":
            continue
        if str(v.get("submitted_at") or "")[:10] == day:
            n += 1
    return n


def effective_limit(platform: str, requested: int | None, daily_limit: int) -> tuple[int, int, int]:
    """跨多次运行生效的每日上限。返回 (本次可用名额, 今日已投, 今日剩余额度)。"""
    used = daily_submitted_count(platform)
    remain = max(0, int(daily_limit) - used)
    want = remain if requested is None else max(0, int(requested))
    return min(want, remain), used, remain


def cleanup_old_files(screenshot_days: int = 30, step_log_days: int = 14) -> dict:
    """清理过期截图 / 步骤日志（不删 applications/profile/config）。返回删除数量。"""
    removed = {"screenshots": 0, "step_logs": 0}
    now = time.time()
    try:
        if screenshot_days > 0 and SCREEN_DIR.exists():
            for f in SCREEN_DIR.iterdir():
                if f.is_file() and now - f.stat().st_mtime > screenshot_days * 86400:
                    try:
                        f.unlink()
                        removed["screenshots"] += 1
                    except OSError:
                        pass
        step_dir = DATA_DIR / "auto_runs" / "steps"
        if step_log_days > 0 and step_dir.exists():
            for f in step_dir.iterdir():
                if f.is_file() and now - f.stat().st_mtime > step_log_days * 86400:
                    try:
                        f.unlink()
                        removed["step_logs"] += 1
                    except OSError:
                        pass
    except Exception:  # noqa: BLE001
        pass
    return removed


def _rec_ts(rec) -> str:
    """投递记录里用于比较新旧的时间戳（没有就返回空串）。"""
    if not isinstance(rec, dict):
        return ""
    for k in ("submitted_at", "ts", "updated_at", "applied_at", "checked_at"):
        if rec.get(k):
            return str(rec[k])
    return ""


def save_applications(data: dict) -> None:
    """保存投递记录（跨进程安全：加锁 + 与磁盘现有内容合并，再原子替换）。

    四个平台现在并行投递，各自只往自己的 key 里写；如果直接整文件覆盖，后保存的会把
    别的平台刚写入的记录冲掉。这里在锁内重新读盘 → applied 按 key 合并（时间戳较新的为准；
    磁盘已有而内存没有的 key 保留）、log 按内容去重合并 → 写临时文件后 os.replace。
    """
    data.setdefault("applied", {})
    data.setdefault("log", [])
    with file_lock("applications"):
        disk: dict = {"applied": {}, "log": []}
        if APPLICATIONS_FILE.exists():
            try:
                disk = json.loads(APPLICATIONS_FILE.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                disk = {"applied": {}, "log": []}
        disk.setdefault("applied", {})
        disk.setdefault("log", [])
        for k, v in data["applied"].items():
            old = disk["applied"].get(k)
            if old is None:
                disk["applied"][k] = v
                continue
            tv, to = _rec_ts(v), _rec_ts(old)
            # 时间戳较新的为准；都没时间戳时保留磁盘已有（可能是别的平台刚更新的）
            if tv and (not to or tv >= to):
                disk["applied"][k] = v
        seen = {json.dumps(e, sort_keys=True, ensure_ascii=False) for e in disk["log"]}
        for e in data["log"]:
            s = json.dumps(e, sort_keys=True, ensure_ascii=False)
            if s not in seen:
                disk["log"].append(e)
                seen.add(s)
        # 去重/精简（去掉 detail_head 等大字段）+ 只保留最近 MAX_APP_LOG 条
        slim: list[dict] = []
        seen_slim: set[str] = set()
        for e in disk["log"]:
            se = slim_log_entry(e)
            sj = json.dumps(se, sort_keys=True, ensure_ascii=False)
            if sj not in seen_slim:
                seen_slim.add(sj)
                slim.append(se)
        out = {
            "applied": disk["applied"],
            "log": slim[-MAX_APP_LOG:],
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        atomic_write_json(APPLICATIONS_FILE, out)
        # 同步回内存，后续再 save 时不会把旧内容当新变化
        data["applied"] = disk["applied"]
        data["log"] = out["log"]
        data["updated_at"] = out["updated_at"]
