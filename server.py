"""
P3 - Transaction fantome : mini-banque TCP
ETAPE 4 : protocole + journal + verrou + reprise + idempotence + conflits
          + pannes simulees (--crash-at).

Points d'arret (arret BRUTAL avec os._exit, sans aucun nettoyage) :
  BEFORE_LOG              avant l'ecriture dans le journal
  TORN_WRITE              moitie de la ligne ecrite, puis arret
  AFTER_LOG_BEFORE_REPLY  journal ecrit, mais reponse jamais envoyee (cas du sujet)
  AFTER_REPLY             apres l'envoi de la reponse
Option --crash-id TX_001 : ne planter que sur cet identifiant.
"""
import argparse
import json
import os
import socket
import threading
from datetime import datetime, timezone

INITIAL_BALANCES = {"A": 100, "B": 50}
CRASH_POINTS = ["BEFORE_LOG", "TORN_WRITE", "AFTER_LOG_BEFORE_REPLY", "AFTER_REPLY"]


class Bank:
    def __init__(self, journal_path, crash_at=None, crash_id=None):
        self.crash_at = crash_at              # ETAPE 4 : point de panne voulu
        self.crash_id = crash_id              # None = premier nouveau virement
        self.lock = threading.Lock()          # un seul virement traite a la fois
        self.balances = dict(INITIAL_BALANCES)
        self.seq = 0
        self.processed = {}                   # id -> enregistrement du journal (ETAPE 3)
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
        """Rejoue UN enregistrement sur l'etat en memoire.
        Meme fonction pour la reprise ET pour le fonctionnement normal :
        l'etat en memoire est toujours le resultat du journal."""
        if rec["type"] == "INIT":
            self.balances = dict(rec["balances"])
        elif rec["type"] == "TX":
            if rec["status"] == "OK":
                self.balances[rec["src"]] -= rec["amount"]
                self.balances[rec["dst"]] += rec["amount"]
            self.processed[rec["id"]] = rec   # on retient l'identifiant et son resultat
        self.seq = rec["seq"]

    # ---------- journal ----------
    def _append(self, record, torn=False):
        """Ecrit UNE ligne JSON et force l'ecriture sur le disque (fsync)."""
        self.seq += 1
        record = {"seq": self.seq, **record}
        line = json.dumps(record) + "\n"
        if torn:                              # panne simulee en pleine ecriture
            self.journal.write(line[: len(line) // 2])
            self.journal.flush()
            os.fsync(self.journal.fileno())
            self._die("TORN_WRITE")
        self.journal.write(line)
        self.journal.flush()                  # vide le tampon Python
        os.fsync(self.journal.fileno())       # force le systeme a ecrire sur disque
        return record

    # ---------- pannes simulees (ETAPE 4) ----------
    def _is_crash(self, point, tx_id):
        return self.crash_at == point and self.crash_id in (None, tx_id)

    def _maybe_crash(self, point, tx_id):
        if self._is_crash(point, tx_id):
            self._die(point)

    def _die(self, point):
        print(f"*** PANNE SIMULEE au point {point} ***", flush=True)
        os._exit(1)                           # arret brutal : pas de fermeture, pas de nettoyage

    # ---------- operations ----------
    def transfer(self, req):
        tx_id, src, dst, amount = (req.get(k) for k in ("id", "src", "dst", "amount"))

        if not isinstance(tx_id, str) or not tx_id:
            return {"status": "ERROR", "reason": "BAD_ID"}

        with self.lock:
            # 1) identifiant deja traite ? (IDEMPOTENCE et CONFLITS)
            known = self.processed.get(tx_id)
            if known is not None:
                if (known["src"], known["dst"], known["amount"]) == (src, dst, amount):
                    # relance identique : on rend le resultat ENREGISTRE, sans rien refaire
                    return {"id": tx_id, "status": known["status"],
                            "balances": known["balances"], "replayed": True}
                # meme id, autres donnees : refus, et aucun effet
                return {"id": tx_id, "status": "REJECTED", "reason": "ID_CONFLICT"}

            # 2) validation du format (non journalisee, l'id n'est PAS consomme)
            if src not in self.balances or dst not in self.balances or src == dst:
                return {"id": tx_id, "status": "ERROR", "reason": "BAD_ACCOUNT"}
            if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
                return {"id": tx_id, "status": "ERROR", "reason": "BAD_AMOUNT"}

            # 3) decision metier, et soldes qui en resulteraient
            status = "OK" if self.balances[src] >= amount else "INSUFFICIENT_FUNDS"
            new_balances = dict(self.balances)
            if status == "OK":
                new_balances[src] -= amount
                new_balances[dst] += amount

            # 4) ecriture durable : effet + resultat dans UNE seule ligne
            self._maybe_crash("BEFORE_LOG", tx_id)
            record = self._append({
                "type": "TX", "id": tx_id, "src": src, "dst": dst,
                "amount": amount, "status": status, "balances": new_balances,
                "ts": datetime.now(timezone.utc).isoformat(),
            }, torn=self._is_crash("TORN_WRITE", tx_id))

            # 5) memoire mise a jour par la MEME fonction que la reprise
            self._apply(record)

            # PANNE : effet deja durable, mais le client n'aura aucune reponse
            self._maybe_crash("AFTER_LOG_BEFORE_REPLY", tx_id)

            resp = {"id": tx_id, "status": status,
                    "balances": dict(self.balances), "replayed": False}
            if self._is_crash("AFTER_REPLY", tx_id):
                resp["_die"] = True           # marque interne : arret apres l'envoi
            return resp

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
            die = resp.pop("_die", False)
            f.write((json.dumps(resp) + "\n").encode())
            f.flush()
            if die:                           # ETAPE 4 : panne APRES la reponse
                bank._die("AFTER_REPLY")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--journal", default="journal.jsonl")
    ap.add_argument("--crash-at", choices=CRASH_POINTS, default=None,
                    help="simuler une panne brutale a ce point")
    ap.add_argument("--crash-id", default=None,
                    help="ne planter que sur ce identifiant de transaction")
    args = ap.parse_args()

    bank = Bank(args.journal, args.crash_at, args.crash_id)
    if args.crash_at:
        print(f"Panne programmee : {args.crash_at} (id = {args.crash_id or 'premier nouveau virement'})", flush=True)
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