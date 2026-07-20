"""
Gerador de Licenças — DJ Mix Player
Interface gráfica para gerar arquivos .lic por máquina.
Execute: pythonw tools/gerador_licenca.pyw
"""
import base64
import json
import sys
import tkinter as tk
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

_PRIVATE_KEY_B64 = "edka0BQ+fKgjBxZs2GBcRUDDXXvc64P4b0d2kR7l6Es="

BG       = "#1a1a2e"
BG2      = "#16213e"
ACCENT   = "#7c3aed"
ACCENT_H = "#6d28d9"
FG       = "#e2e8f0"
FG2      = "#94a3b8"
GREEN    = "#22c55e"
RED      = "#ef4444"
RADIUS   = 8
FONT     = ("Segoe UI", 10)
FONT_B   = ("Segoe UI", 10, "bold")
FONT_LG  = ("Segoe UI", 13, "bold")
MONO     = ("Consolas", 11)


def _sign(machine_id: str, user: str, issued: str, expiry) -> str:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding, PrivateFormat, NoEncryption,
        )
    except ImportError:
        raise RuntimeError("Instale: pip install cryptography")

    priv = Ed25519PrivateKey.from_private_bytes(base64.b64decode(_PRIVATE_KEY_B64))
    payload = f"{machine_id}|{user}|{issued}|{expiry}".encode()
    return base64.b64encode(priv.sign(payload)).decode()


def _styled_entry(parent, **kw) -> tk.Entry:
    e = tk.Entry(
        parent,
        bg=BG2, fg=FG, insertbackground=FG,
        relief="flat", bd=0,
        highlightthickness=1, highlightbackground="#334155", highlightcolor=ACCENT,
        font=kw.pop("font", FONT),
        **kw,
    )
    return e


def _btn(parent, text, cmd, accent=False) -> tk.Button:
    bg = ACCENT if accent else "#334155"
    ab = ACCENT_H if accent else "#475569"
    b = tk.Button(
        parent, text=text, command=cmd,
        bg=bg, fg=FG, activebackground=ab, activeforeground=FG,
        relief="flat", bd=0, padx=16, pady=8,
        font=FONT_B, cursor="hand2",
    )
    b.bind("<Enter>", lambda e: b.config(bg=ab))
    b.bind("<Leave>", lambda e: b.config(bg=bg))
    return b


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Gerador de Licenças — DJ Mix Player")
        self.configure(bg=BG)
        self.resizable(False, False)

        self._build()
        self._center()

    def _build(self):
        pad = dict(padx=24, pady=6)

        # ── Título ────────────────────────────────────────────────────────────
        tk.Label(self, text="Gerador de Licenças", bg=BG, fg=FG, font=FONT_LG
                 ).pack(pady=(24, 2))
        tk.Label(self, text="DJ Mix Player — uso exclusivo do desenvolvedor",
                 bg=BG, fg=FG2, font=("Segoe UI", 9)).pack(pady=(0, 16))

        sep = tk.Frame(self, bg="#334155", height=1)
        sep.pack(fill="x", padx=24, pady=(0, 16))

        # ── Machine ID ────────────────────────────────────────────────────────
        tk.Label(self, text="Machine ID  (enviado pelo usuário)",
                 bg=BG, fg=FG2, font=FONT, anchor="w").pack(fill="x", **pad)
        self._mid = _styled_entry(self, width=36, font=MONO)
        self._mid.pack(fill="x", **pad)
        self._mid.bind("<KeyRelease>", self._normalise_mid)

        # ── Nome ─────────────────────────────────────────────────────────────
        tk.Label(self, text="Nome do usuário",
                 bg=BG, fg=FG2, font=FONT, anchor="w").pack(fill="x", **pad)
        self._name = _styled_entry(self, width=36)
        self._name.pack(fill="x", **pad)

        # ── Validade ──────────────────────────────────────────────────────────
        tk.Label(self, text="Validade  (deixe em branco = permanente)",
                 bg=BG, fg=FG2, font=FONT, anchor="w").pack(fill="x", **pad)

        exp_frame = tk.Frame(self, bg=BG)
        exp_frame.pack(fill="x", **pad)

        self._use_expiry = tk.BooleanVar(value=False)
        tk.Checkbutton(
            exp_frame, text="Definir validade",
            variable=self._use_expiry, command=self._toggle_expiry,
            bg=BG, fg=FG, activebackground=BG, activeforeground=FG,
            selectcolor=BG2, font=FONT,
        ).pack(side="left")

        self._exp_frame = tk.Frame(self, bg=BG)
        self._exp_frame.pack(fill="x", padx=24)

        today = date.today()
        self._exp_day  = self._spin(self._exp_frame, 1, 31,  today.day,   3)
        tk.Label(self._exp_frame, text="/", bg=BG, fg=FG2, font=FONT).pack(side="left")
        self._exp_mon  = self._spin(self._exp_frame, 1, 12,  today.month, 3)
        tk.Label(self._exp_frame, text="/", bg=BG, fg=FG2, font=FONT).pack(side="left")
        self._exp_year = self._spin(self._exp_frame, today.year, today.year + 10, today.year, 5)
        self._exp_frame.pack_forget()

        # ── Status ────────────────────────────────────────────────────────────
        self._status = tk.Label(self, text="", bg=BG, fg=FG2, font=FONT,
                                wraplength=360, justify="left")
        self._status.pack(fill="x", padx=24, pady=(12, 0))

        sep2 = tk.Frame(self, bg="#334155", height=1)
        sep2.pack(fill="x", padx=24, pady=12)

        # ── Botão ─────────────────────────────────────────────────────────────
        _btn(self, "Gerar e Salvar Licença (.lic)", self._generate, accent=True
             ).pack(pady=(0, 24), padx=24, fill="x")

    def _normalise_mid(self, _event=None):
        val = self._mid.get().upper().replace(" ", "")
        pos = self._mid.index("insert")
        self._mid.delete(0, "end")
        self._mid.insert(0, val)
        self._mid.icursor(min(pos, len(val)))

    def _spin(self, parent, from_, to, init, width) -> ttk.Spinbox:
        s = ttk.Spinbox(parent, from_=from_, to=to, width=width,
                        font=FONT, justify="center")
        s.set(init)
        s.pack(side="left", padx=2)
        return s

    def _toggle_expiry(self):
        if self._use_expiry.get():
            self._exp_frame.pack(fill="x", padx=24, pady=(2, 0))
        else:
            self._exp_frame.pack_forget()

    def _center(self):
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")

    def _set_status(self, msg, color=FG2):
        self._status.config(text=msg, fg=color)
        self.update_idletasks()

    def _generate(self):
        machine_id = self._mid.get().strip().upper()
        user       = self._name.get().strip()

        if not machine_id:
            self._set_status("Preencha o Machine ID.", RED)
            return
        if len(machine_id) != 16 or not all(c in "0123456789ABCDEF" for c in machine_id):
            self._set_status("Machine ID inválido — deve ter 16 caracteres hex.", RED)
            return
        if not user:
            self._set_status("Preencha o nome do usuário.", RED)
            return

        expiry = None
        if self._use_expiry.get():
            try:
                expiry = date(
                    int(self._exp_year.get()),
                    int(self._exp_mon.get()),
                    int(self._exp_day.get()),
                ).isoformat()
            except ValueError:
                self._set_status("Data de validade inválida.", RED)
                return

        issued = date.today().isoformat()
        self._set_status("Assinando licença...", FG2)

        try:
            sig = _sign(machine_id, user, issued, expiry)
        except Exception as e:
            self._set_status(f"Erro ao assinar: {e}", RED)
            return

        lic = {
            "machine_id": machine_id,
            "user":       user,
            "issued":     issued,
            "expiry":     expiry,
            "signature":  sig,
        }

        default_name = f"license_{machine_id[:8]}.lic"
        path = filedialog.asksaveasfilename(
            title="Salvar licença",
            initialfile=default_name,
            defaultextension=".lic",
            filetypes=[("Licença", "*.lic"), ("Todos", "*.*")],
        )
        if not path:
            self._set_status("Cancelado.", FG2)
            return

        Path(path).write_text(
            json.dumps(lic, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        val_txt = f"Validade: {expiry}" if expiry else "Validade: permanente"
        self._set_status(
            f"Licença gerada com sucesso!\n"
            f"Usuário: {user}\n"
            f"Máquina: {machine_id}\n"
            f"{val_txt}\n"
            f"Arquivo: {Path(path).name}",
            GREEN,
        )


if __name__ == "__main__":
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    App().mainloop()
