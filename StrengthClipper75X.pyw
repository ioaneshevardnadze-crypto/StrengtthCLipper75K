"""StrengthClipper75X: GPU screen recorder with instant clips (Windows 10/11, FFmpeg 8.1+)."""
import ctypes, os, queue, shutil, socket, subprocess, sys, threading, time, winsound
from ctypes import wintypes
from pathlib import Path
import customtkinter as ctk
import pyaudiowpatch as pyaudio
from PIL import ImageGrab

NAME = "StrengthClipper75X"
APPDIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
RES = Path(getattr(sys, "_MEIPASS", APPDIR))
FFMPEG = str(APPDIR / "ffmpeg.exe") if (APPDIR / "ffmpeg.exe").exists() else "ffmpeg"
OUT = Path.home() / "Videos" / NAME
BUF = OUT / ".buffer"
NOWIN, SEG = 0x08000000, 2
ACCENT, BG, CARD, SOFT, RED = "#7c5cff", "#0d0f15", "#171a24", "#252a38", "#ff4d6a"
user32 = ctypes.windll.user32

def run(args, timeout=20):
    try:
        return subprocess.run([FFMPEG, "-hide_banner", *args], capture_output=True, text=True,
                              errors="ignore", creationflags=NOWIN, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, "", "timed out (no frames)")

def windows():
    found = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            t = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, t, n + 1)
            if t.value not in (NAME, "Program Manager", "Windows Input Experience"):
                found.append((t.value[:30], hwnd))
        return True
    user32.EnumWindows(proto(each), 0)
    return found

def pick_method(hwnd, w, h, fps):
    """Try capture methods from lightest to heaviest on this PC."""
    enc = "libx264"
    for e in ("h264_nvenc", "h264_amf", "h264_qsv"):
        if run(["-f", "lavfi", "-i", "color=s=640x360", "-frames:v", "1",
                "-c:v", e, "-f", "null", "-"]).returncode == 0:
            enc = e
            break
    src = (f"gfxcapture=hwnd={hwnd}:max_framerate={fps}" if hwnd
           else f"ddagrab=framerate={fps}")
    gpu = {"h264_qsv": f"{src},hwmap=derive_device=qsv,format=qsv,vpp_qsv=w={w}:h={h}:format=nv12",
           "h264_nvenc": src, "h264_amf": src}.get(enc)
    cpu = f"{src},hwdownload,format=bgra,scale={w}:{h}:flags=fast_bilinear,fps={fps},format=nv12"
    methods = [("GPU", gpu, enc), ("Mixed", cpu, enc), ("CPU", cpu, "libx264")]
    report, best = [], None
    for name, graph, codec in methods:
        if not graph:
            continue
        start = time.time()
        r = run(["-filter_complex", graph + "[v]", "-map", "[v]", "-frames:v", str(fps * 2),
                 "-c:v", codec, "-f", "null", "-"])
        took = time.time() - start
        report.append(f"{name} {codec}: code {r.returncode}, {took:.1f}s\n{r.stderr[-900:]}")
        if r.returncode == 0:
            if best is None or took < best[0]:
                best = (took, name, graph, codec)
            if took < 5.5:
                break
    (OUT / "report.txt").write_text("\n\n".join(report), encoding="utf-8")
    return best and best[1:]

class Feed:
    """One sound device sent to FFmpeg over localhost; silence is filled in."""
    def __init__(self, pa, dev):
        self.rate, self.ch = int(dev["defaultSampleRate"]), dev["maxInputChannels"]
        self.data, self.lock, self.alive = bytearray(), threading.Lock(), True
        self.server = socket.create_server(("127.0.0.1", 0))
        self.stream = pa.open(format=pyaudio.paInt16, channels=self.ch, rate=self.rate,
                              input=True, input_device_index=dev["index"],
                              stream_callback=self.grab)
        threading.Thread(target=self.send, daemon=True).start()

    def grab(self, data, *_):
        with self.lock:
            self.data += data
        return None, pyaudio.paContinue

    def args(self):
        return ["-f", "s16le", "-ar", str(self.rate), "-ac", str(self.ch),
                "-i", f"tcp://127.0.0.1:{self.server.getsockname()[1]}"]

    def send(self):
        try:
            conn, _ = self.server.accept()
            with self.lock:
                self.data.clear()
            start, sent, size = time.monotonic(), 0, 2 * self.ch
            lag, second = self.rate // 10 * size, self.rate * size
            while self.alive:
                time.sleep(0.02)
                due = int((time.monotonic() - start) * self.rate) * size - sent
                with self.lock:
                    chunk = bytes(self.data[:due])
                    del self.data[:len(chunk)]
                    if len(self.data) > second:
                        del self.data[:-second // 2]
                if due - len(chunk) > lag:  # nothing is playing
                    chunk += bytes(due - len(chunk) - lag)
                conn.sendall(chunk)
                sent += len(chunk)
        except OSError:
            pass

    def close(self):
        self.alive = False
        self.stream.close()
        self.server.close()

class App(ctk.CTk):
    def __init__(self):
        super().__init__(fg_color=BG)
        self.title(NAME)
        self.geometry("1100x650")
        self.after(100, lambda: self.state("zoomed"))
        if (RES / "icon.ico").exists():
            self.after(300, lambda: self.iconbitmap(str(RES / "icon.ico")))
        self.pa, self.q = pyaudio.PyAudio(), queue.Queue()
        self.proc, self.feeds, self.rec_from, self.busy = None, [], None, False
        self.hwnd, self.down = None, {}

        side = ctk.CTkFrame(self, width=260, fg_color=CARD, corner_radius=18)
        side.pack(side="left", fill="y", padx=12, pady=12)
        ctk.CTkLabel(side, text="S", width=54, height=54, corner_radius=16, fg_color=ACCENT,
                     font=("Segoe UI Black", 30)).pack(pady=(16, 4))
        ctk.CTkLabel(side, text=NAME, font=("Segoe UI Black", 18)).pack(padx=14)
        ctk.CTkLabel(side, text="CAPTURE SOURCE", text_color="#8b91a7").pack(pady=(14, 0))
        self.list = ctk.CTkScrollableFrame(side, width=230, fg_color="transparent")
        self.list.pack(fill="both", expand=True, padx=6)
        self.button(side, "⟳ Refresh", self.refresh).pack(fill="x", padx=14, pady=14)

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(side="left", fill="both", expand=True, padx=(0, 12), pady=12)
        bar = ctk.CTkFrame(main, fg_color="transparent")
        bar.pack(side="bottom", fill="x")
        self.start_btn = self.button(bar, "▶  Start clipping", self.toggle, ACCENT)
        self.rec_btn = self.button(bar, "●  Record  F9", self.record)
        for b in (self.start_btn, self.button(bar, "✂  Save clip  F8", self.clip),
                  self.rec_btn, self.button(bar, "📁  Videos", lambda: os.startfile(OUT))):
            b.pack(side="left", expand=True, fill="x", padx=4)

        card = ctk.CTkFrame(main, fg_color=CARD, corner_radius=18)
        card.pack(side="bottom", fill="x", pady=10)
        def choice(row, col, text, values, default):
            ctk.CTkLabel(card, text=text).grid(row=row, column=col, padx=(16, 8), pady=8, sticky="w")
            s = ctk.CTkSegmentedButton(card, values=values, selected_color=ACCENT)
            s.set(default)
            s.grid(row=row, column=col + 1, sticky="w")
            return s
        self.res = choice(0, 0, "Quality", ["720p", "900p", "1080p"], "720p")
        self.fps = choice(1, 0, "FPS", ["30", "60", "80", "100", "120"], "60")
        self.length = choice(0, 2, "Clip (sec)", ["15", "30", "60", "120"], "30")
        sw = ctk.CTkFrame(card, fg_color="transparent")
        sw.grid(row=1, column=2, columnspan=2, sticky="w", padx=16)
        self.game = ctk.CTkSwitch(sw, text="Game sound", progress_color=ACCENT)
        self.mic = ctk.CTkSwitch(sw, text="Microphone", progress_color=ACCENT)
        for s in (self.game, self.mic):
            s.select()
            s.pack(side="left", padx=(0, 18))

        self.status = ctk.CTkLabel(main, text="Ready", text_color="#8b91a7")
        self.status.pack(side="bottom")
        self.view = ctk.CTkLabel(main, text="", fg_color="#05060a", corner_radius=18)
        self.view.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.preview()
        self.keys()
        self.tick()

    def button(self, parent, text, command, color=SOFT):
        return ctk.CTkButton(parent, text=text, command=command, fg_color=color, height=44,
                             corner_radius=12, hover_color="#3d4460",
                             font=("Segoe UI Semibold", 14))

    def say(self, text):
        self.status.configure(text=text)

    def refresh(self):
        for child in self.list.winfo_children():
            child.destroy()
        for label, hwnd in [("🖥  Full screen", None), *windows()]:
            b = self.button(self.list, label, lambda h=hwnd: self.choose(h),
                            ACCENT if hwnd == self.hwnd else "transparent")
            b.configure(anchor="w", height=34)
            b.pack(fill="x", pady=2)

    def choose(self, hwnd):
        if self.proc or self.busy:
            self.say("Press Stop before changing the source")
            return
        self.hwnd = hwnd
        self.refresh()

    def preview(self):
        if self.state() != "iconic":
            if self.proc or self.busy:
                self.view.configure(image=None, text="●  Capturing\nPreview is off to save FPS")
            else:
                try:
                    img = ImageGrab.grab(window=self.hwnd) if self.hwnd else ImageGrab.grab()
                    img.thumbnail((max(self.view.winfo_width() - 30, 100),
                                   max(self.view.winfo_height() - 30, 100)))
                    self.view.configure(image=ctk.CTkImage(img, size=img.size), text="")
                except Exception as e:
                    self.view.configure(image=None, text=f"No preview: {e}")
        self.after(700, self.preview)

    def toggle(self, record=False):
        if self.proc:
            self.stop()
        elif not self.busy:
            self.busy = True
            self.say("Testing the best capture method for your PC...")
            h, fps = int(self.res.get()[:-1]), int(self.fps.get())
            hwnd = self.hwnd
            def work():
                try:
                    found = pick_method(hwnd, h * 16 // 9, h, fps)
                except OSError:
                    found = None
                self.q.put(lambda: self.launch(found, h, fps, record))
            threading.Thread(target=work, daemon=True).start()

    def launch(self, found, h, fps, record):
        self.busy = False
        if not found:
            self.say("Capture failed. Send me report.txt from the Videos folder.")
            return
        mode, graph, codec = found
        shutil.rmtree(BUF, ignore_errors=True)
        BUF.mkdir(parents=True, exist_ok=True)
        warn = ""
        for switch, get in ((self.game, self.pa.get_default_wasapi_loopback),
                            (self.mic, lambda: self.pa.get_device_info_by_index(
                                self.pa.get_host_api_info_by_type(
                                    pyaudio.paWASAPI)["defaultInputDevice"]))):
            if switch.get():
                try:
                    self.feeds.append(Feed(self.pa, get()))
                except Exception:
                    warn = f"  (no {switch.cget('text').lower()})"
        cmd = [FFMPEG, "-hide_banner", "-loglevel", "warning"]
        for feed in self.feeds:
            cmd += feed.args()
        graph += "[v]"
        if len(self.feeds) == 2:
            graph += ";[0:a][1:a]amix=inputs=2:normalize=0[a]"
        cmd += ["-filter_complex", graph, "-map", "[v]"]
        if self.feeds:
            cmd += ["-map", "[a]" if len(self.feeds) == 2 else "0:a",
                    "-c:a", "aac", "-b:a", "160k", "-ac", "2"]
        mbps = max(8, h * fps // 3500)
        cmd += ["-c:v", codec, "-b:v", f"{mbps}M", "-g", str(fps * SEG)]
        if codec in ("h264_qsv", "libx264"):
            cmd += ["-preset", "veryfast" if codec == "h264_qsv" else "ultrafast"]
        cmd += ["-f", "segment", "-segment_time", str(SEG), "-reset_timestamps", "1",
                str(BUF / "s%07d.ts")]
        with open(OUT / "ffmpeg.log", "w") as log:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log,
                                         creationflags=NOWIN)
        self.start_btn.configure(text="■  Stop", fg_color=RED)
        self.say(f"Capturing with {mode} mode ({codec}){warn}")
        winsound.MessageBeep()
        if record:
            self.record()

    def segments(self):
        return sorted(BUF.glob("s*.ts"))

    def save(self, files, kind):
        if not files:
            self.say("Nothing captured yet")
            return
        job = OUT / f".job{time.time_ns()}"
        job.mkdir()
        for f in files:
            os.link(f, job / f.name)
        dest = OUT / f"{kind}_{time.strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
        def work():
            (job / "list.txt").write_text("".join(f"file '{f.name}'\n" for f in files))
            r = run(["-y", "-f", "concat", "-safe", "0", "-i", str(job / "list.txt"),
                     "-c", "copy", str(dest)], timeout=None)
            if r.returncode == 0:
                shutil.rmtree(job, ignore_errors=True)
                self.q.put(lambda: (self.say(f"Saved {dest.name}"), winsound.MessageBeep()))
            else:
                (OUT / "save.log").write_text(r.stderr)
                self.q.put(lambda: self.say("Save failed. Send me save.log"))
        threading.Thread(target=work).start()

    def clip(self):
        if self.proc:
            count = -(-int(self.length.get()) // SEG) + 1
            self.save(self.segments()[-count:], "Clip")

    def record(self):
        if not self.proc:
            self.toggle(record=True)
        elif self.rec_from is None:
            files = self.segments()
            self.rec_from = files[-1].name if files else ""
            self.rec_btn.configure(text="■  Stop recording  F9", fg_color=RED)
            winsound.MessageBeep()
        else:
            self.finish_recording()

    def finish_recording(self):
        if self.rec_from is not None:
            self.save([f for f in self.segments() if f.name >= self.rec_from], "Recording")
            self.rec_from = None
            self.rec_btn.configure(text="●  Record  F9", fg_color=SOFT)

    def stop(self):
        proc, self.proc = self.proc, None
        try:
            proc.communicate(b"q", timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
        for feed in self.feeds:
            feed.close()
        self.feeds = []
        self.finish_recording()
        self.start_btn.configure(text="▶  Start clipping", fg_color=ACCENT)
        self.say("Stopped")

    def keys(self):
        for key, action in ((0x77, self.clip), (0x78, self.record)):  # F8, F9
            pressed = bool(user32.GetAsyncKeyState(key) & 0x8000)
            if pressed and not self.down.get(key):
                action()
            self.down[key] = pressed
        self.after(50, self.keys)

    def tick(self):
        while not self.q.empty():
            self.q.get()()
        if self.proc and self.proc.poll() is not None:
            self.stop()
            self.say("Capture stopped unexpectedly. Send me ffmpeg.log")
        elif self.proc:
            keep = int(self.length.get()) // SEG + 5
            for f in self.segments()[:-keep]:
                if self.rec_from is None or f.name < self.rec_from:
                    f.unlink(missing_ok=True)
        self.after(500, self.tick)

    def close(self):
        if self.proc:
            self.stop()
        self.destroy()

if __name__ == "__main__":
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    ctk.deactivate_automatic_dpi_awareness()
    ctk.set_appearance_mode("dark")
    OUT.mkdir(parents=True, exist_ok=True)
    App().mainloop()
