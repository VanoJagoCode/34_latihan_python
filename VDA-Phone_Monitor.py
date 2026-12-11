import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import ttk
    HAS_TK = True
except Exception:
    HAS_TK = False


class PhoneMonitorEngine:
    MEDIA_EXTS = {
        ".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".bmp",
        ".mp4", ".mkv", ".avi", ".mov", ".3gp", ".mp3", ".m4a", ".wav", ".ogg",
    }

    def __init__(self, refresh_interval: int = 2, log_file: str = "riwayat_monitor.txt"):
        self.refresh_interval = refresh_interval
        self.log_file = log_file
        self.start_time = time.time()
        self.device_spec = self._detect_device_spec()
        self._storage_root = self._find_storage_root()
        self._last_breakdown_time = 0.0
        self._cached_breakdown = None

    def _find_storage_root(self):
        for path in ("/storage/emulated/0", "/sdcard"):
            if path and os.path.isdir(path):
                try:
                    os.listdir(path)
                    return path
                except Exception:
                    continue
        return None

    def _read_file(self, path: str):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                val = f.read().strip()
                return val if val != "" else None
        except Exception:
            return None

    def _run_cmd(self, cmd: list, timeout: float = 1.5):
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if res.returncode == 0 and res.stdout:
                return res.stdout.strip()
        except Exception:
            pass
        return None

    def _getprop(self, prop: str):
        return self._run_cmd(["getprop", prop], timeout=1.5)

    def _detect_bit_mode(self, arch: str) -> str:
        bits_str, _ = platform.architecture()
        if "64" in bits_str or any(k in (arch or "").lower() for k in ("64", "aarch64", "x86_64")):
            return "64-bit"
        if "32" in bits_str or any(k in (arch or "").lower() for k in ("arm", "i386", "i686")):
            return "32-bit"
        return bits_str or "Unknown"

    def _detect_resolution(self):
        wm_out = self._run_cmd(["wm", "size"], timeout=1.5)
        if wm_out:
            matches = re.findall(r"(\d+\s*x\s*\d+)", wm_out)
            if matches:
                return matches[-1].replace(" ", "")
        return None

    def _detect_device_spec(self) -> dict:
        brand = platform.system()
        model = platform.node() or "Unknown"
        os_info = f"{platform.system()} {platform.release()}"
        hardware = platform.processor() or "Unknown"
        arch = platform.machine() or "Unknown"
        kernel = platform.release() or "Unknown"
        cores = os.cpu_count() or 0

        prop_mfr = self._getprop("ro.product.manufacturer") or self._getprop("ro.product.brand")
        prop_model = self._getprop("ro.product.model")
        prop_rel = self._getprop("ro.build.version.release")
        prop_sdk = self._getprop("ro.build.version.sdk")
        prop_hw = (
            self._getprop("ro.hardware")
            or self._getprop("ro.board.platform")
            or self._getprop("ro.soc.model")
        )
        prop_abi = self._getprop("ro.product.cpu.abi")
        prop_kver = self._getprop("ro.kernel.version")

        if prop_mfr:
            brand = prop_mfr.capitalize()
        if prop_model:
            model = prop_model
        if prop_rel or prop_sdk:
            os_info = f"Android {prop_rel or '?'} (API {prop_sdk or '?'})"
        if prop_hw:
            hardware = prop_hw
        if prop_abi:
            arch = prop_abi
        if prop_kver:
            kernel = f"{kernel} ({prop_kver})"

        spec = {
            "brand": brand,
            "model": model,
            "os_info": os_info,
            "hardware": hardware,
            "arch": arch,
            "bit_mode": self._detect_bit_mode(arch),
            "kernel": kernel[:32],
            "cores": cores,
        }
        res = self._detect_resolution()
        if res:
            spec["resolution"] = res
        return spec

    def _get_memory_info(self):
        meminfo = self._read_file("/proc/meminfo")
        if not meminfo:
            return None, None, None, None

        values_kb = {}
        for line in meminfo.splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                key = parts[0].strip()
                num_str = "".join(ch for ch in parts[1] if ch.isdigit())
                if num_str:
                    values_kb[key] = float(num_str)

        total_kb = values_kb.get("MemTotal")
        avail_kb = values_kb.get("MemAvailable", values_kb.get("MemFree"))
        ram_free_mb = (avail_kb / 1024.0) if (total_kb and avail_kb is not None) else None
        ram_total_mb = (total_kb / 1024.0) if total_kb else None

        swap_total_kb = values_kb.get("SwapTotal")
        swap_free_kb = values_kb.get("SwapFree")
        swap_free_mb = (swap_free_kb / 1024.0) if (swap_total_kb and swap_free_kb is not None) else None
        swap_total_mb = (swap_total_kb / 1024.0) if swap_total_kb else None

        return ram_free_mb, ram_total_mb, swap_free_mb, swap_total_mb

    def _dir_size_bytes(self, root_path: str, only_media: bool = False, max_entries: int = 8000) -> int:
        if not root_path or not os.path.isdir(root_path):
            return 0
        total = 0
        scanned = 0
        try:
            for dirpath, _, filenames in os.walk(root_path):
                for fn in filenames:
                    scanned += 1
                    if scanned > max_entries:
                        return total
                    if only_media:
                        ext = os.path.splitext(fn)[1].lower()
                        if ext not in self.MEDIA_EXTS:
                            continue
                    fp = os.path.join(dirpath, fn)
                    try:
                        total += os.path.getsize(fp)
                    except OSError:
                        pass
        except Exception:
            pass
        return total

    def _get_storage_breakdown_gb(self, used_gb):
        now = time.time()
        # Refresh breakdown tiap 15 detik agar ringan dan tetap responsif
        if self._cached_breakdown is not None and (now - self._last_breakdown_time) < 15.0:
            return self._cached_breakdown

        root = self._storage_root
        if not root:
            return None

        gb = 1024 ** 3
        photo_bytes = 0
        for sub in ("DCIM", "Pictures", "Movies", "Music"):
            sub_p = os.path.join(root, sub)
            photo_bytes += self._dir_size_bytes(sub_p, only_media=True, max_entries=5000)
        dl_p = os.path.join(root, "Download")
        photo_bytes += self._dir_size_bytes(dl_p, only_media=True, max_entries=2500)

        game_bytes = 0
        for g_sub in (os.path.join(root, "Android", "obb"), os.path.join(root, "Android", "data")):
            game_bytes += self._dir_size_bytes(g_sub, only_media=False, max_entries=5000)

        photo_gb = photo_bytes / gb
        game_gb = game_bytes / gb

        other_gb = None
        if isinstance(used_gb, (int, float)):
            accounted = photo_gb + game_gb
            other_gb = max(0.0, used_gb - accounted)

        result = {
            "photos_gb": photo_gb,
            "games_gb": game_gb,
            "other_gb": other_gb,
        }
        self._cached_breakdown = result
        self._last_breakdown_time = now
        return result

    def _get_storage_gb(self):
        candidates = ["/storage/emulated/0", "/sdcard", os.path.expanduser("~"), "/"]
        for path in candidates:
            if path and os.path.exists(path):
                try:
                    usage = shutil.disk_usage(path)
                    gb = 1024 ** 3
                    free_gb = usage.free / gb
                    total_gb = usage.total / gb
                    used_gb = max(0.0, total_gb - free_gb)
                    breakdown = self._get_storage_breakdown_gb(used_gb)
                    return free_gb, total_gb, breakdown
                except Exception:
                    continue
        return None, None, None

    def _get_cpu_speed(self):
        detected_cores = os.cpu_count() or 0
        cpu_base = "/sys/devices/system/cpu"
        core_entries = []

        if os.path.isdir(cpu_base):
            try:
                entries = [
                    e for e in os.listdir(cpu_base)
                    if e.startswith("cpu") and e[3:].isdigit()
                ]
                entries.sort(key=lambda x: int(x[3:]))
                core_entries = entries
            except Exception:
                core_entries = []

        total_slots = max(detected_cores, len(core_entries))
        per_core_mhz = [None] * total_slots
        active_freqs = []

        for entry in core_entries:
            idx = int(entry[3:])
            if idx >= total_slots:
                continue
            cur_path = os.path.join(cpu_base, entry, "cpufreq", "scaling_cur_freq")
            raw = self._read_file(cur_path)
            if raw and raw.isdigit():
                khz = int(raw)
                if khz > 0:
                    mhz = khz / 1000.0
                    per_core_mhz[idx] = mhz
                    active_freqs.append(mhz)

        avg_mhz = (sum(active_freqs) / len(active_freqs)) if active_freqs else None
        return avg_mhz, total_slots, per_core_mhz

    def write_log(self, stats: dict):
        try:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ram_str = (
                f"{stats['ram_free_mb']:.0f}/{stats['ram_total_mb']:.0f}MB"
                if isinstance(stats.get("ram_free_mb"), (int, float))
                else "-"
            )
            st_str = (
                f"{stats['storage_free_gb']:.2f}/{stats['storage_total_gb']:.2f}GB"
                if isinstance(stats.get("storage_free_gb"), (int, float))
                else "-"
            )
            per_core = stats.get("per_core_mhz") or []
            cores_str = ",".join(
                f"C{i}:{f:.0f}M" if isinstance(f, (int, float)) else f"C{i}:OFF"
                for i, f in enumerate(per_core)
            )
            line = f"[{now}] RAM={ram_str} | Storage={st_str} | Cores=[{cores_str}]\n"
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def collect_stats(self) -> dict:
        ram_free_mb, ram_total_mb, swap_free_mb, swap_total_mb = self._get_memory_info()
        st_free_gb, st_total_gb, st_breakdown = self._get_storage_gb()
        cpu_mhz, cpu_cores, per_core_mhz = self._get_cpu_speed()

        return {
            "ram_free_mb": ram_free_mb,
            "ram_total_mb": ram_total_mb,
            "swap_free_mb": swap_free_mb,
            "swap_total_mb": swap_total_mb,
            "storage_free_gb": st_free_gb,
            "storage_total_gb": st_total_gb,
            "storage_breakdown": st_breakdown,
            "cpu_mhz": cpu_mhz,
            "cpu_cores": cpu_cores,
            "per_core_mhz": per_core_mhz,
            "session_sec": time.time() - self.start_time,
        }


class CpuZGuiApp:
    BG_DARK = "#12161F"
    BG_CARD = "#1B2230"
    BG_ROW = "#222B3C"
    ACCENT = "#00B4D8"
    ACCENT_ALT = "#00E5A8"
    TEXT_MAIN = "#F1F5F9"
    TEXT_MUTED = "#94A3B8"

    def __init__(self, engine: PhoneMonitorEngine):
        self.engine = engine
        self.root = tk.Tk()
        self.root.title("VDA Phone Monitor")
        self.root.configure(bg=self.BG_DARK)
        self.root.geometry("420x740")
        self.root.bind_all("<KeyPress-x>", lambda e: self.exit_app())
        self.root.bind_all("<KeyPress-X>", lambda e: self.exit_app())

        self._build_header()
        self._build_tabs()
        self._build_footer()
        self._update_loop()

    def _build_header(self):
        hdr = tk.Frame(self.root, bg="#0B0E14", padx=14, pady=12)
        hdr.pack(fill="x")

        tk.Label(
            hdr,
            text="VDA Phone Monitor",
            font=("Sans", 15, "bold"),
            fg=self.ACCENT_ALT,
            bg="#0B0E14",
        ).pack(anchor="w")

        model_str = f"{self.engine.device_spec.get('brand', '')} {self.engine.device_spec.get('model', '')}".strip()
        tk.Label(
            hdr,
            text=model_str,
            font=("Sans", 10),
            fg=self.TEXT_MUTED,
            bg="#0B0E14",
        ).pack(anchor="w")

    def _style_notebook(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("CPUZ.TNotebook", background=self.BG_DARK, borderwidth=0)
        style.configure(
            "CPUZ.TNotebook.Tab",
            background=self.BG_CARD,
            foreground=self.TEXT_MUTED,
            padding=[10, 6],
            font=("Sans", 9, "bold"),
        )
        style.map(
            "CPUZ.TNotebook.Tab",
            background=[("selected", self.ACCENT)],
            foreground=[("selected", "#071018")],
        )

    def _add_kv_row(self, parent, label: str, value: str, row_idx: int):
        bg = self.BG_ROW if row_idx % 2 == 0 else self.BG_CARD
        row = tk.Frame(parent, bg=bg, padx=10, pady=7)
        row.pack(fill="x", pady=1)

        tk.Label(
            row,
            text=label,
            font=("Sans", 9, "bold"),
            fg=self.TEXT_MUTED,
            bg=bg,
            width=15,
            anchor="w",
        ).pack(side="left")

        tk.Label(
            row,
            text=value,
            font=("Monospace", 9, "bold"),
            fg=self.TEXT_MAIN,
            bg=bg,
            anchor="e",
        ).pack(side="right", fill="x", expand=True)

    def _build_tabs(self):
        self._style_notebook()
        self.nb = ttk.Notebook(self.root, style="CPUZ.TNotebook")
        self.nb.pack(fill="both", expand=True, padx=10, pady=8)

        self.tab_soc = tk.Frame(self.nb, bg=self.BG_DARK, padx=4, pady=6)
        self.tab_mem = tk.Frame(self.nb, bg=self.BG_DARK, padx=4, pady=6)
        self.tab_sys = tk.Frame(self.nb, bg=self.BG_DARK, padx=4, pady=6)

        self.nb.add(self.tab_soc, text="SoC / CPU")
        self.nb.add(self.tab_mem, text="RAM & Storage")
        self.nb.add(self.tab_sys, text="System")

    def _build_footer(self):
        ftr = tk.Frame(self.root, bg="#0B0E14", padx=12, pady=8)
        ftr.pack(fill="x", side="bottom")

        self.lbl_session = tk.Label(
            ftr,
            text="Sesi: 00m 00d",
            font=("Monospace", 9),
            fg=self.TEXT_MUTED,
            bg="#0B0E14",
        )
        self.lbl_session.pack(side="left")

        tk.Button(
            ftr,
            text="Exit (X)",
            command=self.exit_app,
            bg="#DC2626",
            fg="#FFFFFF",
            activebackground="#B91C1C",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Sans", 9, "bold"),
            padx=12,
            pady=4,
        ).pack(side="right")

    def _clear_frame(self, frame):
        for w in frame.winfo_children():
            w.destroy()

    def _render_soc_tab(self, spec: dict, stats: dict):
        self._clear_frame(self.tab_soc)

        card_spec = tk.LabelFrame(
            self.tab_soc,
            text=" PROCESSOR SPEC ",
            font=("Sans", 9, "bold"),
            fg=self.ACCENT,
            bg=self.BG_CARD,
            bd=1,
            relief="solid",
            padx=8,
            pady=8,
        )
        card_spec.pack(fill="x", pady=(0, 8))

        rows = [
            ("Chipset", spec.get("hardware", "-")),
            ("Architecture", f"{spec.get('arch', '-')} ({spec.get('bit_mode', '-')})"),
            ("Cores", f"{stats.get('cpu_cores') or spec.get('cores', '-')} Cores"),
        ]
        for i, (k, v) in enumerate(rows):
            self._add_kv_row(card_spec, k, str(v), i)

        card_clk = tk.LabelFrame(
            self.tab_soc,
            text=" REAL-TIME CLOCKS ",
            font=("Sans", 9, "bold"),
            fg=self.ACCENT_ALT,
            bg=self.BG_CARD,
            bd=1,
            relief="solid",
            padx=8,
            pady=8,
        )
        card_clk.pack(fill="both", expand=True)

        avg_mhz = stats.get("cpu_mhz")
        avg_str = f"{avg_mhz:.0f} MHz ({avg_mhz/1000:.2f} GHz)" if isinstance(avg_mhz, (int, float)) else "-"
        self._add_kv_row(card_clk, "Average", avg_str, 0)

        per_core = stats.get("per_core_mhz") or []
        grid = tk.Frame(card_clk, bg=self.BG_CARD, pady=6)
        grid.pack(fill="both", expand=True)

        for idx, mhz in enumerate(per_core):
            r = idx // 2
            c = idx % 2
            if isinstance(mhz, (int, float)) and mhz > 0:
                val_txt = f"{mhz/1000:.2f} GHz" if mhz >= 1000 else f"{mhz:.0f} MHz"
                fg_c = self.ACCENT_ALT
            else:
                val_txt = "OFF"
                fg_c = self.TEXT_MUTED

            box = tk.Frame(grid, bg=self.BG_ROW, padx=8, pady=6, highlightbackground="#334155", highlightthickness=1)
            box.grid(row=r, column=c, padx=4, pady=4, sticky="nsew")
            grid.columnconfigure(c, weight=1)

            tk.Label(box, text=f"Core #{idx}", font=("Sans", 8, "bold"), fg=self.TEXT_MUTED, bg=self.BG_ROW).pack(anchor="w")
            tk.Label(box, text=val_txt, font=("Monospace", 10, "bold"), fg=fg_c, bg=self.BG_ROW).pack(anchor="w")

    def _render_mem_tab(self, stats: dict):
        self._clear_frame(self.tab_mem)

        card_ram = tk.LabelFrame(
            self.tab_mem,
            text=" RAM & SWAP ",
            font=("Sans", 9, "bold"),
            fg=self.ACCENT,
            bg=self.BG_CARD,
            bd=1,
            relief="solid",
            padx=8,
            pady=8,
        )
        card_ram.pack(fill="x", pady=(0, 8))

        r_free = stats.get("ram_free_mb")
        r_tot = stats.get("ram_total_mb")
        if isinstance(r_free, (int, float)) and isinstance(r_tot, (int, float)) and r_tot > 0:
            r_used = r_tot - r_free
            r_pct = (r_used / r_tot) * 100.0
            self._add_kv_row(card_ram, "Total RAM", f"{r_tot:.0f} MB", 0)
            self._add_kv_row(card_ram, "Used RAM", f"{r_used:.0f} MB ({r_pct:.0f}%)", 1)
            self._add_kv_row(card_ram, "Free RAM", f"{r_free:.0f} MB", 2)

        s_free = stats.get("swap_free_mb")
        s_tot = stats.get("swap_total_mb")
        if isinstance(s_free, (int, float)) and isinstance(s_tot, (int, float)) and s_tot > 0:
            s_used = s_tot - s_free
            self._add_kv_row(card_ram, "Swap Total", f"{s_tot:.0f} MB", 3)
            self._add_kv_row(card_ram, "Swap Free", f"{s_free:.0f} MB (Used {s_used:.0f} MB)", 4)

        card_st = tk.LabelFrame(
            self.tab_mem,
            text=" STORAGE & RINCIAN PENGGUNAAN ",
            font=("Sans", 9, "bold"),
            fg=self.ACCENT_ALT,
            bg=self.BG_CARD,
            bd=1,
            relief="solid",
            padx=8,
            pady=8,
        )
        card_st.pack(fill="x")

        st_free = stats.get("storage_free_gb")
        st_tot = stats.get("storage_total_gb")
        row_i = 0
        if isinstance(st_free, (int, float)) and isinstance(st_tot, (int, float)) and st_tot > 0:
            st_used = st_tot - st_free
            st_pct = (st_used / st_tot) * 100.0
            self._add_kv_row(card_st, "Total Space", f"{st_tot:.2f} GB", row_i); row_i += 1
            self._add_kv_row(card_st, "Used Space", f"{st_used:.2f} GB ({st_pct:.0f}%)", row_i); row_i += 1
            self._add_kv_row(card_st, "Free Space", f"{st_free:.2f} GB", row_i); row_i += 1

        bd = stats.get("storage_breakdown")
        if isinstance(bd, dict):
            p_gb = bd.get("photos_gb")
            g_gb = bd.get("games_gb")
            o_gb = bd.get("other_gb")
            if isinstance(p_gb, (int, float)):
                self._add_kv_row(card_st, "Foto & Media", f"{p_gb:.2f} GB", row_i); row_i += 1
            if isinstance(g_gb, (int, float)) and g_gb > 0:
                self._add_kv_row(card_st, "Game & Data", f"{g_gb:.2f} GB", row_i); row_i += 1
            if isinstance(o_gb, (int, float)):
                self._add_kv_row(card_st, "Sistem & Lainnya", f"{o_gb:.2f} GB", row_i); row_i += 1

    def _render_sys_tab(self, spec: dict):
        self._clear_frame(self.tab_sys)

        card_sys = tk.LabelFrame(
            self.tab_sys,
            text=" DEVICE & OS INFO ",
            font=("Sans", 9, "bold"),
            fg=self.ACCENT,
            bg=self.BG_CARD,
            bd=1,
            relief="solid",
            padx=8,
            pady=8,
        )
        card_sys.pack(fill="x")

        items = [
            ("Brand", spec.get("brand", "-")),
            ("Model", spec.get("model", "-")),
            ("OS / API", spec.get("os_info", "-")),
            ("Kernel", spec.get("kernel", "-")),
        ]
        if spec.get("resolution"):
            items.append(("Resolution", spec["resolution"]))

        for i, (k, v) in enumerate(items):
            self._add_kv_row(card_sys, k, str(v), i)

    def _update_loop(self):
        stats = self.engine.collect_stats()
        self.engine.write_log(stats)

        self._render_soc_tab(self.engine.device_spec, stats)
        self._render_mem_tab(stats)
        self._render_sys_tab(self.engine.device_spec)

        elapsed = int(stats.get("session_sec", 0))
        mins, secs = divmod(elapsed, 60)
        self.lbl_session.config(text=f"Sesi: {mins:02d}m {secs:02d}d")

        self.root.after(self.engine.refresh_interval * 1000, self._update_loop)

    def exit_app(self):
        self.root.destroy()

    def run(self):
        self.root.mainloop()


class CpuZCardConsoleApp:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    DIM = "\033[2m"

    def __init__(self, engine: PhoneMonitorEngine):
        self.engine = engine
        self.stop_event = threading.Event()

    def _watch_exit_key(self):
        try:
            if sys.stdin is None or not sys.stdin.readable():
                return
            while not self.stop_event.is_set():
                line = sys.stdin.readline()
                if not line:
                    break
                if line.strip().lower() == "x":
                    self.stop_event.set()
                    break
        except Exception:
            pass

    def _render_card(self, spec: dict, stats: dict):
        print("\033[H\033[2J", end="", flush=True)
        model_str = f"{spec.get('brand', '')} {spec.get('model', '')}".strip()
        print(f"{self.CYAN}================ VDA Phone Monitor ================{self.RESET}")
        print(f"{self.BOLD} [ DEVICE ]{self.RESET} {model_str} | {spec.get('os_info', '-')}")
        print(f" Chipset : {spec.get('hardware', '-')} | {spec.get('arch', '-')} ({spec.get('bit_mode', '-')})")
        print(f" Kernel  : {spec.get('kernel', '-')}")
        if spec.get("resolution"):
            print(f" Layar   : {spec['resolution']}")

        print(f"{self.CYAN}-------------------------------------------------{self.RESET}")
        print(f"{self.BOLD} [ MEMORY ]{self.RESET}")

        r_free, r_tot = stats.get("ram_free_mb"), stats.get("ram_total_mb")
        if isinstance(r_free, (int, float)) and isinstance(r_tot, (int, float)) and r_tot > 0:
            r_pct = ((r_tot - r_free) / r_tot) * 100.0
            print(f" RAM     : Free {r_free:.0f} MB / {r_tot:.0f} MB (Used {r_pct:.0f}%)")

        s_free, s_tot = stats.get("swap_free_mb"), stats.get("swap_total_mb")
        if isinstance(s_free, (int, float)) and isinstance(s_tot, (int, float)) and s_tot > 0:
            print(f" Swap    : Free {s_free:.0f} MB / {s_tot:.0f} MB")

        print(f"{self.CYAN}-------------------------------------------------{self.RESET}")
        print(f"{self.BOLD} [ STORAGE & RINCIAN PENGGUNAAN ]{self.RESET}")

        st_free, st_tot = stats.get("storage_free_gb"), stats.get("storage_total_gb")
        if isinstance(st_free, (int, float)) and isinstance(st_tot, (int, float)) and st_tot > 0:
            st_pct = ((st_tot - st_free) / st_tot) * 100.0
            print(f" Total   : Free {st_free:.2f} GB / {st_tot:.2f} GB (Used {st_pct:.0f}%)")

        bd = stats.get("storage_breakdown")
        if isinstance(bd, dict):
            p_gb = bd.get("photos_gb")
            g_gb = bd.get("games_gb")
            o_gb = bd.get("other_gb")
            if isinstance(p_gb, (int, float)):
                print(f" - Foto & Media   : {p_gb:.2f} GB")
            if isinstance(g_gb, (int, float)) and g_gb > 0:
                print(f" - Game & Data    : {g_gb:.2f} GB")
            if isinstance(o_gb, (int, float)):
                print(f" - Sistem & Lain  : {o_gb:.2f} GB")

        print(f"{self.CYAN}-------------------------------------------------{self.RESET}")
        avg_mhz = stats.get("cpu_mhz")
        cores = stats.get("cpu_cores")
        avg_txt = f"{avg_mhz:.0f} MHz ({avg_mhz/1000:.2f} GHz)" if isinstance(avg_mhz, (int, float)) else "-"
        print(f"{self.BOLD} [ CPU CLOCKS ({cores or 0} Cores) ]{self.RESET} Avg: {self.GREEN}{avg_txt}{self.RESET}")

        per_core = stats.get("per_core_mhz") or []
        for i in range(0, len(per_core), 2):
            m1 = per_core[i]
            t1 = f"C{i}: {m1/1000:.2f}G" if isinstance(m1, (int, float)) and m1 >= 1000 else (f"C{i}: {m1:.0f}M" if isinstance(m1, (int, float)) else f"C{i}: OFF")
            if i + 1 < len(per_core):
                m2 = per_core[i + 1]
                t2 = f"C{i+1}: {m2/1000:.2f}G" if isinstance(m2, (int, float)) and m2 >= 1000 else (f"C{i+1}: {m2:.0f}M" if isinstance(m2, (int, float)) else f"C{i+1}: OFF")
                print(f"  [{t1:<11}]   [{t2:<11}]")
            else:
                print(f"  [{t1:<11}]")

        elapsed = int(stats.get("session_sec", 0))
        mins, secs = divmod(elapsed, 60)
        print(f"{self.CYAN}================================================={self.RESET}")
        print(f"{self.DIM}Sesi {mins:02d}m {secs:02d}d | Ketik X + Enter untuk keluar{self.RESET}", flush=True)

    def run(self):
        threading.Thread(target=self._watch_exit_key, daemon=True).start()
        try:
            while not self.stop_event.is_set():
                stats = self.engine.collect_stats()
                self.engine.write_log(stats)
                self._render_card(self.engine.device_spec, stats)
                steps = max(1, int(self.engine.refresh_interval / 0.2))
                for _ in range(steps):
                    if self.stop_event.is_set():
                        break
                    time.sleep(0.2)
        except KeyboardInterrupt:
            self.stop_event.set()
        print(f"\nVDA Phone Monitor keluar (X).")


if __name__ == "__main__":
    engine = PhoneMonitorEngine(refresh_interval=2)
    if HAS_TK:
        try:
            CpuZGuiApp(engine).run()
        except Exception:
            CpuZCardConsoleApp(engine).run()
    else:
        CpuZCardConsoleApp(engine).run()
