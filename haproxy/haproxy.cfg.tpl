# Généré par scripts/setup.sh à partir de .env  (nœud @NODE@)
global
    log stdout format raw local0
    maxconn 4000
    ssl-default-bind-options ssl-min-ver TLSv1.2 no-tls-tickets
    ssl-default-bind-ciphersuites TLS_AES_128_GCM_SHA256:TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256
    ssl-default-bind-ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384

defaults
    log global
    mode http
    option httplog
    option dontlognull
    option redispatch
    retries 2
    timeout connect 3s
    timeout client 30s
    timeout server 30s
    timeout http-request 10s
    timeout http-keep-alive 10s
    timeout check 3s
    errorfile 503 /etc/haproxy/errors/503.http

# ── HTTP -> HTTPS ──
frontend fe_http
    bind *:80
    http-request redirect scheme https code 301

# ── entrée publique (IP virtuelle @VIP@) ──
frontend fe_https
    bind *:443 ssl crt /certs/ alpn h2,http/1.1
    # aiguillage par nom de domaine (SNI + en-tête Host)
    acl h_shop    hdr(host),field(1,:) -i @DOMAIN_SHOP@
    acl h_grafana hdr(host),field(1,:) -i @DOMAIN_GRAFANA@
    acl h_stats   hdr(host),field(1,:) -i @DOMAIN_STATS@
    acl h_ops     hdr(host),field(1,:) -i @DOMAIN_GRAFANA@ @DOMAIN_STATS@
    # l'en-tête Host n'est lisible qu'à la requête : on garde le résultat dans une variable pour les règles de réponse
    http-request set-var(txn.ops) int(1) if h_ops
    acl is_ops var(txn.ops) -m found
    # limitation de débit par IP : 300 requêtes / 10 s
    stick-table type ip size 100k expire 30s store http_req_rate(10s)
    http-request track-sc0 src
    http-request deny deny_status 429 if { sc_http_req_rate(0) gt 300 }
    # /metrics n'est jamais exposé publiquement (Prometheus scrute directement les instances)
    http-request deny deny_status 404 if { path_beg /metrics }
    http-request set-header X-Forwarded-For %[src]
    http-request set-header X-Forwarded-Proto https
    http-response del-header Server
    http-response set-header X-LB-Node @NODE@
    http-response set-header Strict-Transport-Security "max-age=31536000"
    http-response set-header X-Content-Type-Options nosniff
    http-response set-header X-Frame-Options DENY unless is_ops
    http-response set-header Referrer-Policy no-referrer
    # CSP / anti-iframe : appliqués aux applications, pas à Grafana ni aux stats (qui ont besoin de JavaScript)
    http-response set-header Content-Security-Policy "default-src 'self'; style-src 'unsafe-inline'; script-src 'none'; form-action 'self'; frame-ancestors 'none'" unless is_ops
    use_backend be_shop if h_shop
    use_backend be_grafana if h_grafana
    use_backend be_stats if h_stats
    default_backend be_helpdesk

# ── Client A : HelpDesk (sessions dans Redis : aucune affinité nécessaire) ──
backend be_helpdesk
    balance roundrobin
    option httpchk
    # /ready = la base (primaire) ET Redis répondent : sinon l'instance est retirée du pool
    http-check send meth GET uri /ready ver HTTP/1.1 hdr Host @DOMAIN_HELPDESK@
    http-check expect status 200
    default-server inter 2s fall 3 rise 2 slowstart 10s on-marked-down shutdown-sessions
    server app1 @VM1_IP@:8001 check
    server app2 @VM1_IP@:8002 check
    server app3 @VM2_IP@:8003 check
    server app4 @VM2_IP@:8004 check

# ── Client B : Boutique ──
backend be_shop
    balance leastconn
    option httpchk
    http-check send meth GET uri /ready ver HTTP/1.1 hdr Host @DOMAIN_SHOP@
    http-check expect status 200
    default-server inter 2s fall 3 rise 2 slowstart 10s on-marked-down shutdown-sessions
    server shop1 @VM1_IP@:8101 check
    server shop2 @VM2_IP@:8102 check

# ── Grafana par nom de domaine : gf1 (VM1) en priorité, gf2 (VM2) en secours (chaque Grafana a sa propre base locale) ──
backend be_grafana
    option httpchk
    http-check send meth GET uri /api/health ver HTTP/1.1 hdr Host @DOMAIN_GRAFANA@
    http-check expect status 200
    # Grafana écoute en HTTPS avec le certificat du nœud ; liaison interne entre VM du labo, donc pas de vérification du certificat
    default-server inter 3s fall 3 rise 2 ssl verify none check check-ssl
    server gf1 @VM1_IP@:3000
    server gf2 @VM2_IP@:3000 backup

# ── statistiques HAProxy par nom de domaine (celles du nœud qui répond, donc de celui qui porte la VIP) ──
backend be_stats
    stats enable
    stats uri /
    stats refresh 5s
    stats auth @STATS_AUTH@

# ── supervision (accès restreint par le pare-feu aux seules VM du projet) ──
frontend fe_stats
    bind @NODE_IP@:8404 ssl crt /tls/node.pem
    stats enable
    stats uri /
    stats refresh 5s
    stats auth @STATS_AUTH@

frontend fe_prom
    bind @NODE_IP@:8405
    http-request use-service prometheus-exporter if { path /metrics }
    http-request deny

# ── sonde locale pour keepalived et le healthcheck Docker ──
frontend fe_local
    bind 127.0.0.1:8081
    monitor-uri /lb-ok
