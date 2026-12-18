"""The autodl window: paste a playlist, watch it run, see the report, re-run past playlists.

It drives the CLI as a subprocess (one code path for both; Stop = SIGINT, which the CLI
turns into "keep what's downloaded, stop the rest")."""

import csv
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

from . import providers

ROOT = Path.home() / "Music/autodl"
ASK = "Keep autodl running until they arrive?"
PLACEHOLDER = "Paste a Spotify, YouTube, YouTube Music or SoundCloud playlist link"
COLORS = {"ok": "#1a7f37", "wait": "#b35900", "miss": "#cf222e", "note": "#6e7781"}
STATUS_TAG = {"downloaded": "ok", "already": "ok", "waiting": "wait", "missing": "miss"}


def cli(*args: str) -> list[str]:
    """The CLI command, inside the app bundle (see app.py) or from source."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "cli", *args]
    return [sys.executable, "-m", "autodl", *args]


def classify(line: str) -> str:
    if line.startswith("  ✓"):
        return "ok"
    if line.startswith("  …"):
        return "wait"
    if line.startswith("  ✗"):
        return "miss"
    if line.startswith(("note:", "warning:")):
        return "note"
    return ""


def report(folder: Path) -> list[dict]:
    try:
        with open(folder / "autodl-report.csv", newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


def playlists(root: Path) -> list[dict]:
    """Playlists run before: one row per folder with a manifest, most recent first."""
    rows = []
    for manifest in root.glob("*/.autodl.json"):
        folder = manifest.parent
        source = folder / ".autodl-source"
        rep = folder / "autodl-report.csv"
        rows.append({
            "name": folder.name, "folder": folder,
            "done": len(json.loads(manifest.read_text())),
            "missing": sum(r["status"] in ("missing", "waiting") for r in report(folder)),
            "last": (rep if rep.exists() else manifest).stat().st_mtime,
            "url": source.read_text().strip() if source.exists() else "",
        })
    return sorted(rows, key=lambda r: -r["last"])


class App:
    def __init__(self, root: tk.Tk):
        self.root, self.proc, self.lines, self.folder = root, None, queue.Queue(), None
        root.title("autodl")
        root.geometry("900x600")
        root.protocol("WM_DELETE_WINDOW", self.close)

        top = ttk.Frame(root, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Playlist").pack(side="left")
        self.url = tk.StringVar()
        self.entry = ttk.Entry(top, textvariable=self.url)
        self.entry.pack(side="left", fill="x", expand=True, padx=6)
        self.entry.bind("<Return>", lambda e: self.run())
        self.entry.bind("<FocusIn>", lambda e: self.placeholder(False))
        self.entry.bind("<FocusOut>", lambda e: self.placeholder(True))
        self.placeholder(True)
        self.run_btn = ttk.Button(top, text="Run", command=self.run)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(top, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(6, 0))

        opts = ttk.Frame(root, padding=(8, 0))
        opts.pack(fill="x")
        self.flac, self.download_only, self.no_mik, self.lower = (tk.BooleanVar() for _ in range(4))
        for text, var in (("Prefer FLAC (else MP3 320)", self.flac), ("Download only", self.download_only),
                          ("Skip Mixed In Key", self.no_mik), ("Accept lower bitrate if nothing else", self.lower)):
            ttk.Checkbutton(opts, text=text, variable=var).pack(side="left", padx=(0, 12))

        self.ask = ttk.Frame(root, padding=8)
        self.ask_label = ttk.Label(self.ask, text="")
        self.ask_label.pack(side="left")
        ttk.Button(self.ask, text="Wait for them", command=lambda: self.answer("y")).pack(side="left", padx=6)
        ttk.Button(self.ask, text="Don't wait", command=lambda: self.answer("n")).pack(side="left")

        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=8, pady=8)
        self.log = tk.Text(self.tabs, wrap="word", state="disabled", font=("Menlo", 11))
        for tag, color in COLORS.items():
            self.log.tag_configure(tag, foreground=color)
        self.tabs.add(self.log, text="Log")

        self.table = self.tree(("artist", "title", "status", "released", "reason"), (160, 220, 80, 90, 400))
        self.tabs.add(self.table.master, text="Report")

        past = ttk.Frame(self.tabs)
        bar = ttk.Frame(past)
        bar.pack(fill="x", side="bottom")
        self.again = ttk.Button(bar, text="Run again", command=self.run_again, state="disabled")
        self.again.pack(side="right", pady=4)
        ttk.Button(bar, text="Open folder", command=self.open_folder).pack(side="right", padx=6, pady=4)
        self.past = self.tree(("name", "done", "missing", "last run"), (380, 70, 70, 140), past)
        self.past.bind("<<TreeviewSelect>>", lambda e: self.show_past())
        self.tabs.add(past, text="Playlists")
        self.load_past()
        root.after(100, self.drain)
        if not providers.keychain("autodl-soulseek"):  # first launch: make a random Soulseek login
            root.after(300, lambda: self.start(["new-account"]))

    def placeholder(self, show: bool) -> None:
        """ttk.Entry has no placeholder: grey hint text while the field is empty and unfocused."""
        if show and not self.url.get():
            self.url.set(PLACEHOLDER)
            self.entry.configure(foreground=COLORS["note"])
        elif not show and self.url.get() == PLACEHOLDER:
            self.url.set("")
            self.entry.configure(foreground="")

    def link(self) -> str:
        url = self.url.get().strip()
        return "" if url == PLACEHOLDER else url

    def tree(self, cols, widths, parent=None) -> ttk.Treeview:
        frame = ttk.Frame(parent or self.tabs)
        t = ttk.Treeview(frame, columns=cols, show="headings")
        for col, width in zip(cols, widths):
            t.heading(col, text=col.capitalize(), command=lambda c=col: self.sort(t, c))
            t.column(col, width=width, anchor="w")
        for tag, color in COLORS.items():
            t.tag_configure(tag, foreground=color)
        sb = ttk.Scrollbar(frame, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        t.pack(fill="both", expand=True)
        if parent:  # a notebook tab is placed by the notebook, not packed
            frame.pack(fill="both", expand=True)
        return t

    def sort(self, t: ttk.Treeview, col: str) -> None:
        rows = sorted(t.get_children(), key=lambda i: t.set(i, col))
        if rows and rows == list(t.get_children()):
            rows.reverse()
        for n, i in enumerate(rows):
            t.move(i, "", n)

    # --- running the CLI ---------------------------------------------------

    def start(self, args: list[str]) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.tabs.select(0)
        self.proc = subprocess.Popen(cli(*args), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", bufsize=1)
        threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()
        self.run_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")

    def read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            self.lines.put(line)
        proc.wait()
        self.lines.put(None)

    def drain(self) -> None:
        try:
            while True:
                line = self.lines.get_nowait()
                if line is None:
                    self.done()
                    continue
                if m := re.search(r" to fetch → (.+)$", line):
                    self.folder = Path(m.group(1).strip())
                if line.startswith(ASK):
                    self.ask_label.configure(text="Some tracks are queued with slow peers (places above).")
                    self.ask.pack(fill="x", before=self.tabs)
                    continue
                self.log.configure(state="normal")
                self.log.insert("end", line, classify(line))
                self.log.see("end")
                self.log.configure(state="disabled")
        except queue.Empty:
            pass
        self.root.after(100, self.drain)

    def done(self) -> None:
        self.proc = None
        self.ask.pack_forget()
        self.run_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        if self.folder:
            self.show_report(self.folder)
        self.load_past()

    def run(self) -> None:
        url = self.link()
        if not url or self.proc:
            return
        flags = [f for f, var in (("--flac", self.flac), ("--download-only", self.download_only),
                                  ("--no-mik", self.no_mik), ("--lower-quality", self.lower)) if var.get()]
        self.folder = None
        self.start([url, *flags, "--ask"])

    def answer(self, yes_no: str) -> None:
        self.ask.pack_forget()
        if self.proc:
            self.proc.stdin.write(yes_no + "\n")
            self.proc.stdin.flush()

    def stop(self) -> None:
        if self.proc:
            self.proc.send_signal(signal.SIGINT)
            self.stop_btn.configure(state="disabled")

    def close(self) -> None:
        if self.proc:
            if not messagebox.askyesno("autodl", "A run is in progress. Stop it and quit?"):
                return
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(60)  # lets the CLI save its manifest and stop slskd
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.root.destroy()

    # --- report and past playlists ------------------------------------------

    def show_report(self, folder: Path) -> None:
        self.table.delete(*self.table.get_children())
        for r in report(folder):
            self.table.insert("", "end", values=(r["artist"], r["title"], r["status"], r.get("released", ""),
                                                 r["reason"]), tags=(STATUS_TAG.get(r["status"], ""),))

    def load_past(self) -> None:
        self.past_rows = {str(r["folder"]): r for r in playlists(ROOT)}
        self.past.delete(*self.past.get_children())
        for key, r in self.past_rows.items():
            last = datetime.fromtimestamp(r["last"]).strftime("%Y-%m-%d %H:%M")
            self.past.insert("", "end", iid=key, values=(r["name"], r["done"], r["missing"], last))

    def selected(self) -> dict | None:
        sel = self.past.selection()
        return self.past_rows.get(sel[0]) if sel else None

    def show_past(self) -> None:
        r = self.selected()
        if r:
            self.show_report(r["folder"])
            self.again.configure(state="normal" if r["url"] else "disabled")

    def run_again(self) -> None:
        r = self.selected()
        if r and r["url"]:
            self.placeholder(False)
            self.url.set(r["url"])
            self.entry.configure(foreground="")
            self.run()

    def open_folder(self) -> None:
        r = self.selected()
        subprocess.run(["open", str(r["folder"] if r else ROOT)])


def main() -> None:
    if not getattr(sys, "frozen", False):  # uv's Python looks for Tcl in the venv, not where it lives
        for var, lib in (("TCL_LIBRARY", "tcl[89].*"), ("TK_LIBRARY", "tk[89].*")):
            if found := sorted((Path(sys.base_prefix) / "lib").glob(lib)):
                os.environ.setdefault(var, str(found[-1]))
    root = tk.Tk()
    App(root)
    root.mainloop()
