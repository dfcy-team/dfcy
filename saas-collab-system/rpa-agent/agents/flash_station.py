"""Windows desktop station. Only shop discovery and preview calls are supported."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import requests
from playwright.sync_api import sync_playwright

from lazada_bindings import cycle, environments
from lazada_flash_browser import preview_copy

API = "https://xtsy.dingfengchuangyu.com/api/internal/marketing/flash-sales/lazada/"
V2 = "https://xtsy.dingfengchuangyu.com/api/rpa/v2/"
ROOT = Path(os.environ["LOCALAPPDATA"]) / "DFCYStation"
KEY = ROOT / "station.dat"
SETTINGS = ROOT / "settings.json"
NOTICE = queue.Queue()


class Blob(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("data", ctypes.c_void_p)]


def protect(raw, decrypt=False):
    buf = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.addressof(buf))
    output = Blob()
    crypt = ctypes.windll.crypt32
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise OSError("Windows 数据保护不可用")
    try:
        return ctypes.string_at(output.data, output.length)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(output.data))


def save(path, content):
    tmp = path.with_suffix(".new")
    tmp.write_bytes(content)
    os.replace(tmp, path)


def startup(enable):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        if enable:
            cmd = [sys.executable]
            if not getattr(sys, "frozen", False):
                cmd.append(str(Path(__file__).resolve()))
            winreg.SetValueEx(key, "DFCYPreviewStation", 0, winreg.REG_SZ, subprocess.list2cmdline(cmd + ["--auto"]))
        else:
            try:
                winreg.DeleteValue(key, "DFCYPreviewStation")
            except FileNotFoundError:
                pass


def available():
    try:
        with socket.create_connection(("127.0.0.1", 45008), timeout=1):
            return True
    except OSError:
        return False


def launch(path):
    if available():
        return
    exe = Path(path)
    if not exe.is_file() or exe.name.lower() not in ("站斧.exe", "zhanfu.exe"):
        raise ValueError("请选择站斧程序")
    subprocess.Popen([str(exe), "--multip", "--run_type=web_driver", "--ipc_type=http", "--httpport=45008"],
                     cwd=str(exe.parent), creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(45):
        if available():
            return
        time.sleep(1)
    raise OSError("站斧未就绪")


def driver(action, mall):
    response = requests.post("http://127.0.0.1:45008", timeout=35, allow_redirects=False,
                             json={"action": action, "module": "WebDriverModule", "browserId": mall})
    response.raise_for_status()
    body = response.json()
    if body.get("ret") not in (None, 200) or body.get("returnObj") is False:
        raise ValueError
    return body.get("returnObj")


def browser_processes():
    # Snapshot process IDs only. No command lines or browser profile data.
    if not hasattr(ctypes, "windll"):
        return None
    ids = (wintypes.DWORD * 32768)()
    size = wintypes.DWORD()
    if not ctypes.windll.psapi.EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(size)):
        return None
    if size.value == ctypes.sizeof(ids):
        return None
    return set(ids[:size.value // ctypes.sizeof(wintypes.DWORD)])


def started_here(context, before):
    if before is None:
        return False
    try:
        session = context.browser.new_browser_cdp_session()
        try:
            processes = session.send("SystemInfo.getProcessInfo")["processInfo"]
            pid, = [p["id"] for p in processes if p["type"] == "browser"]
            return pid > 0 and pid not in before
        finally:
            session.detach()
    except Exception:
        return False


class ShopWindow:
    def __init__(self, pw):
        self.pw = pw
        self.context = self.current = self.key = None
        self.startup = []

    def page(self, store, mall, seller):
        key = (store, mall, seller)
        if key != self.key:
            self.close()
            before = browser_processes()
            self.context = open_shop(self.pw, mall)
            self.key = key
            pages = self.context.pages
            if len(pages) == 1 and started_here(self.context, before):
                self.startup = [(pages[0], pages[0].url)]
        previous = self.current
        self.current = self.context.new_page()
        if previous and not previous.is_closed():
            previous.close()
        return self.current

    def close(self):
        pages = self.startup
        if self.current:
            pages.append((self.current, None))
        self.context = self.current = self.key = None
        self.startup = []
        for page, original in pages:
            try:
                if not page.is_closed() and (original is None or page.url == original):
                    page.close()
            except Exception:
                NOTICE.put(("log", "店铺窗口关闭未确认，请检查。"))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def open_shop(pw, mall):
    driver("OpenBrowser", mall)
    for _ in range(6):
        time.sleep(1)
        try:
            info = driver("GetBrowserWebDriver", mall)
            port = int((info.get("data") or info)["WebDriverPort"])
            if 0 < port < 65536:
                browser = pw.chromium.connect_over_cdp("http://127.0.0.1:" + str(port), timeout=12000)
                return browser.contexts[0]
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    raise OSError


class Disabled(Exception):
    pass


def run_round(key, stop, rescan):
    def post(path, **body):
        op = body.get("op")
        if not ((path == "discovery/" and op in ("poll", "report")) or
                (re.fullmatch(r"\d+/worker/", path) and op in ("claim_draft", "finish_draft"))):
            raise ValueError
        if op == "poll" and rescan:
            body["rescan"] = True
        if stop.is_set() and op in ("poll", "claim_draft"):
            raise InterruptedError
        response = requests.post(API + path, headers={"Authorization": "Station " + key}, json=body,
                                 timeout=(8, 95), allow_redirects=False)
        if response.status_code in (401, 403):
            raise Disabled
        if response.status_code != 200 or response.json().get("success") is not True:
            raise ValueError
        data = response.json()["data"]
        if op == "poll":
            NOTICE.put(("beat", time.strftime("%H:%M:%S")))
            NOTICE.put(("log", "待核验 %d 家店铺" % len(data["stores"])))
        elif op == "report":
            NOTICE.put(("log", "店铺 %s · %s" % (body["id"], {
                "verified": "核验一致", "matched": "已匹配", "missing": "找不到环境",
                "duplicate": "环境重名", "unverified": "请检查登录", "conflict": "绑定冲突",
                "mismatch": "身份不一致"}.get(data["state"], "待检查"))))
        elif op == "finish_draft":
            NOTICE.put(("log", "核对 %d 个 SKU，库存差异 %d，未提交" % (body["verified"], body["differences"])))
        return data

    rows = environments()
    with sync_playwright() as pw, ShopWindow(pw) as shop:
        def inspect(name, mall):
            if stop.is_set():
                raise InterruptedError
            return shop.page(name, mall, None)
        cycle(post, rows, inspect, preview_copy, close_shop=shop.close)


def run(code, name, path, flags, stop, wake):
    try:
        if code:
            NOTICE.put(("state", "正在配对"))
            try:
                protect(b"check")
                modern = len(code) == 32
                body = {"protocol_version":2, "code":code} if modern else {"code":code, "name":name}
                res = requests.post((V2 if modern else API) + "pair/", json=body,
                                    timeout=(8, 30), allow_redirects=False)
                if res.status_code != 200:
                    NOTICE.put(("log", "绑定未完成，请检查绑定码、有效期和在途任务。"))
                    return
                save(KEY, protect((("v2:" if modern else "") + res.json()["data"]["credential"]).encode()))
                NOTICE.put(("log", "配对成功，设备凭据已由 Windows 加密保存。"))
            except Exception:
                NOTICE.put(("log", "配对结果未知，请先在 SaaS 查看设备状态。"))
                return
        key = protect(KEY.read_bytes(), True).decode()
        rescan = False
        while not stop.is_set():
            try:
                if not available() and flags["launch"]:
                    NOTICE.put(("state", "正在启动站斧"))
                    launch(path)
                if not available():
                    raise OSError
                NOTICE.put(("state", "正在检查"))
                if key.startswith("v2:"):
                    from preview_v2 import station_round
                    station_round(key[3:], stop, sys.modules[__name__])
                else:
                    run_round(key, stop, rescan)
                NOTICE.put(("state", "运行中 · 等待任务"))
            except Disabled:
                NOTICE.put(("log", "设备已迁移、停用或授权失效，请重新配对。"))
                break
            except Exception:
                NOTICE.put(("state", "连接异常"))
                NOTICE.put(("log", "请检查站斧登录、45008 端口及 SaaS 网络。"))
                if not flags["recover"] or stop.is_set():
                    break
            rescan = wake.wait(30 if key.startswith("v2:") else 60)
            wake.clear()
    except Exception:
        NOTICE.put(("log", "无法读取本机设备凭据，请在当前 Windows 用户下重新配对。"))
    finally:
        NOTICE.put(("done", ""))


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    ctypes.windll.kernel32.CreateMutexW.restype = wintypes.HANDLE
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\DFCYPreviewStation")
    if not mutex or ctypes.windll.kernel32.GetLastError() == 183:
        messagebox.showinfo("站斧执行端", "执行端已启动，请从任务栏打开。")
        return
    cfg = json.loads(SETTINGS.read_text("utf8")) if SETTINGS.exists() else {}
    root = tk.Tk()
    root.title("DFCY 站斧执行端")
    root.geometry("660x570")
    root.minsize(590, 540)
    root.option_add("*Font", ("Microsoft YaHei UI", 10))
    pane = ttk.Frame(root, padding=22)
    pane.pack(fill="both", expand=True)
    pane.columnconfigure(1, weight=1)
    pane.rowconfigure(9, weight=1)
    ttk.Label(pane, text="站斧执行端", font=("Microsoft YaHei UI", 18, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    state = tk.StringVar(value="已停止" if KEY.exists() else "待配对")
    ttk.Label(pane, textvariable=state, foreground="#176c64").grid(row=0, column=2, sticky="e")
    ttk.Label(pane, text="Lazada 菲律宾站  /  只核验身份和预览商品，不提交活动", foreground="#536275").grid(
        row=1, column=0, columnspan=3, sticky="w", pady=(4, 16))
    name = tk.StringVar(value=cfg.get("name", socket.gethostname()))
    path = tk.StringVar(value=cfg.get("path", r"D:\Program Files\ZhanFu\站斧.exe"))
    code = tk.StringVar()
    for i, (label, var) in enumerate([("设备名称", name), ("站斧程序", path), ("一次性绑定码", code)], 2):
        ttk.Label(pane, text=label).grid(row=i, column=0, sticky="w", pady=6)
        ttk.Entry(pane, textvariable=var, show="*" if i == 4 else "").grid(row=i, column=1, sticky="ew", padx=10)
    def browse():
        selected = filedialog.askopenfilename(filetypes=[("站斧", "*.exe")])
        if selected:
            path.set(selected)
    ttk.Button(pane, text="选择程序", command=browse).grid(row=3, column=2)
    options = ttk.Frame(pane)
    options.grid(row=5, column=0, columnspan=3, sticky="w", pady=12)
    flags = {}
    for key, title in (("auto", "登录 Windows 后启动"), ("launch", "自动启动站斧"), ("recover", "断线重连")):
        flags[key] = tk.BooleanVar(value=cfg.get(key, key != "auto"))
        ttk.Checkbutton(options, text=title, variable=flags[key]).pack(side="left", padx=(0, 16))
    beat = tk.StringVar(value="最近心跳  —")
    ttk.Label(pane, textvariable=beat).grid(row=6, column=0, columnspan=3, sticky="w")
    bar = ttk.Frame(pane)
    bar.grid(row=7, column=0, columnspan=3, sticky="ew", pady=12)
    log = tk.Text(pane, height=8, state="disabled", bg="#f4f7fb", relief="flat", padx=10, pady=8)
    log.grid(row=9, column=0, columnspan=3, sticky="nsew")
    stop, wake = threading.Event(), threading.Event()
    active = False
    closing = False

    def start():
        nonlocal active
        value = code.get().strip()
        if active:
            return
        if not value and not KEY.exists():
            messagebox.showinfo("设备配对", "请先从 SaaS 的站斧绑定管理生成绑定码。")
            return
        data = {k: v.get() for k, v in flags.items()}
        data.update(name=name.get().strip(), path=path.get().strip())
        if not data["name"] or (value and not re.fullmatch(r"[1-9][0-9]{0,17}\.[A-F0-9]{24}|[A-Za-z0-9_-]{32}", value)):
            messagebox.showwarning("设备配对", "请检查设备名称及绑定码格式。")
            return
        if data["launch"] and not available() and not Path(data["path"]).is_file():
            messagebox.showwarning("站斧", "请选择本机的站斧程序。")
            return
        save(SETTINGS, json.dumps(data, ensure_ascii=False).encode())
        startup(data["auto"])
        code.set("")
        active = True
        stop.clear()
        wake.clear()
        start_button.config(state="disabled")
        threading.Thread(target=run, args=(value, data["name"], data["path"], data, stop, wake), daemon=True).start()

    def halt():
        if active:
            state.set("正在停止 · 等待本次核对结束")
            stop.set()
            wake.set()

    def close():
        nonlocal closing
        closing = True
        if active:
            halt()
        else:
            root.destroy()

    start_button = ttk.Button(bar, text="配对并启动" if not KEY.exists() else "启动", command=start)
    start_button.pack(side="left")
    ttk.Button(bar, text="停止", command=halt).pack(side="left", padx=8)
    ttk.Button(bar, text="重新检测", command=lambda: wake.set() if active else start()).pack(side="left")
    ttk.Button(bar, text="最小化", command=root.iconify).pack(side="right")
    ttk.Label(pane, text="运行日志  ·  修改选项后需重新启动执行端").grid(row=8, column=0, columnspan=3, sticky="w")
    def refresh():
        nonlocal active
        while not NOTICE.empty():
            kind, msg = NOTICE.get()
            if kind == "state":
                state.set(msg)
            elif kind == "beat":
                beat.set("最近心跳  " + msg)
            elif kind == "done":
                active = False
                state.set("已停止")
                start_button.config(state="normal")
            else:
                log.config(state="normal")
                log.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
                if int(log.index("end").split(".")[0]) > 160:
                    log.delete("1.0", "2.0")
                log.see("end")
                log.config(state="disabled")
        if closing and not active:
            root.destroy()
        else:
            root.after(300, refresh)
    root.protocol("WM_DELETE_WINDOW", close)
    root.after(200, refresh)
    if "--auto" in sys.argv and KEY.exists():
        root.iconify()
        root.after(500, start)
    root.mainloop()


if __name__ == "__main__":
    main()
