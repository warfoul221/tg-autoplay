# ============================================================
#  TG → VLC / MPV autoplay — полностью автоматический скрипт
#  Запуск: python tg_auto_next.py
# ============================================================
import sys, subprocess

def _ensure_pkg(import_name, pip_name=None):
    try:
        __import__(import_name); return True
    except ImportError: pass
    pkg = pip_name or import_name
    print(f"[Setup] Устанавливаю {pkg}...")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", pkg, "--quiet"]); return True
    except Exception as e:
        print(f"[Setup] Не удалось установить {pkg}: {e}"); return False

# Обязательные зависимости
if not _ensure_pkg("pyperclip"):
    print("pip install pyperclip"); input("Enter..."); sys.exit(1)

import os, re, json, time, shutil, ctypes, base64, threading, tempfile
import urllib.request, urllib.parse, socket, secrets, io, zipfile, queue, uuid, random
import pyperclip
from ctypes import wintypes

# ============ КОНФИГУРАЦИЯ ============
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = {
    "api_id": 0, "api_hash": "",
    "proxy_host": "127.0.0.1", "proxy_port": 1443, "proxy_secret": None,
    "player": "auto",               # "auto" | "vlc" | "mpv"
    "vlc_path": None, "mpv_path": None,
    "vlc_port": 8089, "vlc_pass": "tgvlc123",
    "direction": "right", "image_wait": 4, "fullscreen": True,
}

def _load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg_path = os.path.join(BASE_DIR, "config.json")
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8") as f: cfg.update(json.load(f))
        except Exception: pass
    return cfg

CFG = _load_config()
API_ID = CFG["api_id"]; API_HASH = CFG["api_hash"]
if not API_ID or not API_HASH:
    print("\n[Config] Укажите api_id и api_hash (получить можно на https://telegram.org):")
    API_ID = int(input("api_id: ").strip())
    API_HASH = input("api_hash: ").strip()
    CFG["api_id"] = API_ID; CFG["api_hash"] = API_HASH
    try:
        with open(os.path.join(BASE_DIR, "config.json"), "w", encoding="utf-8") as f:
            json.dump(CFG, f, indent=2, ensure_ascii=False)
    except Exception:
        pass
PROXY_HOST = CFG["proxy_host"]; PROXY_PORT = CFG["proxy_port"]; PROXY_SECRET = CFG["proxy_secret"]
VLC_PORT = CFG["vlc_port"]; VLC_PASS = CFG["vlc_pass"]
DIRECTION = CFG["direction"]; IMAGE_WAIT = CFG["image_wait"]; FULLSCREEN = CFG["fullscreen"]

DB_ENC_KEY_B64 = base64.b64encode(b"tg_tdlib_key_123").decode()
CHANNEL_ID_STEP = 1 << 20
DB_DIR = os.path.join(BASE_DIR, "tdlib_session")
TEMP_DIR = os.path.join(tempfile.gettempdir(), "tg_tdlib_media")
LOCK_FILE = os.path.join(BASE_DIR, ".tg_scroll.pid")
DL_MAX_RETRIES = 3; DL_STALL_SEC = 30; DL_TOTAL_SEC = 1800; DL_BACKOFF = [2,5,10]

# ============ WINAPI ДЛЯ NAMED PIPE И ХОТКЕЕВ ============
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
user32 = ctypes.WinDLL('user32', use_last_error=True)

CreateFileW = kernel32.CreateFileW
CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
CreateFileW.restype = wintypes.HANDLE

PeekNamedPipe = kernel32.PeekNamedPipe
PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD]
PeekNamedPipe.restype = wintypes.BOOL

ReadFile = kernel32.ReadFile
ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPVOID]
ReadFile.restype = wintypes.BOOL

WriteFile = kernel32.WriteFile
WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPVOID]
WriteFile.restype = wintypes.BOOL

CloseHandle = kernel32.CloseHandle
CloseHandle.argtypes = [wintypes.HANDLE]
CloseHandle.restype = wintypes.BOOL

RegisterHotKey = user32.RegisterHotKey
RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
RegisterHotKey.restype = wintypes.BOOL

UnregisterHotKey = user32.UnregisterHotKey
UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
UnregisterHotKey.restype = wintypes.BOOL

PeekMessageW = user32.PeekMessageW
PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
PeekMessageW.restype = wintypes.BOOL

GetAsyncKeyState = user32.GetAsyncKeyState
GetAsyncKeyState.argtypes = [ctypes.c_int]
GetAsyncKeyState.restype = ctypes.c_short

# ============ INSTANCE LOCK ============
def _pid_alive(pid):
    try:
        r = subprocess.run(['tasklist','/FI',f'PID eq {pid}','/NH','/FO','CSV'], capture_output=True, text=True, timeout=5)
        return str(pid) in r.stdout
    except Exception: return False

def _find_python_running_our_scripts():
    base = BASE_DIR.lower()
    try:
        ps = ("Get-CimInstance Win32_Process -Filter \"name='python.exe'\" | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
        r = subprocess.run(['powershell','-NoProfile','-Command',ps], capture_output=True, text=True, timeout=10)
        if r.returncode != 0 or not r.stdout.strip(): return []
        data = json.loads(r.stdout)
        if isinstance(data, dict): data = [data]
        my = os.getpid(); out = []
        for p in data:
            pid = p.get('ProcessId'); cmd = (p.get('CommandLine') or '').lower()
            if pid and int(pid) != my and ('tg_auto_next' in cmd or base in cmd):
                out.append(int(pid))
        return out
    except Exception: return []

def _kill_pid(pid):
    try: subprocess.run(['taskkill','/F','/PID',str(pid)], capture_output=True, timeout=5); return True
    except Exception: return False

def _is_binlog_locked():
    b = os.path.join(DB_DIR, "td.binlog")
    if not os.path.exists(b): return False
    tmp = b + f".__test_{os.getpid()}"
    try: os.rename(b, tmp); os.rename(tmp, b); return False
    except OSError: return True

def _wait_unlocked(t=5.0):
    s = time.time()
    while time.time()-s < t:
        if not _is_binlog_locked(): return True
        time.sleep(0.3)
    return not _is_binlog_locked()

def _acquire_instance():
    os.makedirs(DB_DIR, exist_ok=True)
    if os.path.exists(LOCK_FILE):
        try:
            old = int(open(LOCK_FILE).read().strip())
            if old != os.getpid() and _pid_alive(old):
                print(f"[Setup] Завершаю предыдущий запуск PID={old}")
                _kill_pid(old); time.sleep(1.0)
        except Exception: pass
        try: os.remove(LOCK_FILE)
        except Exception: pass
    if _is_binlog_locked():
        print("[Setup] Файл сессии занят, ищу процессы...")
        pids = _find_python_running_our_scripts()
        if pids:
            print(f"[Setup] Завершаю: {pids}")
            for p in pids: _kill_pid(p)
            _wait_unlocked(5.0)
        if _is_binlog_locked():
            print("\n[ОШИБКА] td.binlog всё ещё заблокирован.")
            return False
    try: open(LOCK_FILE,'w').write(str(os.getpid()))
    except Exception: pass
    return True

def _release_instance():
    try:
        if os.path.exists(LOCK_FILE) and int(open(LOCK_FILE).read().strip()) == os.getpid():
            os.remove(LOCK_FILE)
    except Exception: pass

# ============ TG WS PROXY SETUP ============
TgWsProxy_URL = "https://github.com/Flowseal/tg-ws-proxy/releases/latest/download/TgWsProxy_windows.exe"
TgWsProxy_EXE = os.path.join(BASE_DIR, "TgWsProxy_windows.exe")
TgWsProxy_CFG_DIR = os.path.join(os.environ.get("APPDATA", BASE_DIR), "TgWsProxy")
TgWsProxy_CFG = os.path.join(TgWsProxy_CFG_DIR, "config.json")

def _port_open(host, port, timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout): return True
    except Exception: return False

def _download_tgwsproxy():
    print(f"[Proxy] Скачиваю TG WS Proxy...")
    try:
        urllib.request.urlretrieve(TgWsProxy_URL, TgWsProxy_EXE)
        return True
    except Exception: return False

def _ensure_tgwsproxy_binary():
    global TgWsProxy_EXE
    if os.path.exists(TgWsProxy_EXE): return True
    found = shutil.which("TgWsProxy_windows.exe") or shutil.which("TgWsProxy")
    if found:
        TgWsProxy_EXE = found
        return True
    return _download_tgwsproxy()

def _ensure_proxy_config():
    global PROXY_SECRET, CFG
    os.makedirs(TgWsProxy_CFG_DIR, exist_ok=True)
    existing = {}
    if os.path.exists(TgWsProxy_CFG):
        try:
            with open(TgWsProxy_CFG, "r", encoding="utf-8") as f: existing = json.load(f)
        except Exception: pass
    secret = existing.get("secret")
    if not secret or len(str(secret)) < 32:
        secret = "dd" + secrets.token_hex(16)
    cfg = {"host": PROXY_HOST, "port": PROXY_PORT, "secret": secret, **{k:v for k,v in existing.items() if k not in ("host","port","secret")}}
    try:
        with open(TgWsProxy_CFG, "w", encoding="utf-8") as f: json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception: pass
    PROXY_SECRET = secret; CFG["proxy_secret"] = secret
    return secret

def _start_proxy_if_needed():
    if _port_open(PROXY_HOST, PROXY_PORT): return True
    if not _ensure_tgwsproxy_binary(): return False
    _ensure_proxy_config()
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        subprocess.Popen([TgWsProxy_EXE], creationflags=flags)
    except Exception: return False
    for _ in range(20):
        if _port_open(PROXY_HOST, PROXY_PORT): return True
        time.sleep(0.5)
    return False

# ============ ПОИСК РЕСУРСОВ ============
def _find_tdjson():
    cand = [os.path.join(BASE_DIR, "tdjson.dll")]
    try:
        import aiotdlib
        a = os.path.dirname(aiotdlib.__file__)
        cand += [os.path.join(a,"native","tdjson.dll"), os.path.join(a,"tdjson.dll")]
    except ImportError: pass
    for c in cand:
        if os.path.exists(c): return c
    return None

def _find_vlc():
    if CFG.get("vlc_path") and os.path.exists(CFG["vlc_path"]): return CFG["vlc_path"]
    for c in [r"C:\Program Files\VideoLAN\VLC\vlc.exe", r"C:\Program Files (x86)\VideoLAN\VLC\vlc.exe", r"C:\VLC\vlc.exe", os.path.join(BASE_DIR,"vlc.exe")]:
        if os.path.exists(c): return c
    return None

def _find_mpv():
    if CFG.get("mpv_path") and os.path.exists(CFG["mpv_path"]): return CFG["mpv_path"]
    for c in [r"C:\Program Files\mpv\mpv.exe", r"C:\Program Files (x86)\mpv\mpv.exe", os.path.join(BASE_DIR, "mpv.exe")]:
        if os.path.exists(c): return c
    mpv_dir = os.path.join(BASE_DIR, "mpv_portable")
    if os.path.isdir(mpv_dir):
        for root, dirs, files in os.walk(mpv_dir):
            if "mpv.exe" in files: return os.path.join(root, "mpv.exe")
    return shutil.which("mpv")

TDLIB_DLL = _find_tdjson()

# ============ ПРОВЕРКА И ЗАГРУЗКА ПЛЕЕРА ============
def verify_player(path, name):
    if not path or not os.path.exists(path): return False
    try:
        cmd = [path, "--version"]
        if name.lower() == "vlc": cmd = [path, "-I", "dummy", "--version"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        out = (r.stdout + r.stderr).lower()
        if name.lower() == "vlc":
            if "vlc media player" in out or r.returncode == 0: return True
        elif name.lower() == "mpv":
            if "mpv" in out and r.returncode == 0: return True
    except Exception: pass
    return False

def download_mpv_portable():
    print("\n[Player] Автоматическая загрузка MPV...")
    api_url = "https://api.github.com/repos/zhongfly/mpv-winbuild/releases/latest"
    try:
        req = urllib.request.Request(api_url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=15) as resp: data = json.loads(resp.read().decode('utf-8'))
        download_url = None
        for asset in data.get('assets', []):
            name = asset['name'].lower()
            if 'mpv' in name and 'x86_64' in name and 'ffmpeg' not in name and 'dev' not in name and 'debug' not in name and name.endswith('.7z'):
                download_url = asset['browser_download_url']; print(f"[Player] Найдена сборка: {asset['name']}"); break
        if not download_url: return False
    except Exception as e: return False

    archive_path = os.path.join(BASE_DIR, "mpv_archive.tmp")
    try:
        req = urllib.request.Request(download_url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=120) as resp, open(archive_path, 'wb') as f: f.write(resp.read())
    except Exception as e:
        if os.path.exists(archive_path): os.remove(archive_path)
        return False

    extract_dir = os.path.join(BASE_DIR, "mpv_portable")
    os.makedirs(extract_dir, exist_ok=True)
    szr_path = os.path.join(BASE_DIR, "7zr.exe")
    try:
        urllib.request.urlretrieve("https://www.7-zip.org/a/7zr.exe", szr_path)
        subprocess.run([szr_path, "x", archive_path, f"-o{extract_dir}", "-y"], check=True, capture_output=True)
        if os.path.exists(szr_path): os.remove(szr_path)
    except Exception as e:
        if os.path.exists(archive_path): os.remove(archive_path)
        return False

    if os.path.exists(archive_path): os.remove(archive_path)
    mpv_exe_path = None
    for root, dirs, files in os.walk(extract_dir):
        if "mpv.exe" in files: mpv_exe_path = os.path.join(root, "mpv.exe"); break

    if mpv_exe_path:
        CFG["player"] = "mpv"; CFG["mpv_path"] = mpv_exe_path
        try:
            with open(os.path.join(BASE_DIR, "config.json"), "w", encoding="utf-8") as f: json.dump(CFG, f, indent=2, ensure_ascii=False)
        except Exception: pass
        return True
    return False

def create_backend():
    player_pref = CFG.get("player", "auto").lower()
    while True:
        vlc_path = _find_vlc(); mpv_path = _find_mpv()
        chosen_name, chosen_path = None, None
        if player_pref == "vlc" and vlc_path: chosen_name, chosen_path = "vlc", vlc_path
        elif player_pref == "mpv" and mpv_path: chosen_name, chosen_path = "mpv", mpv_path
        elif player_pref == "auto":
            if vlc_path and mpv_path:
                print("\n[Player] Найдены оба плеера:")
                print(f"  1) VLC ({vlc_path})")
                print(f"  2) MPV ({mpv_path})")
                ans = input("Выберите [1/2]: ").strip() or "1"
                if ans == "2": chosen_name, chosen_path = "mpv", mpv_path
                else: chosen_name, chosen_path = "vlc", vlc_path
            elif vlc_path: chosen_name, chosen_path = "vlc", vlc_path
            elif mpv_path: chosen_name, chosen_path = "mpv", mpv_path

        if chosen_name and chosen_path:
            print(f"[Player] Проверка {chosen_name.upper()} ({chosen_path})...")
            if verify_player(chosen_path, chosen_name):
                if chosen_name == "vlc": return VLCBackend(chosen_path)
                else: return MPVBackend(chosen_path)
            else: print(f"\n[ОШИБКА] Плеер {chosen_name.upper()} не запускается!")
        else: print("\n[Player] Не найдено ни VLC, ни MPV.")

        print("\nЧто будем делать?")
        print("  1) Скачать рабочий MPV (portable) автоматически")
        print("  2) Указать путь к другому плееру вручную")
        print("  3) Выйти из программы")
        ans = input("Выберите [1/2/3]: ").strip()
        if ans == "1":
            if download_mpv_portable(): return MPVBackend(CFG["mpv_path"])
            else: ans = "2"
        if ans == "2":
            p = input("Введите полный путь к vlc.exe или mpv.exe: ").strip('"').strip()
            if os.path.exists(p):
                name = "vlc" if "vlc" in os.path.basename(p).lower() else "mpv"
                if verify_player(p, name):
                    CFG["player"] = name; CFG[f"{name}_path"] = p
                    try:
                        with open(os.path.join(BASE_DIR, "config.json"), "w", encoding="utf-8") as f: json.dump(CFG, f, indent=2, ensure_ascii=False)
                    except Exception: pass
                    if name == "vlc": return VLCBackend(p)
                    else: return MPVBackend(p)
                else: print("[ОШИБКА] Этот файл также не запускается."); time.sleep(2)
            else: print("[ОШИБКА] Файл по указанному пути не существует."); time.sleep(2)
        elif ans == "3" or ans == "": return None

# ============ BACKENDS ============
class VLCBackend:
    name = "VLC"
    def __init__(self, path): self.path = path; self._proc = None
    def start(self, first_file):
        args = [self.path, first_file, "--extraintf=http", f"--http-port={VLC_PORT}", f"--http-password={VLC_PASS}",
                "--no-play-and-exit", "--one-instance", "--no-video-title-show", "--no-repeat", "--no-loop", f"--image-duration={IMAGE_WAIT}"]
        if FULLSCREEN: args.append("--fullscreen")
        self._proc = subprocess.Popen(args)
    def get_state(self):
        url = f"http://127.0.0.1:{VLC_PORT}/requests/status.json"
        req = urllib.request.Request(url)
        auth = base64.b64encode(f":{VLC_PASS}".encode()).decode()
        req.add_header("Authorization", f"Basic {auth}")
        try:
            with urllib.request.urlopen(req, timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data.get("state")
        except Exception: return None
    def play_file(self, path):
        uri = "file:///" + path.replace("\\", "/")
        url = f"http://127.0.0.1:{VLC_PORT}/requests/status.json?command=in_play&input={urllib.parse.quote(uri)}"
        req = urllib.request.Request(url)
        auth = base64.b64encode(f":{VLC_PASS}".encode()).decode()
        req.add_header("Authorization", f"Basic {auth}")
        try: urllib.request.urlopen(req, timeout=2)
        except Exception: pass
    def is_running(self): return self._proc is not None and self._proc.poll() is None
    def close(self):
        if self._proc and self._proc.poll() is None:
            try: self._proc.terminate()
            except Exception: pass

class MPVBackend:
    name = "MPV"
    def __init__(self, path):
        self.path = path
        self.pipe_name = r"\\.\pipe\tg_scroll_mpv_" + str(uuid.uuid4())[:8]
        self._proc = None
        self._handle = None
        self._lock = threading.Lock()
        self._state = "loading"  # "loading" | "playing" | "paused" | "stopped"
        self._load_started_at = 0.0
        self._reader_thread = None

    def _open_pipe(self):
        h = CreateFileW(self.pipe_name, 0x80000000 | 0x40000000, 0, None, 3, 0, None)
        if h == wintypes.HANDLE(-1).value or h is None: return None
        return h

    def _write_pipe(self, data):
        if not self._handle: return False
        written = wintypes.DWORD()
        return bool(WriteFile(self._handle, data, len(data), ctypes.byref(written), None))

    def start(self, first_file):
        self._state = "loading"
        self._load_started_at = time.time()
        try: subprocess.run(['taskkill', '/F', '/IM', 'mpv.exe'], capture_output=True, timeout=2)
        except: pass
        time.sleep(0.5)

        custom_input = os.path.join(TEMP_DIR, "mpv_clean_input.conf")
        os.makedirs(TEMP_DIR, exist_ok=True)
        with open(custom_input, "w", encoding="utf-8") as f:
            f.write("Alt+LEFT ignore\nAlt+RIGHT ignore\nCtrl+Alt+LEFT ignore\nCtrl+Alt+RIGHT ignore\n")

        args = [
            self.path, first_file,
            f"--input-ipc-server={self.pipe_name}",
            "--no-terminal", "--force-window=yes",
            "--idle=yes", "--keep-open=yes", "--pause=no",
            "--no-config", f"--input-conf={custom_input}",
            "--osc=yes",
            f"--image-display-duration={IMAGE_WAIT}",
        ]
        if FULLSCREEN: args.append("--fullscreen")
        
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        
        for _ in range(150):
            if self._proc.poll() is not None:
                _, err = self._proc.communicate()
                print(f"[MPV] Ошибка запуска: {err.decode('utf-8', errors='ignore')}")
                raise RuntimeError("MPV упал при запуске")
            h = self._open_pipe()
            if h:
                self._handle = h
                self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
                self._reader_thread.start()
                self._send(["observe_property", 1, "pause"])
                self._send(["observe_property", 2, "eof-reached"])
                self._send(["observe_property", 3, "idle-active"])
                return
            time.sleep(0.1)
        raise RuntimeError("MPV: не удалось подключиться к именованному пайпу за 15 секунд")

    def _read_loop(self):
        buf = b""
        avail = wintypes.DWORD()
        read = wintypes.DWORD()
        while self._handle:
            with self._lock:
                if not self._handle: break
                ok = PeekNamedPipe(self._handle, None, 0, None, ctypes.byref(avail), None)
                if not ok:
                    break
                if avail.value > 0:
                    chunk = ctypes.create_string_buffer(avail.value)
                    if ReadFile(self._handle, chunk, avail.value, ctypes.byref(read), None) and read.value > 0:
                        buf += chunk.raw[:read.value]
            if b"\n" in buf:
                lines = buf.split(b"\n")
                buf = lines[-1]
                for raw_line in lines[:-1]:
                    line = raw_line.strip()
                    if not line: continue
                    try:
                        data = json.loads(line.decode("utf-8", errors="ignore"))
                        ev = data.get("event")
                        if ev in ("file-loaded", "playback-restart"):
                            self._load_started_at = 0.0
                            if self._state != "paused":
                                self._state = "playing"
                        elif ev == "end-file":
                            if self._load_started_at == 0.0:
                                self._state = "stopped"
                        elif ev == "property-change":
                            name = data.get("name")
                            val = data.get("data")
                            if name == "eof-reached" and val is True and self._load_started_at == 0.0:
                                self._state = "stopped"
                            elif name == "idle-active" and val is True and self._load_started_at == 0.0:
                                self._state = "stopped"
                            elif name == "pause" and self._load_started_at == 0.0 and self._state != "stopped":
                                self._state = "paused" if val else "playing"
                    except Exception:
                        pass
            else:
                time.sleep(0.015)

    def _send(self, cmd):
        if not self._handle: return None
        msg = json.dumps({"command": cmd}).encode("utf-8") + b"\n"
        with self._lock:
            return True if self._write_pipe(msg) else None

    def get_state(self):
        if not self._proc or self._proc.poll() is not None: return None
        if self._load_started_at > 0:
            if (time.time() - self._load_started_at) < 2.5:
                return "loading"
            self._load_started_at = 0.0
            if self._state == "loading":
                self._state = "playing"
        return self._state

    def play_file(self, path): 
        self._state = "loading"
        self._load_started_at = time.time()
        win_path = os.path.normpath(path)
        res = self._send(["loadfile", win_path, "replace"])
        self._send(["set_property", "pause", False])
        if not res:
            print("[MPV ОШИБКА] Не удалось отправить команду loadfile в пайп!", flush=True)
        
    def is_running(self): return self._proc is not None and self._proc.poll() is None
    def close(self):
        with self._lock:
            if self._handle:
                try: CloseHandle(self._handle)
                except Exception: pass
                self._handle = None
        if self._proc and self._proc.poll() is None:
            try: self._proc.terminate()
            except Exception: pass

# ============ ХОТКЕИ (REGISTERHOTKEY + WINAPI POLLING С ОБЩИМ АНТИДРЕБЕЗГОМ) ============
nav_lock = threading.Lock()
nav_offset = 0
quit_event = threading.Event()

def _setup_hotkeys():
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    MOD_NOREPEAT = 0x4000
    VK_CONTROL = 0x11
    VK_MENU = 0x12
    VK_LEFT = 0x25
    VK_RIGHT = 0x27
    VK_Q = 0x51
    VK_OEM_COMMA = 0xBC
    VK_OEM_PERIOD = 0xBE
    VK_1 = 0x31
    VK_2 = 0x32
    WM_HOTKEY = 0x0312
    PM_REMOVE = 0x0001

    last_fire = {"next": 0.0, "prev": 0.0}
    DEBOUNCE = 0.35

    def _trigger(direction, delta, text):
        global nav_offset
        now = time.time()
        with nav_lock:
            if now - last_fire[direction] < DEBOUNCE:
                return
            last_fire[direction] = now
            nav_offset += delta
        print(f"\n[Hotkey] {text}", flush=True)

    def _hotkey_thread():
        RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_RIGHT)
        RegisterHotKey(None, 2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_LEFT)
        RegisterHotKey(None, 3, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_Q)
        RegisterHotKey(None, 4, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_2)
        RegisterHotKey(None, 5, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_1)

        msg = wintypes.MSG()
        held = {}

        def _check_vk(vk, active, on_fire):
            pressed = ((GetAsyncKeyState(vk) & 0x8000) != 0) and active
            if pressed and not held.get(vk, False):
                held[vk] = True
                on_fire()
            elif not pressed:
                held[vk] = False

        while not quit_event.is_set():
            while PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_HOTKEY:
                    hid = msg.wParam
                    if hid in (1, 4):
                        _trigger("next", 1, "→ Следующий")
                    elif hid in (2, 5):
                        _trigger("prev", -1, "← Предыдущий")
                    elif hid == 3:
                        quit_event.set()
                        print("\n[Hotkey] Q Выход", flush=True)

            ctrl = (GetAsyncKeyState(VK_CONTROL) & 0x8000) != 0
            alt = (GetAsyncKeyState(VK_MENU) & 0x8000) != 0
            ca = ctrl and alt
            _check_vk(VK_RIGHT, ca, lambda: _trigger("next", 1, "→ Следующий"))
            _check_vk(VK_LEFT, ca, lambda: _trigger("prev", -1, "← Предыдущий"))
            _check_vk(VK_OEM_PERIOD, ca, lambda: _trigger("next", 1, "→ Следующий"))
            _check_vk(VK_OEM_COMMA, ca, lambda: _trigger("prev", -1, "← Предыдущий"))
            _check_vk(VK_Q, ca, lambda: (quit_event.set(), print("\n[Hotkey] Q Выход", flush=True)))

            time.sleep(0.015)

        for i in range(1, 6):
            UnregisterHotKey(None, i)

    t = threading.Thread(target=_hotkey_thread, daemon=True)
    t.start()
    print("[Hotkeys] Глобальные: Ctrl+Alt+→ / Ctrl+Alt+← (или Ctrl+Alt+1 / 2) / Ctrl+Alt+Q")

# ============ TDLib ============
class TDLib:
    def __init__(self, dll):
        self.lib = ctypes.CDLL(dll)
        self.lib.td_create_client_id.restype = ctypes.c_int; self.lib.td_create_client_id.argtypes = []
        self.lib.td_send.argtypes = [ctypes.c_int, ctypes.c_char_p]; self.lib.td_send.restype = None
        self.lib.td_receive.argtypes = [ctypes.c_double]; self.lib.td_receive.restype = ctypes.c_char_p
        self.lib.td_execute.argtypes = [ctypes.c_char_p]; self.lib.td_execute.restype = ctypes.c_char_p
        try:
            r = self.lib.td_execute(json.dumps({"@type":"getOption","name":"version"}).encode())
            if r: o = json.loads(r.decode()); print(f"[TDLib] Версия: {o.get('value')}")
        except Exception: pass
        try: self.lib.td_execute(json.dumps({"@type":"setLogVerbosityLevel","new_verbosity_level":1}).encode())
        except Exception: pass
        self.client_id = self.lib.td_create_client_id()
        self.pending = {}; self.lock = threading.Lock(); self._rid = 0
        self._ready = threading.Event(); self._error = None
        self._proxy_sent = False; self._inp = threading.Lock()
        self._auth_state = "unknown"; self._phone_cache = None
        threading.Thread(target=self._recv_loop, daemon=True).start()
        self._send({"@type":"getAuthorizationState"})

    def _send(self, req): self.lib.td_send(self.client_id, json.dumps(req).encode())
    def _recv_loop(self):
        while True:
            raw = self.lib.td_receive(1.0)
            if not raw: continue
            try: u = json.loads(raw.decode())
            except Exception: continue
            if u.get("@type") == "updateAuthorizationState":
                try: self._on_auth(u["authorization_state"])
                except Exception as e: self._error = e; self._ready.set()
                continue
            ex = u.get("@extra")
            if ex and ex in self.pending:
                e, h = self.pending.pop(ex); h.append(u); e.set()

    def _get_phone(self):
        if self._phone_cache: return self._phone_cache
        p = os.environ.get("TG_PHONE","").strip()
        if not p:
            with self._inp:
                if not os.path.isdir(DB_DIR) or not os.listdir(DB_DIR):
                    print("\n" + "="*60); print("  ПЕРВЫЙ ЗАПУСК — введите номер телефона Telegram"); print("="*60)
                p = input("Номер (+79101234567): ").strip()
        if not p: raise RuntimeError("Номер не введён")
        self._phone_cache = p; return p

    def _on_auth(self, st):
        t = st["@type"]; self._auth_state = t; print(f"[TDLib auth] {t}")
        if t == "authorizationStateWaitTdlibParameters":
            if not self._proxy_sent:
                self._proxy_sent = True
                threading.Thread(target=self._setup_auth, daemon=True).start()
            return
        if t == "authorizationStateWaitPhoneNumber":
            try: self._send({"@type":"setAuthenticationPhoneNumber","phone_number":self._get_phone(),"settings":{"@type":"phoneNumberAuthenticationSettings","allow_flash_call":False,"is_current_phone_number":True,"allow_sms_retriever_api":False}})
            except Exception as e: self._error = e; self._ready.set()
        elif t == "authorizationStateWaitCode":
            with self._inp: c = input("\nКод из Telegram: ").strip()
            self._send({"@type":"checkAuthenticationCode","code":c})
        elif t == "authorizationStateWaitPassword":
            with self._inp: p = input("\nПароль 2FA: ").strip()
            self._send({"@type":"checkAuthenticationPassword","password":p})
        elif t == "authorizationStateReady": self._ready.set()
        elif t == "authorizationStateClosed": self._error = RuntimeError("closed"); self._ready.set()

    def _setup_auth(self):
        self._send({"@type":"addProxy","proxy":{"@type":"proxy","server":PROXY_HOST,"port":PROXY_PORT,"type":{"@type":"proxyTypeMtproto","secret":PROXY_SECRET}},"enable":True})
        time.sleep(0.2)
        try:
            self.call({"@type":"setTdlibParameters","database_directory":DB_DIR,"files_directory":os.path.join(DB_DIR,"files"),"database_encryption_key":DB_ENC_KEY_B64,"use_message_database":True,"use_secret_chats":False,"api_id":API_ID,"api_hash":API_HASH,"system_language_code":"en","device_model":"Desktop","system_version":"Windows 10","application_version":"1.0","use_file_database":True,"use_chat_info_database":True,"enable_storage_optimizer":False}, timeout=30)
        except Exception as e: self._error = e; self._ready.set()

    def call(self, req, timeout=60):
        with self.lock: self._rid += 1; rid = str(self._rid)
        req = dict(req); req["@extra"] = rid
        e = threading.Event(); h = []
        self.pending[rid] = (e, h); self._send(req)
        if not e.wait(timeout): self.pending.pop(rid,None); raise TimeoutError(req.get("@type"))
        r = h[0]
        if r.get("@type") == "error": raise RuntimeError(f"{req.get('@type')}: {r.get('message')}")
        return r

    def wait_ready(self, timeout=600):
        s = time.time(); last = -1
        while time.time()-s < timeout:
            if self._ready.is_set(): break
            if self._error: raise self._error
            e = int(time.time()-s)
            if e//10 != last:
                last = e//10
                if self._auth_state != "authorizationStateWaitCode":
                    print(f"[TDLib] Ждём... ({e}s, {self._auth_state})")
            time.sleep(0.5)
        else: raise TimeoutError(f"timeout ({self._auth_state})")
        if self._error: raise self._error
        return True

# ============ TELEGRAM HELPERS ============
def parse_tg_link(text):
    if not text: return None, None
    m = re.search(r't\.me/c/(\d+)/(\d+)', text)
    if m: return int(f"-100{m.group(1)}"), int(m.group(2))
    m = re.search(r't\.me/([a-zA-Z0-9_]+)/(\d+)', text)
    if m: return m.group(1), int(m.group(2))
    return None, None

def resolve_chat(td, ref):
    if isinstance(ref, int): return td.call({"@type":"getChat","chat_id":ref}, timeout=20)["id"]
    return td.call({"@type":"searchPublicChat","username":ref}, timeout=20)["id"]

def get_message(td, cid, mid):
    try: return td.call({"@type":"getMessage","chat_id":cid,"message_id":mid}, timeout=15)
    except Exception: return None

def get_history(td, cid, fid, off, lim):
    return td.call({"@type":"getChatHistory","chat_id":cid,"from_message_id":fid,"offset":off,"limit":lim,"only_local":False}, timeout=20)

def extract_media(msg):
    if not msg: return None, None
    c = msg.get("content",{}); t = c.get("@type")
    if t == "messageVideo": return c["video"]["video"], "video"
    if t == "messageVideoNote": return c["video_note"]["video"], "videonote"
    if t == "messageVoiceNote": return c["voice_note"]["voice"], "voice"
    if t == "messageAudio": return c["audio"]["audio"], "audio"
    if t == "messageAnimation": return c["animation"]["animation"], "video"
    if t == "messagePhoto":
        s = c["photo"]["sizes"]
        return (s[-1]["photo"], "photo") if s else (None, None)
    return None, None

def download_file(td, fo, dest, label=""):
    fid = fo["id"]; start = time.time(); last_err = None
    for att in range(1, DL_MAX_RETRIES+1):
        if att > 1:
            w = DL_BACKOFF[min(att-2, len(DL_BACKOFF)-1)]
            print(f"\n[TDLib] {label}: ретрай {att} через {w}s"); time.sleep(w)
        td._send({"@type":"downloadFile","file_id":fid,"priority":32,"offset":0,"limit":0,"synchronous":False})
        lp = -1; lds = -1; lct = time.time(); stall = False; abort = False
        while True:
            if time.time()-start > DL_TOTAL_SEC: raise TimeoutError(label)
            try: f = td.call({"@type":"getFile","file_id":fid}, timeout=15)
            except Exception as e: last_err = e; abort = True; break
            loc = f.get("local",{}); tot = f.get("expected_size") or f.get("size") or 0
            dl = loc.get("downloaded_size",0); done = loc.get("is_downloading_completed",False)
            path = loc.get("path","")
            
            if done and path:
                if tot > 0: print(f"\r[TDLib] {label}: 100% ({tot/1048576:.1f} MB)            ")
                dest_dir = os.path.dirname(dest)
                if dest_dir: os.makedirs(dest_dir, exist_ok=True)
                path = os.path.normpath(path)
                if not os.path.exists(path): raise FileNotFoundError(f"Файл не найден: {path}")
                try: shutil.copy2(path, dest)
                except Exception:
                    with open(path, 'rb') as fsrc, open(dest, 'wb') as fdst: shutil.copyfileobj(fsrc, fdst)
                try: td.call({"@type":"deleteFile","file_id":fid}, timeout=5)
                except Exception: pass
                return dest
                
            if dl != lds: lds = dl; lct = time.time()
            elif time.time()-lct > DL_STALL_SEC: last_err = TimeoutError("stall"); stall = True; break
            if tot > 0:
                pct = min(100, int(dl*100/tot))
                if pct != lp: lp = pct; print(f"[TDLib] {label}: {pct}% ({dl/1048576:.1f}/{tot/1048576:.1f} MB)", end="\r")
            time.sleep(0.15)
        if stall or abort: continue
    raise TimeoutError(f"{label} ({last_err})")

MEDIA_EXT = {"video": "mp4", "videonote": "mp4", "voice": "ogg", "audio": "mp3", "photo": "jpg"}
MEDIA_LABEL = {"video": "Видео", "videonote": "Кружочек", "voice": "Голосовое", "audio": "Аудио", "photo": "Фото"}

def find_and_download(td, cid, sid, step, max_hops=50):
    cur = sid; print(f"\n[find] {'→' if step>0 else '←'} от #{sid//CHANNEL_ID_STEP}", flush=True)
    for _ in range(max_hops):
        msg = get_message(td, cid, cur)
        if msg:
            fo, k = extract_media(msg)
            if fo:
                ext = MEDIA_EXT.get(k, "bin")
                out = os.path.join(TEMP_DIR, f"td_{cur}.{ext}")
                lab = f"{MEDIA_LABEL.get(k, 'Медиа')} #{cur//CHANNEL_ID_STEP}"
                try: download_file(td, fo, out, lab); return cur, out, k
                except Exception as e:
                    print(f"\n[find] Не удалось #{cur//CHANNEL_ID_STEP}: {e}", flush=True)
                    if step > 0: cur += CHANNEL_ID_STEP; continue
                    return None, None, None
        if step > 0: cur += CHANNEL_ID_STEP
        else:
            try:
                h = get_history(td, cid, cur, 0, 20)
                old = [m["id"] for m in h.get("messages",[]) if m["id"] < cur]
                if not old: return None, None, None
                cur = max(old)
            except Exception: return None, None, None
    return None, None, None

def safe_delete(p):
    if p and os.path.exists(p):
        try: os.remove(p)
        except Exception: pass

def play_transition(backend, td, cid, nid, old, step):
    if not nid: 
        print(f"[{backend.name}] ОШИБКА: неверный ID", flush=True)
        return None
    print(f"[{backend.name}] Запрашиваю медиа для #{nid//CHANNEL_ID_STEP}...", flush=True)
    r = find_and_download(td, cid, nid, step)
    if not r: 
        print(f"[{backend.name}] Медиа не найдено.", flush=True)
        return None
    rid, rf, rk = r
    if os.path.exists(rf) and os.path.getsize(rf) == 0:
        print(f"[Error] Файл {os.path.basename(rf)} имеет размер 0 байт! Пропускаю.", flush=True)
        return None
    print(f"[{backend.name}] Отправляю в плеер: {os.path.basename(rf)}", flush=True)
    backend.play_file(rf)
    if rf != old:
        time.sleep(0.4)
        safe_delete(old)
    print(f"[{backend.name}] Переход #{rid//CHANNEL_ID_STEP} ({rk})", flush=True)
    return rid, rf, rk

# ============ CLIPBOARD MONITOR ============
clip_event = threading.Event()
last_clip = [""]
def _clipboard_monitor():
    while True:
        try:
            current = pyperclip.paste().strip()
            if current != last_clip[0]:
                last_clip[0] = current
                clip_event.set()
        except Exception: pass
        time.sleep(0.5)

# ============ MAIN ============
def main():
    global nav_offset
    print("="*60); print("  TG → Player autoplay (Видео / Кружочки / Голосовые / Фото)"); print("="*60)
    if not TDLIB_DLL:
        print("\n[ОШИБКА] tdjson.dll не найден. Положите рядом или: pip install aiotdlib")
        return

    backend = create_backend()
    if not backend: return
    print()

    _start_proxy_if_needed()
    _setup_hotkeys(); print()

    td = TDLib(TDLIB_DLL)
    print("[TDLib] Авторизация...")
    td.wait_ready(600)
    print("=== Готово ===\n")

    print("Скопируйте ссылку на пост Telegram в буфер...")
    pyperclip.copy("")
    last_clip[0] = ""
    threading.Thread(target=_clipboard_monitor, daemon=True).start()
    
    ref, pid = None, None
    while not ref:
        if clip_event.is_set():
            clip_event.clear()
            ref, pid = parse_tg_link(last_clip[0])
        time.sleep(0.3)

    cid = resolve_chat(td, ref)
    sid = pid * CHANNEL_ID_STEP; step = 1 if DIRECTION=='right' else -1
    cid_, cf, ck = find_and_download(td, cid, sid, step)
    if not cid_: print("Медиа не найдено."); return

    if os.path.exists(cf) and os.path.getsize(cf) == 0:
        print("ОШИБКА: скачанный файл пуст! Завершение.")
        return

    print(f"[{backend.name}] Открываю #{cid_//CHANNEL_ID_STEP} ({ck})", flush=True)
    backend.start(cf)
    load_started_at = time.time()
    started = False; was_paused = False; photo_t0 = time.time()

    while True:
        if quit_event.is_set(): break
        if not backend.is_running(): break

        with nav_lock:
            offset = nav_offset
            nav_offset = 0

        if offset != 0:
            dir_step = step if offset > 0 else -step
            hops = abs(offset)
            print(f"[Debug] Навигация: {'→' if dir_step > 0 else '←'} (шагов: {hops})", flush=True)
            target_id = cid_
            for _ in range(hops):
                if dir_step > 0:
                    target_id = target_id + CHANNEL_ID_STEP
                else:
                    try:
                        h = get_history(td, cid, target_id, 0, 20)
                        old = [m["id"] for m in h.get("messages",[]) if m["id"] < target_id]
                        target_id = max(old) if old else None
                    except Exception:
                        target_id = None
                if not target_id:
                    break
            r = play_transition(backend, td, cid, target_id, cf, dir_step)
            if r:
                cid_, cf, ck = r
                started=False; was_paused=False; photo_t0=time.time()
                load_started_at = time.time()
            continue

        if clip_event.is_set():
            clip_event.clear()
            r2, p2 = parse_tg_link(last_clip[0])
            if r2:
                print("[Debug] Обнаружена новая ссылка в буфере", flush=True)
                try:
                    cid = resolve_chat(td, r2)
                    nid, nf, nk = find_and_download(td, cid, p2*CHANNEL_ID_STEP, step)
                    if nid:
                        backend.play_file(nf)
                        time.sleep(0.4)
                        safe_delete(cf); cid_, cf, ck = nid, nf, nk
                        started=False; was_paused=False; photo_t0=time.time()
                        load_started_at = time.time()
                except Exception as e: print(f"[Debug] Ошибка буфера: {e}", flush=True)
            continue

        state = backend.get_state()
        need_next = False

        if state == "loading":
            time.sleep(0.05)
            continue

        if state == "playing":
            if not started: started = True
            if was_paused: was_paused = False
            load_started_at = 0
        elif state == "paused":
            if not was_paused: was_paused = True

        if ck == "photo":
            if state == "paused": photo_t0 += 0.05
            elif (time.time() - photo_t0) >= IMAGE_WAIT: need_next = True
        else:
            if state == "stopped":
                if started:
                    need_next = True
                else:
                    if load_started_at > 0 and (time.time() - load_started_at) > 15:
                        print(f"\n[Предупреждение] Медиа #{cid_//CHANNEL_ID_STEP} не запустилось за 15 секунд. Пропускаю.", flush=True)
                        need_next = True

        if need_next:
            print(f"[Debug] Воспроизведение закончилось. Автопереход...", flush=True)
            if step > 0: ss = cid_ + CHANNEL_ID_STEP
            else:
                try:
                    h = get_history(td, cid, cid_, 0, 2)
                    old = [m["id"] for m in h.get("messages",[]) if m["id"] < cid_]
                    ss = max(old) if old else None
                except Exception: ss = None
            if ss is None: break
            r = play_transition(backend, td, cid, ss, cf, step)
            if not r: break
            cid_, cf, ck = r
            started=False; was_paused=False; photo_t0=time.time()
            load_started_at = time.time()

        time.sleep(0.05)

    backend.close()

if __name__ == '__main__':
    import traceback
    if not _acquire_instance():
        input("\nEnter..."); sys.exit(1)
    try: main()
    except KeyboardInterrupt: pass
    except Exception:
        print("\nОШИБКА:"); traceback.print_exc()
    finally:
        _release_instance()
        shutil.rmtree(TEMP_DIR, ignore_errors=True)
        input("\nEnter для выхода...")

