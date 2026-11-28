"""HelpDesk minimal : un client ouvre des tickets et suit leur traitement ; l'admin les traite et gère les comptes."""
import json, os, re, secrets, socket, time
from functools import wraps
import psycopg, redis
from flask import Flask, abort, g, redirect, request
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest, multiprocess
from werkzeug.security import check_password_hash, generate_password_hash

APP = os.getenv("APP_NAME", "app?")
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
    pw, db = os.getenv("REDIS_PASSWORD") or None, int(os.getenv("REDIS_DB", "0"))
    sents = os.getenv("REDIS_SENTINELS")
    if sents:  # haute disponibilité : Sentinel désigne le maître courant
        from redis.sentinel import Sentinel
        sl = [(x.rsplit(":", 1)[0], int(x.rsplit(":", 1)[1])) for x in sents.split(",") if x.strip()]
        sen = Sentinel(sl, sentinel_kwargs=dict(password=pw, socket_timeout=1, socket_connect_timeout=1), password=pw, db=db, socket_timeout=2, socket_connect_timeout=1, decode_responses=True)
        return sen.master_for(os.getenv("REDIS_MASTER", "hosting"))
    return redis.Redis(host=os.getenv("REDIS_HOST", "redis"), password=pw, db=db, socket_timeout=2, decode_responses=True)

R = make_redis()
REQ = Counter("helpdesk_requests_total", "Requêtes HTTP", ["app", "status"])
LOGINFAIL = Counter("helpdesk_login_failures_total", "Échecs de connexion", ["app"])
STATUS = ["ouvert", "en cours", "résolu"]
STAFF = ("admin", "agent")      # « agent » : comptes d'anciennes installations, traités comme admin
SESS, USESS, MAX_SESSION = "hd:sess:", "hd:usess:", 8 * 3600
NAME_RE = re.compile(r"^[a-z0-9_.-]{3,30}$")
MSG = {"created": "Ticket créé.", "ok": "Modification enregistrée.", "reg": "Compte créé : bienvenue.", "pw": "Mot de passe réinitialisé.",
       "bad": "Valeurs invalides.", "dup": "Ce nom d'utilisateur existe déjà."}
app = Flask(__name__)

# ───────────────────────── base de données ─────────────────────────
def q(sql, args=(), one=False):
    with POOL.connection() as c:
        cur = c.execute(sql, args)
        if cur.description is None:
            return None
        return cur.fetchone() if one else cur.fetchall()

M1 = """
CREATE TABLE users(id serial PRIMARY KEY, username text UNIQUE NOT NULL, password_hash text NOT NULL, role text NOT NULL DEFAULT 'user');
CREATE TABLE tickets(id serial PRIMARY KEY, title text NOT NULL, description text NOT NULL DEFAULT '', priority text NOT NULL DEFAULT 'moyenne',
  status text NOT NULL DEFAULT 'ouvert', author_id int NOT NULL REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(),
  assigned_to int REFERENCES users(id), first_response_at timestamptz, resolved_at timestamptz);
CREATE TABLE audit(id serial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(), username text, action text, detail text, ip text, served_by text);
CREATE TABLE ticket_comments(id serial PRIMARY KEY, ticket_id int NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
  author text NOT NULL, body text NOT NULL, internal boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX tickets_status_idx ON tickets(status);
CREATE INDEX tickets_assigned_idx ON tickets(assigned_to);
"""
MIGRATIONS = [(1, M1), (2, "CREATE INDEX audit_ts_idx ON audit(ts)")]  # schéma inchangé : les installations existantes restent compatibles
DEMO = [  # (titre, statut, auteur, il y a N heures)
    ("Impossible de se connecter au VPN", "en cours", "client1", 30), ("Imprimante réseau hors ligne", "résolu", "client1", 150),
    ("Mot de passe expiré", "résolu", "client2", 120), ("Écran noir au démarrage du poste", "ouvert", "client", 3),
    ("Nouvelle adresse e-mail à créer", "ouvert", "client2", 6), ("Accès refusé à la boutique en ligne", "en cours", "client", 20),
]

def seed(c):
    pw = os.getenv("SEED_PASSWORD")
    if not pw:
        print("SEED_PASSWORD manquant : aucun compte créé"); return
    if c.execute("SELECT count(*) FROM users").fetchone()[0] == 0:
        h = generate_password_hash(pw)
        for u, r in (("admin", "admin"), ("client", "user")):
            c.execute("INSERT INTO users(username,password_hash,role) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (u, h, r))
    if os.getenv("SEED_DEMO", "1") != "0" and c.execute("SELECT count(*) FROM tickets").fetchone()[0] == 0:
        for u in ("client1", "client2"):  # comptes de démo : mot de passe aléatoire (réinitialisable par l'admin)
            c.execute("INSERT INTO users(username,password_hash,role) VALUES (%s,%s,'user') ON CONFLICT DO NOTHING", (u, generate_password_hash(secrets.token_urlsafe(16))))
        ids = dict(c.execute("SELECT username,id FROM users").fetchall())
        for t, s, au, hrs in DEMO:
            c.execute("INSERT INTO tickets(title,description,status,author_id,created_at,resolved_at) VALUES (%s,'Ticket de démonstration.',%s,%s,now()-%s*interval '1 hour',"
                      "CASE WHEN %s::text='résolu' THEN now() END)", (t, s, ids.get(au, ids.get("admin")), hrs, s))

def migrate():  # migrations versionnées ; verrou consultatif : plusieurs instances peuvent démarrer en même temps
    with POOL.connection() as c:
        c.execute("SELECT pg_advisory_xact_lock(727401)")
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

def auth(*roles):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if not g.user:
                return redirect("/login")
            if roles and g.user["role"] not in roles:
                abort(403)
            if request.method == "POST" and not secrets.compare_digest(request.form.get("csrf", ""), g.user["csrf"]):
                abort(403)
            return f(*a, **k)
        return w
    return deco

def drop_sessions(uid, keep=None):  # déconnecte toutes les sessions d'un utilisateur (réinitialisation de mot de passe)
    for sid in R.smembers(USESS + str(uid)):
        if sid != keep:
            R.delete(SESS + sid)
    R.delete(USESS + str(uid))

def start_session(uid, name, to="/"):
    sid = secrets.token_urlsafe(32)
    R.setex(SESS + sid, 1800, json.dumps({"id": uid, "name": name, "csrf": secrets.token_hex(16), "t0": int(time.time())}))
    R.sadd(USESS + str(uid), sid); R.expire(USESS + str(uid), 86400)
    r = redirect(to)
    r.set_cookie("sid", sid, httponly=True, secure=True, samesite="Strict", max_age=1800)
    return r

def staff():
    return g.user and g.user["role"] in STAFF

# ───────────────────────── cycle de requête ─────────────────────────
@app.before_request
def load():  # session dans Redis (partagée entre toutes les instances) ; le rôle est relu en base à chaque requête
    g.user = None
    if request.path in ("/health", "/ready", "/metrics", "/api/info"):
        return
    ensure()
    t = request.cookies.get("sid")
    v = R.get(SESS + t) if t else None
    if v:
        u = json.loads(v)
        row = q("SELECT role FROM users WHERE id=%s", (u["id"],), one=True)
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
def ready():  # utilisé par HAProxy : l'instance n'est « prête » que si la base (primaire) ET Redis répondent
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
        kip, kusr = "hd:fail:ip:" + ip(), "hd:fail:u:" + ip() + ":" + u
        if int(R.get(kip) or 0) >= 20 or int(R.get(kusr) or 0) >= 5:
            err = "Trop de tentatives. Réessayez dans 5 minutes."
        else:
            row = q("SELECT id,password_hash FROM users WHERE username=%s", (u,), one=True)
            if row and check_password_hash(row[1], request.form.get("password", "")):
                R.delete(kusr)
                return start_session(row[0], u)
            for k in (kip, kusr):
                R.incr(k); R.expire(k, 300)
            LOGINFAIL.labels(APP).inc()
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
                row = q("INSERT INTO users(username,password_hash,role) VALUES (%s,%s,'user') RETURNING id", (u, generate_password_hash(p)), one=True)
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

# ───────────────────────── tickets ─────────────────────────
@app.get("/")
@auth()
def home():
    st = request.args.get("status", "")
    cond, p = [], []
    if not staff():
        cond.append("t.author_id=%s"); p.append(g.user["id"])
    base = (" WHERE " + " AND ".join(cond)) if cond else ""
    counts = dict(q("SELECT t.status,count(*) FROM tickets t" + base + " GROUP BY t.status", p))
    if st in STATUS:
        cond.append("t.status=%s"); p.append(st)
    rows = q("SELECT t.id,t.title,t.status,c.username,to_char(t.created_at,'DD/MM HH24:MI') FROM tickets t JOIN users c ON c.id=t.author_id"
             + ((" WHERE " + " AND ".join(cond)) if cond else "") + " ORDER BY t.id DESC LIMIT 100", p)
    return page("home", rows=rows, counts=counts, st=st)

@app.post("/tickets")
@auth()
def new_ticket():
    t, d = request.form.get("title", "").strip()[:100], request.form.get("description", "").strip()[:1000]
    if not t:
        return redirect("/?m=bad")
    i = q("INSERT INTO tickets(title,description,author_id) VALUES (%s,%s,%s) RETURNING id", (t, d, g.user["id"]), one=True)[0]
    return redirect(f"/tickets/{i}?m=created")

def ticket_or_404(i):
    r = q("SELECT t.id,t.title,t.description,t.status,c.username,to_char(t.created_at,'DD/MM/YYYY HH24:MI'),t.author_id FROM tickets t JOIN users c ON c.id=t.author_id WHERE t.id=%s", (i,), one=True)
    if not r or (not staff() and r[6] != g.user["id"]):
        abort(404)
    return r

@app.get("/tickets/<int:i>")
@auth()
def ticket_view(i):
    t = ticket_or_404(i)
    com = q("SELECT author,body,to_char(created_at,'DD/MM HH24:MI') FROM ticket_comments WHERE ticket_id=%s ORDER BY id", (i,))
    return page("ticket", t=t, com=com)

@app.post("/tickets/<int:i>/comment")
@auth()
def comment(i):
    ticket_or_404(i)
    b = request.form.get("body", "").strip()[:1000]
    if b:
        q("INSERT INTO ticket_comments(ticket_id,author,body) VALUES (%s,%s,%s)", (i, g.user["name"], b))
        if staff():
            q("UPDATE tickets SET first_response_at=coalesce(first_response_at,now()) WHERE id=%s", (i,))
    return redirect(f"/tickets/{i}?m=ok")

@app.post("/tickets/<int:i>/status")
@auth(*STAFF)
def set_status(i):
    ticket_or_404(i)
    s = request.form.get("status", "")
    if s not in STATUS:
        return redirect(f"/tickets/{i}?m=bad")
    q("UPDATE tickets SET status=%s, first_response_at=CASE WHEN %s::text<>'ouvert' THEN coalesce(first_response_at,now()) ELSE first_response_at END,"
      " resolved_at=CASE WHEN %s::text='résolu' THEN now() ELSE NULL END WHERE id=%s", (s, s, s, i))
    return redirect(f"/tickets/{i}?m=ok")

# ───────────────────────── administration des comptes ─────────────────────────
@app.get("/users")
@auth(*STAFF)
def users():
    return page("users", rows=q("SELECT u.id,u.username,u.role,count(t.id) FROM users u LEFT JOIN tickets t ON t.author_id=u.id GROUP BY u.id ORDER BY u.username"))

@app.post("/users/<int:i>/password")
@auth(*STAFF)
def reset_pw(i):
    p = request.form.get("password", "")
    if not 8 <= len(p) <= 72:
        return redirect("/users?m=bad")
    q("UPDATE users SET password_hash=%s WHERE id=%s", (generate_password_hash(p), i))
    drop_sessions(i)
    return redirect("/users?m=pw")

@app.post("/users/<int:i>/role")
@auth(*STAFF)
def set_role(i):
    if i == g.user["id"] or request.form.get("role") not in ("user", "admin"):  # on ne se retire pas soi-même les droits admin
        return redirect("/users?m=bad")
    q("UPDATE users SET role=%s WHERE id=%s", (request.form["role"], i))
    return redirect("/users?m=ok")

# ───────────────────────── gabarit ─────────────────────────
def page(view, **k):
    return TPL.render(view=view, app=APP, node=NODE, u=g.user, staff=staff(), status=STATUS, msg=MSG.get(request.args.get("m", "")), **k)

T = """<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>HelpDesk</title><style>
:root{--bg:#f4f6f8;--sf:#fff;--ink:#14202b;--mu:#5c6b78;--ln:#d8e0e6;--ac:#0b6a86;--ok:#1b7a47;--wa:#a85a08;--bd:#b3261e;color-scheme:light}
@media(prefers-color-scheme:dark){:root{--bg:#0f161c;--sf:#17212a;--ink:#e6eef2;--mu:#93a6b2;--ln:#2a3a46;--ac:#4cc0e0;--ok:#4cc98a;--wa:#e8a04a;--bd:#ff8a80;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
.w{max-width:900px;margin:0 auto;padding:0 16px 40px}header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;padding:14px 0;border-bottom:1px solid var(--ln);margin-bottom:20px}
header b{font-size:1.2rem;color:var(--ac);margin-right:auto}header form{margin:0}a{color:var(--ac)}nav a{margin-right:14px}
.card{background:var(--sf);border:1px solid var(--ln);border-radius:8px;padding:16px;margin-bottom:16px;overflow-x:auto}h1{font-size:1.4rem;margin:0 0 14px}h2{font-size:1.05rem;margin:0 0 10px}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px;border-bottom:1px solid var(--ln);vertical-align:top}th{color:var(--mu);font-weight:600;font-size:.85rem}
input,select,textarea,button{font:inherit;padding:8px 10px;border-radius:6px;border:1px solid var(--ln);background:var(--sf);color:var(--ink);max-width:100%}
button.p{background:var(--ac);color:var(--sf);border-color:var(--ac);cursor:pointer}button{cursor:pointer}textarea{width:100%;min-height:80px}
.f{display:grid;gap:10px}.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.mu{color:var(--mu)}.err{color:var(--bd)}.ok{color:var(--ok)}
.b{padding:2px 10px;border-radius:99px;font-size:.8rem;font-weight:600;border:1px solid var(--ln);white-space:nowrap}.s-ouvert{color:var(--wa)}.s-en-cours{color:var(--ac)}.s-résolu{color:var(--ok)}
.pill{background:var(--sf);border:1px solid var(--ln);border-radius:99px;padding:2px 12px;font-size:.8rem}footer{margin-top:24px;text-align:center;font-size:.85rem}
.msg{background:var(--sf);border-left:4px solid var(--ok);padding:10px 14px;margin-bottom:16px;border-radius:4px}.c{border-bottom:1px solid var(--ln);padding:8px 0}
</style></head><body><div class="w">
<header><b>HelpDesk</b>{% if u %}<nav><a href="/">Tickets</a>{% if staff %}<a href="/users">Utilisateurs</a>{% endif %}</nav>
<span class="mu">{{ u.name }} · {{ 'admin' if staff else 'client' }}</span>
<form method="post" action="/logout"><input type="hidden" name="csrf" value="{{ u.csrf }}"><button>Déconnexion</button></form>{% endif %}</header>
{% if msg %}<div class="msg">{{ msg }}</div>{% endif %}

{% if view == 'login' %}<div class="card" style="max-width:380px;margin:30px auto"><h1>Connexion</h1>{% if err %}<p class="err">{{ err }}</p>{% endif %}
<form class="f" method="post"><input name="username" placeholder="Nom d'utilisateur" autocomplete="username" required><input name="password" type="password" placeholder="Mot de passe" autocomplete="current-password" required>
<button class="p">Se connecter</button></form><p class="mu">Pas de compte ? <a href="/register">Créer un compte client</a></p></div>

{% elif view == 'register' %}<div class="card" style="max-width:380px;margin:30px auto"><h1>Créer un compte</h1>{% if err %}<p class="err">{{ err }}</p>{% endif %}
<form class="f" method="post"><input name="username" placeholder="Nom d'utilisateur" autocomplete="username" required><input name="password" type="password" placeholder="Mot de passe (8 caractères min.)" autocomplete="new-password" required>
<button class="p">Créer mon compte</button></form><p class="mu"><a href="/login">Déjà un compte</a></p></div>

{% elif view == 'home' %}
{% if not staff %}<div class="card"><h2>Nouveau ticket</h2><form class="f" method="post" action="/tickets"><input type="hidden" name="csrf" value="{{ u.csrf }}">
<input name="title" placeholder="Résumé du problème" maxlength="100" required><textarea name="description" placeholder="Détails (facultatif)" maxlength="1000"></textarea><div><button class="p">Envoyer</button></div></form></div>{% endif %}
<div class="card"><div class="row" style="justify-content:space-between"><h2>{{ 'Tous les tickets' if staff else 'Mes tickets' }}</h2>
<div class="row"><a href="/">Tous ({{ counts.values()|sum }})</a>{% for s in status %}<a href="/?status={{ s }}"{% if st == s %} style="font-weight:700"{% endif %}>{{ s }} ({{ counts.get(s, 0) }})</a>{% endfor %}</div></div>
<table><tr><th>#</th><th>Titre</th>{% if staff %}<th>Client</th>{% endif %}<th>Statut</th><th>Créé</th></tr>
{% for r in rows %}<tr><td>{{ r[0] }}</td><td><a href="/tickets/{{ r[0] }}">{{ r[1] }}</a></td>{% if staff %}<td>{{ r[3] }}</td>{% endif %}<td><span class="b s-{{ r[2]|replace(' ', '-') }}">{{ r[2] }}</span></td><td class="mu">{{ r[4] }}</td></tr>
{% else %}<tr><td colspan="5" class="mu">Aucun ticket.</td></tr>{% endfor %}</table></div>

{% elif view == 'ticket' %}<div class="card"><p class="mu"><a href="/">← Tickets</a></p><h1>#{{ t[0] }} · {{ t[1] }}</h1>
<p class="mu">Par {{ t[4] }} le {{ t[5] }} · <span class="b s-{{ t[3]|replace(' ', '-') }}">{{ t[3] }}</span></p><p style="white-space:pre-wrap">{{ t[2] }}</p>
{% if staff %}<form class="row" method="post" action="/tickets/{{ t[0] }}/status"><input type="hidden" name="csrf" value="{{ u.csrf }}"><select name="status">{% for s in status %}<option{% if s == t[3] %} selected{% endif %}>{{ s }}</option>{% endfor %}</select><button class="p">Changer le statut</button></form>{% endif %}</div>
<div class="card"><h2>Échanges</h2>{% for c in com %}<div class="c"><b>{{ c[0] }}</b> <span class="mu">{{ c[2] }}</span><div style="white-space:pre-wrap">{{ c[1] }}</div></div>{% else %}<p class="mu">Aucun message.</p>{% endfor %}
<form class="f" method="post" action="/tickets/{{ t[0] }}/comment" style="margin-top:12px"><input type="hidden" name="csrf" value="{{ u.csrf }}"><textarea name="body" maxlength="1000" placeholder="Votre message" required></textarea><div><button class="p">Répondre</button></div></form></div>

{% elif view == 'users' %}<div class="card"><h1>Utilisateurs</h1><table><tr><th>Compte</th><th>Rôle</th><th>Tickets</th><th>Réinitialiser le mot de passe</th></tr>
{% for r in rows %}<tr><td>{{ r[1] }}</td><td><form class="row" method="post" action="/users/{{ r[0] }}/role" style="margin:0"><input type="hidden" name="csrf" value="{{ u.csrf }}">
<select name="role"><option value="user"{% if r[2] not in ('admin','agent') %} selected{% endif %}>client</option><option value="admin"{% if r[2] in ('admin','agent') %} selected{% endif %}>admin</option></select><button>OK</button></form></td><td>{{ r[3] }}</td>
<td><form class="row" method="post" action="/users/{{ r[0] }}/password" style="margin:0"><input type="hidden" name="csrf" value="{{ u.csrf }}"><input name="password" type="password" placeholder="Nouveau mot de passe" minlength="8"><button>OK</button></form></td></tr>{% endfor %}</table></div>

{% elif view == 'error' %}<div class="card"><h1>{{ 'Accès refusé' if code == 403 else 'Page introuvable' }}</h1><p><a href="/">Retour</a></p></div>{% endif %}
<footer class="mu"><span class="pill">Servi par {{ app }} · {{ node }}</span></footer></div></body></html>"""
TPL = app.jinja_env.from_string(T)
