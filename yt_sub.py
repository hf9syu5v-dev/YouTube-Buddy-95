import argparse, concurrent.futures, html, http.client, json, os, re, socket, ssl, struct, sys
import threading, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse
DEEPL_API_KEY = os.environ.get("DEEPL_API_KEY", "4a4c7096-e367-4247-ba37-56777cc87a4d:fx").strip()
BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "sub_cache"
SERVER_HOST, SERVER_PORT = "127.0.0.1", int(os.environ.get("SUB_SERVER_PORT", "8765"))
DEEPL_BATCH, GOOGLE_BATCH, GOOGLE_WORKERS = 25, 12, 3
FIRST_CHUNK_CUES = 36
_SOUND_TAG_RE = re.compile(
    r"[\[\(]\s*(?:music|applause|laughter|cheering|sighs?|gasps?|groans?|silence|inaudible|foreign|singing|beeps?|bell|clapping|background\s+noise|sound|audio|音乐|掌声|笑声)\s*[\]\)]",
    re.IGNORECASE,
)
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_ACTIVE_PROXY: str = ""
_DEEPL_EXHAUSTED = False
_LOG_HOOK: Optional[Callable[[str], None]] = None
def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    if _LOG_HOOK:
        try:
            _LOG_HOOK(line)
            return
        except Exception:
            pass
    if sys.stdout is not None:
        try:
            print(line, flush=True)
        except Exception:
            pass
def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Unexpected EOF from SOCKS5 proxy")
        buf.extend(chunk)
    return bytes(buf)
class Socks5HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int = 443, proxy_host: str = "127.0.0.1", proxy_port: int = 1080, timeout: float = 15):
        super().__init__(host, port=port, timeout=timeout)
        self._proxy_host = proxy_host
        self._proxy_port = proxy_port
    def connect(self) -> None:
        raw_sock = socket.create_connection((self._proxy_host, self._proxy_port), self.timeout)
        try:
            raw_sock.sendall(b"\x05\x01\x00")
            greet = _recv_exact(raw_sock, 2)
            if greet != b"\x05\x00":
                raise RuntimeError(f"SOCKS5 auth rejected: {greet!r}")
            hb = self.host.encode("utf-8")
            pkt = b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + struct.pack("!H", self.port or 443)
            raw_sock.sendall(pkt)
            hdr = _recv_exact(raw_sock, 4)
            if hdr[1] != 0:
                raise RuntimeError(f"SOCKS5 connect failed: rep={hdr[1]}")
            atyp = hdr[3]
            if atyp == 1:
                _recv_exact(raw_sock, 6)
            elif atyp == 3:
                _recv_exact(raw_sock, _recv_exact(raw_sock, 1)[0] + 2)
            elif atyp == 4:
                _recv_exact(raw_sock, 18)
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
        except Exception:
            raw_sock.close()
            raise
def parse_proxy_url(raw: str) -> Tuple[str, str, int]:
    s = (raw or "").strip()
    if not s or s.lower() in ("none", "direct"):
        return ("", "", 0)
    scheme = "http"
    if s.startswith("socks5://"):
        scheme, s = "socks5", s[9:]
    elif s.startswith("socks5h://"):
        scheme, s = "socks5", s[10:]
    elif s.startswith("socks="):
        scheme, s = "socks5", s[6:]
    elif s.startswith("http://"):
        scheme, s = "http", s[7:]
    elif s.startswith("https://"):
        scheme, s = "http", s[8:]
    if ":" not in s:
        return ("", "", 0)
    host, port_s = s.rsplit(":", 1)
    host = host.strip().strip("/")
    try:
        port = int(port_s.strip().strip("/"))
    except ValueError:
        return ("", "", 0)
    return (scheme, host, port) if (host and port > 0) else ("", "", 0)
def http_request_bytes(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    proxy: str = "",
    timeout: float = 15,
) -> bytes:
    req_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", **(headers or {})}
    scheme, phost, pport = parse_proxy_url(proxy)
    if scheme == "socks5":
        parsed = urlparse(url)
        conn = Socks5HTTPSConnection(parsed.hostname or "", port=parsed.port or 443, proxy_host=phost, proxy_port=pport, timeout=timeout)
        try:
            conn.request(method, parsed.path + (f"?{parsed.query}" if parsed.query else ""), body=body, headers=req_headers)
            resp = conn.getresponse()
            data = resp.read()
            if resp.status >= 400:
                raise RuntimeError(f"HTTP error {resp.status}")
            return data
        finally:
            conn.close()
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    proxy_map = {"http": f"http://{phost}:{pport}", "https": f"http://{phost}:{pport}"} if scheme == "http" else {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxy_map))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP error {e.code}") from e
def tcp_port_open(host: str, port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False
def _probe_candidate(cand: str) -> bool:
    try:
        return len(http_request_bytes(
            "https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=zh-CN&dt=t&q=hi",
            proxy=cand, timeout=3.5
        )) > 2
    except Exception:
        return False
def resolve_proxy_smart(user_input: str = "auto") -> str:
    global _ACTIVE_PROXY
    s = (user_input or "").strip()
    if s.lower() in ("none", "direct"):
        _ACTIVE_PROXY = ""
        log("[Proxy] Using DIRECT (forced).")
        return _ACTIVE_PROXY
    if s and s.lower() != "auto":
        if "://" in s:
            if _probe_candidate(s):
                _ACTIVE_PROXY = s
                log(f"[Proxy] Connected via: {s}")
                return _ACTIVE_PROXY
            _ACTIVE_PROXY = s
            log(f"[Proxy] Probe timed out, applied user proxy: {s}")
            return _ACTIVE_PROXY
        for cand in (f"http://{s}", f"socks5://{s}"):
            log(f"[Proxy] Testing {cand}...")
            if _probe_candidate(cand):
                _ACTIVE_PROXY = cand
                log(f"[Proxy] Connected via: {cand}")
                return _ACTIVE_PROXY
        log("[Proxy] Specified address failed, falling back to auto-probe...")
    log("[Proxy] Auto-probing network environment...")
    sys_proxies = urllib.request.getproxies()
    for k in ("https", "http"):
        val = sys_proxies.get(k)
        if val:
            sc, h, p = parse_proxy_url(val)
            if sc:
                cand = f"{sc}://{h}:{p}"
                log(f"[Proxy] Testing OS System Proxy: {cand}")
                if _probe_candidate(cand):
                    _ACTIVE_PROXY = cand
                    log(f"[Proxy] Connected via System Proxy: {cand}")
                    return _ACTIVE_PROXY
    log("[Proxy] Testing DIRECT...")
    if _probe_candidate(""):
        _ACTIVE_PROXY = ""
        log("[Proxy] Connected via DIRECT!")
        return _ACTIVE_PROXY
    for port in (7890, 7897, 10809, 10808, 1080, 1081, 8080, 20171):
        if not tcp_port_open("127.0.0.1", port, 0.15):
            continue
        order = (f"socks5://127.0.0.1:{port}", f"http://127.0.0.1:{port}") if port in (1080, 10808) else (f"http://127.0.0.1:{port}", f"socks5://127.0.0.1:{port}")
        for cand in order:
            log(f"[Proxy] Open port {port}, testing {cand}...")
            if _probe_candidate(cand):
                _ACTIVE_PROXY = cand
                log(f"[Proxy] Connected via: {cand}")
                return _ACTIVE_PROXY
    _ACTIVE_PROXY = ""
    log("[Proxy] No working proxy found, defaulted to DIRECT.")
    return _ACTIVE_PROXY
def extract_video_id(url_or_id: str) -> str:
    s = url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})", s)
    if not m:
        raise ValueError(f"Invalid YouTube URL or ID: {url_or_id}")
    return m.group(1)
def clean_text(text: str) -> str:
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", "", text)
    text = _SOUND_TAG_RE.sub("", text)
    text = re.sub(r"[♪♫]+", "", text)
    return re.sub(r"\s+", " ", text).strip()
def _fix_overlaps(cues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for i in range(len(cues) - 1):
        if cues[i]["end_ms"] > cues[i + 1]["start_ms"]:
            cues[i]["end_ms"] = cues[i + 1]["start_ms"]
    return [c for c in cues if c["end_ms"] > c["start_ms"]]
def parse_json3(raw: str) -> List[Dict[str, Any]]:
    raw_cues = []
    for ev in json.loads(raw).get("events", []):
        if "segs" not in ev or "tStartMs" not in ev: continue
        text = clean_text("".join(s.get("utf8", "") for s in ev["segs"]))
        if not text: continue
        st, dur = int(ev["tStartMs"]), int(ev.get("dDurationMs", 0))
        raw_cues.append({"start_ms": st, "end_ms": st + (dur if dur > 0 else 3000), "en": text, "zh": ""})
    return _fix_overlaps(raw_cues)
def parse_timedtext_xml(raw: str) -> List[Dict[str, Any]]:
    root = ET.fromstring(raw)
    raw_cues = []
    for p in root.findall(".//p"):
        if "t" not in p.attrib: continue
        st, dur = int(p.attrib["t"]), int(p.attrib.get("d", "0"))
        text = clean_text("".join(p.itertext()))
        if text: raw_cues.append({"start_ms": st, "end_ms": st + (dur if dur > 0 else 3000), "en": text, "zh": ""})
    if not raw_cues:
        for el in root.findall(".//text"):
            if "start" not in el.attrib: continue
            st, dur = int(float(el.attrib["start"]) * 1000), int(float(el.attrib.get("dur", "3.0")) * 1000)
            text = clean_text("".join(el.itertext()))
            if text: raw_cues.append({"start_ms": st, "end_ms": st + (dur if dur > 0 else 3000), "en": text, "zh": ""})
    return _fix_overlaps(raw_cues)
def vtt_ts_to_ms(ts: str) -> int:
    p = ts.strip().split(":")
    h, m, s = p if len(p) == 3 else ["0", p[0], p[1]]
    sec, ms = s.split(".")
    return (int(h) * 3600 + int(m) * 60 + int(sec)) * 1000 + int(ms.ljust(3, "0")[:3])
def parse_vtt(raw: str) -> List[Dict[str, Any]]:
    ts_pat = re.compile(r"((?:\d{2}:)?\d{2}:\d{2}\.\d{3})\s*-->\s*((?:\d{2}:)?\d{2}:\d{2}\.\d{3})")
    cues, seen = [], []
    for block in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        ts_idx, st, ed = None, 0, 0
        for idx, line in enumerate(lines):
            m = ts_pat.search(line)
            if m:
                ts_idx, st, ed = idx, vtt_ts_to_ms(m.group(1)), vtt_ts_to_ms(m.group(2))
                break
        if ts_idx is None: continue
        body = [clean_text(l) for l in lines[ts_idx + 1:]]
        body = [l for l in body if l]
        if not body: continue
        text = " ".join(l for l in body if not (seen and l == seen[-1]) and l not in seen[-3:]).strip()
        if not text: continue
        if cues and text.startswith(cues[-1]["en"]) and len(text) > len(cues[-1]["en"]) and st - cues[-1]["start_ms"] < 2000 and len(cues[-1]["en"]) < 60:
            cues[-1]["en"], cues[-1]["end_ms"] = text, max(cues[-1]["end_ms"], ed)
            seen.append(text); continue
        if cues and text == cues[-1]["en"]:
            cues[-1]["end_ms"] = max(cues[-1]["end_ms"], ed); continue
        cues.append({"start_ms": st, "end_ms": ed, "en": text, "zh": ""})
        seen.extend(body)
    return _fix_overlaps(cues)
def parse_any_subtitle(raw: str) -> List[Dict[str, Any]]:
    s = raw.lstrip()
    if s.startswith("{"): return parse_json3(raw)
    if s.startswith("<"): return parse_timedtext_xml(raw)
    return parse_vtt(raw)
def merge_short_cues(cues: List[Dict[str, Any]], min_chars: int = 25, max_chars: int = 95, max_gap_ms: int = 600) -> List[Dict[str, Any]]:
    if not cues: return []
    merged = [dict(cues[0])]
    for c in cues[1:]:
        prev = merged[-1]
        gap = c["start_ms"] - prev["end_ms"]
        clen = len(prev["en"]) + 1 + len(c["en"])
        if not prev["en"].endswith((".", "?", "!")) and gap <= max_gap_ms and (len(prev["en"]) < min_chars or clen <= max_chars) and clen <= max_chars:
            prev["en"], prev["end_ms"] = f"{prev['en']} {c['en']}", c["end_ms"]
        else:
            merged.append(dict(c))
    return merged
def deepl_translate_batch(lines: List[str], ctx: str = "") -> List[str]:
    if not DEEPL_API_KEY: raise RuntimeError("No DeepL key")
    ep = "https://api-free.deepl.com/v2/translate" if DEEPL_API_KEY.endswith(":fx") else "https://api.deepl.com/v2/translate"
    payload: Dict[str, Any] = {"text": lines, "source_lang": "EN", "target_lang": "ZH-HANS"}
    if ctx.strip(): payload["context"] = ctx.strip()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json", "Authorization": f"DeepL-Auth-Key {DEEPL_API_KEY}"}
    last_err = None
    for p in ([_ACTIVE_PROXY, ""] if _ACTIVE_PROXY else [""]):
        try:
            data = json.loads(http_request_bytes(ep, "POST", hdrs, body, p, 20).decode("utf-8"))
            tr = data.get("translations", [])
            if len(tr) != len(lines): raise RuntimeError("DeepL count mismatch")
            return [t.get("text", "").strip() or o for t, o in zip(tr, lines)]
        except Exception as e:
            last_err = e
            if "456" in str(e) or "403" in str(e): raise
    raise RuntimeError(f"DeepL failed: {last_err}")
def google_translate_single(text: str) -> str:
    q = urllib.parse.quote(text, safe="")
    for client in ("dict-chrome-ex", "gtx"):
        url = f"https://translate.googleapis.com/translate_a/single?client={client}&sl=en&tl=zh-CN&dt=t&q={q}"
        for attempt in range(2):
            try:
                data = json.loads(http_request_bytes(url, proxy=_ACTIVE_PROXY, timeout=15).decode("utf-8"))
                if isinstance(data, list) and data and isinstance(data[0], list):
                    return "".join(it[0] for it in data[0] if isinstance(it, list) and it and isinstance(it[0], str))
                if isinstance(data, list) and data and isinstance(data[0], str):
                    return "".join(data)
            except Exception:
                time.sleep(0.25 * (attempt + 1))
    raise RuntimeError("Google Translate failed")
def google_translate_batch(lines: List[str]) -> List[str]:
    cleaned = [l.replace("\n", " ").strip() for l in lines]
    joined = "\n".join(cleaned)
    if len(joined) <= 950:
        try:
            parts = [p.strip() for p in google_translate_single(joined).splitlines() if p.strip()]
            if len(parts) == len(cleaned): return parts
        except Exception:
            pass
    out = []
    for l in cleaned:
        try: out.append(google_translate_single(l).strip() or l)
        except Exception: out.append(l)
    return out
def translate_slice(cues: List[Dict[str, Any]], indices: List[int], job: Optional[Dict[str, Any]] = None, video_id: str = "") -> None:
    global _DEEPL_EXHAUSTED
    if not indices: return
    batches = [indices[i : i + GOOGLE_BATCH] for i in range(0, len(indices), GOOGLE_BATCH)]
    if DEEPL_API_KEY and not _DEEPL_EXHAUSTED:
        for i in range(0, len(indices), DEEPL_BATCH):
            sub_idx = indices[i : i + DEEPL_BATCH]
            try:
                zh_list = deepl_translate_batch([cues[k]["en"] for k in sub_idx])
                for k, zh in zip(sub_idx, zh_list):
                    cues[k]["zh"] = zh
                if job:
                    with job["lock"]:
                        job["done"] += len(sub_idx)
                        log(f"[{video_id}] DeepL: {job['done']}/{job['total']}")
                continue
            except Exception as e:
                if "456" in str(e):
                    _DEEPL_EXHAUSTED = True
                    log(f"[{video_id}] DeepL quota (456) -> fast Google Translate")
                else:
                    log(f"[{video_id}] DeepL error ({e}) -> fast Google Translate")
                batches = [indices[j : j + GOOGLE_BATCH] for j in range(i, len(indices), GOOGLE_BATCH)]
                break
        else:
            return
    with concurrent.futures.ThreadPoolExecutor(max_workers=GOOGLE_WORKERS) as pool:
        fmap = {pool.submit(google_translate_batch, [cues[k]["en"] for k in b]): b for b in batches}
        for fut in concurrent.futures.as_completed(fmap):
            b = fmap[fut]
            zh_list = fut.result()
            for k, zh in zip(b, zh_list):
                cues[k]["zh"] = zh
            if job:
                with job["lock"]:
                    job["done"] += len(b)
                    log(f"[{video_id}] Google: {job['done']}/{job['total']}")
def ms_to_srt_ts(ms: int) -> str:
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
def cues_to_srt(cues: List[Dict[str, Any]]) -> str:
    return "\n\n".join(f"{i}\n{ms_to_srt_ts(c['start_ms'])} --> {ms_to_srt_ts(c['end_ms'])}\n{c.get('zh','').strip()}\n{c.get('en','').strip()}" for i, c in enumerate(cues, 1)) + "\n"
def save_cache(video_id: str, cues: List[Dict[str, Any]]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / f"{video_id}.json").write_text(json.dumps({"video_id": video_id, "status": "done", "cues": cues}, ensure_ascii=False, indent=2), encoding="utf-8")
    (CACHE_DIR / f"{video_id}.srt").write_text(cues_to_srt(cues), encoding="utf-8")
def job_snapshot(job: Dict[str, Any]) -> Dict[str, Any]:
    with job["lock"]:
        return {"video_id": job["video_id"], "status": job["status"], "done": job["done"], "total": job["total"], "cues": [dict(c) for c in job["cues"]]}
def start_or_get_progressive(video_id: str, raw_sub: Optional[str] = None, current_ms: int = 0, force: bool = False) -> Dict[str, Any]:
    json_cache = CACHE_DIR / f"{video_id}.json"
    if json_cache.exists() and not force:
        d = json.loads(json_cache.read_text(encoding="utf-8"))
        d.setdefault("status", "done"); d["done"] = d["total"] = len(d.get("cues", []))
        return d
    with _JOBS_LOCK:
        job = _JOBS.get(video_id)
        if job and not force:
            return job_snapshot(job)
        if not raw_sub:
            raise RuntimeError("No browser subtitle payload provided.")
        cues = merge_short_cues(parse_any_subtitle(raw_sub))
        if not cues:
            raise RuntimeError("Empty subtitle track.")
        start_idx = next((i for i, c in enumerate(cues) if c["end_ms"] >= current_ms), 0)
        ordered = list(range(start_idx, len(cues))) + list(range(0, start_idx))
        first_part, rest_part = ordered[:FIRST_CHUNK_CUES], ordered[FIRST_CHUNK_CUES:]
        job = {"video_id": video_id, "cues": cues, "total": len(cues), "done": 0, "status": "translating", "lock": threading.Lock()}
        _JOBS[video_id] = job
    t0 = time.time()
    log(f"[{video_id}] Priority chunk: {len(first_part)}/{len(cues)} cues...")
    translate_slice(cues, first_part, job, video_id=video_id)
    log(f"[{video_id}] First chunk ready in {time.time() - t0:.1f}s!")
    if not rest_part:
        with job["lock"]: job["status"] = "done"
        save_cache(video_id, cues)
    else:
        def bg_worker() -> None:
            try:
                translate_slice(cues, rest_part, job, video_id=video_id)
                with job["lock"]: job["status"] = "done"
                save_cache(video_id, cues)
                log(f"[{video_id}] Done! {len(cues)} cues cached in {time.time() - t0:.1f}s.")
            except Exception as e:
                with job["lock"]: job["status"] = "error"
                log(f"[{video_id}] Background error: {e}")
        threading.Thread(target=bg_worker, daemon=True).start()
    return job_snapshot(job)
class SubtitleHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None: pass
    def _send_json(self, code: int, data: Any) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*"); self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type"); self.end_headers(); self.wfile.write(raw)
    def do_OPTIONS(self) -> None:
        self.send_response(204); self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS"); self.send_header("Access-Control-Allow-Headers", "Content-Type"); self.end_headers()
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        if parsed.path == "/ping":
            vid = qs.get("v", ["unknown"])[0]
            log(f"[Browser] Connected on video: {vid}")
            self._send_json(200, {"ok": True, "video_id": vid}); return
        if parsed.path != "/subs":
            self._send_json(404, {"error": "Not Found"}); return
        try:
            vid = extract_video_id(qs.get("v", [""])[0])
            force = qs.get("force", ["0"])[0] == "1"
            cache_only = qs.get("cache_only", ["0"])[0] == "1"
            progress = qs.get("progress", ["0"])[0] == "1"
            if (cache_only or progress) and not force:
                with _JOBS_LOCK: job = _JOBS.get(vid)
                if job: self._send_json(200, job_snapshot(job)); return
                p = CACHE_DIR / f"{vid}.json"
                if p.exists():
                    d = json.loads(p.read_text(encoding="utf-8"))
                    d.setdefault("status", "done"); d["done"] = d["total"] = len(d.get("cues", []))
                    log(f"[HTTP] Cache HIT for {vid}")
                    self._send_json(200, d); return
                log(f"[HTTP] Cache MISS for {vid}")
                self._send_json(404, {"cached": False}); return
            self._send_json(404, {"error": "Use POST /subs with browser raw_sub"})
        except Exception as e:
            log(f"[Error] {e}")
            self._send_json(500, {"error": str(e)})
    def do_POST(self) -> None:
        if urlparse(self.path).path != "/subs":
            self._send_json(404, {"error": "Not Found"}); return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
            vid = extract_video_id(body.get("video_id", ""))
            raw_sub = body.get("raw_sub") or body.get("raw_json3")
            cur_ms = int(body.get("current_ms", 0) or 0)
            force = bool(body.get("force", False))
            log(f"[HTTP] POST /subs vid={vid} ({len(raw_sub or '')} bytes)")
            self._send_json(200, start_or_get_progressive(vid, raw_sub=raw_sub, current_ms=cur_ms, force=force))
        except Exception as e:
            log(f"[Error] {e}")
            self._send_json(500, {"ok": False, "error": str(e)})
def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--proxy", default="auto")
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    if args.serve:
        resolve_proxy_smart(args.proxy)
        srv = ThreadingHTTPServer((SERVER_HOST, SERVER_PORT), SubtitleHandler)
        log(f"Python Server listening at http://{SERVER_HOST}:{SERVER_PORT}")
        try: srv.serve_forever()
        except KeyboardInterrupt: srv.server_close()
if __name__ == "__main__":
    main()