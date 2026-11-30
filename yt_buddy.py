import json, os, queue, struct, sys, threading
from http.server import ThreadingHTTPServer
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, scrolledtext
BASE_DIR = Path(__file__).resolve().parent
CFG_PATH = BASE_DIR / "yt_sub_config.json"
ICO_PATH = BASE_DIR / "youtube_buddy.ico"
import yt_sub
class QueueLogStream:
    def __init__(self, log_q: queue.Queue):
        self.q = log_q
        self._buf = ""
    def write(self, data: str) -> int:
        if not data: return 0
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip(): self.q.put(line)
        return len(data)
    def flush(self) -> None:
        if self._buf.strip():
            self.q.put(self._buf.strip())
            self._buf = ""
def build_cc_zh_ico() -> bytes:
    W, H = 32, 32
    pixels = [[(0, 0, 128, 255) for _ in range(W)] for _ in range(H)]
    for x in range(W):
        pixels[0][x] = pixels[1][x] = (223, 223, 223, 255)
        pixels[H - 1][x] = pixels[H - 2][x] = (64, 64, 64, 255)
    for y in range(H):
        pixels[y][0] = pixels[y][1] = (223, 223, 223, 255)
        pixels[y][W - 1] = pixels[y][W - 2] = (64, 64, 64, 255)
    for r, row in enumerate(["01110001110", "10001010001", "10000010000", "10000010000", "10001010001", "01110001110"]):
        for c, ch in enumerate(row):
            if ch == "1": pixels[5 + r][5 + c] = (255, 255, 255, 255)
    for r, row in enumerate(["00100", "00010", "11111", "00010", "00100"]):
        for c, ch in enumerate(row):
            if ch == "1": pixels[6 + r][20 + c] = (0, 255, 255, 255)
    zh_mask = [
        "000001100000", "000001100000", "011111111110", "011001100110",
        "011001100110", "011001100110", "011111111110", "000001100000",
        "000001100000", "000001100000", "000001100000",
    ]
    for r, row in enumerate(zh_mask):
        for c, ch in enumerate(row):
            if ch == "1": pixels[15 + r][10 + c] = (255, 224, 102, 255)
    bmp = struct.pack("<IIIHHIIIIII", 40, W, H * 2, 1, 32, 0, W * H * 4, 0, 0, 0, 0)
    xor_b = bytearray()
    for y in range(H - 1, -1, -1):
        for x in range(W):
            r, g, b, a = pixels[y][x]
            xor_b.extend((b, g, r, a))
    img = bmp + bytes(xor_b) + (b"\x00" * ((W // 8) * H))
    return struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", W, H, 0, 0, 1, 32, len(img), 22) + img
class BuddyServerController:
    def __init__(self, on_status=None, log_q=None):
        self.server = None
        self.thread = None
        self.running = False
        self.last_port = None
        self.on_status = on_status or (lambda msg: None)
        self.log_q = log_q
    def _emit_log(self, msg: str) -> None:
        if self.log_q is not None: self.log_q.put(msg)
    def start(self, proxy_input: str = "auto", port: int = None) -> int:
        if self.running and self.server: return self.server.server_address[1]
        yt_sub._LOG_HOOK = self._emit_log
        yt_sub.resolve_proxy_smart(proxy_input)
        bind_port = yt_sub.SERVER_PORT if port is None else port
        self.server = ThreadingHTTPServer((yt_sub.SERVER_HOST, bind_port), yt_sub.SubtitleHandler)
        self.running = True
        self.last_port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        yt_sub.log(f"Server listening at http://{yt_sub.SERVER_HOST}:{self.last_port}")
        self.on_status(f"RUNNING :{self.last_port} | {yt_sub._ACTIVE_PROXY or 'DIRECT'}")
        return self.last_port
    def stop(self) -> None:
        if self.server:
            try: self.server.shutdown(); self.server.server_close()
            except Exception: pass
        self.server = None; self.running = False
        yt_sub.log("Server stopped.")
        self.on_status("STOPPED")
def load_saved_config() -> dict:
    if CFG_PATH.exists():
        try:
            d = json.loads(CFG_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict): return d
        except Exception: pass
    return {"YT_PROXY": "auto"}
def save_proxy_config(proxy_val: str) -> None:
    cfg = load_saved_config()
    cfg["YT_PROXY"] = proxy_val.strip() or "auto"
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
def acquire_single_instance_mutex():
    if os.name != "nt": return None
    try:
        import ctypes
        h = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\YouTubeBuddy95SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183: return False
        return h
    except Exception: return None
def launch_gui() -> None:
    ICO_PATH.write_bytes(build_cc_zh_ico())
    cfg = load_saved_config()
    if cfg.get("DEEPL_API_KEY"):
        yt_sub.DEEPL_API_KEY = str(cfg["DEEPL_API_KEY"]).strip()
    root = tk.Tk()
    if acquire_single_instance_mutex() is False:
        root.withdraw(); messagebox.showinfo("YouTube Buddy 95", "YouTube Buddy 95 已经在运行中了！"); root.destroy(); return
    log_q: queue.Queue = queue.Queue()
    q_stream = QueueLogStream(log_q)
    sys.stdout = q_stream; sys.stderr = q_stream
    root.title("YouTube Buddy 95")
    root.geometry("540x440")
    root.minsize(460, 360)
    root.configure(bg="#C0C0C0")
    try: root.iconbitmap(str(ICO_PATH))
    except Exception: pass
    outer = tk.Frame(root, bg="#C0C0C0", relief="raised", bd=2, padx=10, pady=10)
    outer.pack(fill="both", expand=True)
    header = tk.Frame(outer, bg="#000080", relief="sunken", bd=1, padx=8, pady=6)
    header.pack(fill="x", pady=(0, 8))
    icon_cv = tk.Canvas(header, width=32, height=24, bg="#000080", highlightthickness=0)
    icon_cv.pack(side="left", padx=(0, 8))
    icon_cv.create_rectangle(1, 2, 17, 13, outline="#FFFFFF", width=1)
    icon_cv.create_text(9, 8, text="CC", fill="#FFFFFF", font=("Consolas", 7, "bold"))
    icon_cv.create_text(20, 8, text=">", fill="#00FFFF", font=("Consolas", 8, "bold"))
    icon_cv.create_text(27, 13, text="中", fill="#FFE066", font=("Microsoft YaHei", 10, "bold"))
    tk.Label(header, text="YouTube Buddy 95", bg="#000080", fg="#FFFFFF", font=("MS Sans Serif", 11, "bold")).pack(side="left")
    proxy_row = tk.Frame(outer, bg="#C0C0C0")
    proxy_row.pack(fill="x", pady=(0, 8))
    tk.Label(proxy_row, text="代理(auto/地址):", bg="#C0C0C0", font=("Microsoft YaHei", 9)).pack(side="left", padx=(0, 6))
    proxy_var = tk.StringVar(value=cfg.get("YT_PROXY") or "auto")
    entry_proxy = tk.Entry(proxy_row, textvariable=proxy_var, relief="sunken", bd=2, font=("Consolas", 10), bg="#FFFFFF")
    entry_proxy.pack(side="left", fill="x", expand=True)
    status_var = tk.StringVar(value="STATUS: STOPPED")
    ctrl = BuddyServerController(on_status=lambda m: root.after(0, status_var.set, f"STATUS: {m}"), log_q=log_q)
    def on_toggle():
        if ctrl.running:
            ctrl.stop()
            entry_proxy.config(state="normal")
            btn_toggle.config(text="开关：启动服务 [OFF]", fg="#000000")
        else:
            p_val = proxy_var.get().strip() or "auto"
            proxy_var.set(p_val)
            save_proxy_config(p_val)
            entry_proxy.config(state="disabled")
            btn_toggle.config(state="disabled", text="开关：探测网络并启动中...")
            status_var.set("STATUS: PROBING NETWORK...")
            def worker():
                try:
                    ctrl.start(proxy_input=p_val)
                    root.after(0, lambda: btn_toggle.config(state="normal", text="开关：停止服务 [ON]", fg="#006600"))
                except Exception as e:
                    log_q.put(f"[Error] {e}")
                    root.after(0, lambda: (
                        entry_proxy.config(state="normal"),
                        btn_toggle.config(state="normal", text="开关：启动服务 [OFF]", fg="#000000"),
                        status_var.set("STATUS: ERROR"),
                        messagebox.showerror("Error", str(e), parent=root)
                    ))
            threading.Thread(target=worker, daemon=True).start()
    btn_toggle = tk.Button(
        outer, text="开关：启动服务 [OFF]", command=on_toggle,
        bg="#C0C0C0", fg="#000000", activebackground="#D4D0C8",
        relief="raised", bd=3, font=("Microsoft YaHei", 10, "bold"), pady=6, cursor="hand2"
    )
    btn_toggle.pack(fill="x", pady=(0, 8))
    tk.Label(outer, textvariable=status_var, bg="#000000", fg="#00FF66", relief="sunken", bd=2, anchor="w", padx=6, pady=3, font=("Consolas", 9, "bold")).pack(fill="x", pady=(0, 6))
    tk.Label(outer, text="实时运行日志 (Hysteria 95 Style):", bg="#C0C0C0", anchor="w", font=("Microsoft YaHei", 8)).pack(fill="x")
    log_box = scrolledtext.ScrolledText(outer, bg="#0A0A0A", fg="#00FF66", insertbackground="#00FF66", relief="sunken", bd=2, font=("Consolas", 9), state="disabled", wrap="word")
    log_box.pack(fill="both", expand=True, pady=(2, 0))
    def drain_logs():
        batch = []
        for _ in range(60):
            try: batch.append(log_q.get_nowait())
            except queue.Empty: break
        if batch:
            log_box.config(state="normal")
            log_box.insert("end", "\n".join(batch) + "\n")
            lc = int(log_box.index("end-1c").split(".")[0])
            if lc > 600: log_box.delete("1.0", f"{lc - 500}.0")
            log_box.see("end")
            log_box.config(state="disabled")
        root.after(100, drain_logs)
    log_q.put(f"[System] YouTube Buddy 95 (Python v6.0) ready. Folder: {BASE_DIR}")
    log_q.put(f"[System] Proxy setting: {proxy_var.get()} (type 'auto' or IP:Port)")
    root.after(100, drain_logs)
    root.protocol("WM_DELETE_WINDOW", lambda: (ctrl.stop(), root.destroy()))
    root.mainloop()
if __name__ == "__main__":
    launch_gui()