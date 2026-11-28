"""Tests du HelpDesk minimal (PostgreSQL et Redis locaux requis). Usage : python3 tests/test_helpdesk.py app/app.py"""
import os, sys, re, importlib.util
for k, v in dict(DB_HOSTS="127.0.0.1", DB_NAME="hd_test", DB_USER="hd", DB_PASSWORD="pw", REDIS_HOST="127.0.0.1", REDIS_PASSWORD="rpw", REDIS_DB="0", SEED_PASSWORD="Demo-pass-1", APP_NAME="app1", NODE="vm1").items():
    os.environ.setdefault(k, v)
spec = importlib.util.spec_from_file_location("hd", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
app = m.app; app.config["TESTING"] = False
B = "https://lab.local"
fails = []
def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)
def client(u=None, pw="Demo-pass-1"):
    c = app.test_client()
    if u:
        r = c.post("/login", data=dict(username=u, password=pw), base_url=B); ok(r.status_code == 302, f"connexion {u}")
    return c
def csrf(c):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', c.get("/", base_url=B).get_data(as_text=True)).group(1)
def get(c, p, code=200, has=(), hasnt=()):
    r = c.get(p, base_url=B); t = r.get_data(as_text=True)
    ok(r.status_code == code, f"GET {p} -> {r.status_code} (attendu {code})")
    for h in has: ok(h in t, f"   contient {h!r}")
    for h in hasnt: ok(h not in t, f"   ne contient pas {h!r}")
    return t

# sondes et sécurité de base
get(app.test_client(), "/health", has=["ok"]); get(app.test_client(), "/ready", has=["ready"]); get(app.test_client(), "/api/info", has=["app1", "vm1"])
r = app.test_client().get("/", base_url=B); ok(r.status_code == 302 and "/login" in r.headers["Location"], "accueil sans session -> /login")
r = app.test_client().post("/login", data=dict(username="admin", password="mauvais"), base_url=B); ok(r.status_code == 200 and "Identifiants invalides" in r.get_data(as_text=True), "mauvais mot de passe refusé")

adm, cl = client("admin"), client("client")
# client : ne voit que ses tickets, pas les pages admin
get(cl, "/", has=["Nouveau ticket", "Mes tickets", "Écran noir au démarrage du poste", "Servi par app1"], hasnt=["Imprimante réseau hors ligne", "Utilisateurs"])
get(cl, "/users", 403); get(cl, "/tickets/1", 404)
tok = csrf(cl)
r = cl.post("/tickets", data=dict(title="Test <b>XSS</b>", description="d"), base_url=B); ok(r.status_code == 403, "POST sans CSRF refusé")
r = cl.post("/tickets", data=dict(csrf=tok, title="Test <b>XSS</b>", description="d"), base_url=B); ok(r.status_code == 302, "création ticket")
loc = r.headers["Location"]; tid = int(re.search(r"/tickets/(\d+)", loc).group(1))
get(cl, loc, has=["Ticket créé.", "&lt;b&gt;XSS&lt;/b&gt;"], hasnt=["<b>XSS</b>", "Changer le statut"])
r = cl.post("/tickets", data=dict(csrf=tok, title="  "), base_url=B); ok(r.status_code == 302 and "m=bad" in r.headers["Location"], "titre vide refusé")
r = cl.post(f"/tickets/{tid}/comment", data=dict(csrf=tok, body="Bonjour admin"), base_url=B); ok(r.status_code == 302, "commentaire client")
r = cl.post(f"/tickets/{tid}/status", data=dict(csrf=tok, status="résolu"), base_url=B); ok(r.status_code == 403, "client ne peut pas changer le statut")

# admin : voit tout, répond, change le statut
tad = csrf(adm)
get(adm, "/", has=["Tous les tickets", "Imprimante réseau hors ligne", f"Test &lt;b&gt;XSS"], hasnt=["Nouveau ticket"])
get(adm, "/?status=résolu", has=["Imprimante réseau hors ligne"], hasnt=["Écran noir"]); get(adm, "/users", has=["client1", "Réinitialiser"])
get(adm, f"/tickets/{tid}", has=["Bonjour admin", "Changer le statut"])
r = adm.post(f"/tickets/{tid}/comment", data=dict(csrf=tad, body="Pris en charge"), base_url=B); ok(r.status_code == 302, "commentaire admin")
r = adm.post(f"/tickets/{tid}/status", data=dict(csrf=tad, status="en cours"), base_url=B); ok(r.status_code == 302, "admin -> en cours")
r = adm.post(f"/tickets/{tid}/status", data=dict(csrf=tad, status="nimporte"), base_url=B); ok("m=bad" in r.headers["Location"], "statut inconnu refusé")
adm.post(f"/tickets/{tid}/status", data=dict(csrf=tad, status="résolu"), base_url=B)
row = m.q("SELECT status,resolved_at IS NOT NULL,first_response_at IS NOT NULL FROM tickets WHERE id=%s", (tid,), one=True); ok(row == ("résolu", True, True), f"statut + dates ({row})")
get(cl, f"/tickets/{tid}", has=["Pris en charge", "résolu"])

# inscription, rôles, mot de passe
c2 = app.test_client(); r = c2.post("/register", data=dict(username="nouveau", password="Motdepasse1"), base_url=B); ok(r.status_code == 302, "inscription client")
get(c2, "/", has=["nouveau · client"])
r = app.test_client().post("/register", data=dict(username="nouveau", password="Motdepasse1"), base_url=B); ok("existe déjà" in r.get_data(as_text=True), "doublon refusé")
r = app.test_client().post("/register", data=dict(username="x", password="court"), base_url=B); ok(r.status_code == 200 and "caractères" in r.get_data(as_text=True), "valeurs invalides refusées")
uid = m.q("SELECT id FROM users WHERE username='nouveau'", one=True)[0]
r = adm.post(f"/users/{uid}/password", data=dict(csrf=tad, password="Autre-mdp-12"), base_url=B); ok("m=pw" in r.headers["Location"], "réinitialisation du mot de passe")
get(c2, "/", 302)  # sessions de ce compte supprimées
client("nouveau", "Autre-mdp-12")
r = adm.post(f"/users/{uid}/role", data=dict(csrf=tad, role="admin"), base_url=B); ok("m=ok" in r.headers["Location"], "promotion admin")
aid = m.q("SELECT id FROM users WHERE username='admin'", one=True)[0]
r = adm.post(f"/users/{aid}/role", data=dict(csrf=tad, role="user"), base_url=B); ok("m=bad" in r.headers["Location"], "un admin ne se retire pas ses droits")
m.q("UPDATE users SET role='user' WHERE username='nouveau'")

# déconnexion
r = cl.post("/logout", data=dict(csrf=tok), base_url=B); ok(r.status_code == 302, "déconnexion"); get(cl, "/", 302)
print("\n%d échec(s)" % len(fails)); sys.exit(1 if fails else 0)
