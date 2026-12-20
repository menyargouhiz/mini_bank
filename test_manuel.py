import socket, json, sys

def ask(msg):
    s = socket.create_connection(("127.0.0.1", 9000))
    s.sendall((json.dumps(msg) + "\n").encode())
    rep = s.makefile().readline()
    s.close()
    return rep

if len(sys.argv) > 1 and sys.argv[1] == "solde":
    print(ask({"op": "BALANCES"}))
else:
    print(ask({"op": "TRANSFER", "id": "TX_001", "src": "A", "dst": "B", "amount": 30}))