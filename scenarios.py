"""
P3 - Transaction fantome : scenarios reproductibles (ETAPE 7)

Chaque scenario :
  1. ANNONCE les resultats attendus AVANT de lancer quoi que ce soit ;
  2. lance le vrai serveur et le vrai client (processus separes) ;
  3. compare chaque observation a l'annonce : [OK] ou [ECART] ;
  4. lance le controleur independant ;
  5. sauvegarde toutes les traces dans logs/<scenario>/.

Usage :
  python scenarios.py sujet          # le cas du sujet (panne avant la reponse)
  python scenarios.py points         # les 4 points d'arret
  python scenarios.py concurrence    # 200 virements concurrents + relances + kill -9
  python scenarios.py validation     # relance pendant qu'un autre virement arrive
  python scenarios.py all            # tout
Code de sortie : 0 si aucun ecart, 1 sinon.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from client import Client, describe  # noqa: E402  (le CLIENT peut etre reutilise, pas le serveur)

PY = sys.executable
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")
CHECKER = os.path.join(HERE, "checker.py")
SERVER = os.path.join(HERE, "server.py")


def read_journal(path):
    """Lit le journal tel qu'il est sur disque : (enregistrements complets, derniere ligne tronquee ?)."""
    with open(path, "rb") as f:
        parts = f.read().split(b"\n")
    recs = []
    for raw in parts[:-1]:
        if raw.strip():
            try:
                recs.append(json.loads(raw))
            except json.JSONDecodeError:
                pass
    return recs, bool(parts[-1].strip())


class Scenario:
    def __init__(self, name, port):
        self.name, self.port, self.ecarts, self.server = name, port, 0, None
        self.dir = os.path.join(HERE, "logs", name)
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir)
        self.journal = os.path.join(self.dir, "journal.jsonl")
        self.history = os.path.join(self.dir, "history.jsonl")
        self.out = open(os.path.join(self.dir, "scenario.txt"), "w", encoding="utf-8")
        self.slog = open(os.path.join(self.dir, "server.log"), "w", encoding="utf-8")
        self.client = Client(port=port, history=self.history, timeout=2.0)

    # ---------- affichage ----------
    def say(self, text=""):
        print(text, flush=True)
        self.out.write(text + "\n")
        self.out.flush()

    def expect(self, label, cond, detail=""):
        if cond:
            self.say(f"  [OK]    {label}")
        else:
            self.say(f"  [ECART] {label} {detail}")
            self.ecarts += 1

    # ---------- serveur ----------
    def start_server(self, *extra):
        self.slog.write(f"\n--- lancement : server.py {' '.join(extra)} ---\n")
        self.server = subprocess.Popen(
            [PY, SERVER, "--port", str(self.port), "--journal", self.journal, *extra],
            stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=ENV, cwd=HERE)
        while True:
            line = self.server.stdout.readline()
            if not line:
                raise RuntimeError("le serveur s'est arrete au demarrage")
            self.slog.write(line)
            self.slog.flush()
            if "Serveur pret" in line:
                return

    def _drain(self):
        for line in self.server.stdout:
            self.slog.write(line)
        self.slog.flush()

    def wait_crash(self):
        self.server.wait(timeout=10)
        self._drain()
        return self.server.returncode

    def kill_server(self):
        if self.server and self.server.poll() is None:
            self.server.kill()                # equivalent d'un kill -9
            self.server.wait()
            self._drain()

    # ---------- controleur ----------
    def _checker(self, *extra):
        r = subprocess.run([PY, CHECKER, "--journal", self.journal, "--history", self.history, *extra],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV, cwd=HERE)
        return r.returncode, r.stdout + r.stderr

    def check(self, verbose=True):
        rc, out = self._checker("--server", f"127.0.0.1:{self.port}")
        with open(os.path.join(self.dir, "checker.txt"), "w", encoding="utf-8") as f:
            f.write(out)
        if verbose:
            self.say(out.rstrip())
        else:
            self.say(f"  controleur : {out.count('[PASS]')} regles PASS, {out.count('[FAIL]')} FAIL")
        self.expect("le controleur independant valide toutes les regles", rc == 0)

    def audit(self, tx_id):
        _, out = self._checker("--audit", tx_id)
        with open(os.path.join(self.dir, f"audit_{tx_id}.txt"), "w", encoding="utf-8") as f:
            f.write(out)
        self.say(out.rstrip())

    def finish(self):
        self.kill_server()
        self.say(f"\nRESULTAT DU SCENARIO '{self.name}' : "
                 + ("aucun ecart avec les annonces" if not self.ecarts else f"{self.ecarts} ECART(S)"))
        self.say(f"Traces : logs/{self.name}/")
        self.out.close()
        self.slog.close()
        return self.ecarts


# =====================================================================
def scenario_sujet(port):
    s = Scenario("sujet", port)
    s.say("=== SCENARIO DU SUJET : panne apres l'enregistrement, avant la reponse ===")
    s.say("Depart : A = 100, B = 50. Virement TX_001 de 30 de A vers B.\n")
    s.say("RESULTATS ATTENDUS (annonces avant lancement) :")
    s.say("  1. Le serveur plante apres le journal : le client ne recoit RIEN.")
    s.say("  2. Pourtant TX_001 est au journal (seq 2) avec soldes A=70, B=80.   [observation : ligne seq 2]")
    s.say("  3. Apres redemarrage, meme demande -> OK, replayed=true, A=70, B=80 (pas de 2e debit).")
    s.say("  4. Meme identifiant avec 35 -> REJECTED / ID_CONFLICT, soldes inchanges.")
    s.say("  5. Une seule ligne TX_001 au journal ; le controleur valide les 7 regles.\n")

    s.say("--- Lancement : serveur avec panne programmee, premier envoi ---")
    s.start_server("--crash-at", "AFTER_LOG_BEFORE_REPLY", "--crash-id", "TX_001")
    e = s.client.transfer("TX_001", "A", "B", 30)
    s.say(f"  client : {describe(e)}")
    s.expect("le client n'a recu aucune reponse", e["outcome"] == "NO_RESPONSE")
    s.expect("le serveur s'est arrete brutalement (code 1)", s.wait_crash() == 1)
    recs, _ = read_journal(s.journal)
    tx = [r for r in recs if r.get("id") == "TX_001"]
    s.expect("TX_001 est au journal a seq 2 alors que le client n'a rien recu",
             len(tx) == 1 and tx[0]["seq"] == 2)
    s.expect("soldes enregistres : A=70, B=80", bool(tx) and tx[0]["balances"] == {"A": 70, "B": 80})

    s.say("\n--- Redemarrage sans panne, relance identique ---")
    s.start_server()
    e = s.client.transfer("TX_001", "A", "B", 30)
    r = e["response"] or {}
    s.say(f"  client : {describe(e)}")
    s.expect("relance : OK, replayed=true, A=70, B=80",
             r.get("status") == "OK" and r.get("replayed") is True and r.get("balances") == {"A": 70, "B": 80})

    s.say("\n--- Meme identifiant, montant 35 ---")
    e = s.client.transfer("TX_001", "A", "B", 35)
    r = e["response"] or {}
    s.say(f"  client : {describe(e)}")
    s.expect("refus ID_CONFLICT", r.get("reason") == "ID_CONFLICT")
    s.expect("soldes inchanges A=70, B=80", s.client.balances() == {"A": 70, "B": 80})

    recs, _ = read_journal(s.journal)
    s.expect("une seule ligne TX_001 au journal", sum(r.get("id") == "TX_001" for r in recs) == 1)

    s.say("\n--- Controleur independant ---")
    s.check()
    s.say("\n--- Audit de TX_001 ---")
    s.audit("TX_001")
    return s.finish()


# =====================================================================
POINTS = {   # ce que chaque point d'arret doit produire
    "BEFORE_LOG":             dict(client="NO_RESPONSE", journal="absent",   replayed=False),
    "TORN_WRITE":             dict(client="NO_RESPONSE", journal="torn",     replayed=False),
    "AFTER_LOG_BEFORE_REPLY": dict(client="NO_RESPONSE", journal="complete", replayed=True),
    "AFTER_REPLY":            dict(client="RESPONSE",    journal="complete", replayed=True),
}


def run_point(point, port):
    exp = POINTS[point]
    s = Scenario(f"points_{point}", port)
    s.say(f"=== POINT D'ARRET {point} ===")
    s.say("ATTENDU : "
          f"client = {exp['client']} ; etat de TX_001 dans le journal apres la panne = {exp['journal']} ; "
          f"relance replayed = {exp['replayed']} ; soldes finaux A=80, B=70 ; 1 seule ligne TX_001.")
    s.start_server("--crash-at", point, "--crash-id", "TX_001")
    e0 = s.client.transfer("TX_000", "B", "A", 10)            # un autre identifiant, sans panne
    s.expect("TX_000 (autre identifiant) traite normalement", (e0["response"] or {}).get("status") == "OK")
    e1 = s.client.transfer("TX_001", "A", "B", 30)
    s.say(f"  client : {describe(e1)}")
    s.expect(f"resultat cote client = {exp['client']}", e1["outcome"] == exp["client"])
    s.expect("le serveur s'est arrete brutalement", s.wait_crash() == 1)
    recs, torn = read_journal(s.journal)
    state = "complete" if any(r.get("id") == "TX_001" for r in recs) else ("torn" if torn else "absent")
    s.expect(f"etat de TX_001 dans le journal = {exp['journal']}", state == exp["journal"], f"(observe : {state})")

    s.start_server()
    e2 = s.client.transfer("TX_001", "A", "B", 30)
    r = e2["response"] or {}
    s.say(f"  relance : {describe(e2)}")
    s.expect(f"relance : replayed = {exp['replayed']}", r.get("status") == "OK" and r.get("replayed") is exp["replayed"])
    s.expect("soldes finaux A=80, B=70", s.client.balances() == {"A": 80, "B": 70})
    recs, _ = read_journal(s.journal)
    s.expect("une seule ligne TX_001 au journal", sum(r.get("id") == "TX_001" for r in recs) == 1)
    s.check(verbose=False)
    result = dict(point=point, client=e1["outcome"], journal=state, replayed=r.get("replayed"))
    return s.finish(), result


def scenario_points(port):
    s_total, rows = 0, []
    for p in POINTS:
        ec, row = run_point(p, port)
        s_total += ec
        rows.append(row)
        print()
    print("=== RECAPITULATIF DES POINTS D'ARRET ===")
    print(f"{'point':24s} {'client':13s} {'journal apres panne':20s} relance replayed")
    for r in rows:
        print(f"{r['point']:24s} {r['client']:13s} {r['journal']:20s} {r['replayed']}")
    return s_total


# =====================================================================
def scenario_concurrence(port):
    s = Scenario("concurrence", port)
    s.say("=== CONCURRENCE : 20 threads x 10 virements, 40 % de relances, puis kill -9 ===")
    s.say("ATTENDU : total conserve (150) ; chaque identifiant a au plus une ligne au journal ;")
    s.say("          apres kill -9 et redemarrage, les soldes sont EXACTEMENT les memes ; controleur : 7/7 PASS.\n")
    s.start_server()
    r = subprocess.run([PY, os.path.join(HERE, "client.py"), "--port", str(port), "--history", s.history,
                        "concurrent", "--workers", "20", "--per-worker", "10", "--dup", "0.4", "--seed", "7"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV, cwd=HERE)
    s.say(r.stdout.rstrip())
    s.expect("conservation du total constatee par le client", "conservation du total    : OK" in r.stdout)
    recs, _ = read_journal(s.journal)
    ids = [x["id"] for x in recs if x.get("type") == "TX"]
    s.expect("aucun identifiant en double au journal", len(ids) == len(set(ids)), f"({len(ids)} lignes, {len(set(ids))} ids)")
    before = s.client.balances()
    s.kill_server()
    s.say("\n--- kill -9 puis redemarrage ---")
    s.start_server()
    s.expect(f"soldes identiques apres reprise {before}", s.client.balances() == before)
    s.check()
    return s.finish()


# =====================================================================
def scenario_validation(port):
    s = Scenario("validation", port)
    s.say("=== CAS DE VALIDATION : relance de TX_A PENDANT qu'un autre virement (TX_B) arrive ===")
    s.say("Depart : A=100, B=50. TX_A = A->B 30 (le serveur plante avant de repondre). TX_B = B->A 10.\n")
    s.say("ATTENDU :")
    s.say("  - TX_A : effet au journal malgre le silence du serveur (A=70, B=80) ;")
    s.say("  - apres redemarrage, relance de TX_A et envoi de TX_B SIMULTANES :")
    s.say("      TX_A -> replayed=true avec le resultat enregistre (A=70, B=80), TX_B -> OK replayed=false ;")
    s.say("  - soldes finaux A=80, B=70 quel que soit l'ordre ; controleur 7/7 PASS.\n")
    s.start_server("--crash-at", "AFTER_LOG_BEFORE_REPLY", "--crash-id", "TX_A")
    e = s.client.transfer("TX_A", "A", "B", 30)
    s.say(f"  client : {describe(e)}")
    s.expect("TX_A : aucune reponse", e["outcome"] == "NO_RESPONSE")
    s.wait_crash()
    recs, _ = read_journal(s.journal)
    s.expect("TX_A est pourtant au journal (A=70, B=80)",
             any(r.get("id") == "TX_A" and r.get("balances") == {"A": 70, "B": 80} for r in recs))

    s.say("\n--- Redemarrage ; deux clients en meme temps ---")
    s.start_server()
    res, barrier = {}, threading.Barrier(2)

    def go(key, tx_id, src, dst, amount):
        barrier.wait()
        res[key] = s.client.transfer(tx_id, src, dst, amount)

    t1 = threading.Thread(target=go, args=("A", "TX_A", "A", "B", 30))
    t2 = threading.Thread(target=go, args=("B", "TX_B", "B", "A", 10))
    t1.start(); t2.start(); t1.join(); t2.join()
    ra, rb = res["A"]["response"] or {}, res["B"]["response"] or {}
    s.say(f"  relance TX_A : {describe(res['A'])}")
    s.say(f"  nouveau TX_B : {describe(res['B'])}")
    s.expect("TX_A : replayed=true, resultat enregistre A=70, B=80",
             ra.get("replayed") is True and ra.get("balances") == {"A": 70, "B": 80})
    s.expect("TX_B : OK, replayed=false", rb.get("status") == "OK" and rb.get("replayed") is False)
    s.expect("soldes finaux A=80, B=70", s.client.balances() == {"A": 80, "B": 70})
    s.say("")
    s.check()
    s.say("\n--- Audit de TX_A ---")
    s.audit("TX_A")
    return s.finish()


# =====================================================================
def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=["sujet", "points", "concurrence", "validation", "all"])
    ap.add_argument("--port", type=int, default=9200, help="port TCP utilise par les scenarios")
    a = ap.parse_args()
    runs = {"sujet": scenario_sujet, "points": scenario_points,
            "concurrence": scenario_concurrence, "validation": scenario_validation}
    todo = list(runs) if a.scenario == "all" else [a.scenario]
    total = 0
    for name in todo:
        total += runs[name](a.port)
        print("\n" + "=" * 70 + "\n")
    print("BILAN GLOBAL :", "TOUS LES SCENARIOS CONFORMES AUX ANNONCES" if not total else f"{total} ECART(S)")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
