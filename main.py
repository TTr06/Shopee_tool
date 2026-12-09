import asyncio
import json
import logging
import os
import random
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
import cv2
import numpy as np
from telethon import TelegramClient, events
from telethon.tl.functions import PingRequest

logging.getLogger("telethon").setLevel(logging.ERROR)

sys.stdout.reconfigure(encoding="utf-8")
os.system("")

API_ID = 35941628
API_HASH = "4ff2740f67c881028c1ae826a3765f47"
TARGET_CHANNEL = "xueshopee"
CONFIG_FILE = "config.json"
SESSION_NAME = "user_session"
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
DEFAULT_MAX_WAIT_SECONDS = 960
CLAIM_SCAN_TIMEOUT = 90
CLAIM_DELAY_MIN = 2.0
CLAIM_DELAY_MAX = 10.0
VALID_INITIAL_MINUTES = {5, 10}
MIN_COINS = 300
MAX_VIEW_TO_SLOT_RATIO = 2.0
CYCLE_OVERHEAD_MINUTES = 0.5
LIVE_TAB_SWIPE_DELAY_MIN = 2.5
LIVE_TAB_SWIPE_DELAY_MAX = 3.8
LIVE_TAB_REF_WIDTH = 443.0

COLOR_RESET = "\033[0m"
COLOR_CYAN = "\033[1;36m"
COLOR_GREEN = "\033[1;32m"
COLOR_YELLOW = "\033[1;33m"
COLOR_RED = "\033[1;31m"
COLOR_MAGENTA = "\033[1;35m"


class CmdLineInterface:
    def __init__(self, prompt="shopee> "):
        self.cmd_prompt = prompt
        self.b_running = False
        self.commands = {}
        self.cmd_syntax = {}
        self.cmd_help = {}
        self.log_lock = threading.Lock()

    def set_cmd_prompt(self, prompt):
        self.cmd_prompt = prompt

    def show_cmd_prompt(self):
        sys.stdout.write(f"\r\033[K{COLOR_CYAN}{self.cmd_prompt}{COLOR_RESET}")
        sys.stdout.flush()

    def clear_screen(self):
        os.system("cls" if os.name == "nt" else "clear")

    def add_cmd(self, name, func, syntax="", help_desc=""):
        name_lower = name.lower()
        self.commands[name_lower] = func
        self.cmd_syntax[name_lower] = syntax or name
        self.cmd_help[name_lower] = help_desc

    def parse_cmd(self, line):
        parts = line.strip().split()
        if not parts:
            return "", []
        return parts[0].lower(), parts[1:]

    def get_tag_color(self, tag):
        t = tag.lower()
        if t in ["tele", "info"]:
            return COLOR_CYAN
        elif t in ["adb", "reward", "ok"]:
            return COLOR_GREEN
        elif t in ["ocr", "wait"]:
            return COLOR_YELLOW
        elif t in ["auto"]:
            return COLOR_MAGENTA
        elif t in ["warn", "error"]:
            return COLOR_RED
        return COLOR_CYAN

    def log(self, tag, message):
        now = datetime.now().strftime("%H:%M:%S")
        color = self.get_tag_color(tag)
        formatted_line = f"[{now}] {color}[{tag}]{COLOR_RESET} {message}"
        with self.log_lock:
            sys.stdout.write(f"\r\033[K{formatted_line}\n")
            sys.stdout.write(f"{COLOR_CYAN}{self.cmd_prompt}{COLOR_RESET}")
            sys.stdout.flush()

    def do_unknown(self, cmd_name):
        print(f"{COLOR_RED}[!] Lenh '{cmd_name}' khong hop le. Go 'help'{COLOR_RESET}")

    def do_quit(self, args):
        self.b_running = False
        print(f"{COLOR_YELLOW}[*] Thoat chuong trinh.{COLOR_RESET}")

    def run(self):
        self.b_running = True
        while self.b_running:
            try:
                self.show_cmd_prompt()
                line = sys.stdin.readline()
                if not line:
                    break
                cmd_str = line.strip()
                if not cmd_str:
                    continue

                cmd_name, args = self.parse_cmd(cmd_str)
                if cmd_name in self.commands:
                    self.commands[cmd_name](args)
                else:
                    self.do_unknown(cmd_name)
            except (KeyboardInterrupt, EOFError):
                print()
                self.do_quit([])
                break
            except Exception as e:
                self.log("error", f"{e}")


class ShopeeCoinHunterCLI(CmdLineInterface):
    def __init__(self):
        super().__init__("shopee> ")

        self.client = None
        self.loop = None
        self.phone_code_hash = None
        self.user_authorized = False
        self.user_name = "N/A"
        self.phone_number = ""
        self.latest_messages = []
        self.opened_urls = set()

        self.device_id = None
        self.device_connected = False
        self.device_model = ""
        self.target_device_id = ""

        self.auto_hunting_enabled = False
        self.auto_mode = None
        self.auto_thread = None

        self.tpl_luu = None
        self.tpl_banner = None
        self.tpl_ready = None
        self.tpl_initial = None
        self.tpl_durations = []
        self.tpl_live_tab_bar = None
        self.tpl_live_bottom_tab = None
        self.tpl_live_bottom_tabs = []
        self.load_templates()

        self.init_cmd()
        self.load_user_config()
        self.check_adb_device()

        self.start_async_loop()
        self.auto_connect_if_logged_in()

    def init_cmd(self):
        self.add_cmd("start", self.do_start, "start", "Bat auto san xu (link Telegram)")
        self.add_cmd("live-tab", self.do_live_tab, "live-tab", "Bat auto luot tab Live vet xu")
        self.add_cmd("stop", self.do_stop, "stop", "Tat auto san xu / live-tab")
        self.add_cmd("status", self.do_status, "status", "Xem trang thai (ADB, Tele, Auto)")
        self.add_cmd("latest", self.do_latest, "latest", "Xem link/tin Telegram moi nhat")
        self.add_cmd("open", self.do_open, "open <url>", "Mo link qua ADB")
        self.add_cmd("otp", self.do_otp, "otp [sdt]", "Gui ma OTP Telegram")
        self.add_cmd("verify", self.do_verify, "verify <code>", "Xac thuc ma OTP")
        self.add_cmd("logout", self.do_logout, "logout", "Dang xuat Telegram")
        self.add_cmd("device", self.do_device, "device [1|id]", "Xem/chon thiet bi ADB")
        self.add_cmd("devices", self.do_device, "devices", "Xem/chon thiet bi ADB")
        self.add_cmd("clear", self.do_clear, "clear", "Xoa man hinh")
        self.add_cmd("cls", self.do_clear, "cls", "Xoa man hinh")
        self.add_cmd("help", self.do_help, "help", "Danh sach lenh")
        self.add_cmd("quit", self.do_quit, "quit", "Thoat")
        self.add_cmd("exit", self.do_quit, "exit", "Thoat")

    def load_templates(self):
        luu_path = os.path.join(TEMPLATES_DIR, "btn_luu_target.png")
        if not os.path.exists(luu_path):
            luu_path = os.path.join(TEMPLATES_DIR, "btn_claim.png")
        if os.path.exists(luu_path):
            self.tpl_luu = cv2.imread(luu_path)

        banner_path = os.path.join(TEMPLATES_DIR, "phan_thuong_banner.png")
        if os.path.exists(banner_path):
            self.tpl_banner = cv2.imread(banner_path)

        for ready_name in [
            "khung_nhan_thuong.png",
            "nhan_de_nhan.png",
            "reward_ready.png",
            "btn_nhan_de_nhan.png",
            "mau_nhan_thuong.png",
        ]:
            ready_path = os.path.join(TEMPLATES_DIR, ready_name)
            if os.path.exists(ready_path):
                self.tpl_ready = cv2.imread(ready_path)
                if self.tpl_ready is not None:
                    break

        for init_name in [
            "khung_ban_dau.png",
            "xem_5_mins.png",
            "xem_5mins.png",
            "countdown.png",
        ]:
            init_path = os.path.join(TEMPLATES_DIR, init_name)
            if os.path.exists(init_path):
                self.tpl_initial = cv2.imread(init_path)
                if self.tpl_initial is not None:
                    break

        self.tpl_durations = []
        if os.path.isdir(TEMPLATES_DIR):
            skip_prefixes = (
                "phan_thuong",
                "btn_",
                "nhan_de_nhan",
                "khung_nhan_thuong",
                "reward_ready",
                "mau_nhan_thuong",
                "live_",
            )
            for fname in sorted(os.listdir(TEMPLATES_DIR)):
                low = fname.lower()
                if not low.endswith((".png", ".jpg", ".jpeg")):
                    continue
                if low.startswith(skip_prefixes):
                    continue
                if low.startswith(("xem_", "time_", "mins_")) or re.search(r"(\d+)\s*(?:mins?|p)\b", low):
                    m = re.search(r"(\d+)", low)
                    if m:
                        img = cv2.imread(os.path.join(TEMPLATES_DIR, fname))
                        if img is not None:
                            self.tpl_durations.append((int(m.group(1)), img))

        live_bar_path = os.path.join(TEMPLATES_DIR, "live_tab_bar.png")
        if os.path.exists(live_bar_path):
            self.tpl_live_tab_bar = cv2.imread(live_bar_path)

        self.tpl_live_bottom_tabs = []
        for bot_name in ["live_bottom_tab_home.png", "live_bottom_tab.png"]:
            bot_path = os.path.join(TEMPLATES_DIR, bot_name)
            if os.path.exists(bot_path):
                img = cv2.imread(bot_path)
                if img is not None:
                    self.tpl_live_bottom_tabs.append(img)
        self.tpl_live_bottom_tab = self.tpl_live_bottom_tabs[0] if self.tpl_live_bottom_tabs else None

    def start_async_loop(self):
        self.loop = asyncio.new_event_loop()

        def _run_loop():
            asyncio.set_event_loop(self.loop)
            self.loop.run_forever()

        t = threading.Thread(target=_run_loop, daemon=True)
        t.start()

    def load_user_config(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.phone_number = data.get("phone", "")
                    self.target_device_id = data.get("device_id", "")
            except Exception:
                pass

    def save_user_config(self, phone=None, device_id=None):
        if phone is not None:
            self.phone_number = phone
        if device_id is not None:
            self.target_device_id = device_id
        try:
            data = {}
            if os.path.exists(CONFIG_FILE):
                try:
                    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                        data = json.load(f)
                except Exception:
                    data = {}
            if self.phone_number:
                data["phone"] = self.phone_number
            if getattr(self, "target_device_id", ""):
                data["device_id"] = self.target_device_id
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    def auto_connect_if_logged_in(self):
        if os.path.exists(f"{SESSION_NAME}.session"):
            asyncio.run_coroutine_threadsafe(self._async_auto_login(), self.loop)

    async def _async_auto_login(self):
        try:
            self.client = TelegramClient(SESSION_NAME, API_ID, API_HASH, loop=self.loop)
            await self.client.connect()
            if await self.client.is_user_authorized():
                me = await self.client.get_me()
                self.user_authorized = True
                self.user_name = me.first_name or "User"
                if me.phone:
                    self.phone_number = f"+{me.phone}"
                self.set_cmd_prompt(f"{self.user_name}@shopee> ")
                self.log("Tele", f"Dang nhap: {self.user_name} ({self.phone_number})")
                await self._start_listening_async()
            else:
                self.user_authorized = False
                self.log("Tele", "Session het han. Nhap: otp <sdt>")
        except Exception as e:
            self.log("error", f"Tele connect: {e}")

    async def _start_listening_async(self):
        try:
            entity = await self.client.get_entity(TARGET_CHANNEL)
            messages = await self.client.get_messages(entity, limit=15)
            self.latest_messages = [
                self.process_message_data(msg) for msg in messages if msg.message
            ]
            self.latest_messages = [m for m in self.latest_messages if m.get("url")]
            self.log("Tele", f"Theo doi @{TARGET_CHANNEL} ({len(self.latest_messages)} link san sang)")
        except Exception as e:
            self.log("error", f"Tele get msg: {e}")

        async def _keepalive_task():
            while True:
                try:
                    await asyncio.sleep(45)
                    if self.client and self.client.is_connected():
                        await self.client(PingRequest(ping_id=random.randint(0, 999999)))
                except asyncio.CancelledError:
                    break
                except Exception:
                    pass

        self.loop.create_task(_keepalive_task())

        @self.client.on(events.NewMessage(chats=TARGET_CHANNEL))
        async def new_msg_handler(event):
            data = self.process_message_data(event.message)
            if data.get("url"):
                self.latest_messages.insert(0, data)
                self.latest_messages = self.latest_messages[:25]
                coins = data.get("coins", 0)
                slots = data.get("slots", 0)
                views = data.get("views", 0)
                url = data.get("url")
                self.log("Tele", f"Tin: {coins} xu | {slots} slot | {views} view | {url}")

    def _parse_scaled_int(self, num_str, has_k=False):
        if not num_str:
            return 0
        s = num_str.strip()
        try:
            if has_k:
                return int(float(s.replace(",", ".")) * 1000)
            return int(s.replace(".", "").replace(",", ""))
        except ValueError:
            return 0

    def parse_coin_and_slots(self, text):
        coins, slots, _, _ = self.parse_message_metrics(text)
        return coins, slots

    def parse_message_metrics(self, text):
        coins = 0
        slots = 0
        views = 0
        duration_mins = None
        if not text:
            return coins, slots, views, duration_mins

        coin_m = re.search(r"(\d+(?:[.,]\d+)?)\s*(k)?\s*(?:xu|coin)", text, re.IGNORECASE)
        if not coin_m:
            coin_m = re.search(r"(?:xu|coin)[\s:]*(\d+(?:[.,]\d+)?)\s*(k)?", text, re.IGNORECASE)
        if coin_m:
            coins = self._parse_scaled_int(coin_m.group(1), bool(coin_m.group(2)))

        slot_m = re.search(
            r"(?:còn|con)?\s*(\d+(?:[.,]\d+)?)\s*(k)?(?:/\d+(?:[.,]\d+)?k?)?\s*(?:lượt(?!\s*xem)|luot(?!\s*xem)|slot|turn|vé|ve|suất|suat)",
            text,
            re.IGNORECASE,
        )
        if not slot_m:
            slot_m = re.search(
                r"(?:lượt(?!\s*xem)|luot(?!\s*xem)|slot|còn|con)[\s:]*(\d+(?:[.,]\d+)?)\s*(k)?",
                text,
                re.IGNORECASE,
            )
        if slot_m:
            slots = self._parse_scaled_int(slot_m.group(1), bool(slot_m.group(2)))

        view_m = re.search(
            r"(\d+(?:[.,]\d+)?)\s*(k)?\s*(?:mắt(?:\s*xem)?|mat(?:\s*xem)?|lượt\s*xem|luot\s*xem|người\s*xem|nguoi\s*xem|views?)",
            text,
            re.IGNORECASE,
        )
        if not view_m:
            view_m = re.search(
                r"(?:mắt(?:\s*xem)?|mat(?:\s*xem)?|lượt\s*xem|luot\s*xem|người\s*xem|nguoi\s*xem|views?|👁️?|👀)\s*[:\-]?\s*(\d+(?:[.,]\d+)?)\s*(k)?",
                text,
                re.IGNORECASE,
            )
        if view_m:
            views = self._parse_scaled_int(view_m.group(1), bool(view_m.group(2)))

        dur_m = re.search(r"(\d{1,2})\s*(?:phút|phut|mins?|p\b)", text, re.IGNORECASE)
        if dur_m:
            try:
                d_val = int(dur_m.group(1))
                if 1 <= d_val <= 30:
                    duration_mins = d_val
            except ValueError:
                duration_mins = None

        return coins, slots, views, duration_mins

    def score_candidate_message(self, msg, now=None):
        coins = msg.get("coins", 0)
        slots = msg.get("slots", 0)
        views = msg.get("views", 0)
        duration_mins = msg.get("duration_mins")

        if coins < MIN_COINS:
            return False, 0.0, duration_mins or 5, 0.0

        if views > 0 and slots > 0 and views > slots * MAX_VIEW_TO_SLOT_RATIO:
            return False, 0.0, duration_mins or 5, 0.0

        est_mins = duration_mins if duration_mins in VALID_INITIAL_MINUTES else (duration_mins or 5)
        cycle_mins = float(est_mins) + CYCLE_OVERHEAD_MINUTES

        if slots > 0 and views > 0:
            win_prob = 1.0 if views <= slots else (float(slots) / float(views))
        elif slots > 0:
            win_prob = 0.90
        else:
            win_prob = 0.85

        fresh_factor = 1.0
        if now is not None and msg.get("date"):
            msg_date = msg.get("date")
            if msg_date.tzinfo is None:
                msg_date = msg_date.replace(tzinfo=timezone.utc)
            age = max(0.0, (now - msg_date).total_seconds())
            fresh_factor = max(0.75, 1.0 - age / 240.0)

        expected_cpm = (float(coins) / cycle_mins) * win_prob * fresh_factor
        return True, expected_cpm, est_mins, win_prob

    def extract_shopee_url(self, text):
        if not text:
            return None
        urls = re.findall(r"(https?://[^\s]+)", text)
        for u in urls:
            clean = u.rstrip(" .,;!?)>")
            if any(k in clean for k in ["shopee.vn", "shp.ee", "vn.shp.ee", "s.shopee.vn"]):
                return clean
        return None

    def process_message_data(self, msg_obj):
        text = msg_obj.message or ""
        date = msg_obj.date
        coins, slots, views, duration_mins = self.parse_message_metrics(text)
        url = self.extract_shopee_url(text)

        if not url and msg_obj.entities:
            for ent, ent_text in msg_obj.get_entities_text():
                if hasattr(ent, "url") and ent.url:
                    if any(k in ent.url for k in ["shopee.vn", "shp.ee", "vn.shp.ee", "s.shopee.vn"]):
                        url = ent.url.rstrip(" .,;!?)>")
                        break

        return {
            "text": text,
            "date": date,
            "coins": coins,
            "slots": slots,
            "views": views,
            "duration_mins": duration_mins,
            "url": url,
        }

    def run_adb_cmd(self, command, raw=False):
        try:
            cmd = list(command)
            if not raw and self.device_id and len(cmd) >= 2 and cmd[0] == "adb":
                if cmd[1] not in ["devices", "start-server", "kill-server", "version"] and "-s" not in cmd:
                    cmd.insert(1, "-s")
                    cmd.insert(2, self.device_id)

            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            return result.stdout.strip()
        except Exception:
            return None

    def get_connected_devices(self):
        output = self.run_adb_cmd(["adb", "devices", "-l"], raw=True)
        if not output:
            return []

        lines = output.split("\n")[1:]
        devices = []
        for line in lines:
            line_str = line.strip()
            if not line_str:
                continue
            parts = line_str.split()
            if len(parts) >= 2 and parts[1] == "device":
                serial = parts[0]
                model = ""
                for p in parts[2:]:
                    if p.startswith("model:"):
                        model = p.split(":", 1)[1]
                devices.append({
                    "serial": serial,
                    "model": model or "Android",
                })
        return devices

    def check_adb_device(self):
        devices = self.get_connected_devices()
        if not devices:
            self.device_id = None
            self.device_connected = False
            self.device_model = ""
            return False

        serials = [d["serial"] for d in devices]
        if self.device_id and self.device_id in serials:
            self.device_connected = True
            for d in devices:
                if d["serial"] == self.device_id:
                    self.device_model = d["model"]
            return True

        if hasattr(self, "target_device_id") and self.target_device_id and self.target_device_id in serials:
            self.device_id = self.target_device_id
            self.device_connected = True
            for d in devices:
                if d["serial"] == self.device_id:
                    self.device_model = d["model"]
            return True

        self.device_id = devices[0]["serial"]
        self.device_model = devices[0]["model"]
        self.device_connected = True
        return True

    def force_stop_shopee(self):
        self.run_adb_cmd(["adb", "shell", "am", "force-stop", "com.shopee.vn"])

    def launch_shopee_app(self):
        self.run_adb_cmd([
            "adb", "shell", "monkey", "-p", "com.shopee.vn",
            "-c", "android.intent.category.LAUNCHER", "1"
        ])

    def open_url_via_adb(self, url):
        if not url:
            return False

        if not (url.startswith("http://") or url.startswith("https://")):
            url = "https://" + url

        adb_cmd = [
            "adb", "shell", "am", "start",
            "-a", "android.intent.action.VIEW",
            "-d", url,
        ]
        output = self.run_adb_cmd(adb_cmd)
        return bool(output and "Error" not in output)

    def capture_screen_cv2(self):
        try:
            cmd = ["adb"]
            if self.device_id:
                cmd.extend(["-s", self.device_id])
            cmd.extend(["exec-out", "screencap", "-p"])

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            data, _ = proc.communicate(timeout=4)
            if data:
                return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        except Exception:
            pass
        return None

    def human_like_tap(self, cx, cy, bw=60, bh=25, pre_delay=None):
        if pre_delay is None:
            time.sleep(random.uniform(0.35, 0.75))
        elif pre_delay > 0:
            time.sleep(pre_delay)

        max_dx = max(5, int(bw * 0.35))
        max_dy = max(3, int(bh * 0.30))
        rx = cx + random.randint(-max_dx, max_dx)
        ry = cy + random.randint(-max_dy, max_dy)

        ex = rx + random.randint(-1, 1)
        ey = ry + random.randint(-1, 1)
        press_duration = random.randint(90, 140)

        self.run_adb_cmd([
            "adb", "shell", "input", "swipe",
            str(rx), str(ry), str(ex), str(ey), str(press_duration)
        ])
        return rx, ry

    def _interruptible_sleep(self, seconds):
        end_t = time.time() + max(0.0, float(seconds))
        while time.time() < end_t:
            if not self.auto_hunting_enabled:
                return False
            time.sleep(min(0.25, max(0.05, end_t - time.time())))
        return self.auto_hunting_enabled

    def _edge_magnitude(self, img):
        if img is None or img.size == 0:
            return None
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        return cv2.magnitude(gx, gy)

    def _match_template_edge_multiscale(self, region, tpl, scales, threshold=0.42):
        if region is None or region.size == 0 or tpl is None:
            return -1.0, None
        region_edge = self._edge_magnitude(region)
        if region_edge is None:
            return -1.0, None
        best_v = -1.0
        best_loc = None
        best_scale = 1.0
        for s in scales:
            if s <= 0.1:
                continue
            resz = cv2.resize(tpl, (0, 0), fx=s, fy=s)
            th, tw = resz.shape[:2]
            if th > region.shape[0] or tw > region.shape[1] or th < 8 or tw < 8:
                continue
            tpl_edge = self._edge_magnitude(resz)
            if tpl_edge is None or float(np.std(tpl_edge)) < 2.0:
                continue
            res = cv2.matchTemplate(region_edge, tpl_edge, cv2.TM_CCOEFF_NORMED)
            # Loai tru o phang (std ~ 0) co the gay diem ao ~1.0 trong TM_CCOEFF_NORMED
            local_mean = cv2.boxFilter(region_edge, cv2.CV_32F, (tw, th), anchor=(0, 0), normalize=True)
            valid_mean = local_mean[:res.shape[0], :res.shape[1]]
            res = np.where(valid_mean > 8.0, res, -1.0)
            _, max_v, _, max_l = cv2.minMaxLoc(res)
            if max_v > best_v:
                best_v = max_v
                best_loc = max_l
                best_scale = s

        if best_v >= threshold and best_loc is not None:
            bw = int(tpl.shape[1] * best_scale)
            bh = int(tpl.shape[0] * best_scale)
            return best_v, (best_loc[0], best_loc[1], best_loc[0] + bw, best_loc[1] + bh)
        return best_v, None

    def _find_live_bottom_tab(self, screen):
        if screen is None or screen.size == 0:
            return None, 0.0
        h, w = screen.shape[:2]
        fallback = (int(w * 0.583), int(h * 0.922), max(40, int(w * 0.12)), max(24, int(h * 0.045)))

        tpls = getattr(self, "tpl_live_bottom_tabs", None) or (
            [self.tpl_live_bottom_tab] if self.tpl_live_bottom_tab is not None else []
        )
        if tpls:
            # Quet rong tu 84% den 100% chieu cao de bat dung ca may co thanh dieu huong 3 nut Android lan may cu chi
            ry1 = int(h * 0.84)
            roi = screen[ry1:h, :]
            base_s = w / LIVE_TAB_REF_WIDTH
            scales = base_s * np.linspace(0.78, 1.22, 15)

            best_score = -1.0
            best_rect = None
            for tpl in tpls:
                score, rect = self._match_template_edge_multiscale(
                    roi, tpl, scales, threshold=0.42
                )
                if rect is not None and score > best_score:
                    best_score = score
                    best_rect = rect

            if best_rect is not None:
                mx1, my1, mx2, my2 = best_rect
                cx = (mx1 + mx2) // 2
                cy = ry1 + (my1 + my2) // 2
                return (cx, cy, max(36, mx2 - mx1), max(22, my2 - my1)), best_score

        return fallback, 0.0

    def _detect_live_tab_state(self, screen):
        if screen is None or screen.size == 0:
            return {
                "in_feed": False,
                "live_selected": False,
                "live_btn": None,
                "bar_box": None,
                "score": -1.0,
            }

        h, w = screen.shape[:2]
        fallback_live_btn = (int(w * 0.425), int(h * 0.075), max(40, int(w * 0.10)), max(20, int(h * 0.03)))
        score = -1.0

        if self.tpl_live_tab_bar is not None:
            ry1, ry2 = int(h * 0.02), int(h * 0.14)
            rx1, rx2 = int(w * 0.12), int(w * 0.92)
            roi = screen[ry1:ry2, rx1:rx2]
            base_s = w / LIVE_TAB_REF_WIDTH
            scales = base_s * np.linspace(0.78, 1.22, 15)
            score, rect = self._match_template_edge_multiscale(
                roi, self.tpl_live_tab_bar, scales, threshold=0.38
            )
            if rect is not None:
                mx1, my1, mx2, my2 = rect
                tx1, ty1, tx2, ty2 = rx1 + mx1, ry1 + my1, rx1 + mx2, ry1 + my2
                bw = max(1, tx2 - tx1)
                bh = max(1, ty2 - ty1)

                live_btn = (
                    tx1 + int(bw * 0.315),
                    ty1 + int(bh * 0.38),
                    max(36, int(bw * 0.14)),
                    max(18, int(bh * 0.55)),
                )

                bar_patch = screen[ty1:ty2, tx1:tx2]
                live_selected = False
                if bar_patch.size > 0:
                    pb = bar_patch[:, :, 0].astype(np.int16)
                    pg = bar_patch[:, :, 1].astype(np.int16)
                    pr = bar_patch[:, :, 2].astype(np.int16)
                    white_mask = (pb >= 205) & (pg >= 205) & (pr >= 205) & (np.abs(pb - pr) <= 28)

                    uy1, uy2 = int(bh * 0.65), min(bh, int(bh * 0.98))
                    if uy2 > uy1:
                        u_band = white_mask[uy1:uy2, :]
                        video_u = float(np.mean(u_band[:, int(bw * 0.03):int(bw * 0.19)]))
                        live_u = float(np.mean(u_band[:, int(bw * 0.25):int(bw * 0.38)]))
                        drama_u = float(np.mean(u_band[:, int(bw * 0.46):int(bw * 0.67)]))
                        choban_u = float(np.mean(u_band[:, int(bw * 0.76):int(bw * 0.96)]))
                        other_max = max(video_u, drama_u, choban_u)
                        if live_u >= 0.04 and live_u >= other_max + 0.02:
                            live_selected = True
                        elif score >= 0.58 and live_u >= other_max:
                            live_selected = True

                return {
                    "in_feed": True,
                    "live_selected": live_selected,
                    "live_btn": live_btn,
                    "bar_box": (tx1, ty1, tx2, ty2),
                    "score": score,
                }

        # Fallback: kiem tra thanh duoi nen den + icon Live & Video (khi nen video phia tren qua sang/nhieu)
        bot_coords, bot_score = self._find_live_bottom_tab(screen)
        is_dark_bottom = False
        if bot_coords is not None and bot_score >= 0.50:
            bcx, bcy, bbw, bbh = bot_coords
            by1, by2 = max(0, bcy - bbh // 2), min(h, bcy + bbh // 2)
            bx1, bx2 = max(0, bcx - bbw // 2), min(w, bcx + bbw // 2)
            bot_patch = screen[by1:by2, bx1:bx2]
            is_dark_bottom = bot_patch.size > 0 and float(np.mean(bot_patch)) < 65.0
        if is_dark_bottom and bot_score >= 0.55:
            return {
                "in_feed": True,
                "live_selected": False,
                "live_btn": fallback_live_btn,
                "bar_box": None,
                "score": score,
            }

        return {
            "in_feed": False,
            "live_selected": False,
            "live_btn": fallback_live_btn if bot_coords else None,
            "bar_box": None,
            "score": score,
        }

    def ensure_in_live_tab(self, force_restart=False):
        if not self.auto_hunting_enabled:
            return False

        if not force_restart:
            screen = self.capture_screen_cv2()
            if screen is not None:
                state = self._detect_live_tab_state(screen)
                if state["in_feed"] and state["live_selected"]:
                    return True

                if state["in_feed"] and not state["live_selected"] and state["live_btn"]:
                    cx, cy, bw, bh = state["live_btn"]
                    self.log("Auto", "[Live-Tab] Dang o feed Live & Video, bam chon tab 'Live'...")
                    self.human_like_tap(cx, cy, bw, bh)
                    if not self._interruptible_sleep(2.8):
                        return False
                    screen2 = self.capture_screen_cv2()
                    if screen2 is not None and self._detect_live_tab_state(screen2)["live_selected"]:
                        return True

                # Thu bam truc tiep tab 'Live & Video' o thanh duoi (neu dang o trang chu Shopee)
                bot_btn, bot_score = self._find_live_bottom_tab(screen)
                if bot_btn is not None and bot_score >= 0.42:
                    cx, cy, bw, bh = bot_btn
                    self.log(
                        "Auto",
                        f"[Live-Tab] Bam tab 'Live & Video' tai ({cx}, {cy}) [score={bot_score:.2f}]...",
                    )
                    self.human_like_tap(cx, cy, bw, bh)
                    if not self._interruptible_sleep(3.2):
                        return False
                    screen2 = self.capture_screen_cv2()
                    if screen2 is not None:
                        st2 = self._detect_live_tab_state(screen2)
                        if st2["in_feed"] and st2["live_selected"]:
                            return True
                        if st2["live_btn"]:
                            lx, ly, lbw, lbh = st2["live_btn"]
                            self.log("Auto", f"[Live-Tab] Chuyen sang muc 'Live' tai ({lx}, {ly})...")
                            self.human_like_tap(lx, ly, lbw, lbh)
                            if not self._interruptible_sleep(2.8):
                                return False
                            screen3 = self.capture_screen_cv2()
                            if screen3 is not None and self._detect_live_tab_state(screen3)["live_selected"]:
                                return True

        # Khoi dong lai Shopee va mo tu dau vao tab Live
        self.log("Auto", "[Live-Tab] Khoi dong lai Shopee va mo tab Live...")
        self.force_stop_shopee()
        if not self._interruptible_sleep(1.5):
            return False
        self.launch_shopee_app()
        if not self._interruptible_sleep(5.0):
            return False

        bot_btn = None
        bot_score = 0.0
        for wait_try in range(2):
            screen = self.capture_screen_cv2()
            if screen is None:
                return False
            bot_btn, bot_score = self._find_live_bottom_tab(screen)
            if bot_btn is not None and bot_score >= 0.42:
                break
            if wait_try == 0:
                # Co the dang hien popup quang cao luc mo app -> thu bam Back va doi them 2s
                self.run_adb_cmd(["adb", "shell", "input", "keyevent", "4"])
                if not self._interruptible_sleep(2.0):
                    return False

        if bot_btn is not None:
            cx, cy, bw, bh = bot_btn
            self.log(
                "Auto",
                f"[Live-Tab] Bam tab 'Live & Video' tai ({cx}, {cy}) [score={bot_score:.2f}]...",
            )
            self.human_like_tap(cx, cy, bw, bh)
            if not self._interruptible_sleep(3.2):
                return False

        screen2 = self.capture_screen_cv2()
        if screen2 is not None:
            st2 = self._detect_live_tab_state(screen2)
            if st2["in_feed"] and st2["live_selected"]:
                return True
            h, w = screen2.shape[:2]
            live_btn = st2["live_btn"] or (int(w * 0.425), int(h * 0.075), max(40, int(w * 0.10)), max(20, int(h * 0.03)))
            lx, ly, lbw, lbh = live_btn
            self.log("Auto", "[Live-Tab] Bam chon tab 'Live'...")
            self.human_like_tap(lx, ly, lbw, lbh)
            if not self._interruptible_sleep(2.8):
                return False
            screen3 = self.capture_screen_cv2()
            if screen3 is not None:
                st3 = self._detect_live_tab_state(screen3)
                return bool(st3["in_feed"] or st3["live_selected"])

        return False

    def swipe_next_live(self, screen=None):
        if screen is None:
            screen = self.capture_screen_cv2()
        if screen is not None and screen.size > 0:
            h, w = screen.shape[:2]
        else:
            h, w = 2400, 1080

        x1 = random.randint(int(w * 0.42), int(w * 0.58))
        y1 = random.randint(int(h * 0.70), int(h * 0.78))
        x2 = max(int(w * 0.30), min(int(w * 0.70), x1 + random.randint(-35, 35)))
        y2 = random.randint(int(h * 0.22), int(h * 0.30))
        duration = random.randint(240, 380)

        self.run_adb_cmd([
            "adb", "shell", "input", "swipe",
            str(x1), str(y1), str(x2), str(y2), str(duration)
        ])
        wait_s = random.uniform(LIVE_TAB_SWIPE_DELAY_MIN, LIVE_TAB_SWIPE_DELAY_MAX)
        self._interruptible_sleep(wait_s)

    def _screens_look_similar(self, s1, s2):
        if s1 is None or s2 is None or s1.shape != s2.shape:
            return False
        h, w = s1.shape[:2]
        c1 = cv2.cvtColor(s1[int(h * 0.20):int(h * 0.75), int(w * 0.15):int(w * 0.85)], cv2.COLOR_BGR2GRAY)
        c2 = cv2.cvtColor(s2[int(h * 0.20):int(h * 0.75), int(w * 0.15):int(w * 0.85)], cv2.COLOR_BGR2GRAY)
        r1 = cv2.resize(c1, (64, 64))
        r2 = cv2.resize(c2, (64, 64))
        diff = float(np.mean(np.abs(r1.astype(np.float32) - r2.astype(np.float32))))
        return diff < 6.0

    def _match_template_multiscale_with_score(self, region, tpl, scales, threshold=0.70):
        if region is None or region.size == 0 or tpl is None:
            return -1.0, None
        best_v = -1.0
        best_loc = None
        best_scale = 1.0
        for s in scales:
            resz = cv2.resize(tpl, (0, 0), fx=s, fy=s)
            if resz.shape[0] > region.shape[0] or resz.shape[1] > region.shape[1]:
                continue
            res = cv2.matchTemplate(region, resz, cv2.TM_CCOEFF_NORMED)
            _, max_v, _, max_l = cv2.minMaxLoc(res)
            if max_v > best_v:
                best_v = max_v
                best_loc = max_l
                best_scale = s

        if best_v >= threshold and best_loc is not None:
            bw = int(tpl.shape[1] * best_scale)
            bh = int(tpl.shape[0] * best_scale)
            return best_v, (best_loc[0], best_loc[1], best_loc[0] + bw, best_loc[1] + bh)
        return best_v, None

    def _match_template_multiscale(self, region, tpl, scales, threshold=0.70):
        _, rect = self._match_template_multiscale_with_score(region, tpl, scales, threshold=threshold)
        return rect

    def _find_phan_thuong_banner(self, screen):
        if screen is None:
            return None

        h, w = screen.shape[:2]
        roi_y1 = int(h * 0.05)
        roi_y2 = int(h * 0.50)
        roi_x1 = 0
        roi_x2 = w
        roi = screen[roi_y1:roi_y2, roi_x1:roi_x2]
        if roi.size == 0:
            return None

        matched = self._match_template_multiscale(
            roi, self.tpl_banner, np.linspace(0.55, 2.6, 22), threshold=0.68
        )
        if matched is not None:
            mx1, my1, mx2, my2 = matched
            return (roi_x1 + mx1, roi_y1 + my1, roi_x1 + mx2, roi_y1 + my2)

        # Fallback: tim banner vien vang nen xanh dam
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        yellow_mask = cv2.inRange(hsv, np.array([16, 100, 140]), np.array([38, 255, 255]))
        yellow_mask = cv2.morphologyEx(yellow_mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(yellow_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            cx, cy, cw, ch = cv2.boundingRect(cnt)
            if int(w * 0.14) <= cw <= int(w * 0.50) and ch > 10:
                ratio = cw / float(ch)
                if 2.8 <= ratio <= 7.0:
                    patch = roi[cy:cy + ch, cx:cx + cw]
                    b, g, r = cv2.split(patch)
                    dark_blue = (b.astype(np.int16) - r.astype(np.int16) > 20) & (b > 60)
                    white_txt = (b > 190) & (g > 190) & (r > 190)
                    if np.mean(dark_blue) > 0.25 and np.mean(white_txt) > 0.04:
                        return (roi_x1 + cx, roi_y1 + cy, roi_x1 + cx + cw, roi_y1 + cy + ch)

        return None

    def _find_blue_reward_box(self, screen, banner_box=None):
        if screen is None:
            return None

        h, w = screen.shape[:2]
        if banner_box is not None:
            bx1, by1, bx2, by2 = banner_box
            ban_w = max(40, bx2 - bx1)
            ban_h = max(15, by2 - by1)
            wx1 = max(0, bx1 - int(ban_w * 0.40))
            wx2 = min(w, bx2 + int(ban_w * 0.40))
            wy1 = max(0, by2 - 4)
            wy2 = min(h, by2 + int(ban_h * 9.0))
        else:
            ban_w = None
            wx1 = int(w * 0.40)
            wx2 = w
            wy1 = int(h * 0.08)
            wy2 = int(h * 0.78)

        win = screen[wy1:wy2, wx1:wx2]
        if win.size == 0:
            return None

        hsv = cv2.cvtColor(win, cv2.COLOR_BGR2HSV)
        b = win[:, :, 0].astype(np.int16)
        r = win[:, :, 2].astype(np.int16)

        hsv_blue = (
            (hsv[:, :, 0] >= 90)
            & (hsv[:, :, 0] <= 130)
            & (hsv[:, :, 1] >= 40)
            & (hsv[:, :, 2] >= 70)
        )
        blue_mask = (hsv_blue & (b - r > 16)).astype(np.uint8) * 255
        blue_mask = cv2.morphologyEx(blue_mask, cv2.MORPH_CLOSE, np.ones((7, 5), np.uint8))

        contours, _ = cv2.findContours(blue_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        candidates = []
        for cnt in contours:
            cx, cy, cw, ch = cv2.boundingRect(cnt)
            if ban_w is not None:
                valid_w = (ban_w * 0.55 <= cw <= ban_w * 1.75)
            else:
                valid_w = (w * 0.14 <= cw <= w * 0.52)
            if not valid_w:
                continue

            if cw * 0.30 <= ch <= cw * 0.85:
                candidates.append((wx1 + cx, wy1 + cy, wx1 + cx + cw, wy1 + cy + ch))
            elif cw * 0.14 <= ch < cw * 0.30:
                # Truong hop vien xanh hai ben thanh xu bi manh/dut, chi bat duoc phan dau xanh phia tren
                fx1, fy1 = wx1 + cx, wy1 + cy
                fx2 = wx1 + cx + cw
                fy2 = min(h, fy1 + int(cw * 0.50))
                lower_part = screen[fy1 + ch:fy2, fx1:fx2]
                if lower_part.size > 0 and np.mean(self._white_pill_mask(lower_part)) >= 0.18:
                    candidates.append((fx1, fy1, fx2, fy2))

        if not candidates:
            if banner_box is not None:
                return self._find_blue_reward_box(screen, banner_box=None)
            return None

        # Chon o xanh o ben duoi cung trong khung phan thuong
        candidates.sort(key=lambda rect: rect[3], reverse=True)
        return candidates[0]

    def _white_pill_mask(self, img):
        b = img[:, :, 0].astype(np.int16)
        g = img[:, :, 1].astype(np.int16)
        r = img[:, :, 2].astype(np.int16)
        return (b >= 205) & (g >= 205) & (r >= 195)

    def _bright_white_mask(self, img):
        b = img[:, :, 0].astype(np.int16)
        g = img[:, :, 1].astype(np.int16)
        r = img[:, :, 2].astype(np.int16)
        return (b >= 210) & (g >= 210) & (r >= 208) & (np.abs(b - r) <= 15)

    def _compute_xu_pill_coords(self, box_img, fx1, fy1, fw, fh):
        lower_y1 = int(fh * 0.48)
        lower = box_img[lower_y1:int(fh * 0.95), :]
        if lower.size > 0:
            pill_mask = (self._white_pill_mask(lower).astype(np.uint8)) * 255
            pill_mask = cv2.morphologyEx(pill_mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
            contours, _ = cv2.findContours(pill_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            best_pill = None
            best_area = 0
            for cnt in contours:
                px, py, pw, ph = cv2.boundingRect(cnt)
                if pw >= fw * 0.50 and ph >= fh * 0.20:
                    area = pw * ph
                    if area > best_area:
                        best_area = area
                        best_pill = (px, py, pw, ph)
            if best_pill is not None:
                px, py, pw, ph = best_pill
                cx = fx1 + px + pw // 2
                cy = fy1 + lower_y1 + py + ph // 2
                return (cx, cy, max(40, int(pw * 0.78)), max(18, int(ph * 0.60)))

        cx = fx1 + fw // 2
        cy = fy1 + int(fh * 0.71)
        return (cx, cy, max(40, int(fw * 0.72)), max(18, int(fh * 0.28)))

    def _detect_initial_duration_minutes(self, box_img):
        if not self.tpl_durations or box_img is None or box_img.size == 0:
            return None
        fh = box_img.shape[0]
        top_half = box_img[0:max(1, int(fh * 0.55)), :]
        best_mins = None
        best_score = -1.0
        scales = np.linspace(0.55, 2.6, 22)
        for mins, tpl in self.tpl_durations:
            if mins not in VALID_INITIAL_MINUTES:
                continue
            score, rect = self._match_template_multiscale_with_score(
                top_half, tpl, scales, threshold=0.72
            )
            if rect is not None and score > best_score:
                best_score = score
                best_mins = mins
        return best_mins

    def _inspect_blue_box(self, screen, blue_box, check_ready=True):
        fx1, fy1, fx2, fy2 = blue_box
        box_img = screen[fy1:fy2, fx1:fx2]
        if box_img.size == 0:
            return {
                "initial_minutes": None,
                "is_initial": False,
                "is_ready": False,
                "claim_coords": None,
            }

        fh, fw = box_img.shape[:2]
        is_initial = False
        is_ready = False
        claim_coords = None

        right_pill = box_img[int(fh * 0.56):int(fh * 0.84), int(fw * 0.76):int(fw * 0.92)]
        left_pill = box_img[int(fh * 0.56):int(fh * 0.84), int(fw * 0.08):int(fw * 0.20)]

        right_white_ratio = float(np.mean(self._bright_white_mask(right_pill))) if right_pill.size > 0 else 0.0
        left_white_ratio = float(np.mean(self._bright_white_mask(left_pill))) if left_pill.size > 0 else 0.0

        top_band = box_img[int(fh * 0.16):int(fh * 0.42), :]
        center_white_ratio = 0.0
        edge_white_ratio = 1.0
        if top_band.size > 0:
            tb = top_band[:, :, 0].astype(np.int16)
            tg = top_band[:, :, 1].astype(np.int16)
            tr = top_band[:, :, 2].astype(np.int16)
            txt_white = (tb >= 190) & (tg >= 190) & (tr >= 190) & (np.abs(tb - tr) <= 35)
            center_white_ratio = float(np.mean(txt_white[:, int(fw * 0.22):int(fw * 0.78)]))
            left_edge = float(np.mean(txt_white[:, int(fw * 0.06):int(fw * 0.14)]))
            right_edge = float(np.mean(txt_white[:, int(fw * 0.86):int(fw * 0.94)]))
            edge_white_ratio = max(left_edge, right_edge)

        # Chi nhan dien khung ban dau hop le khi khop "Xem x min de nhan" voi x in {5, 10} va thanh xu chua trang thuan
        initial_minutes = None
        if right_white_ratio < 0.65:
            initial_minutes = self._detect_initial_duration_minutes(box_img)
            if initial_minutes in VALID_INITIAL_MINUTES:
                is_initial = True

        if check_ready:
            # 1. Khi co anh mau nhan thuong trong templates/, bat buoc khop chinh xac mau + mep phai trang thuan + chu can giua
            if self.tpl_ready is not None:
                matched_ready = self._match_template_multiscale(
                    box_img, self.tpl_ready, np.linspace(0.55, 2.6, 22), threshold=0.78
                )
                if matched_ready is not None and right_white_ratio >= 0.65 and edge_white_ratio <= 0.08:
                    is_ready = True
                    claim_coords = self._compute_xu_pill_coords(box_img, fx1, fy1, fw, fh)
            else:
                # 2. Chi dung heuristic mau sac khi chua co file mau tpl_ready
                if (
                    right_white_ratio >= 0.72
                    and left_white_ratio >= 0.65
                    and center_white_ratio >= 0.02
                    and edge_white_ratio <= 0.08
                ):
                    is_ready = True
                    claim_coords = self._compute_xu_pill_coords(box_img, fx1, fy1, fw, fh)

            # 3. Fallback tuong thich nut Luu cam cu neu xuat hien ben trong o xanh
            if not is_ready and self.tpl_luu is not None:
                matched_luu = self._match_template_multiscale(
                    box_img, self.tpl_luu, np.linspace(0.65, 2.6, 16), threshold=0.70
                )
                if matched_luu is not None:
                    mx1, my1, mx2, my2 = matched_luu
                    bw = mx2 - mx1
                    bh = my2 - my1
                    cx = fx1 + (mx1 + mx2) // 2
                    cy = fy1 + (my1 + my2) // 2
                    p_y1, p_y2 = max(0, cy - 6), min(screen.shape[0], cy + 6)
                    p_x1, p_x2 = max(0, cx - 12), min(screen.shape[1], cx + 12)
                    patch = screen[p_y1:p_y2, p_x1:p_x2]
                    if patch.size > 0:
                        mean_b, mean_g, mean_r = patch.mean(axis=(0, 1))
                        if mean_r > 160 and mean_r > mean_b + 35:
                            is_ready = True
                            claim_coords = (cx, cy, bw, bh)

        return {
            "initial_minutes": initial_minutes,
            "is_initial": is_initial,
            "is_ready": is_ready,
            "claim_coords": claim_coords,
        }

    def scan_screen_for_coins(self, screen, target_frame=None, check_ready=True):
        if screen is None:
            return {
                "has_phan_thuong": False,
                "banner_box": None,
                "blue_box": None,
                "initial_minutes": None,
                "is_initial": False,
                "has_ready": False,
                "luu_coords": None,
            }

        banner_box = self._find_phan_thuong_banner(screen) if target_frame is None else None
        has_phan_thuong = banner_box is not None

        blue_box = self._find_blue_reward_box(screen, banner_box=banner_box)
        if blue_box is None and target_frame is not None:
            blue_box = target_frame

        if blue_box is None and self.tpl_durations:
            h, w = screen.shape[:2]
            ry1, ry2 = int(h * 0.05), int(h * 0.78)
            rx1, rx2 = int(w * 0.35), w
            roi = screen[ry1:ry2, rx1:rx2]
            best_score = -1.0
            best_rect = None
            scales = np.linspace(0.55, 2.6, 22)
            for mins, tpl in self.tpl_durations:
                if mins not in VALID_INITIAL_MINUTES:
                    continue
                sc, rect = self._match_template_multiscale_with_score(roi, tpl, scales, threshold=0.72)
                if rect is not None and sc > best_score:
                    best_score = sc
                    best_rect = rect
            if best_rect is not None:
                mx1, my1, mx2, my2 = best_rect
                fx1, fy1, fx2, fy2 = rx1 + mx1, ry1 + my1, rx1 + mx2, ry1 + my2
                fw_m = fx2 - fx1
                fh_m = fy2 - fy1
                if fh_m < fw_m * 0.35:
                    fy2 = min(h, fy1 + int(fw_m * 0.50))
                patch = screen[fy1:fy2, fx1:fx2]
                if patch.size > 0:
                    b = patch[:, :, 0].astype(np.int16)
                    r = patch[:, :, 2].astype(np.int16)
                    if np.mean(b - r > 16) > 0.15:
                        blue_box = (fx1, fy1, fx2, fy2)

        initial_minutes = None
        is_initial = False
        has_ready = False
        luu_coords = None

        if blue_box is not None:
            info = self._inspect_blue_box(screen, blue_box, check_ready=check_ready)
            initial_minutes = info["initial_minutes"]
            is_initial = info["is_initial"]
            has_ready = info["is_ready"]
            luu_coords = info["claim_coords"]

        if check_ready and not has_ready and self.tpl_ready is not None:
            h, w = screen.shape[:2]
            ry1, ry2 = int(h * 0.05), int(h * 0.75)
            rx1, rx2 = int(w * 0.35), w
            roi = screen[ry1:ry2, rx1:rx2]
            matched = self._match_template_multiscale(
                roi, self.tpl_ready, np.linspace(0.55, 2.6, 22), threshold=0.78
            )
            if matched is not None:
                mx1, my1, mx2, my2 = matched
                fx1, fy1, fx2, fy2 = rx1 + mx1, ry1 + my1, rx1 + mx2, ry1 + my2
                fw_m = fx2 - fx1
                fh_m = fy2 - fy1
                # Neu anh mau chi la phan chu "Nhan de nhan" phia tren, mo rong xuong het o xanh
                if fh_m < fw_m * 0.35:
                    fy2 = min(h, fy1 + int(fw_m * 0.50))
                patch = screen[fy1:fy2, fx1:fx2]
                if patch.size > 0:
                    b = patch[:, :, 0].astype(np.int16)
                    r = patch[:, :, 2].astype(np.int16)
                    pfh, pfw = patch.shape[:2]
                    right_pill = patch[int(pfh * 0.56):int(pfh * 0.84), int(pfw * 0.76):int(pfw * 0.92)]
                    right_white = float(np.mean(self._bright_white_mask(right_pill))) if right_pill.size > 0 else 0.0
                    if np.mean(b - r > 25) > 0.15 and right_white >= 0.65:
                        has_ready = True
                        blue_box = (fx1, fy1, fx2, fy2)
                        luu_coords = self._compute_xu_pill_coords(patch, fx1, fy1, fx2 - fx1, fy2 - fy1)

        return {
            "has_phan_thuong": has_phan_thuong,
            "banner_box": banner_box,
            "blue_box": blue_box,
            "initial_minutes": initial_minutes,
            "is_initial": is_initial,
            "has_ready": has_ready,
            "luu_coords": luu_coords,
        }

    def auto_hunter_worker(self):
        self.launch_shopee_app()
        time.sleep(3.5)

        while self.auto_hunting_enabled:
            if not self.check_adb_device():
                self.log("ADB", "Chua ket noi thiet bi")
                time.sleep(3)
                continue

            if not self.latest_messages:
                time.sleep(2)
                continue

            now = datetime.now(timezone.utc)
            newest_msg = self.latest_messages[0]
            newest_date = newest_msg.get("date")
            if newest_date and newest_date.tzinfo is None:
                newest_date = newest_date.replace(tzinfo=timezone.utc)

            newest_age = (now - newest_date).total_seconds() if newest_date else 999999

            if newest_age > 180:
                time.sleep(2)
                continue

            candidates = []
            for msg in self.latest_messages:
                msg_date = msg.get("date")
                if msg_date and msg_date.tzinfo is None:
                    msg_date = msg_date.replace(tzinfo=timezone.utc)
                age = (now - msg_date).total_seconds() if msg_date else 999999

                if -10 <= age <= 70:
                    url = msg.get("url")
                    if url and url not in self.opened_urls:
                        eligible, cpm, est_mins, win_prob = self.score_candidate_message(msg, now=now)
                        if eligible:
                            candidates.append((cpm, est_mins, win_prob, msg))

            if not candidates:
                time.sleep(1.5)
                continue

            candidates.sort(
                key=lambda item: (item[0], item[3].get("coins", 0), item[3].get("slots", 0), item[3].get("date")),
                reverse=True,
            )
            best_cpm, est_mins, win_prob, target = candidates[0]
            url = target["url"]
            coins = target.get("coins", 0)
            slots = target.get("slots", 0)
            views = target.get("views", 0)

            self.log(
                "Auto",
                f"Mo link: [{coins} xu | {slots} slot | {views} view | ~{est_mins}p | ~{best_cpm:.1f} xu/p] -> {url}",
            )
            self.opened_urls.add(url)

            if not self.open_url_via_adb(url):
                self.log("error", "Mo link ADB that bai")
                time.sleep(2)
                continue

            time.sleep(3.5)
            self.monitor_and_claim_coins()

    def live_tab_worker(self):
        claimed_count = 0
        skipped_count = 0
        off_tab_count = 0
        stuck_swipe_count = 0

        if not self.ensure_in_live_tab(force_restart=False):
            if not self.auto_hunting_enabled:
                return
            self.log("warn", "[Live-Tab] Chua xac nhan duoc tab Live, van thu quet & luot...")

        while self.auto_hunting_enabled:
            if not self.check_adb_device():
                self.log("ADB", "Chua ket noi thiet bi")
                self._interruptible_sleep(3.0)
                continue

            screen = self.capture_screen_cv2()
            if screen is None:
                self._interruptible_sleep(2.0)
                continue

            state = self._detect_live_tab_state(screen)
            if not state["in_feed"] or not state["live_selected"]:
                off_tab_count += 1
                self.log(
                    "warn",
                    f"[Live-Tab] Khong o tab Live (in_feed={state['in_feed']}, live={state['live_selected']}, lan {off_tab_count}). Dang dua ve tab Live...",
                )
                self.ensure_in_live_tab(force_restart=(off_tab_count >= 2))
                if off_tab_count >= 2:
                    off_tab_count = 0
                continue

            off_tab_count = 0
            result = self.monitor_and_claim_coins(
                restart_after=False,
                max_initial_attempts=2,
                initial_screen=screen,
            )
            if not self.auto_hunting_enabled:
                return

            if result == "claimed":
                claimed_count += 1
                self.log("Auto", f"[Live-Tab] Da vet thanh cong ({claimed_count} luot). Luot sang live tiep theo...")
                self._interruptible_sleep(1.5)
            elif result == "timeout":
                self.log("Auto", "[Live-Tab] Het thoi gian cho live nay. Luot sang live tiep theo...")
            else:
                skipped_count += 1
                self.log("Auto", f"[Live-Tab] Khong co o xanh 5/10p (bo qua {skipped_count}). Luot live tiep theo...")

            before_swipe = self.capture_screen_cv2()
            swipe_ref = before_swipe if before_swipe is not None else screen
            self.swipe_next_live(screen=swipe_ref)
            if not self.auto_hunting_enabled:
                return

            after_swipe = self.capture_screen_cv2()
            if self._screens_look_similar(before_swipe, after_swipe):
                stuck_swipe_count += 1
                if stuck_swipe_count == 2:
                    self.log("warn", "[Live-Tab] Man hinh khong doi sau khi luot, thu bam Back...")
                    self.run_adb_cmd(["adb", "shell", "input", "keyevent", "4"])
                    self._interruptible_sleep(1.5)
                elif stuck_swipe_count >= 3:
                    self.log("warn", "[Live-Tab] Bi ket feed/popup, khoi dong lai vao tab Live...")
                    stuck_swipe_count = 0
                    self.ensure_in_live_tab(force_restart=True)
            else:
                stuck_swipe_count = 0

    def _scan_target_frame_with_fallback(self, screen, target_frame_roi, check_ready=True):
        scan_data = self.scan_screen_for_coins(screen, check_ready=check_ready)
        if scan_data.get("blue_box") is None and target_frame_roi is not None:
            fallback_data = self.scan_screen_for_coins(
                screen, target_frame=target_frame_roi, check_ready=check_ready
            )
            if fallback_data.get("blue_box") is not None:
                return fallback_data
        return scan_data

    def monitor_and_claim_coins(self, restart_after=True, max_initial_attempts=3, initial_screen=None):
        found_banner = False
        last_scan_data = None

        # Buoc 1: Nhan dang khung ban dau bang OpenCV (chua quet trang thai nhan thuong)
        for attempt in range(max_initial_attempts):
            if not self.auto_hunting_enabled:
                return "stopped"

            screen = initial_screen if (attempt == 0 and initial_screen is not None) else self.capture_screen_cv2()
            if screen is not None:
                last_scan_data = self.scan_screen_for_coins(screen, check_ready=False)
                if last_scan_data.get("has_phan_thuong") or last_scan_data.get("blue_box") is not None:
                    found_banner = True
                    break
            if attempt + 1 < max_initial_attempts:
                if not self._interruptible_sleep(1.5 if not restart_after else 2.0):
                    return "stopped"

        if not found_banner:
            if restart_after:
                self.log("warn", "Khong thay 'PHAN THUONG'. Restart Shopee")
                self.force_stop_shopee()
                self._interruptible_sleep(1.5)
                self.launch_shopee_app()
                self._interruptible_sleep(4.0)
            return "skip"

        target_frame_roi = last_scan_data.get("blue_box") if last_scan_data else None
        initial_minutes = last_scan_data.get("initial_minutes") if last_scan_data else None
        retry_count = 2 if restart_after else 1
        if target_frame_roi is None or initial_minutes not in VALID_INITIAL_MINUTES:
            for attempt in range(retry_count):
                if not self.auto_hunting_enabled:
                    return "stopped"
                if not self._interruptible_sleep(1.5 if not restart_after else 2.0):
                    return "stopped"
                screen = self.capture_screen_cv2()
                if screen is not None:
                    last_scan_data = self.scan_screen_for_coins(screen, check_ready=False)
                    target_frame_roi = last_scan_data.get("blue_box")
                    initial_minutes = last_scan_data.get("initial_minutes")
                    if target_frame_roi is not None and initial_minutes in VALID_INITIAL_MINUTES:
                        break

        if target_frame_roi is None or initial_minutes not in VALID_INITIAL_MINUTES:
            if restart_after:
                banner_dbg = last_scan_data.get("banner_box") if last_scan_data else None
                self.log(
                    "warn",
                    f"Khong thay o 'Xem 5/10 mins de nhan' (banner={banner_dbg}, blue={target_frame_roi}, mins={initial_minutes}). Bo qua",
                )
                self.force_stop_shopee()
                self._interruptible_sleep(1.5)
                self.launch_shopee_app()
                self._interruptible_sleep(3.5)
            return "skip"

        self.log("Info", f"Khung xanh ban dau: Xem {initial_minutes} mins de nhan {target_frame_roi} - Quet lai moi 1p")
        max_wait = initial_minutes * 60 + CLAIM_SCAN_TIMEOUT

        # Buoc 2: Moi 1 phut quet lai 1 lan xem da co khung nhan thuong chua
        start_wait_time = time.time()
        last_scan_data = None
        entered_final_poll = False

        while self.auto_hunting_enabled:
            elapsed = time.time() - start_wait_time
            if elapsed > max_wait:
                self.log("warn", "Qua thoi gian cho toi da (Timeout)")
                break

            if initial_minutes is not None and elapsed >= initial_minutes * 60:
                if not entered_final_poll:
                    self.log("Wait", f"Da du {initial_minutes}p - Quet nhanh o nhan thuong...")
                    entered_final_poll = True
                sleep_s = 2
            else:
                sleep_s = 60

            for _ in range(sleep_s):
                if not self.auto_hunting_enabled:
                    return "stopped"
                time.sleep(1.0)

            screen = self.capture_screen_cv2()
            if screen is not None:
                scan_data = self._scan_target_frame_with_fallback(
                    screen, target_frame_roi, check_ready=True
                )
                last_scan_data = scan_data
                if scan_data.get("blue_box") is not None:
                    target_frame_roi = scan_data["blue_box"]
                if scan_data.get("has_ready") and (scan_data.get("luu_coords") is not None):
                    break

            if not entered_final_poll:
                mins_done = int((time.time() - start_wait_time) // 60)
                self.log("Wait", f"Da cho {mins_done}p - Chua thay khung nhan thuong, doi 1p quet lai...")

        if not self.auto_hunting_enabled:
            return "stopped"

        luu_coords = last_scan_data.get("luu_coords") if (last_scan_data and last_scan_data.get("has_ready")) else None
        if luu_coords is not None:
            cx, cy, bw, bh = luu_coords
            claim_delay = random.uniform(CLAIM_DELAY_MIN, CLAIM_DELAY_MAX)
            self.log("Reward", f"Thay o nhan thuong, cho ngau nhien {claim_delay:.1f}s truoc khi bam...")

            if not self._interruptible_sleep(claim_delay):
                return "stopped"

            rx, ry = self.human_like_tap(cx, cy, bw, bh, pre_delay=0.0)
            self.log("Reward", f"Da bam ngau nhien trong khung tai ({rx}, {ry}) [tam=({cx}, {cy})]")
            self._interruptible_sleep(3.0)
            self.log("Reward", "Hoan tat nhan xu")
            if restart_after:
                self.force_stop_shopee()
                self._interruptible_sleep(1.5)
                self.launch_shopee_app()
                self._interruptible_sleep(3.5)
            return "claimed"
        else:
            self.log("warn", "Khong thay o nhan thuong sau khi cho du thoi gian")
            if restart_after:
                self.force_stop_shopee()
                self._interruptible_sleep(1.5)
                self.launch_shopee_app()
                self._interruptible_sleep(3.5)
            return "timeout"

    def format_age_seconds(self, seconds):
        seconds = max(0, int(seconds))
        if seconds < 60:
            return f"{seconds}s"
        elif seconds < 3600:
            return f"{seconds // 60}p"
        else:
            return f"{seconds // 3600}h"

    def do_start(self, args):
        if self.auto_hunting_enabled:
            mode_info = f" ({self.auto_mode})" if self.auto_mode else ""
            print(f"{COLOR_YELLOW}[!] Auto da bat{mode_info}. Go 'stop' truoc neu muon doi che do.{COLOR_RESET}")
            return

        if not self.check_adb_device():
            print(f"{COLOR_RED}[-] ADB chua ket noi{COLOR_RESET}")
            return

        self.auto_hunting_enabled = True
        self.auto_mode = "tele"
        self.log("Auto", "BAT (che do Telegram)")
        self.auto_thread = threading.Thread(target=self.auto_hunter_worker, daemon=True)
        self.auto_thread.start()

    def do_live_tab(self, args):
        if self.auto_hunting_enabled:
            mode_info = f" ({self.auto_mode})" if self.auto_mode else ""
            print(f"{COLOR_YELLOW}[!] Auto da bat{mode_info}. Go 'stop' truoc neu muon doi che do.{COLOR_RESET}")
            return

        if not self.check_adb_device():
            print(f"{COLOR_RED}[-] ADB chua ket noi{COLOR_RESET}")
            return

        self.auto_hunting_enabled = True
        self.auto_mode = "live-tab"
        self.log("Auto", "BAT (che do live-tab - luot tab Live vet xu)")
        self.auto_thread = threading.Thread(target=self.live_tab_worker, daemon=True)
        self.auto_thread.start()

    def do_stop(self, args):
        if not self.auto_hunting_enabled:
            print(f"{COLOR_YELLOW}[!] Auto da tat{COLOR_RESET}")
            return

        prev_mode = self.auto_mode
        self.auto_hunting_enabled = False
        self.auto_mode = None
        mode_info = f" ({prev_mode})" if prev_mode else ""
        self.log("Auto", f"TAT{mode_info}")

    def do_status(self, args):
        self.check_adb_device()
        devices = self.get_connected_devices()
        dev_count = len(devices)
        if not self.device_connected or not self.device_id:
            adb_str = "Chua ket noi"
        else:
            model_info = f" ({self.device_model})" if getattr(self, "device_model", "") else ""
            if dev_count > 1:
                adb_str = f"{self.device_id}{model_info} [{dev_count} thiet bi]"
            else:
                adb_str = f"{self.device_id}{model_info}"

        tele_str = f"{self.phone_number} ({self.user_name})" if self.user_authorized else "Chua dang nhap"
        auto_str = f"ON ({self.auto_mode or 'tele'})" if self.auto_hunting_enabled else "OFF"

        print(f"ADB      : {adb_str}")
        print(f"Telegram : {tele_str}")
        print(f"Auto     : {auto_str}")
        print(f"Queue    : {len(self.latest_messages)} tin")
        print(f"Opened   : {len(self.opened_urls)} link")

    def do_latest(self, args):
        if not self.latest_messages:
            print("Chua co tin")
            return

        now = datetime.now(timezone.utc)
        for idx, msg in enumerate(self.latest_messages[:7]):
            d = msg.get("date")
            if d and d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            age = self.format_age_seconds((now - d).total_seconds()) if d else "N/A"
            coins = msg.get("coins", 0)
            slots = msg.get("slots", 0)
            views = msg.get("views", 0)
            eligible, cpm, est_mins, _ = self.score_candidate_message(msg, now=now)
            url = msg.get("url")
            opened = "[X]" if url in self.opened_urls else ("[+]" if eligible else "[-]")
            print(f"[{idx+1}] {coins} xu | {slots} slot | {views} view | ~{cpm:.1f} xu/p | {age} | {opened} {url}")

    def do_open(self, args):
        if not args:
            print(f"{COLOR_RED}[!] Cu phap: open <url>{COLOR_RESET}")
            return

        url = args[0].strip()
        if self.open_url_via_adb(url):
            self.opened_urls.add(url)
            print(f"{COLOR_GREEN}[+] OK{COLOR_RESET}")
        else:
            print(f"{COLOR_RED}[-] Loi{COLOR_RESET}")

    def do_otp(self, args):
        phone = args[0].strip() if args else self.phone_number
        if not phone:
            print(f"{COLOR_RED}[!] Cu phap: otp <sdt>{COLOR_RESET}")
            return

        phone = phone.replace(" ", "")
        if phone.startswith("0"):
            phone = "+84" + phone[1:]
        elif not phone.startswith("+"):
            phone = "+" + phone

        self.save_user_config(phone)
        print(f"[*] Gui OTP: {phone}")

        async def _req():
            try:
                self.client = TelegramClient(SESSION_NAME, API_ID, API_HASH, loop=self.loop)
                await self.client.connect()
                if not await self.client.is_user_authorized():
                    res = await self.client.send_code_request(phone)
                    self.phone_code_hash = res.phone_code_hash
                    self.log("Tele", f"OTP da gui. Nhap: verify <ma>")
                else:
                    me = await self.client.get_me()
                    self.user_authorized = True
                    self.user_name = me.first_name or "User"
                    self.set_cmd_prompt(f"{self.user_name}@shopee> ")
                    self.log("Tele", f"Dang nhap: {self.user_name}")
                    await self._start_listening_async()
            except Exception as e:
                self.log("error", f"OTP: {e}")

        asyncio.run_coroutine_threadsafe(_req(), self.loop)

    def do_verify(self, args):
        if not args:
            print(f"{COLOR_RED}[!] Cu phap: verify <ma>{COLOR_RESET}")
            return

        code = args[0].strip()
        print(f"[*] Xac thuc: {code}")

        async def _sub():
            try:
                await self.client.sign_in(
                    phone=self.phone_number,
                    code=code,
                    phone_code_hash=self.phone_code_hash,
                )
                me = await self.client.get_me()
                self.user_authorized = True
                self.user_name = me.first_name or "User"
                self.set_cmd_prompt(f"{self.user_name}@shopee> ")
                self.log("Tele", f"Dang nhap thanh cong: {self.user_name}")
                await self._start_listening_async()
            except Exception as e:
                self.log("error", f"Verify: {e}")

        asyncio.run_coroutine_threadsafe(_sub(), self.loop)

    def do_logout(self, args):
        if os.path.exists(f"{SESSION_NAME}.session"):
            try:
                os.remove(f"{SESSION_NAME}.session")
            except Exception:
                pass
        self.user_authorized = False
        self.user_name = "N/A"
        self.set_cmd_prompt("shopee> ")
        print(f"{COLOR_YELLOW}[+] Da dang xuat{COLOR_RESET}")

    def do_device(self, args):
        devices = self.get_connected_devices()
        if not devices:
            print(f"{COLOR_RED}[-] Khong co thiet bi ADB nao dang ket noi.{COLOR_RESET}")
            self.device_id = None
            self.device_connected = False
            self.device_model = ""
            return

        if not args:
            print(f"{COLOR_CYAN}--- DANH SACH THIET BI ADB ({len(devices)}) ---{COLOR_RESET}")
            for idx, d in enumerate(devices, 1):
                serial = d["serial"]
                model = d["model"]
                is_selected = (serial == self.device_id)
                tag = f" {COLOR_GREEN}[DANG CHON]{COLOR_RESET}" if is_selected else ""
                print(f"  [{idx}] {serial} ({model}){tag}")
            print(f"\n{COLOR_YELLOW}* Cu phap chon: device <so_thu_tu> hoac device <serial>{COLOR_RESET}")
            return

        target = args[0].strip()
        selected = None

        if target.isdigit():
            idx = int(target)
            if 1 <= idx <= len(devices):
                selected = devices[idx - 1]
            else:
                print(f"{COLOR_RED}[!] So thu tu {idx} khong hop le (1 -> {len(devices)}).{COLOR_RESET}")
                return
        else:
            for d in devices:
                if d["serial"].lower() == target.lower():
                    selected = d
                    break

        if selected:
            self.device_id = selected["serial"]
            self.device_model = selected["model"]
            self.device_connected = True
            self.save_user_config(device_id=self.device_id)
            print(f"{COLOR_GREEN}[+] Da chon thiet bi: {self.device_id} ({self.device_model}){COLOR_RESET}")
            self.log("ADB", f"Chon thiet bi: {self.device_id} ({self.device_model})")
        else:
            print(f"{COLOR_RED}[!] Khong tim thay thiet bi '{target}'. Go 'device' de xem danh sach.{COLOR_RESET}")

    def do_clear(self, args):
        self.clear_screen()
        self.draw_header()

    def do_help(self, args):
        for name in sorted(self.commands.keys()):
            if name in ["cls", "exit"]:
                continue
            syntax = self.cmd_syntax.get(name, name)
            help_desc = self.cmd_help.get(name, "")
            print(f"  {syntax:14s} : {help_desc}")

    def draw_header(self):
        self.check_adb_device()
        devices = self.get_connected_devices()
        dev_count = len(devices)
        if not self.device_connected or not self.device_id:
            adb_str = "Chua ket noi"
        else:
            model_info = f" ({self.device_model})" if getattr(self, "device_model", "") else ""
            if dev_count > 1:
                adb_str = f"{self.device_id}{model_info} [{dev_count} devices]"
            else:
                adb_str = f"{self.device_id}{model_info}"

        tele_str = f"{self.user_name} ({self.phone_number})" if self.user_authorized else "Chua dang nhap"
        auto_str = f"ON ({self.auto_mode or 'tele'})" if self.auto_hunting_enabled else "OFF"

        print(f"[ADB: {adb_str} | Tele: {tele_str} | Auto: {auto_str}]")
        print("-" * 65)


if __name__ == "__main__":
    app = ShopeeCoinHunterCLI()
    app.draw_header()
    app.run()
