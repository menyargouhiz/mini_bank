"""
P3 - Transaction fantome : controleur independant
ETAPE 6 : verifie le journal du serveur et l'historique du client.

INDEPENDANCE : ce programme n'importe RIEN de server.py ni de client.py.
Il ne lit que deux fichiers (journal.jsonl, history.jsonl) et, en option,
interroge le serveur par TCP pour comparer les soldes finaux.

Usage :
  python checker.py
  python checker.py --server 127.0.0.1:9000
  python checker.py --audit TX_001
Code de sortie : 0 si toutes les regles passent, 1 sinon.
"""
import argparse
import json
import socket
import sys


# ---------- lecture des fichiers ----------
def load_jsonl(path):
    """Renvoie (objets lus, numeros de lignes illisibles, ligne finale incomplete ?)."""
    with open(path, "rb") as f:
        data = f.read()
    parts = data.split(b"\n")
    tail, body = parts[-1], parts[:-1]        # apres le dernier \n : ligne sans fin
    recs, bad = [], []
    for n, raw in enumerate(body, 1):
        if not raw.strip():
            continue
        try:
            recs.append(json.loads(raw))
        except json.JSONDecodeError:
            bad.append(n)
    return recs, bad, bool(tail.strip())


def fp(r):
    """Empreinte d'une demande : (source, destination, montant)."""
    return (r.get("src"), r.get("dst"), r.get("amount"))


def query_server(addr):
    host, port = addr.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=3) as s:
        s.sendall(b'{"op":"BALANCES"}\n')
        return json.loads(s.makefile("rb").readline())["balances"]


# ---------- rapport ----------
class Report:
    def __init__(self):
        self.rows = []

    def add(self, name, problems, info=""):
        self.rows.append((name, problems, info))

    def show(self):
        for name, problems, info in self.rows:
            print(f"[{'FAIL' if problems else 'PASS'}] {name}")
            if info:
                print(f"        {info}")
            for p in problems[:8]:
                print(f"        - {p}")
            if len(problems) > 8:
                print(f"        ... et {len(problems) - 8} autres")
        return not any(p for _, p, _ in self.rows)


def summary(e):
    if e["outcome"] == "RESPONSE":
        r = e["response"]
        if r.get("status") == "REJECTED":
            return f"reponse REJECTED ({r.get('reason')})"
        return f"reponse {r.get('status')}" + (" (replayed)" if r.get("replayed") else "")
    if e["outcome"] == "NO_RESPONSE":
        return f"AUCUNE REPONSE ({e.get('error')})"
    return f"NON ENVOYE ({e.get('error')})"


# ---------- audit d'un identifiant ----------
def audit(tx_id, txs_by_id, by_id):
    print(f"=== Audit de {tx_id} ===")
    print("Historique du client :")
    entries = by_id.get(tx_id, [])
    for e in entries:
        r = e["request"]
        print(f"  tentative {e['attempt']} : {r.get('src')}->{r.get('dst')} {r.get('amount')}  =>  {summary(e)}")
    if not entries:
        print("  (aucune demande)")
    print("Journal du serveur :")
    for t in txs_by_id.get(tx_id, []):
        print(f"  seq {t['seq']} : {t['src']}->{t['dst']} {t['amount']}  statut {t['status']}  soldes apres {t.get('balances')}")
    if tx_id not in txs_by_id:
        print("  (aucune ligne)")
    print("Conclusion :")
    if tx_id in txs_by_id:
        t = txs_by_id[tx_id][0]
        print(f"  Le virement a ete traite par le serveur (seq {t['seq']}, statut {t['status']}).")
        first_resp = next((i for i, e in enumerate(entries) if e["outcome"] == "RESPONSE"), None)
        silent = [e for i, e in enumerate(entries) if e["outcome"] == "NO_RESPONSE" and (first_resp is None or i < first_resp)]
        if silent:
            print(f"  Avant sa premiere reponse, le client a eu {len(silent)} tentative(s) sans reponse alors que "
                  "l'effet etait deja au journal : l'absence de reponse ne prouve PAS un echec.")
    else:
        print("  Aucun effet au journal : le virement n'a pas ete applique.")


# ---------- controles ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", default="journal.jsonl")
    ap.add_argument("--history", default="history.jsonl")
    ap.add_argument("--server", default=None, help="host:port pour comparer les soldes finaux")
    ap.add_argument("--audit", default=None, help="affiche la chronologie d'un identifiant")
    a = ap.parse_args()

    recs, bad, torn = load_jsonl(a.journal)
    hist, hbad, _ = load_jsonl(a.history)
    hist = [e for e in hist if e.get("request", {}).get("op") == "TRANSFER"]

    txs = [r for r in recs if r.get("type") == "TX"]
    txs_by_id = {}
    for t in txs:
        txs_by_id.setdefault(t["id"], []).append(t)
    by_id = {}
    for e in hist:
        by_id.setdefault(e["id"], []).append(e)

    if a.audit:
        audit(a.audit, txs_by_id, by_id)
        return 0

    rep = Report()

    # R1 : journal bien forme
    p = [f"ligne illisible n°{n}" for n in bad]
    if not recs or recs[0].get("type") != "INIT":
        p.append("le journal ne commence pas par INIT")
    for i, r in enumerate(recs, 1):
        if r.get("seq") != i:
            p.append(f"numero de sequence attendu {i}, trouve {r.get('seq')}")
            break
    if any(r.get("type") == "INIT" for r in recs[1:]):
        p.append("INIT apparait plus d'une fois")
    info = f"{len(recs)} enregistrements, {len(txs)} virements"
    if torn:
        info += " | derniere ligne incomplete ignoree (panne en pleine ecriture)"
    rep.add("R1 Journal bien forme (INIT, sequence continue)", p, info)
    if not recs or recs[0].get("type") != "INIT":
        rep.show()
        return 1
    init = dict(recs[0]["balances"])

    # R2 : un identifiant = au plus un effet
    p = [f"{i} : {len(v)} effets (seq {[t['seq'] for t in v]})" for i, v in txs_by_id.items() if len(v) > 1]
    rep.add("R2 Unicite des debits (un identifiant = au plus un effet)", p,
            f"{len(txs_by_id)} identifiants distincts au journal")

    # R3 : chaque effet correspond a une demande de l'historique
    p, attached = [], 0
    for t in txs:
        reqs = by_id.get(t["id"])
        if not reqs:
            p.append(f"seq {t['seq']} : {t['id']} n'a aucune demande dans l'historique")
        elif fp(t) not in {fp(e["request"]) for e in reqs}:
            p.append(f"seq {t['seq']} : {t['id']} a des donnees {fp(t)} qu'aucune demande ne contient")
        else:
            attached += 1
    rep.add("R3 Chaque effet du journal est rattache a une demande", p, f"{attached}/{len(txs)} effets rattaches")

    # R4 : soldes recalcules (decision, instantanes, jamais negatifs)
    bal, p = dict(init), []
    for t in txs:
        s, d, m = t["src"], t["dst"], t["amount"]
        if s not in bal or d not in bal:
            p.append(f"seq {t['seq']} : compte inconnu")
            continue
        expected = "OK" if bal[s] >= m else "INSUFFICIENT_FUNDS"
        if t["status"] != expected:
            p.append(f"seq {t['seq']} : statut {t['status']} mais {expected} attendu (solde de {s} = {bal[s]})")
        if t["status"] == "OK":
            bal[s] -= m
            bal[d] += m
        if min(bal.values()) < 0:
            p.append(f"seq {t['seq']} : solde negatif {bal}")
        if t.get("balances") != bal:
            p.append(f"seq {t['seq']} : soldes notes {t.get('balances')} != soldes recalcules {bal}")
    info = f"soldes recalcules depuis INIT : {bal}"
    if a.server:
        try:
            live = query_server(a.server)
            if live != bal:
                p.append(f"serveur {live} != recalcul {bal}")
            else:
                info += " | identiques a ceux du serveur"
        except OSError as e:
            p.append(f"serveur injoignable ({type(e).__name__})")
    rep.add("R4 Soldes finaux recalcules et coherents", p, info)

    # R5 : conservation du total
    total0, p = sum(init.values()), []
    if sum(bal.values()) != total0:
        p.append(f"total initial {total0} != total final {sum(bal.values())}")
    for t in txs:
        if t.get("balances") and sum(t["balances"].values()) != total0:
            p.append(f"seq {t['seq']} : total {sum(t['balances'].values())} != {total0}")
    rep.add("R5 Conservation du total", p, f"total initial {total0}, total final {sum(bal.values())}")

    # R6 : identifiant reutilise avec d'autres donnees
    p, refused = [], 0
    reused = [i for i, es in by_id.items() if len({fp(e["request"]) for e in es}) > 1]
    for e in hist:
        if e["outcome"] != "RESPONSE":
            continue
        r, jt = e["response"], txs_by_id.get(e["id"], [None])[0]
        who = f"{e['id']} tentative n°{e['attempt']}"
        if r.get("reason") == "ID_CONFLICT":
            refused += 1
            if jt and fp(e["request"]) == fp(jt):
                p.append(f"{who} : refusee comme conflit alors que ses donnees sont celles du journal")
        elif r.get("status") in ("OK", "INSUFFICIENT_FUNDS"):
            if jt is None:
                p.append(f"{who} : reponse {r['status']} sans effet au journal")
            elif fp(e["request"]) != fp(jt):
                p.append(f"{who} : acceptee avec des donnees differentes du journal")
    rep.add("R6 Conflits d'identifiant correctement refuses", p,
            f"{len(reused)} identifiant(s) reutilise(s) avec d'autres donnees, {refused} refus ID_CONFLICT")

    # R7 : les reponses recues correspondent au journal
    p = []
    for i, es in by_id.items():
        firsts = [e for e in es if e["outcome"] == "RESPONSE" and e["response"].get("replayed") is False]
        if len(firsts) > 1:
            p.append(f"{i} : {len(firsts)} reponses 'replayed=false'")
    for e in hist:
        jt = txs_by_id.get(e["id"], [None])[0]
        if e["outcome"] == "RESPONSE" and jt and fp(e["request"]) == fp(jt) and e["response"].get("status") in ("OK", "INSUFFICIENT_FUNDS"):
            r = e["response"]
            if r["status"] != jt["status"] or r.get("balances") != jt.get("balances"):
                p.append(f"{e['id']} tentative n°{e['attempt']} : reponse {r['status']} {r.get('balances')} "
                         f"!= journal {jt['status']} {jt.get('balances')}")
    rep.add("R7 Reponses recues coherentes avec le journal", p, f"{len(hist)} tentatives examinees")

    ok = rep.show()

    # tentatives sans reponse : ce que le journal prouve
    silent = [e for e in hist if e["outcome"] == "NO_RESPONSE"]
    unsent = [e for e in hist if e["outcome"] == "NOT_SENT"]
    print(f"\nINFO Tentatives sans reponse : {len(silent)} | non envoyees : {len(unsent)}")
    for e in silent[:15]:
        jt = txs_by_id.get(e["id"], [None])[0]
        if jt and fp(jt) == fp(e["request"]):
            v = f"EFFET PRESENT au journal (seq {jt['seq']}, statut {jt['status']})"
        elif jt:
            v = f"aucun effet de cette tentative (l'identifiant est lie a d'autres donnees, seq {jt['seq']})"
        else:
            v = "AUCUN EFFET au journal"
        print(f"  {e['id']} tentative n°{e['attempt']} ({e.get('error')}) -> {v}")

    print("\nRESULTAT GLOBAL :", "TOUTES LES REGLES PASSENT" if ok else "AU MOINS UNE REGLE ECHOUE")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())