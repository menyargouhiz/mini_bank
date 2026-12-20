"""
P3 - Transaction fantome : mini-banque TCP
ETAPE 2 : protocole + journal + verrou + reprise apres redemarrage.

Ce que cette etape ne fait PAS encore (voir les etapes suivantes) :
  - idempotence : une relance identique est traitee comme un nouveau virement
  - refus des conflits d'identifiant
  - points d'arret simules (--crash-at)
"""
import argparse
import json
import os
import socket
import threading
from datetime import datetime, timezone

INITIAL_BALANCES = {"A": 100, "B": 50}


class Bank:
    def __init__(self, journal_path):
        self.lock = threading.Lock()          # un seul virement traite a la fois
        self.balances = dict(INITIAL_BALANCES)
        self.seq = 0
        # ETAPE 2 : on relit d'abord le journal existant pour retrouver l'etat
        self._recover(journal_path)
        # puis on l'ouvre en AJOUT ("a") : on n'efface plus jamais rien
        self.journal = open(journal_path, "a", encoding="utf-8")
        if self.seq == 0:                     # journal neuf ou vide
            self._append({"type": "INIT", "balances": dict(self.balances)})

    # ---------- reprise apres panne ----------
    def _recover(self, path):
        """Reconstruit soldes et numero de sequence a partir du journal.
        Une derniere ligne incomplete (panne en pleine ecriture) est supprimee :
        elle n'a jamais ete confirmee, le client renverra sa demande."""
        if not os.path.exists(path):
            return
        with open(path, "rb") as f:
            data = f.read()

        pos = 0        # debut de la ligne en cours
        good = 0       # nombre d'octets de lignes completes et valides
        while pos < len(data):
            end = data.find(b"\n", pos)
            if end == -1:                     # pas de \n final : ligne tronquee
                break
            try:
                rec = json.loads(data[pos:end])
            except json.JSONDecodeError:
                if end + 1 < len(data):       # ligne invalide AU MILIEU : grave
                    raise RuntimeError(f"Journal corrompu a l'octet {pos}")
                break                         # ligne invalide en derniere position
            self._apply(rec)
            pos = good = end + 1

        if good < len(data):                  # on coupe la partie incomplete
            with open(path, "r+b") as f:
                f.truncate(good)
                f.flush()
                os.fsync(f.fileno())
            print(f"Reprise : {len(data) - good} octets incomplets supprimes en fin de journal", flush=True)
        print(f"Reprise : {self.seq} enregistrements relus, soldes = {self.balances}", flush=True)

    def _apply(self, rec):
        """Rejoue UN enregistrement du journal sur l'etat en memoire."""
        if rec["type"] == "INIT":
            self.balances = dict(rec["balances"])
        elif rec["type"] == "TX" and rec["status"] == "OK":
            self.balances[rec["src"]] -= rec["amount"]
            self.balances[rec["dst"]] += rec["amount"]
        self.seq = rec["seq"]

    # ---------- journal ----------
    def _append(self, record):
        """Ecrit UNE ligne JSON et force l'ecriture sur le disque (fsync)."""
        self.seq += 1
        record = {"seq": self.seq, **record}
        self.journal.write(json.dumps(record) + "\n")
        self.journal.flush()                  # vide le tampon Python
        os.fsync(self.journal.fileno())       # force le systeme a ecrire sur disque

    # ---------- operations ----------
    def transfer(self, req):
        tx_id, src, dst, amount = (req.get(k) for k in ("id", "src", "dst", "amount"))

        # 1) validation du format (ces erreurs ne sont pas journalisees)
        if not isinstance(tx_id, str) or not tx_id:
            return {"status": "ERROR", "reason": "BAD_ID"}
        if src not in self.balances or dst not in self.balances or src == dst:
            return {"id": tx_id, "status": "ERROR", "reason": "BAD_ACCOUNT"}
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            return {"id": tx_id, "status": "ERROR", "reason": "BAD_AMOUNT"}

        with self.lock:
            # 2) decision metier
            status = "OK" if self.balances[src] >= amount else "INSUFFICIENT_FUNDS"

            # 3) ecriture durable AVANT de toucher a la memoire
            self._append({
                "type": "TX", "id": tx_id, "src": src, "dst": dst,
                "amount": amount, "status": status,
                "ts": datetime.now(timezone.utc).isoformat(),
            })

            # 4) mise a jour de la memoire (seulement apres le fsync)
            if status == "OK":
                self.balances[src] -= amount
                self.balances[dst] += amount

            result = {"id": tx_id, "status": status,
                      "balances": dict(self.balances)}
        return result

    def get_balances(self):
        with self.lock:
            return {"status": "OK", "balances": dict(self.balances)}


def handle_client(conn, bank):
    """Lit des messages JSON, un par ligne, et repond a chacun."""
    with conn, conn.makefile("rwb") as f:
        for raw in f:                         # lit jusqu'a '\n' (TCP = flux d'octets)
            try:
                req = json.loads(raw)
                op = req.get("op")
                if op == "TRANSFER":
                    resp = bank.transfer(req)
                elif op in ("BALANCES", "BALANCE"):
                    resp = bank.get_balances()
                else:
                    resp = {"status": "ERROR", "reason": "UNKNOWN_OP"}
            except (json.JSONDecodeError, AttributeError):
                resp = {"status": "ERROR", "reason": "BAD_JSON"}
            f.write((json.dumps(resp) + "\n").encode())
            f.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--journal", default="journal.jsonl")
    args = ap.parse_args()

    bank = Bank(args.journal)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.host, args.port))
    srv.listen()
    print(f"Serveur pret sur {args.host}:{args.port}, journal = {args.journal}", flush=True)

    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle_client, args=(conn, bank), daemon=True).start()


if __name__ == "__main__":
    main()