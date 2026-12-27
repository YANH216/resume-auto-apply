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
import random
import socket
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE_DIR = ROOT / "profiles"
DATA_DIR = ROOT / "data"
RECON_DIR = DATA_DIR / "recon"
SCREEN_DIR = DATA_DIR / "screenshots"
APPLICATIONS_FILE = DATA_DIR / "applications.json"
CHROME_EXE = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")

SHARED_PORT = 9333
SHARED_PROFILE = PROFILE_DIR / "liepin"  # 所有平台共用的常驻 Chrome 窗口（已登录猎聘的资料目录）
PLATFORM_PORTS = {"liepin": SHARED_PORT, "boss": SHARED_PORT, "zhaopin": SHARED_PORT, "job51": SHARED_PORT}
PLATFORM_DOMAINS = {
    "liepin": "liepin.com",
    "boss": "zhipin.com",
    "zhaopin": "zhaopin.com",
    "job51": "51job.com",
}

for _d in (PROFILE_DIR, DATA_DIR, RECON_DIR, SCREEN_DIR):
    _d.mkdir(parents=True, exist_ok=True)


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
    def cmd(self, method: str, params: dict | None = None, timeout: float = 30):
        self._msg_id = getattr(self, "_msg_id", 0) + 1
        mid = self._msg_id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(self.ws.recv())
            if msg.get("id") != mid:
                continue  # 事件或其他消息，忽略
            if "error" in msg:
                raise RuntimeError(f"CDP {method} 失败: {msg['error']}")
            return msg.get("result", {})
        raise TimeoutError(f"CDP {method} 超时")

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


def save_applications(data: dict) -> None:
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")
    APPLICATIONS_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
