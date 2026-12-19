"""Jester Checker v1.2: watches the screen for the Jester (purple), Mari (white) and Rin (orange) arrival messages.

Double-click to open. It only reads the screen; it never clicks or types in the game.
"""

import ctypes
import difflib
import io
import json
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import uuid
import winsound

import mss
import pytesseract
from PIL import Image, ImageChops

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # real pixels on scaled displays
except Exception:
    pass

# As a packaged .exe, settings live beside the .exe and bundled files are unpacked to a temp folder.
FROZEN = getattr(sys, "frozen", False)
HERE = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))
BUNDLE = sys._MEIPASS if FROZEN else HERE
SETTINGS = os.path.join(HERE, "settings.json")
ICON = os.path.join(BUNDLE, "jester.ico")
CHECK_EVERY = 20  # default seconds between screen checks
REARM_AFTER = 60.0  # message must be gone this long (or 3 checks, if longer) to alert again

TESSERACT = os.path.join(BUNDLE, "tesseract", "tesseract.exe")
if os.path.exists(TESSERACT):
    os.environ["TESSDATA_PREFIX"] = os.path.join(BUNDLE, "tesseract", "tessdata")
else:
    TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
pytesseract.pytesseract.tesseract_cmd = TESSERACT


def purple_text(img):
    """Black-on-white image holding only the chat's purple (163, 82, 255) pixels."""
    r, g, b = img.convert("RGB").split()
    blue_over_green = ImageChops.subtract(b, g).point(lambda v: 255 if v > 80 else 0)
    red_over_green = ImageChops.subtract(r, g).point(lambda v: 255 if v > 35 else 0)
    blue_over_red = ImageChops.subtract(b, r).point(lambda v: 255 if v > 40 else 0)
    mask = ImageChops.darker(ImageChops.darker(blue_over_green, red_over_green), blue_over_red)
    return ImageChops.invert(mask)


def white_text(img):
    """Black-on-white image holding only the chat's near-white pixels."""
    r, g, b = img.convert("RGB").split()
    darkest = ImageChops.darker(ImageChops.darker(r, g), b)
    return darkest.point(lambda v: 0 if v > 190 else 255)


def orange_text(img):
    """Black-on-white image holding only the chat's orange (255, 136, 67) pixels."""
    r, g, b = img.convert("RGB").split()
    red_over_green = ImageChops.subtract(r, g).point(lambda v: 255 if v > 70 else 0)
    green_over_blue = ImageChops.subtract(g, b).point(lambda v: 255 if v > 35 else 0)
    bright = r.point(lambda v: 255 if v > 150 else 0)
    mask = ImageChops.darker(ImageChops.darker(red_over_green, green_over_blue), bright)
    return ImageChops.invert(mask)


# Each merchant: the chat line to look for, how to pick out its text colour, and what to post.
# Keep the message different from the phrase, or a visible Discord window would set it off.
MERCHANTS = {
    "Jester": {
        "phrase": "Jester has arrived",
        "mask": purple_text,
        "message": ("\U0001F0CF OHOHOHO!! I HAVE SPAWNED!! \U0001F3AA Your favorite Jester has arrived on the island! "
                    "Come, come, hurry hurry, before I vanish in a puff of confetti! HEE HEE HAA!! \U0001F389"),
    },
    "Mari": {
        "phrase": "Mari has arrived",
        "mask": white_text,
        "message": "Hmm.. Hello. I hope I have something... that catches your attention..",
    },
    "Rin": {
        "phrase": "Rin has arrived",
        "mask": orange_text,
        "message": "Hello, stranger. I have arrived",
    },
}


def read_text(img, mask=purple_text):
    """OCR only the part of the image with text of one colour. Empty string if none."""
    clean = mask(img)
    box = ImageChops.invert(clean).getbbox()
    if not box:
        return ""
    clean = clean.crop((max(box[0] - 10, 0), max(box[1] - 10, 0),
                        min(box[2] + 10, clean.width), min(box[3] + 10, clean.height)))
    scale = 3 if clean.width * clean.height < 1_500_000 else 2
    clean = clean.resize((clean.width * scale, clean.height * scale), Image.LANCZOS)
    return pytesseract.image_to_string(clean, config="--psm 11", timeout=20)


def normalize(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def contains(text, phrase):
    """True if the phrase is in the text, allowing a few misread characters."""
    hay, needle = normalize(text), normalize(phrase)
    if not needle:
        return False
    if needle in hay:
        return True
    n = len(needle)
    return any(
        difflib.SequenceMatcher(None, needle, hay[i:i + n]).ratio() >= 0.85
        for i in range(max(len(hay) - n + 1, 0))
    )


WEBHOOK_PATTERN = re.compile(
    r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+/?")


def screenshot_jpeg():
    """The whole screen (all monitors) as JPEG bytes, small enough for Discord."""
    with mss.mss() as sct:
        raw = sct.grab(sct.monitors[0])
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    img.thumbnail((2560, 2560))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85)
    return out.getvalue()


def send_webhook(url, message, user_id="", image=None):
    """Post a message to a Discord webhook. Returns None on success, else what went wrong."""
    url = url.strip()
    if not WEBHOOK_PATTERN.fullmatch(url):
        return "that doesn't look like a Discord webhook URL."
    user_id = user_id.strip()
    if user_id and not user_id.isdigit():
        return "the user ID should be numbers only."
    mentions = {"parse": []}
    if user_id:
        message = f"<@{user_id}> {message}"
        mentions["users"] = [user_id]
    body = json.dumps({"content": message, "allowed_mentions": mentions}).encode()
    content_type = "application/json"
    if image:
        boundary = uuid.uuid4().hex
        body = b"".join([
            f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
            f"Content-Type: application/json\r\n\r\n".encode(), body,
            f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="files[0]"; filename="screen.jpg"\r\n'
            f"Content-Type: image/jpeg\r\n\r\n".encode(), image,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        content_type = f"multipart/form-data; boundary={boundary}"
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": content_type, "User-Agent": "JesterAlert/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=30):
            return None
    except urllib.error.HTTPError as exc:
        return f"Discord refused it (error {exc.code}). Check the URL."
    except OSError:
        return "couldn't reach Discord. Check your internet."


# Jester colours. Text stays dim lavender so the watcher never reads it as a chat line.
PANEL, FIELD, BUTTON, BUTTON_ACTIVE = "#160a26", "#2a1446", "#4b1d8f", "#6a2fc0"
TEXT, DIM = "#b9a8d6", "#75688c"
BORDER = 30  # width of the patterned edge around the controls


def harlequin(window):
    """Put a purple, black and white diamond border on a window; return the frame to fill."""
    canvas = tk.Canvas(window, highlightthickness=0, background="#0b0610")
    canvas.pack()
    frame = tk.Frame(canvas, padx=16, pady=14, highlightthickness=2, highlightbackground="white",
                     highlightcolor="white")
    canvas.create_window(BORDER, BORDER, window=frame, anchor="nw")

    def draw(_event=None):
        width = frame.winfo_reqwidth() + 2 * BORDER
        height = frame.winfo_reqheight() + 2 * BORDER
        canvas.config(width=width, height=height)
        canvas.delete("pattern")
        half_w, half_h = 15, 20
        for row in range(height // half_h + 2):
            for col in range(width // (2 * half_w) + 2):
                x, y = col * 2 * half_w + (row % 2) * half_w, row * half_h
                canvas.create_polygon(x, y - half_h, x + half_w, y, x, y + half_h, x - half_w, y,
                                      fill="#6a1fc2" if row % 2 else "#3d0f78", outline="#0b0610",
                                      width=2, tags="pattern")
                if row % 4 == 0:
                    canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill="white", outline="", tags="pattern")

    frame.bind("<Configure>", draw)  # redraw when the contents grow
    window.after_idle(draw)
    return frame


def paint(frame):
    """Colour the buttons and text boxes."""
    for widget in frame.winfo_children():
        if isinstance(widget, tk.Button):
            widget.config(bg=BUTTON, activebackground=BUTTON_ACTIVE, relief="flat", cursor="hand2")
        elif isinstance(widget, tk.Spinbox):
            widget.config(bg=FIELD, disabledbackground=FIELD, buttonbackground=BUTTON, relief="flat")
        elif isinstance(widget, tk.Entry):
            widget.config(bg=FIELD, disabledbackground=FIELD, relief="flat")


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.stop.set()
        self.alert_window = None
        self.settings = {"watch": list(MERCHANTS), "region": None, "webhook": "", "mari_webhook": "", "rin_webhook": "", "user_id": "", "check_every": CHECK_EVERY}
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                saved = json.load(f)
            if "rin_webhook" not in saved and "watch" in saved:
                saved["watch"].append("Rin")
            self.settings.update(saved)
        except (OSError, ValueError):
            pass

        root.title("Jester Checker v1.2")
        root.resizable(False, False)
        root.tk_setPalette(background=PANEL, foreground=TEXT,
                           activeBackground=BUTTON_ACTIVE, activeForeground=TEXT,
                           disabledForeground=DIM, insertBackground=TEXT,
                           selectColor=FIELD)
        frame = harlequin(root)

        tk.Label(frame, text="Alert me when these arrive:").grid(row=0, column=0, columnspan=2, sticky="w")
        self.watching = {}
        self.checkboxes = []
        row = tk.Frame(frame)
        row.grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))
        for name in MERCHANTS:
            var = self.watching[name] = tk.BooleanVar(value=name in self.settings["watch"])
            box = tk.Checkbutton(row, text=name, variable=var, command=self.save)
            box.pack(side="left", padx=(0, 30))
            self.checkboxes.append(box)

        tk.Label(frame, text="Jester webhook URL:").grid(row=2, column=0, columnspan=2, sticky="w")
        self.webhook = tk.StringVar(value=self.settings["webhook"])
        self.webhook_entry = tk.Entry(frame, textvariable=self.webhook, width=40, show="*")
        self.webhook_entry.grid(row=3, column=0, columnspan=2, sticky="we", pady=(2, 4))
        tk.Label(frame, text="Mari webhook URL (blank = same as Jester):").grid(row=4, column=0, columnspan=2, sticky="w")
        self.mari_webhook = tk.StringVar(value=self.settings["mari_webhook"])
        self.mari_webhook_entry = tk.Entry(frame, textvariable=self.mari_webhook, width=40, show="*")
        self.mari_webhook_entry.grid(row=5, column=0, columnspan=2, sticky="we", pady=(2, 4))
        tk.Label(frame, text="Rin webhook URL (blank = same as Jester):").grid(row=6, column=0, columnspan=2, sticky="w")
        self.rin_webhook = tk.StringVar(value=self.settings["rin_webhook"])
        self.rin_webhook_entry = tk.Entry(frame, textvariable=self.rin_webhook, width=40, show="*")
        self.rin_webhook_entry.grid(row=7, column=0, columnspan=2, sticky="we", pady=(2, 4))
        tk.Label(frame, text="Discord user ID to ping:").grid(row=8, column=0, sticky="w")
        self.user_id = tk.StringVar(value=self.settings["user_id"])
        self.user_id_entry = tk.Entry(frame, textvariable=self.user_id, width=22)
        self.user_id_entry.grid(row=8, column=1, sticky="we", pady=(0, 4))
        tk.Button(frame, text="Save and test webhooks", command=self.test_webhook).grid(
            row=9, column=0, columnspan=2, sticky="we", pady=(0, 10))

        self.area_label = tk.Label(frame)
        self.area_label.grid(row=10, column=0, columnspan=2, sticky="w")
        tk.Button(frame, text="Select chat area", command=self.select_area).grid(row=11, column=0, sticky="we", padx=(0, 4))
        tk.Button(frame, text="Use whole screen", command=lambda: self.set_region(None)).grid(row=11, column=1, sticky="we")

        tk.Label(frame, text="Check every (seconds):").grid(row=12, column=0, sticky="w", pady=(10, 0))
        self.check_every = tk.StringVar(value=str(self.settings["check_every"]))
        self.interval_box = tk.Spinbox(frame, from_=1, to=300, textvariable=self.check_every, width=8)
        self.check_every.set(str(self.settings["check_every"]))  # Spinbox resets it to from_
        self.interval_box.grid(row=12, column=1, sticky="w", pady=(10, 0))

        self.start_button = tk.Button(frame, text="Start watching", command=self.toggle, height=2)
        self.start_button.grid(row=13, column=0, columnspan=2, sticky="we", pady=(12, 4))
        tk.Button(frame, text="Test alert sound", command=self.alert).grid(row=14, column=0, columnspan=2, sticky="we")

        self.status = tk.Label(frame, text="Not watching.", wraplength=300, justify="left")
        self.status.grid(row=15, column=0, columnspan=2, sticky="w", pady=(10, 0))

        paint(frame)
        self.show_region()
        root.after(200, self.poll_events)

    def chosen(self):
        return [name for name, var in self.watching.items() if var.get()]

    def webhook_for(self, name):
        boxes = {"Mari": self.mari_webhook, "Rin": self.rin_webhook}
        own = boxes[name].get().strip() if name in boxes else ""
        return own or self.webhook.get().strip()

    def interval(self):
        """Seconds between checks, kept between 1 and 300. Falls back to the default."""
        try:
            return min(max(int(float(self.check_every.get())), 1), 300)
        except (ValueError, OverflowError):
            return CHECK_EVERY

    def save(self):
        self.settings["watch"] = self.chosen()
        self.settings["check_every"] = self.interval()
        self.check_every.set(str(self.settings["check_every"]))
        self.settings.pop("phrase", None)
        self.settings["webhook"] = self.webhook.get().strip()
        self.settings["mari_webhook"] = self.mari_webhook.get().strip()
        self.settings["rin_webhook"] = self.rin_webhook.get().strip()
        self.settings["user_id"] = self.user_id.get().strip()
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(self.settings, f)
        except OSError:
            pass

    def notify_discord(self, url, message, success, image=None):
        """Send in the background so the window never freezes; report the result in the status line."""
        user_id = self.user_id.get()

        def work():
            shot = image
            if shot is None:
                try:
                    shot = screenshot_jpeg()
                except Exception:
                    pass  # still send the message if the screen can't be captured
            problem = send_webhook(url, message, user_id, shot)
            self.events.put((None, "discord", f"Discord: {problem}" if problem else success))

        threading.Thread(target=work, daemon=True).start()

    def test_webhook(self):
        self.save()
        if not self.chosen():
            self.status.config(text="Check a merchant first.")
            return
        if not all(self.webhook_for(name) for name in self.chosen()):
            self.status.config(text="Paste a webhook URL first.")
            return
        self.status.config(text="Sending test message...")
        for name in self.chosen():
            self.notify_discord(self.webhook_for(name), "(THIS IS A TEST) " + MERCHANTS[name]["message"],
                                f"{name} test message sent to Discord.")

    def show_region(self):
        r = self.settings["region"]
        self.area_label.config(text=f"Watching: {r['width']} x {r['height']} area" if r else "Watching: whole screen")

    def set_region(self, region):
        self.settings["region"] = region
        self.save()
        self.show_region()

    def select_area(self):
        """Dim the screen and let the user drag a box around the chat."""
        with mss.mss() as sct:
            screen = dict(sct.monitors[0])
        self.root.withdraw()
        over = tk.Toplevel(self.root)
        over.overrideredirect(True)
        over.geometry(f"{screen['width']}x{screen['height']}+{screen['left']}+{screen['top']}")
        over.attributes("-alpha", 0.35)
        over.attributes("-topmost", True)
        canvas = tk.Canvas(over, bg="black", cursor="crosshair", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_text(screen["width"] // 2, 40, fill="white", font=("Segoe UI", 16),
                           text="Drag a box around the chat. Esc to cancel.")
        start = {}

        def close():
            over.destroy()
            self.root.deiconify()

        def press(e):
            start.update(x=e.x_root, y=e.y_root, cx=e.x, cy=e.y)
            start["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="white", width=3)

        def drag(e):
            if "rect" in start:
                canvas.coords(start["rect"], start["cx"], start["cy"], e.x, e.y)

        def release(e):
            if "x" not in start:
                return
            left, top = min(start["x"], e.x_root), min(start["y"], e.y_root)
            width, height = abs(e.x_root - start["x"]), abs(e.y_root - start["y"])
            close()
            if width > 40 and height > 15:
                self.set_region({"left": left, "top": top, "width": width, "height": height})

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)
        over.bind("<Escape>", lambda e: close())
        over.focus_force()

    def toggle(self):
        if self.stop.is_set():
            if not self.chosen():
                self.status.config(text="Check a merchant first.")
                return
            self.save()
            self.stop = threading.Event()
            for box in self.checkboxes:
                box.config(state="disabled")
            self.webhook_entry.config(state="disabled")
            self.mari_webhook_entry.config(state="disabled")
            self.rin_webhook_entry.config(state="disabled")
            self.user_id_entry.config(state="disabled")
            self.interval_box.config(state="disabled")
            self.start_button.config(text="Stop watching")
            self.status.config(text="Watching...")
            threading.Thread(target=self.watch, args=(self.stop, self.chosen(), self.settings["check_every"]), daemon=True).start()
        else:
            self.stop.set()
            for box in self.checkboxes:
                box.config(state="normal")
            self.webhook_entry.config(state="normal")
            self.mari_webhook_entry.config(state="normal")
            self.rin_webhook_entry.config(state="normal")
            self.user_id_entry.config(state="normal")
            self.interval_box.config(state="normal")
            self.start_button.config(text="Start watching")
            self.status.config(text="Not watching.")

    def watch(self, stop, names, every):
        last_seen = {}
        while not stop.is_set():
            try:
                with mss.mss() as sct:
                    raw = sct.grab(self.settings["region"] or sct.monitors[0])
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                for name in names:
                    merchant = MERCHANTS[name]
                    if not contains(read_text(img, merchant["mask"]), merchant["phrase"]):
                        continue
                    now = time.monotonic()
                    if name not in last_seen or now - last_seen[name] > max(REARM_AFTER, 3 * every):
                        try:
                            shot = screenshot_jpeg()
                        except Exception:
                            shot = None
                        self.events.put((stop, "found", (name, time.strftime("%I:%M:%S %p"), shot)))
                    last_seen[name] = now
                self.events.put((stop, "checked", time.strftime("%I:%M:%S %p")))
            except Exception as exc:
                self.events.put((stop, "error", str(exc)))
            stop.wait(every)

    def poll_events(self):
        found_at = getattr(self, "found_at", None)
        while not self.events.empty():
            stop, kind, value = self.events.get()
            if kind == "discord":
                self.status.config(text=value)
                self.discord_note = value
                continue
            if stop is not self.stop or stop.is_set():
                continue
            if kind == "found":
                name, value, shot = value
                found_at = self.found_at = f"{name} at {value}"
                self.alert(name)
                if self.webhook_for(name):
                    self.notify_discord(self.webhook_for(name), MERCHANTS[name]["message"], f"Discord: {name} sent at {value}.", shot)
            elif kind == "error":
                self.status.config(text=f"Problem: {value}")
            else:
                last = f"\nLast seen: {found_at}" if found_at else ""
                note = f"\n{self.discord_note}" if getattr(self, "discord_note", None) else ""
                self.status.config(text=f"Watching... last check {value}{last}{note}")
        self.root.after(200, self.poll_events)

    def alert(self, name=None):
        win = self.alert_window = tk.Toplevel(self.root)
        win.title("Jester Checker v1.2")
        win.attributes("-topmost", True)
        body = harlequin(win)
        tk.Label(body, text=f"Spotted on screen:\n{MERCHANTS[name]['phrase']}" if name else "Test alert", font=("Segoe UI", 18, "bold"),
                 padx=30, pady=20).pack()
        tk.Button(body, text="OK", width=12, command=win.destroy).pack(pady=(0, 16))
        paint(body)

        def beep(times):
            # Repeats until OK is pressed, for about 30 seconds at most.
            if times and win.winfo_exists():
                winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)
                self.root.after(1500, beep, times - 1)

        beep(20)


if __name__ == "__main__":
    try:  # gives the taskbar this app's icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("JesterAlert")
    except Exception:
        pass
    root = tk.Tk()
    if os.path.exists(ICON):
        root.iconbitmap(default=ICON)  # "default" covers the popups too
    App(root)
    root.mainloop()
