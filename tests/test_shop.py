"""Tests de la boutique minimale (PostgreSQL et Redis locaux requis). Usage : python3 tests/test_shop.py shop/app.py"""
import os, sys, re, importlib.util
for k, v in dict(DB_HOSTS="127.0.0.1", DB_NAME="shop_test", DB_USER="hd", DB_PASSWORD="pw", REDIS_HOST="127.0.0.1", REDIS_PASSWORD="rpw", REDIS_DB="1", SEED_PASSWORD="Demo-pass-1", APP_NAME="shop1", NODE="vm1").items():
    os.environ.setdefault(k, v)
spec = importlib.util.spec_from_file_location("shop", sys.argv[1]); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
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
    return re.search(r'name="csrf" value="([0-9a-f]+)"', c.get("/orders", base_url=B).get_data(as_text=True)).group(1)
def get(c, p, code=200, has=(), hasnt=()):
    r = c.get(p, base_url=B); t = r.get_data(as_text=True)
    ok(r.status_code == code, f"GET {p} -> {r.status_code} (attendu {code})")
    for h in has: ok(h in t, f"   contient {h!r}")
    for h in hasnt: ok(h not in t, f"   ne contient pas {h!r}")
    return t
def stock(i): return m.q("SELECT stock FROM shop_products WHERE id=%s", (i,), one=True)[0]

get(app.test_client(), "/health", has=["ok"]); get(app.test_client(), "/ready", has=["ready"])
# catalogue public
get(app.test_client(), "/", has=["Montre connectée Pulse", "Connexion", "Servi par shop1"], hasnt=["Produits"])
get(app.test_client(), "/?cat=Chaussures", has=["Baskets Runner"], hasnt=["Montre"]); get(app.test_client(), "/?q=casque", has=["Casque sans fil"], hasnt=["Baskets"]); get(app.test_client(), "/?q=%25_%27")
r = app.test_client().post("/cart/add", data=dict(id=1), base_url=B); ok(r.status_code == 302 and "/login" in r.headers["Location"], "panier sans connexion -> /login")
get(app.test_client(), "/admin", 302); get(app.test_client(), "/orders", 302)

cl, adm = client("client"), client("admin")
get(cl, "/admin", 403); get(adm, "/cart", has=["panier"]) if False else None
pid = m.q("SELECT id FROM shop_products WHERE name LIKE 'Montre%%'", one=True)[0]; s0 = stock(pid)
tok = csrf(cl)
r = cl.post("/cart/add", data=dict(id=pid, qty=2), base_url=B); ok(r.status_code == 403, "ajout panier sans CSRF refusé")
r = cl.post("/cart/add", data=dict(csrf=tok, id=pid, qty=2), base_url=B); ok(r.status_code == 302 and "m=added" in r.headers["Location"], "ajout au panier")
get(cl, "/cart", has=["Montre connectée Pulse", "421.00 TND"])
cl.post("/cart/set", data=dict(csrf=tok, id=pid, qty=1), base_url=B); get(cl, "/cart", has=["210.50 TND"])
r = cl.post("/cart/add", data=dict(csrf=tok, id=999999, qty=1), base_url=B); ok("m=stock" in r.headers["Location"], "produit inconnu refusé")
r = cl.post("/cart/add", data=dict(csrf=tok, id=pid, qty="abc"), base_url=B); ok("m=stock" in r.headers["Location"], "quantité invalide refusée")
r = cl.post("/checkout", data=dict(csrf=tok), base_url=B); ok("m=ordered" in r.headers["Location"], "commande passée")
ok(stock(pid) == s0 - 1, f"stock décrémenté ({s0} -> {stock(pid)})")
get(cl, "/cart", has=["panier est vide"]); get(cl, "/orders", has=["Mes commandes", "Montre connectée Pulse ×1", "en attente", "Annuler"])
oid = m.q("SELECT max(id) FROM shop_orders", one=True)[0]

# rupture de stock : commande refusée, rien n'est modifié
m.q("UPDATE shop_products SET stock=1 WHERE id=%s", (pid,))
cl.post("/cart/set", data=dict(csrf=tok, id=pid, qty=2), base_url=B)
r = cl.post("/checkout", data=dict(csrf=tok), base_url=B); ok("m=stock" in r.headers["Location"], "stock insuffisant -> refus"); ok(stock(pid) == 1, "stock inchangé après refus")
cl.post("/cart/set", data=dict(csrf=tok, id=pid, qty=0), base_url=B)
m.q("UPDATE shop_products SET stock=%s WHERE id=%s", (s0 - 1, pid))

# annulation par le client : stock remis ; pas d'annulation d'une commande d'un autre
r = cl.post(f"/orders/{oid}/cancel", data=dict(csrf=tok), base_url=B); ok("m=ok" in r.headers["Location"], "annulation client"); ok(stock(pid) == s0, "stock remis après annulation")
r = cl.post(f"/orders/{oid}/cancel", data=dict(csrf=tok), base_url=B); ok("m=state" in r.headers["Location"], "double annulation refusée")
c2 = client("nouveau") if False else None
r = app.test_client().post("/register", data=dict(username="acheteur2", password="Motdepasse1"), base_url=B); ok(r.status_code == 302, "inscription client")
b = app.test_client(); b.post("/login", data=dict(username="acheteur2", password="Motdepasse1"), base_url=B); tb = csrf(b)
r = b.post(f"/orders/{oid}/cancel", data=dict(csrf=tb), base_url=B); ok(r.status_code == 404, "commande d'un autre client introuvable")
r = b.post("/register", data=dict(username="acheteur2", password="Motdepasse1"), base_url=B)
r = app.test_client().post("/register", data=dict(username="acheteur2", password="Motdepasse1"), base_url=B); ok("existe déjà" in r.get_data(as_text=True), "doublon refusé")

# admin : commandes et produits
ta = csrf(adm)
cl.post("/cart/add", data=dict(csrf=tok, id=pid, qty=1), base_url=B); cl.post("/checkout", data=dict(csrf=tok), base_url=B); oid2 = m.q("SELECT max(id) FROM shop_orders", one=True)[0]
get(adm, "/orders", has=["Commandes", "client", "chiffre d'affaires", "Montre connectée Pulse ×1"], hasnt=["Annuler"])
r = adm.post(f"/orders/{oid2}/status", data=dict(csrf=ta, status="expédiée"), base_url=B); ok("m=ok" in r.headers["Location"], "admin -> expédiée")
r = adm.post(f"/orders/{oid2}/status", data=dict(csrf=ta, status="n'importe quoi"), base_url=B); ok("m=bad" in r.headers["Location"], "statut inconnu refusé")
r = cl.post(f"/orders/{oid2}/status", data=dict(csrf=tok, status="livrée"), base_url=B); ok(r.status_code == 403, "client ne change pas le statut")
r = cl.post(f"/orders/{oid2}/cancel", data=dict(csrf=tok), base_url=B); ok("m=state" in r.headers["Location"], "client ne peut plus annuler une commande expédiée")
get(adm, "/admin", has=["Produits", "Ajouter un produit", "Montre connectée Pulse"])
r = adm.post("/admin/products", data=dict(csrf=ta, name="Test <b>x</b>", category="Maison", price="12,5", stock="3", discount="10"), base_url=B); ok("m=ok" in r.headers["Location"], "création produit")
npid = m.q("SELECT max(id) FROM shop_products", one=True)[0]
get(adm, "/", has=["Test &lt;b&gt;x&lt;/b&gt;", "11.25"], hasnt=["<b>x</b>"])
r = adm.post(f"/admin/products/{npid}", data=dict(csrf=ta, name="Test", category="Maison", price="20", stock="0", discount="0"), base_url=B); ok("m=ok" in r.headers["Location"], "modification produit"); get(adm, "/", has=["Rupture de stock"])
r = adm.post(f"/admin/products/{npid}", data=dict(csrf=ta, name="Test", category="Maison", price="-5", stock="0"), base_url=B); ok("m=bad" in r.headers["Location"], "prix négatif refusé")
r = adm.post(f"/admin/products/{npid}/delete", data=dict(csrf=ta), base_url=B); ok("m=ok" in r.headers["Location"], "suppression produit")
r = adm.post(f"/admin/products/{pid}/delete", data=dict(csrf=ta), base_url=B); ok("m=fk" in r.headers["Location"], "suppression refusée si commandé")
print("\n%d échec(s)" % len(fails)); sys.exit(1 if fails else 0)
