"""
P3 - Transaction fantome : client de test
ETAPE 5 : envoi de virements, gestion du timeout, historique, mode concurrent.

Commandes :
  python client.py send --id TX_001 --src A --dst B --amount 30
  python client.py balances
  python client.py concurrent --workers 10 --per-worker 5 --dup 0.3 --seed 1

Chaque TENTATIVE d'envoi est ajoutee a history.jsonl, avec l'un des resultats :
  RESPONSE     le serveur a repondu (la reponse est enregistree)
  NO_RESPONSE  la demande est partie, mais aucune reponse (timeout, connexion
               coupee) : le resultat est INCONNU, ce n'est PAS un echec
  NOT_SENT     connexion impossible : la demande n'est jamais arrivee au serveur
"""
import argparse
import json
import random
import socket
import threading
import time
from datetime import datetime, timezone


class Client:
    def __init__(self, host="127.0.0.1", port=9000, history="history.jsonl", timeout=3.0):
        self.host, self.port, self.history, self.timeout = host, port, history, timeout
        self.lock = threading.Lock()
        self.counts = {}                      # id -> nombre de tentatives deja faites
        try:                                  # on reprend les compteurs des lancements precedents
            with open(history, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        i = json.loads(line)["id"]
                        self.counts[i] = self.counts.get(i, 0) + 1
        except FileNotFoundError:
            pass

    def _log(self, entry):
        with self.lock:
            with open(self.history, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    def send(self, req):
        """Envoie UNE tentative, l'enregistre dans l'historique, renvoie l'entree."""
        with self.lock:
            n = self.counts[req["id"]] = self.counts.get(req["id"], 0) + 1
        entry = {"id": req["id"], "attempt": n, "request": req,
                 "t_sent": datetime.now(timezone.utc).isoformat(),
                 "outcome": None, "response": None, "error": None}
        t0 = time.time()
        try:
            s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:                  # serveur injoignable : rien n'est parti
            entry.update(outcome="NOT_SENT", error=type(e).__name__)
        else:
            try:
                with s:
                    s.sendall((json.dumps(req) + "\n").encode())
                    line = s.makefile("rb").readline()
                if line:
                    entry.update(outcome="RESPONSE", response=json.loads(line))
                else:
                    entry.update(outcome="NO_RESPONSE", error="CONNECTION_CLOSED")
            except socket.timeout:
                entry.update(outcome="NO_RESPONSE", error="TIMEOUT")
            except OSError as e:
                entry.update(outcome="NO_RESPONSE", error=type(e).__name__)
        entry["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
        self._log(entry)
        return entry

    def transfer(self, tx_id, src, dst, amount):
        return self.send({"op": "TRANSFER", "id": tx_id, "src": src, "dst": dst, "amount": amount})

    def balances(self):
        """Interroge les soldes (n'est pas ecrit dans l'historique)."""
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        with s:
            s.sendall(b'{"op":"BALANCES"}\n')
            return json.loads(s.makefile("rb").readline())["balances"]


def describe(e):
    """Phrase d'interpretation pour l'humain."""
    if e["outcome"] == "RESPONSE":
        r = e["response"]
        extra = " (relance : resultat deja enregistre)" if r.get("replayed") else ""
        return f"REPONSE {r}{extra}"
    if e["outcome"] == "NO_RESPONSE":
        return (f"PAS DE REPONSE ({e['error']}) -> RESULTAT INCONNU, pas un echec : "
                "le virement a peut-etre eu lieu. Il faut renvoyer le MEME identifiant.")
    return f"NON ENVOYE ({e['error']}) -> la demande n'est pas arrivee au serveur"


# ---------- mode concurrent ----------
def run_concurrent(c, workers, per_worker, dup, seed):
    rng = random.Random(seed)                 # graine : meme scenario a chaque fois
    before = c.balances()
    plans = []
    for w in range(workers):
        reqs = []
        for i in range(per_worker):
            src, dst = rng.sample(sorted(before), 2)
            reqs.append((f"C{seed}_W{w}_{i}", src, dst, rng.randint(1, 20), rng.random() < dup))
        plans.append(reqs)

    results, rlock = [], threading.Lock()

    def worker(reqs):
        for tx_id, src, dst, amount, duplicate in reqs:
            out = [c.transfer(tx_id, src, dst, amount)]
            if duplicate:                     # relance du MEME virement (client impatient)
                out.append(c.transfer(tx_id, src, dst, amount))
            with rlock:
                results.extend(out)

    threads = [threading.Thread(target=worker, args=(p,)) for p in plans]
    t0 = time.time()
    [t.start() for t in threads]
    [t.join() for t in threads]
    after = c.balances()

    ok = [r["response"] for r in results if r["outcome"] == "RESPONSE"]
    print(f"{len(results)} tentatives en {time.time() - t0:.2f} s "
          f"({workers} threads, graine {seed})")
    print("  traites (replayed=false) :", sum(not r.get("replayed") for r in ok))
    print("  relances (replayed=true) :", sum(bool(r.get("replayed")) for r in ok))
    print("  sans reponse / non envoye:", len(results) - len(ok))
    print(f"  soldes avant {before} (total {sum(before.values())})")
    print(f"  soldes apres {after} (total {sum(after.values())})")
    print("  conservation du total    :", "OK" if sum(before.values()) == sum(after.values()) else "VIOLEE !")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--history", default="history.jsonl")
    ap.add_argument("--timeout", type=float, default=3.0)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("send")
    s.add_argument("--id", required=True)
    s.add_argument("--src", required=True)
    s.add_argument("--dst", required=True)
    s.add_argument("--amount", type=int, required=True)

    sub.add_parser("balances")

    c = sub.add_parser("concurrent")
    c.add_argument("--workers", type=int, default=10)
    c.add_argument("--per-worker", type=int, default=5)
    c.add_argument("--dup", type=float, default=0.3, help="probabilite de relance d'un virement")
    c.add_argument("--seed", type=int, default=1)

    a = ap.parse_args()
    cl = Client(a.host, a.port, a.history, a.timeout)

    if a.cmd == "send":
        e = cl.transfer(a.id, a.src, a.dst, a.amount)
        print(f"tentative n°{e['attempt']} de {a.id} : {describe(e)}")
    elif a.cmd == "balances":
        print(cl.balances())
    else:
        run_concurrent(cl, a.workers, a.per_worker, a.dup, a.seed)


if __name__ == "__main__":
    main()