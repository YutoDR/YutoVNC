"""Update notification and download progress dialog for YutoVNC."""

import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from typing import Callable, Optional

from yutovnc import APP_VERSION
from yutovnc.theme import get_theme_colors
from yutovnc.updater import UpdateInfo, download_installer, launch_silent_installer


class UpdateDialog(tk.Toplevel):
    """Modal notification dialog offering 1-click download and silent install of a new release."""

    def __init__(
        self,
        parent: tk.Tk,
        update_info: UpdateInfo,
        on_install_started: Callable[[], None],
        theme_name: str = "dark",
    ):
        super().__init__(parent)
        self.update_info = update_info
        self.on_install_started = on_install_started
        self.colors = get_theme_colors(theme_name)
        self._downloading = False
        self._event_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._poll_after_id: Optional[str] = None

        self.title("🚀 Pembaruan YutoVNC Tersedia")
        self.geometry("520x390")
        self.minsize(460, 340)
        self.configure(bg=self.colors["surface"])
        self.transient(parent)
        self.grab_set()

        self._init_ui()
        self.center_window()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def center_window(self):
        self.update_idletasks()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        w, h = 520, 390
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _init_ui(self):
        body = ttk.Frame(self, style="Surface.TFrame", padding=(22, 18))
        body.pack(fill="both", expand=True)

        ttk.Label(
            body,
            text=f"🚀 Versi Baru Tersedia: {self.update_info.tag_name}",
            style="Title.TLabel",
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")

        ttk.Label(
            body,
            text=f"Versi terpasang saat ini: {APP_VERSION}  →  Versi terbaru: {self.update_info.tag_name}",
            style="SurfaceMuted.TLabel",
        ).pack(anchor="w", pady=(4, 10))

        ttk.Label(
            body,
            text="Catatan Rilis:",
            style="Surface.TLabel",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 4))

        notes_frame = ttk.Frame(body, style="Surface.TFrame")
        notes_frame.pack(fill="both", expand=True, pady=(0, 10))

        notes_text = tk.Text(
            notes_frame,
            height=7,
            wrap="word",
            bg=self.colors["entry_bg"],
            fg=self.colors["entry_fg"],
            relief="flat",
            font=("Segoe UI", 9),
            padx=8,
            pady=6,
        )
        notes_scroll = ttk.Scrollbar(notes_frame, orient="vertical", command=notes_text.yview)
        notes_text.configure(yscrollcommand=notes_scroll.set)
        notes_text.insert("1.0", self.update_info.release_notes or "Pembaruan stabilitas dan peningkatan fitur YutoVNC.")
        notes_text.configure(state="disabled")
        notes_text.pack(side="left", fill="both", expand=True)
        notes_scroll.pack(side="right", fill="y")

        self.progress_bar = ttk.Progressbar(body, orient="horizontal", mode="determinate")
        self.progress_bar.pack(fill="x", pady=(0, 4))

        self.status_lbl = ttk.Label(
            body,
            text=f"Siap mengunduh {self.update_info.asset_name}.",
            style="SurfaceMuted.TLabel",
        )
        self.status_lbl.pack(anchor="w", pady=(0, 10))

        btns = ttk.Frame(body, style="Surface.TFrame")
        btns.pack(fill="x", side="bottom")

        self.later_btn = ttk.Button(btns, text="Nanti Saja", command=self._on_close)
        self.later_btn.pack(side="right", padx=(8, 0))

        self.install_btn = ttk.Button(
            btns,
            text="⬇️ Unduh & Install",
            style="Primary.TButton",
            command=self._start_download_and_install,
        )
        self.install_btn.pack(side="right")

    def _start_download_and_install(self):
        if self._downloading:
            return
        self._downloading = True
        self.install_btn.configure(state="disabled")
        self.later_btn.configure(state="disabled")
        self.status_lbl.configure(text=f"Mengunduh {self.update_info.asset_name}...", foreground=self.colors["accent"])

        def on_progress(downloaded: int, total: int):
            self._event_queue.put(("progress", downloaded, total))

        def worker():
            try:
                installer_path = download_installer(
                    self.update_info.download_url,
                    asset_name=self.update_info.asset_name,
                    on_progress=on_progress,
                )
                self._event_queue.put(("done", installer_path))
            except Exception as exc:
                self._event_queue.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True, name="YutoVNCUpdater").start()
        self._poll_download_events()

    def _poll_download_events(self):
        if not self.winfo_exists():
            return

        while not self._event_queue.empty():
            ev = self._event_queue.get_nowait()
            kind = ev[0]
            if kind == "progress":
                _, downloaded, total = ev
                expected_total = total or self.update_info.asset_size
                if expected_total > 0:
                    pct = min(100, int((downloaded / expected_total) * 100))
                    self.progress_bar.configure(mode="determinate", maximum=100, value=pct)
                    mb_done = downloaded / (1024 * 1024)
                    mb_tot = expected_total / (1024 * 1024)
                    self.status_lbl.configure(
                        text=f"Mengunduh {self.update_info.asset_name}... {pct}% ({mb_done:.1f} / {mb_tot:.1f} MB)"
                    )
                else:
                    self.progress_bar.configure(mode="indeterminate")
                    self.progress_bar.start(12)
                    mb_done = downloaded / (1024 * 1024)
                    self.status_lbl.configure(text=f"Mengunduh {self.update_info.asset_name}... {mb_done:.1f} MB")
            elif kind == "done":
                _, installer_path = ev
                self._poll_after_id = None
                self.progress_bar.stop()
                self.progress_bar.configure(mode="determinate", maximum=100, value=100)
                self.status_lbl.configure(text="Menjalankan installer pembaruan...", foreground=self.colors["online"])
                launch_silent_installer(installer_path)
                self.destroy()
                self.on_install_started()
                return
            elif kind == "error":
                _, err_msg = ev
                self._poll_after_id = None
                self._downloading = False
                self.progress_bar.stop()
                self.install_btn.configure(state="normal")
                self.later_btn.configure(state="normal")
                self.status_lbl.configure(text="Gagal mengunduh pembaruan.", foreground=self.colors["offline"])
                messagebox.showerror("Gagal Mengunduh", f"Tidak dapat mengunduh pembaruan:\n{err_msg}", parent=self)
                return

        if self._downloading and self.winfo_exists():
            self._poll_after_id = self.after(30, self._poll_download_events)

    def _on_close(self):
        if self._downloading:
            return
        if self._poll_after_id:
            try:
                self.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        self.destroy()
