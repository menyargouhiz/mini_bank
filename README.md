# P3 — Transaction fantôme : mini-banque TCP fiable

Sécurité informatique — 3LI ESSTHS 2026/2027 — Responsable de cours : Ala Eddine KHARRAT
Auteure : Menyar Gouhiz — travail individuel

## Sujet

Prolonger la mini-banque TCP du TP : un virement enregistré doit rester correct après un arrêt brutal du
serveur et un nouvel envoi par le client. Chaque demande a un identifiant, un compte source, une destination
et un montant. Le projet fournit :

- un **serveur** (`server.py`) : idempotent, journal durable, reprise après panne, pannes simulables ;
- un **client de test** (`client.py`) : timeout, historique, relances, mode concurrent ;
- un **contrôleur indépendant** (`checker.py`) : ne lit que le journal et l'historique ;
- des **scénarios reproductibles** (`scenarios.py`) dont les traces sont dans `logs/`.

## Contenu du dépôt

```
server.py      serveur TCP + journal + reprise + points d'arrêt (--crash-at)
client.py      client de test (send / balances / concurrent) -> history.jsonl
checker.py     contrôleur indépendant (7 règles + audit d'un identifiant)
scenarios.py   scénarios automatisés avec résultats annoncés avant lancement
gui.py         interface graphique simple (tkinter) qui pilote server/client/checker
logs/          journaux et rapports produits par scenarios.py
```

## Installation

Python 3.8 ou plus récent. **Aucune dépendance externe** (bibliothèque standard uniquement).
Sous Linux/macOS, remplacer `python` par `python3`.

```
python --version
```

## Commande de lancement

```
python server.py --port 9000                 # serveur (journal.jsonl créé ou relu)
python client.py send --id TX_001 --src A --dst B --amount 30
python client.py balances
python client.py concurrent --workers 20 --per-worker 10 --dup 0.4 --seed 7
python checker.py --server 127.0.0.1:9000    # contrôle complet
python checker.py --audit TX_001             # chronologie d'un identifiant
```

Les comptes de départ sont `A = 100` et `B = 50` (constante `INITIAL_BALANCES` dans `server.py`).

## Interface graphique (facultative)

```
python gui.py
```

Fenêtre unique (tkinter, déjà inclus avec Python) : démarrer ou tuer le serveur, choisir un point de panne
(`--crash-at`), envoyer un virement ou **renvoyer la même demande**, voir les soldes, le **journal en direct**,
l'historique du client et le rapport du contrôleur (bouton « Auditer l'identifiant »). L'interface ne contient
aucune logique bancaire : elle lance `server.py`, `client.py` et `checker.py`. Un envoi sans réponse y est
affiché « résultat inconnu, pas un échec ». Le texte d'aide dans la fenêtre rappelle le cas du sujet pas à pas.

## Reproduire la démonstration (exemple de test)

```
python scenarios.py all          # tous les scénarios (port 9200 par défaut)
python scenarios.py sujet        # uniquement le cas du sujet
```

Chaque scénario **annonce d'abord les résultats attendus**, lance le vrai serveur et le vrai client,
compare chaque observation à l'annonce (`[OK]` / `[ECART]`), lance le contrôleur, puis écrit ses traces
dans `logs/<scénario>/` (`scenario.txt`, `journal.jsonl`, `history.jsonl`, `checker.txt`, `audit_*.txt`,
`server.log`). Scénarios : `sujet`, `points` (les 4 pannes), `concurrence` (200 virements concurrents avec
relances, puis `kill -9`), `validation` (relance pendant qu'un autre virement arrive).

## Protocole (JSON, une ligne par message, TCP)

Le serveur lit jusqu'à `\n` : TCP est un flux d'octets, pas une suite de messages.

```
{"op":"TRANSFER","id":"TX_001","src":"A","dst":"B","amount":30}
{"op":"BALANCES"}
```
Réponses : `OK`, `INSUFFICIENT_FUNDS`, `REJECTED` + `reason: ID_CONFLICT`, `ERROR` (format invalide, non journalisé).
Le champ `replayed` indique si la réponse est une relance (résultat déjà enregistré).

## Journal (`journal.jsonl`) : seule source de vérité

Une ligne = un enregistrement. `INIT` (soldes de départ), puis un `TX` par identifiant traité, contenant
**l'effet et son résultat dans la même ligne** (statut et soldes résultants). Il n'existe donc pas d'état
« effet enregistré mais résultat perdu ». Écriture : `write` → `flush` → `os.fsync` **avant** toute
modification de la mémoire et avant la réponse au client. Les soldes en mémoire ne sont qu'un cache
reconstructible. Les refus métier (`INSUFFICIENT_FUNDS`) sont journalisés aussi, pour qu'une relance rende
la même réponse.

## Règle de reprise

Au démarrage, le serveur relit le journal ligne par ligne et rejoue chaque enregistrement avec la **même
fonction** (`_apply`) que celle du fonctionnement normal : soldes, table `id -> résultat`, numéro de séquence.

- Dernière ligne **tronquée** (sans `\n` final ou JSON invalide) : elle est supprimée (`truncate`). Cette
  demande n'a jamais été confirmée au client, qui la renverra.
- Ligne invalide **au milieu** du journal : vraie corruption, le serveur s'arrête avec une erreur plutôt que
  de deviner.

## Idempotence et conflits (sous verrou global)

| Situation | Réponse | Effet |
|---|---|---|
| Identifiant inconnu | traitement normal, `replayed:false` | 1 ligne au journal |
| Identifiant connu, mêmes `(src, dst, amount)` | résultat enregistré, `replayed:true` | aucun |
| Identifiant connu, données différentes | `REJECTED / ID_CONFLICT` | aucun |
| Format invalide | `ERROR` | aucun, l'identifiant n'est pas consommé |

## Points d'arrêt déclenchables (`--crash-at`, `--crash-id`)

Arrêt brutal par `os._exit(1)` (sans nettoyage), sur le premier nouveau virement ou sur l'identifiant donné.

| Point | Arrêt | Journal après la panne | Après redémarrage + relance |
|---|---|---|---|
| `BEFORE_LOG` | avant l'écriture | pas de ligne | traité comme nouveau (`replayed:false`) |
| `TORN_WRITE` | moitié de ligne écrite | ligne tronquée, supprimée à la reprise | traité comme nouveau |
| `AFTER_LOG_BEFORE_REPLY` | journal écrit, réponse jamais envoyée | ligne complète | effet présent, `replayed:true` |
| `AFTER_REPLY` | après l'envoi de la réponse | ligne complète | `replayed:true` |

Le cas du sujet est `AFTER_LOG_BEFORE_REPLY`.

## Contrôleur indépendant

Il n'importe ni `server.py` ni `client.py`. Il lit `journal.jsonl` et `history.jsonl` et, en option, compare
les soldes à ceux du serveur. Règles : **R1** journal bien formé ; **R2** unicité des débits ; **R3** chaque
effet rattaché à une demande ; **R4** soldes et statuts recalculés ; **R5** conservation du total ; **R6**
conflits d'identifiant ; **R7** réponses reçues cohérentes avec le journal. La section INFO indique, pour
chaque tentative sans réponse, si le journal prouve que l'effet a eu lieu. Je l'ai validé sur des journaux
volontairement falsifiés (double débit, montant modifié, ligne supprimée, soldes faux, demandes absentes).

## Cas du sujet (A = 100, B = 50)

| Étape | A | B | Preuve |
|---|---|---|---|
| Virement `TX_001` de 30 enregistré, panne avant la réponse | 70 | 80 | ligne `seq 2` du journal |
| Redémarrage, même demande renvoyée | 70 | 80 | `replayed:true`, toujours une seule ligne `TX_001` |
| Même identifiant avec 35 | 70 | 80 | `REJECTED / ID_CONFLICT`, aucun effet |

## Résultat à auditer

> « Le virement a échoué parce que le client a attendu une réponse sans en recevoir. »

**Faux.** Pour le client, trois situations donnent le même silence : panne avant le journal (`BEFORE_LOG`),
écriture tronquée (`TORN_WRITE`), et panne après le journal (`AFTER_LOG_BEFORE_REPLY`). Seule la dernière
a un effet. Seul le **journal confirmé** tranche : `python checker.py --audit TX_001` montre la tentative 1
sans réponse, la ligne `seq 2` déjà présente, puis la relance qui rend le résultat enregistré. Avant la
relance, l'état réel est « effectué », le client l'ignore ; après la relance, il le sait. Le client note
donc `NO_RESPONSE` (résultat inconnu) et jamais « échec ».

## Limites connues

- Verrou global : sûr et simple, mais un seul virement est traité à la fois (la sûreté prime sur la performance).
- Un seul fichier de journal, sans rotation ni compaction ; une seule instance de serveur.
- Comptes fixes `A` et `B`, sans authentification ni chiffrement des échanges.
- Les pannes sont simulées par `os._exit` : elles ne reproduisent pas une coupure de courant qui perdrait des
  données déjà confiées au système d'exploitation ; la garantie dépend de `fsync` et du matériel.
- Le contrôleur ne voit que les demandes présentes dans l'historique des clients de test.

## Aide extérieure

## Aide extérieure

**Outil d'IA utilisé :** Claude (Anthropic), un assistant conversationnel, pendant tout le projet.

**Ce que l'IA a fourni :**
- la proposition d'architecture : journal en ajout seul avec `fsync`, idempotence par identifiant,
  reprise par relecture du journal, points d'arrêt simulés, contrôleur indépendant ;
- les premières versions du code de `server.py`, `client.py`, `checker.py`, `scenarios.py` et `gui.py` ;
- une première version de ce README et du plan de la vidéo ;
- des explications des notions du sujet (idempotence, durabilité, reprise après panne).

**Ce que j'ai fait moi-même :**
- le choix du sujet P3 et la décision d'ajouter une interface graphique simple ;
- l'exécution et le test de chaque étape sur ma machine (Windows, VS Code) : lancement du serveur,
  du client et du contrôleur, vérification du cas du sujet (panne avant la réponse, relance identique,
  même identifiant avec le montant 35) ;
- la génération des journaux du dossier `logs/` avec `python scenarios.py all` ;
- la création du dépôt Git et GitHub, et la réalisation de la vidéo.

Le code que je rends a été exécuté sur ma machine. J'en assume la responsabilité et je peux expliquer
son fonctionnement.