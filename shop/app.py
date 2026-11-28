"""Boutique minimale : le client parcourt le catalogue, remplit un panier et commande ; l'admin gère les produits et les commandes."""
import json, os, re, secrets, socket, time
from decimal import Decimal
from functools import wraps
import psycopg, redis
from flask import Flask, abort, g, redirect, request
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest, multiprocess
from werkzeug.security import check_password_hash, generate_password_hash

APP = os.getenv("APP_NAME", "shop?")
NODE = os.getenv("NODE", "")
DBPORT = os.getenv("DB_PORT", "5432")
_HP = [h.strip() for h in os.getenv("DB_HOSTS", os.getenv("DB_HOST", "db")).split(",") if h.strip()]  # "ip" ou "ip:port"
HOSTS = [h.rsplit(":", 1)[0] for h in _HP]
PORTS = [h.rsplit(":", 1)[1] if ":" in h else DBPORT for h in _HP]
DBARGS = dict(dbname=os.getenv("DB_NAME"), user=os.getenv("DB_USER"), password=os.getenv("DB_PASSWORD"))
# Plusieurs hôtes + read-write : libpq choisit seul le serveur PRIMAIRE (les applications suivent la promotion du réplica)
CONNINFO = make_conninfo("", host=",".join(HOSTS), port=",".join(PORTS), connect_timeout=2, target_session_attrs="read-write", **DBARGS)
POOL = ConnectionPool(CONNINFO, min_size=1, max_size=int(os.getenv("DB_POOL", "3")), timeout=3, max_idle=120, check=ConnectionPool.check_connection, open=False)
POOL.open()

def make_redis():
    pw, db = os.getenv("REDIS_PASSWORD") or None, int(os.getenv("REDIS_DB", "1"))
    sents = os.getenv("REDIS_SENTINELS")
    if sents:  # haute disponibilité : Sentinel désigne le maître courant
        from redis.sentinel import Sentinel
        sl = [(x.rsplit(":", 1)[0], int(x.rsplit(":", 1)[1])) for x in sents.split(",") if x.strip()]
        sen = Sentinel(sl, sentinel_kwargs=dict(password=pw, socket_timeout=1, socket_connect_timeout=1), password=pw, db=db, socket_timeout=2, socket_connect_timeout=1, decode_responses=True)
        return sen.master_for(os.getenv("REDIS_MASTER", "hosting"))
    return redis.Redis(host=os.getenv("REDIS_HOST", "redis"), password=pw, db=db, socket_timeout=2, decode_responses=True)

R = make_redis()
REQ = Counter("shop_requests_total", "Requêtes HTTP", ["app", "status"])
CATS = ["Électronique", "Mobilier", "Chaussures", "Maison"]
ORDER_ST = ["en attente", "expédiée", "livrée", "annulée"]
SESS, USESS, CART, MAX_SESSION = "shop:sess:", "shop:usess:", "shop:cart:", 8 * 3600
NAME_RE = re.compile(r"^[a-z0-9_.-]{3,30}$")
EFF = "round(price*(100-discount)/100.0,2)"   # prix après remise
MSG = {"ok": "Enregistré.", "added": "Ajouté au panier.", "ordered": "Commande enregistrée, merci !", "stock": "Stock insuffisant pour un des produits.",
       "bad": "Valeurs invalides.", "fk": "Suppression impossible : ce produit figure dans des commandes (mettez son stock à 0).", "state": "Action impossible dans cet état.",
       "reg": "Compte créé : bienvenue.", "dup": "Ce nom d'utilisateur existe déjà."}
app = Flask(__name__)

# ───────────────────────── base de données ─────────────────────────
def q(sql, args=(), one=False):
    with POOL.connection() as c:
        cur = c.execute(sql, args)
        if cur.description is None:
            return None
        return cur.fetchone() if one else cur.fetchall()

M1 = """
CREATE TABLE IF NOT EXISTS shop_users(id serial PRIMARY KEY, username text UNIQUE NOT NULL, password_hash text NOT NULL);
CREATE TABLE IF NOT EXISTS shop_products(id serial PRIMARY KEY, name text NOT NULL, category text NOT NULL, price numeric(10,2) NOT NULL CHECK(price>=0),
  stock int NOT NULL DEFAULT 0 CHECK(stock>=0), sold int NOT NULL DEFAULT 0, discount int NOT NULL DEFAULT 0 CHECK(discount BETWEEN 0 AND 90), created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS shop_customers(id serial PRIMARY KEY, name text NOT NULL, email text, city text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS shop_orders(id serial PRIMARY KEY, customer_id int NOT NULL REFERENCES shop_customers(id), product_id int NOT NULL REFERENCES shop_products(id),
  qty int NOT NULL CHECK(qty>0), unit_price numeric(10,2) NOT NULL, status text NOT NULL DEFAULT 'en attente', created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS shop_returns(id serial PRIMARY KEY, order_id int NOT NULL REFERENCES shop_orders(id), reason text, status text NOT NULL DEFAULT 'demandé', created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS shop_reviews(id serial PRIMARY KEY, product_id int NOT NULL REFERENCES shop_products(id) ON DELETE CASCADE, author text NOT NULL,
  rating int NOT NULL CHECK(rating BETWEEN 1 AND 5), comment text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS shop_purchases(id serial PRIMARY KEY, product_id int NOT NULL REFERENCES shop_products(id), qty int NOT NULL CHECK(qty>0),
  unit_cost numeric(10,2) NOT NULL, supplier text, created_at timestamptz NOT NULL DEFAULT now());
"""
# v100 : boutique client + admin. Remplace l'ancien schéma « back-office » (clients, retours, avis, achats, commandes à un produit) ;
# sur une base neuve les DROP ne font rien. Les produits et les comptes existants sont conservés.
M100 = """
DROP TABLE IF EXISTS shop_returns, shop_reviews, shop_purchases, shop_orders, shop_customers CASCADE;
CREATE TABLE IF NOT EXISTS shop_users(id serial PRIMARY KEY, username text UNIQUE NOT NULL, password_hash text NOT NULL);
ALTER TABLE shop_users ADD COLUMN IF NOT EXISTS role text NOT NULL DEFAULT 'client';
UPDATE shop_users SET role='admin' WHERE username='admin';
CREATE TABLE IF NOT EXISTS shop_products(id serial PRIMARY KEY, name text NOT NULL, category text NOT NULL, price numeric(10,2) NOT NULL CHECK(price>=0),
  stock int NOT NULL DEFAULT 0 CHECK(stock>=0), sold int NOT NULL DEFAULT 0, discount int NOT NULL DEFAULT 0 CHECK(discount BETWEEN 0 AND 90), created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE shop_orders(id serial PRIMARY KEY, user_id int NOT NULL REFERENCES shop_users(id), total numeric(10,2) NOT NULL,
  status text NOT NULL DEFAULT 'en attente', created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE shop_order_lines(id serial PRIMARY KEY, order_id int NOT NULL REFERENCES shop_orders(id) ON DELETE CASCADE,
  product_id int NOT NULL REFERENCES shop_products(id), qty int NOT NULL CHECK(qty>0), unit_price numeric(10,2) NOT NULL);
CREATE INDEX shop_orders_user_idx ON shop_orders(user_id);
"""
MIGRATIONS = [(1, M1), (100, M100)]
PRODUCTS = [  # nom, catégorie, prix, stock, remise %
    ("Montre connectée Pulse", "Électronique", "210.50", 40, 0), ("Casque sans fil Neo", "Électronique", "155.40", 36, 20),
    ("Mini enceinte Pocket", "Électronique", "95.20", 60, 0), ("Lampe de bureau Lumi", "Mobilier", "145.90", 27, 0),
    ("Chaise ergonomique Confort", "Mobilier", "289.00", 8, 15), ("Bureau réglable Flex", "Mobilier", "540.00", 4, 0),
    ("Baskets Runner léger", "Chaussures", "130.00", 45, 0), ("Baskets Urban blanc", "Chaussures", "98.00", 15, 25),
    ("Purificateur d’air Aéro", "Maison", "175.80", 32, 10),
]

def seed(c):
    pw = os.getenv("SEED_PASSWORD")
    if not pw:
        print("SEED_PASSWORD manquant : aucun compte créé"); return
    if c.execute("SELECT count(*) FROM shop_users").fetchone()[0] == 0:
        h = generate_password_hash(pw)
        for u, r in (("admin", "admin"), ("client", "client")):
            c.execute("INSERT INTO shop_users(username,password_hash,role) VALUES (%s,%s,%s)", (u, h, r))
    if os.getenv("SEED_DEMO", "1") != "0" and c.execute("SELECT count(*) FROM shop_products").fetchone()[0] == 0:
        for n, ca, pr, st, di in PRODUCTS:
            c.execute("INSERT INTO shop_products(name,category,price,stock,discount) VALUES (%s,%s,%s,%s,%s)", (n, ca, pr, st, di))

def migrate():  # migrations versionnées ; verrou consultatif : plusieurs instances peuvent démarrer en même temps
    with POOL.connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(727402)")
        c.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version int PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
        done = {r[0] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}
        for v, sql in MIGRATIONS:
            if v not in done:
                c.execute(sql); c.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (v,))
        seed(c)

READY = False
def ensure():
    global READY
    if not READY:
        migrate(); READY = True

# ───────────────────────── outils ─────────────────────────
def ip():  # dernière valeur = celle ajoutée par HAProxy (non falsifiable par le client)
    return request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[-1].strip()

def auth(role=None):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if not g.user:
                return redirect("/login")
            if role and g.user["role"] != role:
                abort(403)
            if request.method == "POST" and not secrets.compare_digest(request.form.get("csrf", ""), g.user["csrf"]):
                abort(403)
            return f(*a, **k)
        return w
    return deco

def admin():
    return bool(g.user) and g.user["role"] == "admin"

def start_session(uid, name, to="/"):
    sid = secrets.token_urlsafe(32)
    R.setex(SESS + sid, 1800, json.dumps({"id": uid, "name": name, "csrf": secrets.token_hex(16), "t0": int(time.time())}))
    R.sadd(USESS + str(uid), sid); R.expire(USESS + str(uid), 86400)
    r = redirect(to)
    r.set_cookie("sid", sid, httponly=True, secure=True, samesite="Strict", max_age=1800)
    return r

def like(s):
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

def intp(s, lo, hi):
    try:
        v = int(s)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None

def money(s, lo=Decimal(0), hi=Decimal(1_000_000)):
    try:
        v = Decimal(str(s).replace(",", ".").strip())
    except Exception:
        return None
    return v.quantize(Decimal("0.01")) if lo <= v <= hi else None

def cart():
    return {int(k): int(v) for k, v in R.hgetall(CART + str(g.user["id"])).items()}

# ───────────────────────── cycle de requête ─────────────────────────
@app.before_request
def load():  # session dans Redis (partagée par shop1 et shop2) ; le rôle est relu en base à chaque requête
    g.user = None
    if request.path in ("/health", "/ready", "/metrics", "/api/info"):
        return
    ensure()
    t = request.cookies.get("sid")
    v = R.get(SESS + t) if t else None
    if v:
        u = json.loads(v)
        row = q("SELECT role FROM shop_users WHERE id=%s", (u["id"],), one=True)
        if not row or time.time() - u.get("t0", 0) > MAX_SESSION:
            R.delete(SESS + t)
        else:
            u["role"] = row[0]
            g.user, g.sid = u, t
            R.expire(SESS + t, 1800)

@app.after_request
def headers(r):
    r.headers["Cache-Control"] = "no-store"
    r.headers["X-Served-By"] = APP
    REQ.labels(APP, str(r.status_code)).inc()
    return r

@app.errorhandler(psycopg.OperationalError)
@app.errorhandler(redis.RedisError)
def down(e):  # base ou Redis en cours de bascule : page qui se rafraîchit seule jusqu'au retour du service
    return ('<!doctype html><html lang="fr"><meta charset="utf-8"><meta http-equiv="refresh" content="3"><title>Bascule en cours</title>'
            '<body style="font:16px system-ui;max-width:30em;margin:15vh auto;padding:0 16px"><h2>Bascule en cours…</h2>'
            f'<p>Le service reprend sur un autre serveur. Cette page se rafraîchit toute seule.</p><p style="color:#666">Réponse de {APP} ({NODE})</p></body></html>'), 503, {"Retry-After": "3"}

@app.errorhandler(403)
@app.errorhandler(404)
def denied(e):
    return page("error", code=e.code), e.code

@app.get("/health")
def health():
    return "ok"

@app.get("/ready")
def ready():  # utilisé par HAProxy : prête seulement si la base (primaire) ET Redis répondent
    ensure(); q("SELECT 1"); R.ping()
    return "ready"

@app.get("/api/info")
def info():
    return {"served_by": APP, "node": NODE, "host": socket.gethostname()}

@app.get("/metrics")
def metrics():
    if os.getenv("PROMETHEUS_MULTIPROC_DIR"):  # plusieurs workers gunicorn : on agrège les compteurs de tous les workers
        reg = CollectorRegistry(); multiprocess.MultiProcessCollector(reg)
        return generate_latest(reg), 200, {"Content-Type": CONTENT_TYPE_LATEST}
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}

# ───────────────────────── compte ─────────────────────────
@app.route("/login", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        u = request.form.get("username", "").strip().lower()[:30]
        kip, kusr = "shop:fail:ip:" + ip(), "shop:fail:u:" + ip() + ":" + u
        if int(R.get(kip) or 0) >= 20 or int(R.get(kusr) or 0) >= 5:
            err = "Trop de tentatives. Réessayez dans 5 minutes."
        else:
            row = q("SELECT id,password_hash FROM shop_users WHERE username=%s", (u,), one=True)
            if row and check_password_hash(row[1], request.form.get("password", "")):
                R.delete(kusr)
                return start_session(row[0], u)
            for k in (kip, kusr):
                R.incr(k); R.expire(k, 300)
            err = "Identifiants invalides."
    return page("login", err=err)

@app.route("/register", methods=["GET", "POST"])
def register():
    err = ""
    if request.method == "POST":
        u, p = request.form.get("username", "").strip().lower(), request.form.get("password", "")
        if not NAME_RE.match(u) or not 8 <= len(p) <= 72:
            err = "Nom : 3 à 30 caractères (lettres, chiffres, . _ -). Mot de passe : 8 caractères minimum."
        else:
            try:
                row = q("INSERT INTO shop_users(username,password_hash,role) VALUES (%s,%s,'client') RETURNING id", (u, generate_password_hash(p)), one=True)
                return start_session(row[0], u, "/?m=reg")
            except psycopg.errors.UniqueViolation:
                err = MSG["dup"]
    return page("register", err=err)

@app.post("/logout")
@auth()
def logout():
    R.delete(SESS + g.sid)
    r = redirect("/login"); r.delete_cookie("sid")
    return r

# ───────────────────────── client : catalogue, panier, commandes ─────────────────────────
@app.get("/")
def home():
    cat, s = request.args.get("cat", ""), request.args.get("q", "").strip()[:40]
    cond, p = [], []
    if cat in CATS:
        cond.append("category=%s"); p.append(cat)
    if s:
        cond.append("name ILIKE %s"); p.append(like(s))
    rows = q(f"SELECT id,name,category,price,discount,{EFF},stock FROM shop_products" + ((" WHERE " + " AND ".join(cond)) if cond else "") + " ORDER BY id", p)
    return page("home", rows=rows, cat=cat, s=s)

@app.post("/cart/add")
@auth()
def cart_add():
    pid, n = intp(request.form.get("id"), 1, 10**9), intp(request.form.get("qty", "1"), 1, 20)
    row = q("SELECT stock FROM shop_products WHERE id=%s", (pid,), one=True) if pid and n else None
    if not row or row[0] < 1:
        return redirect("/?m=stock")
    key = CART + str(g.user["id"])
    now = int(R.hget(key, pid) or 0)
    R.hset(key, pid, min(now + n, row[0], 20)); R.expire(key, 7 * 86400)
    return redirect("/?m=added")

@app.get("/cart")
@auth()
def cart_view():
    c = cart()
    rows = q(f"SELECT id,name,{EFF},stock FROM shop_products WHERE id = ANY(%s) ORDER BY id", (list(c),)) if c else []
    lines = [(r[0], r[1], r[2], c[r[0]], r[2] * c[r[0]], r[3]) for r in rows]
    return page("cart", lines=lines, total=sum((l[4] for l in lines), Decimal(0)))

@app.post("/cart/set")
@auth()
def cart_set():
    pid, n = intp(request.form.get("id"), 1, 10**9), intp(request.form.get("qty"), 0, 20)
    if pid is None or n is None:
        return redirect("/cart?m=bad")
    key = CART + str(g.user["id"])
    R.hdel(key, pid) if n == 0 else R.hset(key, pid, n)
    return redirect("/cart")

class OutOfStock(Exception):
    pass

@app.post("/checkout")
@auth()
def checkout():
    c = cart()
    if not c:
        return redirect("/cart")
    try:
        with POOL.connection() as db:  # une seule transaction : stock décrémenté et commande créée ensemble, ou rien
            lines, total = [], Decimal(0)
            for pid, n in sorted(c.items()):  # ordre fixe : pas d'interblocage entre deux commandes simultanées
                r = db.execute(f"UPDATE shop_products SET stock=stock-%s, sold=sold+%s WHERE id=%s AND stock>=%s RETURNING {EFF}", (n, n, pid, n)).fetchone()
                if not r:
                    raise OutOfStock()
                lines.append((pid, n, r[0])); total += r[0] * n
            oid = db.execute("INSERT INTO shop_orders(user_id,total) VALUES (%s,%s) RETURNING id", (g.user["id"], total)).fetchone()[0]
            for pid, n, pr in lines:
                db.execute("INSERT INTO shop_order_lines(order_id,product_id,qty,unit_price) VALUES (%s,%s,%s,%s)", (oid, pid, n, pr))
    except OutOfStock:
        return redirect("/cart?m=stock")
    R.delete(CART + str(g.user["id"]))
    return redirect("/orders?m=ordered")

@app.get("/orders")
@auth()
def orders():
    rows = q("SELECT o.id,o.status,o.total,to_char(o.created_at,'DD/MM HH24:MI'),u.username,"
             "(SELECT string_agg(p.name||' ×'||l.qty, ', ' ORDER BY l.id) FROM shop_order_lines l JOIN shop_products p ON p.id=l.product_id WHERE l.order_id=o.id) "
             "FROM shop_orders o JOIN shop_users u ON u.id=o.user_id" + ("" if admin() else " WHERE o.user_id=%s") + " ORDER BY o.id DESC LIMIT 100",
             () if admin() else (g.user["id"],))
    stats = q("SELECT count(*),coalesce(sum(total) FILTER (WHERE status<>'annulée'),0) FROM shop_orders", one=True) if admin() else None
    return page("orders", rows=rows, st=ORDER_ST, stats=stats)

def change_status(oid, new, owner=None):  # annulation = le stock est remis ; une commande annulée ne se rouvre pas
    with POOL.connection() as db:
        r = db.execute("SELECT status,user_id FROM shop_orders WHERE id=%s FOR UPDATE", (oid,)).fetchone()
        if not r or (owner and r[1] != owner):
            abort(404)
        if r[0] == "annulée" or new == r[0] or (owner and r[0] != "en attente"):
            return False
        if new == "annulée":
            db.execute("UPDATE shop_products p SET stock=p.stock+l.qty, sold=greatest(p.sold-l.qty,0) FROM shop_order_lines l WHERE l.order_id=%s AND l.product_id=p.id", (oid,))
        db.execute("UPDATE shop_orders SET status=%s WHERE id=%s", (new, oid))
    return True

@app.post("/orders/<int:i>/status")
@auth("admin")
def order_status(i):
    s = request.form.get("status", "")
    if s not in ORDER_ST:
        return redirect("/orders?m=bad")
    return redirect("/orders?m=ok" if change_status(i, s) else "/orders?m=state")

@app.post("/orders/<int:i>/cancel")
@auth()
def order_cancel(i):
    return redirect("/orders?m=ok" if change_status(i, "annulée", owner=g.user["id"]) else "/orders?m=state")

# ───────────────────────── admin : produits ─────────────────────────
@app.get("/admin")
@auth("admin")
def products():
    return page("admin", rows=q("SELECT id,name,category,price,stock,discount FROM shop_products ORDER BY id"), cats=CATS)

def read_product():
    n, c = request.form.get("name", "").strip()[:80], request.form.get("category", "")
    pr, st, di = money(request.form.get("price")), intp(request.form.get("stock"), 0, 100000), intp(request.form.get("discount", "0"), 0, 90)
    return (n, c, pr, st, di) if n and c in CATS and pr is not None and st is not None and di is not None else None

@app.post("/admin/products")
@auth("admin")
def product_create():
    v = read_product()
    if not v:
        return redirect("/admin?m=bad")
    q("INSERT INTO shop_products(name,category,price,stock,discount) VALUES (%s,%s,%s,%s,%s)", v)
    return redirect("/admin?m=ok")

@app.post("/admin/products/<int:i>")
@auth("admin")
def product_update(i):
    v = read_product()
    if not v:
        return redirect("/admin?m=bad")
    q("UPDATE shop_products SET name=%s,category=%s,price=%s,stock=%s,discount=%s WHERE id=%s", (*v, i))
    return redirect("/admin?m=ok")

@app.post("/admin/products/<int:i>/delete")
@auth("admin")
def product_delete(i):
    try:
        q("DELETE FROM shop_products WHERE id=%s", (i,))
    except psycopg.errors.ForeignKeyViolation:
        return redirect("/admin?m=fk")
    return redirect("/admin?m=ok")

# ───────────────────────── gabarit ─────────────────────────
def page(view, **k):
    n = 0
    if g.user and not admin():
        n = sum(cart().values())
    return TPL.render(view=view, app=APP, node=NODE, u=g.user, admin=admin(), n=n, cats=k.pop("cats", CATS), msg=MSG.get(request.args.get("m", "")), **k)

T = """<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>NeoBoutique</title><style>
:root{--bg:#f6f5f9;--sf:#fff;--ink:#1c1626;--mu:#665f73;--ln:#ddd8e6;--ac:#6d3fc8;--ok:#1b7a47;--wa:#a85a08;--bd:#b3261e;color-scheme:light}
@media(prefers-color-scheme:dark){:root{--bg:#141019;--sf:#1d1726;--ink:#ece8f3;--mu:#a59bb5;--ln:#33293f;--ac:#b794f6;--ok:#4cc98a;--wa:#e8a04a;--bd:#ff8a80;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
.w{max-width:1000px;margin:0 auto;padding:0 16px 40px}header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;padding:14px 0;border-bottom:1px solid var(--ln);margin-bottom:20px}
header b{font-size:1.2rem;color:var(--ac);margin-right:auto}header form{margin:0}a{color:var(--ac)}nav a{margin-right:14px}
.card{background:var(--sf);border:1px solid var(--ln);border-radius:8px;padding:16px;margin-bottom:16px;overflow-x:auto}h1{font-size:1.4rem;margin:0 0 14px}h2{font-size:1.05rem;margin:0 0 10px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px;border-bottom:1px solid var(--ln);vertical-align:top}th{color:var(--mu);font-weight:600;font-size:.85rem}
input,select,button{font:inherit;padding:8px 10px;border-radius:6px;border:1px solid var(--ln);background:var(--sf);color:var(--ink);max-width:100%}
button.p{background:var(--ac);color:var(--sf);border-color:var(--ac)}button{cursor:pointer}input[type=number]{width:6em}
.f{display:grid;gap:10px}.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.mu{color:var(--mu)}.err{color:var(--bd)}.ok{color:var(--ok)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:14px}.prod{background:var(--sf);border:1px solid var(--ln);border-radius:8px;padding:14px;display:flex;flex-direction:column;gap:6px}
.prod h3{margin:0;font-size:1rem}.price{font-size:1.15rem;font-weight:700}.old{text-decoration:line-through;color:var(--mu);font-weight:400;font-size:.9rem}.tag{color:var(--wa);font-weight:600;font-size:.85rem}
.pill{background:var(--sf);border:1px solid var(--ln);border-radius:99px;padding:2px 12px;font-size:.8rem}footer{margin-top:24px;text-align:center;font-size:.85rem}
.msg{background:var(--sf);border-left:4px solid var(--ok);padding:10px 14px;margin-bottom:16px;border-radius:4px}
</style></head><body><div class="w">
<header><b>NeoBoutique</b><nav><a href="/">Catalogue</a>{% if u and not admin %}<a href="/cart">Panier ({{ n }})</a>{% endif %}{% if u %}<a href="/orders">{{ 'Commandes' if admin else 'Mes commandes' }}</a>{% endif %}{% if admin %}<a href="/admin">Produits</a>{% endif %}</nav>
{% if u %}<span class="mu">{{ u.name }} · {{ 'admin' if admin else 'client' }}</span><form method="post" action="/logout"><input type="hidden" name="csrf" value="{{ u.csrf }}"><button>Déconnexion</button></form>
{% else %}<a href="/login">Connexion</a><a href="/register">Créer un compte</a>{% endif %}</header>
{% if msg %}<div class="msg">{{ msg }}</div>{% endif %}

{% if view == 'login' %}<div class="card" style="max-width:380px;margin:30px auto"><h1>Connexion</h1>{% if err %}<p class="err">{{ err }}</p>{% endif %}
<form class="f" method="post"><input name="username" placeholder="Nom d'utilisateur" autocomplete="username" required><input name="password" type="password" placeholder="Mot de passe" autocomplete="current-password" required>
<button class="p">Se connecter</button></form><p class="mu">Pas de compte ? <a href="/register">Créer un compte client</a></p></div>

{% elif view == 'register' %}<div class="card" style="max-width:380px;margin:30px auto"><h1>Créer un compte</h1>{% if err %}<p class="err">{{ err }}</p>{% endif %}
<form class="f" method="post"><input name="username" placeholder="Nom d'utilisateur" autocomplete="username" required><input name="password" type="password" placeholder="Mot de passe (8 caractères min.)" autocomplete="new-password" required>
<button class="p">Créer mon compte</button></form></div>

{% elif view == 'home' %}<form class="row" method="get" style="margin-bottom:16px"><input name="q" value="{{ s }}" placeholder="Rechercher" maxlength="40"><select name="cat"><option value="">Toutes les catégories</option>{% for c in cats %}<option{% if c == cat %} selected{% endif %}>{{ c }}</option>{% endfor %}</select><button>Filtrer</button></form>
<div class="grid">{% for r in rows %}<div class="prod"><h3>{{ r[1] }}</h3><span class="mu">{{ r[2] }}</span>
<div class="price">{{ r[5] }} TND{% if r[4] %} <span class="old">{{ r[3] }}</span> <span class="tag">−{{ r[4] }} %</span>{% endif %}</div>
{% if r[6] < 1 %}<span class="err">Rupture de stock</span>{% else %}{% if r[6] < 10 %}<span class="tag">Plus que {{ r[6] }}</span>{% endif %}
{% if not admin %}<form class="row" method="post" action="/cart/add" style="margin:0">{% if u %}<input type="hidden" name="csrf" value="{{ u.csrf }}">{% endif %}<input type="hidden" name="id" value="{{ r[0] }}"><input type="number" name="qty" value="1" min="1" max="20"><button class="p">Ajouter</button></form>{% endif %}{% endif %}</div>
{% else %}<p class="mu">Aucun produit.</p>{% endfor %}</div>

{% elif view == 'cart' %}<div class="card"><h1>Mon panier</h1>{% if lines %}<table><tr><th>Produit</th><th>Prix</th><th>Quantité</th><th>Sous-total</th></tr>
{% for l in lines %}<tr><td>{{ l[1] }}</td><td>{{ l[2] }} TND</td><td><form class="row" method="post" action="/cart/set" style="margin:0"><input type="hidden" name="csrf" value="{{ u.csrf }}"><input type="hidden" name="id" value="{{ l[0] }}"><input type="number" name="qty" value="{{ l[3] }}" min="0" max="20"><button>OK</button></form></td><td>{{ l[4] }} TND</td></tr>{% endfor %}
<tr><td colspan="3"><b>Total</b></td><td><b>{{ total }} TND</b></td></tr></table>
<form method="post" action="/checkout" style="margin-top:14px"><input type="hidden" name="csrf" value="{{ u.csrf }}"><button class="p">Commander (paiement à la livraison)</button></form>
{% else %}<p class="mu">Votre panier est vide. <a href="/">Voir le catalogue</a></p>{% endif %}</div>

{% elif view == 'orders' %}{% if stats %}<div class="card"><b>{{ stats[0] }}</b> commandes · chiffre d'affaires (hors annulées) : <b>{{ stats[1] }} TND</b></div>{% endif %}
<div class="card"><h1>{{ 'Commandes' if admin else 'Mes commandes' }}</h1><table><tr><th>#</th>{% if admin %}<th>Client</th>{% endif %}<th>Contenu</th><th>Total</th><th>Statut</th><th>Date</th></tr>
{% for r in rows %}<tr><td>{{ r[0] }}</td>{% if admin %}<td>{{ r[4] }}</td>{% endif %}<td>{{ r[5] }}</td><td>{{ r[2] }} TND</td>
<td>{% if admin and r[1] != 'annulée' %}<form class="row" method="post" action="/orders/{{ r[0] }}/status" style="margin:0"><input type="hidden" name="csrf" value="{{ u.csrf }}"><select name="status">{% for s in st %}<option{% if s == r[1] %} selected{% endif %}>{{ s }}</option>{% endfor %}</select><button>OK</button></form>
{% else %}{{ r[1] }}{% if not admin and r[1] == 'en attente' %} <form method="post" action="/orders/{{ r[0] }}/cancel" style="display:inline"><input type="hidden" name="csrf" value="{{ u.csrf }}"><button>Annuler</button></form>{% endif %}{% endif %}</td><td class="mu">{{ r[3] }}</td></tr>
{% else %}<tr><td colspan="6" class="mu">Aucune commande.</td></tr>{% endfor %}</table></div>

{% elif view == 'admin' %}<div class="card"><h1>Produits</h1><table><tr><th>Nom</th><th>Catégorie</th><th>Prix (TND)</th><th>Stock</th><th>Remise %</th><th></th></tr>
{% for r in rows %}<tr>
<td><input form="f{{ r[0] }}" name="name" value="{{ r[1] }}" required></td><td><select form="f{{ r[0] }}" name="category">{% for c in cats %}<option{% if c == r[2] %} selected{% endif %}>{{ c }}</option>{% endfor %}</select></td>
<td><input form="f{{ r[0] }}" name="price" value="{{ r[3] }}" size="7" required></td><td><input form="f{{ r[0] }}" type="number" name="stock" value="{{ r[4] }}" min="0" required></td><td><input form="f{{ r[0] }}" type="number" name="discount" value="{{ r[5] }}" min="0" max="90"></td>
<td><div class="row"><form id="f{{ r[0] }}" method="post" action="/admin/products/{{ r[0] }}" style="margin:0"><input type="hidden" name="csrf" value="{{ u.csrf }}"><button class="p">Enregistrer</button></form>
<form method="post" action="/admin/products/{{ r[0] }}/delete" style="margin:0"><input type="hidden" name="csrf" value="{{ u.csrf }}"><button>Supprimer</button></form></div></td></tr>{% endfor %}</table></div>
<div class="card"><h2>Ajouter un produit</h2><form class="row" method="post" action="/admin/products"><input type="hidden" name="csrf" value="{{ u.csrf }}"><input name="name" placeholder="Nom" required>
<select name="category">{% for c in cats %}<option>{{ c }}</option>{% endfor %}</select><input name="price" placeholder="Prix" size="7" required><input type="number" name="stock" placeholder="Stock" min="0" required><input type="number" name="discount" placeholder="Remise %" min="0" max="90"><button class="p">Ajouter</button></form></div>

{% elif view == 'error' %}<div class="card"><h1>{{ 'Accès refusé' if code == 403 else 'Page introuvable' }}</h1><p><a href="/">Retour</a></p></div>{% endif %}
<footer class="mu"><span class="pill">Servi par {{ app }} · {{ node }}</span></footer></div></body></html>"""
TPL = app.jinja_env.from_string(T)
