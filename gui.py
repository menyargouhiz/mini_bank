"""
P3 - Transaction fantome : interface graphique simple (tkinter, bibliotheque standard)

Lancer :  python gui.py

L'interface ne contient AUCUNE logique bancaire : elle pilote les programmes existants.
  - serveur     : lance server.py comme processus separe (avec ou sans panne simulee)
  - virements   : utilise client.py (donc chaque envoi est ecrit dans history.jsonl)
  - controleur  : lance checker.py (7 regles, audit d'un identifiant)
Fichiers utilises : journal.jsonl et history.jsonl, dans le dossier du projet.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from client import Client  # noqa: E402

SERVER = os.path.join(HERE, "server.py")
CHECKER = os.path.join(HERE, "checker.py")
JOURNAL = os.path.join(HERE, "journal.jsonl")
HISTORY = os.path.join(HERE, "history.jsonl")
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")
NO_CRASH = "(aucune panne)"
CRASH_CHOICES = [NO_CRASH, "BEFORE_LOG", "TORN_WRITE", "AFTER_LOG_BEFORE_REPLY", "AFTER_REPLY"]

HELP = (
    "Cas du sujet :\n"
    "1. Panne AFTER_LOG_BEFORE_REPLY, id TX_001 > Demarrer\n"
    "2. Envoyer TX_001 : aucune reponse (serveur mort)\n"
    "3. Onglet Journal : TX_001 y est deja\n"
    "4. Panne (aucune), Demarrer : le journal est relu\n"
    "5. Renvoyer la meme demande : pas de 2e debit\n"
    "6. Montant 35 + Envoyer : ID_CONFLICT\n"
    "7. Lancer le controleur"
)


def read_lines(path):
    """Lignes COMPLETES lues sur disque + derniere ligne incomplete eventuelle."""
    if not os.path.exists(path):
        return [], ""
    with open(path, "rb") as f:
        parts = f.read().split(b"\n")
    return [p for p in parts[:-1] if p.strip()], parts[-1].decode("utf-8", "replace")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("P3 - Mini-banque TCP : interface de demonstration")
        self.geometry("1150x800")
        self.minsize(950, 760)
        self.server = None
        self.crashed = False
        self.started_once = False
        self.last_request = None
        self.q = queue.Queue()
        self._last_text = {}
        self._tick_n = 0
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(300, self._tick)

    # ------------------------------------------------------------ interface
    def _build(self):
        left = ttk.Frame(self, padding=8)
        left.pack(side="left", fill="y")
        right = ttk.Frame(self, padding=(0, 8, 8, 8))
        right.pack(side="left", fill="both", expand=True)

        # 1. serveur
        f = ttk.LabelFrame(left, text=" 1. Serveur ", padding=8)
        f.pack(fill="x", pady=(0, 8))
        self.port = tk.StringVar(value="9000")
        self.crash = tk.StringVar(value=NO_CRASH)
        self.crash_id = tk.StringVar(value="TX_001")
        ttk.Label(f, text="Port").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.port, width=8).grid(row=0, column=1, sticky="w", pady=2)
        ttk.Label(f, text="Panne simulee").grid(row=1, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.crash, values=CRASH_CHOICES, state="readonly", width=24)\
            .grid(row=1, column=1, pady=2)
        ttk.Label(f, text="Id cible").grid(row=2, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.crash_id, width=26).grid(row=2, column=1, pady=2)
        ttk.Label(f, text="(vide = 1er nouveau virement)", foreground="gray").grid(row=3, column=1, sticky="w")
        b = ttk.Frame(f)
        b.grid(row=4, column=0, columnspan=2, pady=(6, 2))
        ttk.Button(b, text="Demarrer", command=self.start_server).pack(side="left", padx=2)
        ttk.Button(b, text="Arreter (kill)", command=self.stop_server).pack(side="left", padx=2)
        self.status = tk.Label(f, text="Serveur arrete", fg="gray", font=("Segoe UI", 10, "bold"))
        self.status.grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))

        # 2. virement
        f = ttk.LabelFrame(left, text=" 2. Virement ", padding=8)
        f.pack(fill="x", pady=(0, 8))
        self.tx_id = tk.StringVar(value="TX_001")
        self.src = tk.StringVar(value="A")
        self.dst = tk.StringVar(value="B")
        self.amount = tk.StringVar(value="30")
        ttk.Label(f, text="Identifiant").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.tx_id, width=20).grid(row=0, column=1, columnspan=3, sticky="w", pady=2)
        ttk.Label(f, text="De").grid(row=1, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.src, values=["A", "B"], state="readonly", width=4).grid(row=1, column=1, sticky="w")
        ttk.Label(f, text="Vers").grid(row=1, column=2, sticky="e")
        ttk.Combobox(f, textvariable=self.dst, values=["A", "B"], state="readonly", width=4).grid(row=1, column=3, sticky="w")
        ttk.Label(f, text="Montant").grid(row=2, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.amount, width=10).grid(row=2, column=1, sticky="w", pady=2)
        b = ttk.Frame(f)
        b.grid(row=3, column=0, columnspan=4, pady=(6, 2))
        ttk.Button(b, text="Envoyer", command=lambda: self.send(False)).pack(side="left", padx=2)
        ttk.Button(b, text="Renvoyer la meme demande", command=lambda: self.send(True)).pack(side="left", padx=2)
        self.result = tk.Label(f, text="Aucun envoi pour l'instant", fg="gray", wraplength=300,
                               justify="left", anchor="w", font=("Segoe UI", 10))
        self.result.grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))

        # 3. soldes
        f = ttk.LabelFrame(left, text=" 3. Soldes ", padding=8)
        f.pack(fill="x", pady=(0, 8))
        self.balances = tk.Label(f, text="A = ?    B = ?    Total = ?", font=("Segoe UI", 13, "bold"))
        self.balances.pack(anchor="w")
        ttk.Button(f, text="Actualiser", command=self.refresh_balances).pack(anchor="w", pady=(4, 0))

        # 4. controle
        f = ttk.LabelFrame(left, text=" 4. Controle ", padding=8)
        f.pack(fill="x", pady=(0, 8))
        b = ttk.Frame(f)
        b.pack()
        ttk.Button(b, text="Lancer le controleur", command=self.run_checker).pack(side="left", padx=2)
        ttk.Button(b, text="Auditer l'identifiant", command=self.run_audit).pack(side="left", padx=2)
        ttk.Button(f, text="Reinitialiser journal + historique", command=self.reset_files).pack(pady=(6, 0))

        tk.Label(left, text=HELP, justify="left", anchor="w", fg="#444", font=("Segoe UI", 8)).pack(fill="x")

        # onglets de droite
        self.nb = ttk.Notebook(right)
        self.nb.pack(fill="both", expand=True)
        self.t_journal = self._tab("Journal (journal.jsonl)")
        self.t_hist = self._tab("Historique du client (history.jsonl)")
        self.t_check = self._tab("Controleur")
        self.t_server = self._tab("Sortie du serveur")

    def _tab(self, title):
        fr = ttk.Frame(self.nb)
        self.nb.add(fr, text=title)
        t = tk.Text(fr, wrap="none", state="disabled", font=("Consolas", 10), bg="#fbfbfb")
        sy = ttk.Scrollbar(fr, command=t.yview)
        sx = ttk.Scrollbar(fr, orient="horizontal", command=t.xview)
        t.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        sy.pack(side="right", fill="y")
        sx.pack(side="bottom", fill="x")
        t.pack(fill="both", expand=True)
        return t

    # ------------------------------------------------------------ utilitaires
    def _set_text(self, widget, content, follow_end=True):
        if self._last_text.get(str(widget)) == content:
            return
        self._last_text[str(widget)] = content
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled")
        if follow_end:
            widget.see("end")

    def _append(self, widget, text):
        widget.configure(state="normal")
        widget.insert("end", text)
        widget.configure(state="disabled")
        widget.see("end")

    def _port(self):
        try:
            return int(self.port.get())
        except ValueError:
            messagebox.showerror("Port", "Le port doit etre un nombre.")
            return None

    def _running(self):
        return self.server is not None and self.server.poll() is None

    def _show_result(self, text, color):
        self.result.configure(text=text, fg=color)

    # ------------------------------------------------------------ serveur
    def start_server(self):
        if self._running():
            messagebox.showinfo("Serveur", "Le serveur tourne deja. Arretez-le d'abord pour changer la panne.")
            return
        port = self._port()
        if port is None:
            return
        cmd = [sys.executable, SERVER, "--port", str(port), "--journal", JOURNAL]
        mode = self.crash.get()
        if mode != NO_CRASH:
            cmd += ["--crash-at", mode]
            if self.crash_id.get().strip():
                cmd += ["--crash-id", self.crash_id.get().strip()]
        self.crashed = False
        self.started_once = True
        self._append(self.t_server, f"--- lancement : server.py {' '.join(cmd[2:])} ---\n")
        self.server = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       encoding="utf-8", errors="replace", env=ENV, cwd=HERE)
        threading.Thread(target=self._read_server, args=(self.server,), daemon=True).start()

    def _read_server(self, proc):
        for line in proc.stdout:
            self.q.put(("server", line))

    def stop_server(self):
        if self._running():
            self.server.kill()                 # arret brutal, comme un kill -9
            self.server.wait()
            self._append(self.t_server, "--- serveur arrete brutalement (kill) ---\n")

    # ------------------------------------------------------------ virements
    def send(self, repeat):
        port = self._port()
        if port is None:
            return
        if repeat:
            if not self.last_request:
                messagebox.showinfo("Virement", "Aucune demande a renvoyer pour l'instant.")
                return
            req = self.last_request
            self.tx_id.set(req["id"]); self.src.set(req["src"]); self.dst.set(req["dst"]); self.amount.set(str(req["amount"]))
        else:
            tx_id = self.tx_id.get().strip()
            try:
                amount = int(self.amount.get())
            except ValueError:
                messagebox.showerror("Montant", "Le montant doit etre un nombre entier.")
                return
            if not tx_id:
                messagebox.showerror("Identifiant", "Saisissez un identifiant (ex. TX_001).")
                return
            req = {"id": tx_id, "src": self.src.get(), "dst": self.dst.get(), "amount": amount}
        self.last_request = req
        self._show_result("Envoi en cours...", "gray")

        def work():
            e = Client(port=port, history=HISTORY, timeout=3.0).transfer(req["id"], req["src"], req["dst"], req["amount"])
            self.q.put(("sent", e))
        threading.Thread(target=work, daemon=True).start()

    def _on_sent(self, e):
        n = f"(tentative n°{e['attempt']} de {e['id']})"
        if e["outcome"] == "RESPONSE":
            r = e["response"]
            bal = r.get("balances")
            if r.get("reason") == "ID_CONFLICT":
                self._show_result(f"✖ REFUSE : identifiant deja utilise avec d'autres donnees (ID_CONFLICT). "
                                  f"Aucun effet. {n}", "#b00020")
            elif r.get("status") == "INSUFFICIENT_FUNDS":
                self._show_result(f"✖ Fonds insuffisants (refus enregistre au journal). Soldes {bal}. {n}", "#b26a00")
            elif r.get("status") == "OK" and r.get("replayed"):
                self._show_result(f"↺ RELANCE : resultat deja enregistre, AUCUN nouveau debit. "
                                  f"Soldes {bal}. {n}", "#0b5cad")
            elif r.get("status") == "OK":
                self._show_result(f"✔ Virement traite. Soldes {bal}. {n}", "#1b7f3b")
            else:
                self._show_result(f"Reponse : {r}. {n}", "#b00020")
        elif e["outcome"] == "NO_RESPONSE":
            self._show_result("? AUCUNE REPONSE : le resultat est INCONNU, ce n'est pas un echec. Le virement a "
                              "peut-etre eu lieu : regardez l'onglet Journal, puis renvoyez le MEME identifiant. "
                              f"{n}", "#b26a00")
        else:
            self._show_result(f"✖ Serveur injoignable ({e['error']}) : la demande n'est pas partie. {n}", "#b00020")
        if e["outcome"] != "RESPONSE":
            self.nb.select(0)                  # sans reponse : on montre le journal, qui seul tranche
        self.refresh_balances()

    def refresh_balances(self):
        port = self._port()
        if port is None:
            return

        def work():
            try:
                bal = Client(port=port, history=HISTORY, timeout=2.0).balances()
                self.q.put(("bal", bal))
            except OSError:
                self.q.put(("bal", None))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ controleur
    def _run_checker(self, *extra):
        def work():
            r = subprocess.run([sys.executable, CHECKER, "--journal", JOURNAL, "--history", HISTORY, *extra],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=ENV, cwd=HERE)
            self.q.put(("check", r.stdout + r.stderr))
        threading.Thread(target=work, daemon=True).start()

    def run_checker(self):
        if not os.path.exists(JOURNAL) or not os.path.exists(HISTORY):
            messagebox.showinfo("Controleur", "Il faut un journal et un historique : envoyez d'abord un virement.")
            return
        extra = []
        if self._running() and self._port():
            extra = ["--server", f"127.0.0.1:{self._port()}"]
        self._run_checker(*extra)

    def run_audit(self):
        if not os.path.exists(JOURNAL) or not os.path.exists(HISTORY):
            messagebox.showinfo("Audit", "Il faut un journal et un historique : envoyez d'abord un virement.")
            return
        self._run_checker("--audit", self.tx_id.get().strip())

    def reset_files(self):
        if self._running():
            messagebox.showinfo("Reinitialiser", "Arretez d'abord le serveur (il garde le journal ouvert).")
            return
        if messagebox.askyesno("Reinitialiser", "Supprimer journal.jsonl et history.jsonl ?\n"
                               "Les comptes repartiront de A = 100, B = 50."):
            for p in (JOURNAL, HISTORY):
                if os.path.exists(p):
                    os.remove(p)
            self._set_text(self.t_check, "")
            self._show_result("Fichiers reinitialises.", "gray")
            self.balances.configure(text="A = ?    B = ?    Total = ?", fg="black")

    # ------------------------------------------------------------ rafraichissement
    def _journal_text(self):
        lines, tail = read_lines(JOURNAL)
        out = []
        for raw in lines:
            try:
                r = json.loads(raw)
            except json.JSONDecodeError:
                out.append("(ligne illisible)")
                continue
            if r.get("type") == "INIT":
                out.append(f"#{r['seq']:<3} INIT   soldes de depart {r['balances']}")
            else:
                out.append(f"#{r['seq']:<3} {r['id']:<10} {r['src']}->{r['dst']} {r['amount']:<5} "
                           f"{r['status']:<19} soldes apres : {r.get('balances')}")
        if tail.strip():
            out.append(f"     ligne INCOMPLETE ({len(tail)} octets) : panne en pleine ecriture, "
                       "supprimee a la reprise")
        return "\n".join(out) if out else "(journal vide : demarrez le serveur)"

    def _history_text(self):
        lines, _ = read_lines(HISTORY)
        out = []
        for raw in lines:
            try:
                e = json.loads(raw)
            except json.JSONDecodeError:
                continue
            q = e["request"]
            if e["outcome"] == "RESPONSE":
                r = e["response"]
                res = r.get("reason") or r.get("status")
                if r.get("replayed"):
                    res += " (replayed)"
            else:
                res = f"{e['outcome']} ({e.get('error')})"
            out.append(f"{e['id']:<10} tentative {e['attempt']}  {q['src']}->{q['dst']} {q['amount']:<5} => {res}")
        return "\n".join(out) if out else "(aucun envoi)"

    def _tick(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "server":
                    self._append(self.t_server, data)
                    if "PANNE SIMULEE" in data:
                        self.crashed = True
                elif kind == "sent":
                    self._on_sent(data)
                elif kind == "bal":
                    if data is None:
                        self.balances.configure(text="serveur injoignable", fg="gray")
                    else:
                        self.balances.configure(
                            text=f"A = {data['A']}    B = {data['B']}    Total = {sum(data.values())}", fg="black")
                elif kind == "check":
                    self._set_text(self.t_check, data, follow_end=False)
                    self.nb.select(2)
        except queue.Empty:
            pass

        if self._running():
            self.status.configure(text=f"● Serveur en marche (port {self.port.get()})", fg="#1b7f3b")
        elif self.crashed:
            self.status.configure(text="● PANNE SIMULEE : serveur mort", fg="#b00020")
        elif self.started_once:
            code = self.server.returncode if self.server else "?"
            self.status.configure(text=f"● Serveur arrete (code {code})", fg="#b00020")
        else:
            self.status.configure(text="● Serveur arrete", fg="gray")

        self._tick_n += 1
        if self._tick_n % 3 == 0:
            self._set_text(self.t_journal, self._journal_text())
            self._set_text(self.t_hist, self._history_text())
        self.after(300, self._tick)

    def _close(self):
        self.stop_server()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()