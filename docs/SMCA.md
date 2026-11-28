# SMCA d'entreprise — plateforme d'hébergement multi-clients (ISO 22301)

**Sujet** : les avantages technologiques d'un Load Balancer dans la chaîne de service d'une plateforme d'hébergement relevant d'un SMCA (Système de Management de la Continuité d'Activité).
Ce document décrit comment le projet (2 VM, HAProxy + keepalived, PostgreSQL répliqué, Redis Sentinel) répond aux exigences de continuité, et **ce qui est mesuré vs. ce qui reste à prouver sur votre infrastructure**.

## 1. Périmètre (ISO 22301 §4.3)
Services : HelpDesk (helpdesk.lab.local) et NeoBoutique (shop.lab.local), hébergés pour deux clients distincts (base, rôle et préfixes Redis séparés).
Infrastructure : 2 VM (VM1, VM2) sur deux hôtes physiques distincts, une IP virtuelle (VIP).
Hors périmètre : réseau amont/Internet, DNS public, poste client, paiement en ligne (la boutique propose panier et commande, paiement à la livraison).

## 2. Rôle du Load Balancer dans la chaîne de service
| Avantage | Mise en œuvre dans le projet | Exigence SMCA servie |
|---|---|---|
| Suppression du point de défaillance unique applicatif | HAProxy répartit vers 4 instances HelpDesk (2 par VM) et 2 instances Shop (1 par VM) | Résilience, réduction du RTO |
| Détection de panne par sonde applicative | `GET /ready` (vérifie PostgreSQL et Redis) toutes les secondes ; une instance malade sort du pool | Détection et réponse rapides |
| Haute disponibilité du LB lui-même | HAProxy sur chaque VM + keepalived (VRRP, VIP unique, sans pré-emption) | Pas de SPOF sur le point d'entrée |
| Maintenance sans interruption | Arrêt d'une instance/VM : le trafic continue sur les autres | Continuité pendant les changements |
| Protection de la capacité | Rate-limit 300 req/10 s par IP, `maxconn`, page 503 contrôlée | Protection contre la saturation |
| Algorithmes adaptés | roundrobin (HelpDesk, sessions partagées Redis) ; leastconn (Shop) | Utilisation équilibrée des ressources |
| Terminaison TLS et en-têtes de sécurité | SNI par client, certificats distincts, HSTS, CSP | Sécurité de l'information |
| Observabilité | Stats HAProxy, exporter Prometheus, `X-LB-Node` | Surveillance et évaluation (§9) |

Prérequis pour que les instances soient interchangeables : sessions dans Redis (pas en mémoire locale), base partagée, migrations versionnées sous verrou.

## 3. Rôles et responsabilités (§5)
| Rôle | Responsabilité |
|---|---|
| Direction / sponsor | Valide objectifs RTO/RPO, ressources, revue annuelle |
| Responsable SMCA | Tient ce document, planifie les exercices, suit les actions |
| Exploitant | Exécute les runbooks (§6), sauvegardes, supervision |
| Clients (propriétaires de service) | Valident la criticité et les RTO/RPO de leur service |
*(À nommer : noms réels à renseigner par votre organisation.)*

## 4. Analyse d'impact (BIA) — objectifs (§8.2)
Valeurs **cibles proposées**, à faire valider par les propriétaires de service.
| Service | Criticité | RTO cible | RPO cible | Mécanisme |
|---|---|---|---|---|
| Point d'entrée (VIP + LB) | Critique | ≤ 10 s | n/a | keepalived + 2 HAProxy |
| HelpDesk (application) | Élevée | ≤ 10 s | n/a | 4 instances, sonde `/ready` |
| Sessions utilisateurs | Moyenne | ≈ 5 s | quelques s | Redis Sentinel (AOF) |
| Données (PostgreSQL) | Critique | ≤ 30 s (bascule automatique) | quelques s à ~1 min* | Réplication en flux asynchrone + `db/failover.sh` |
| Restauration après corruption | Critique | ≤ 1 h | ≤ 24 h | Sauvegarde nocturne (pg_dump) |
\* La réplication est **asynchrone** : les dernières transactions avant la panne peuvent être perdues. Pour un RPO nul il faudrait la réplication synchrone, qui coûte en latence et bloque les écritures si le réplica tombe.

## 5. Scénarios de sinistre et réponse (§8.3)
| # | Scénario | Réponse | Attendu |
|---|---|---|---|
| S1 | Une instance applicative tombe | HAProxy la retire via `/ready` | Aucune interruption visible |
| S2 | HAProxy de la VM porteuse de la VIP tombe | keepalived déplace la VIP | Coupure de l'ordre de quelques secondes |
| S3 | VM entière perdue (l'une ou l'autre) | VIP + instances de l'autre VM ; si la VM portait la base primaire, voir S4 | Capacité réduite (alerte `CapaciteReduite`) |
| S4 | VM portant le primaire PostgreSQL perdue | Promotion automatique du réplica (`db/failover.sh`) ; apps reconnectées seules | Page « Bascule en cours » qui se rafraîchit, puis service rétabli (objectif ≤ 30 s) |
| S5 | Redis maître perdu | Sentinel promeut le réplica | Mesuré : ≈ 3,3 s, sessions conservées |
| S6 | Corruption / suppression de données | Runbook R2 (restauration) | Selon sauvegarde (RPO ≤ 24 h) |
| S7 | Saturation / abus de requêtes | Rate-limit, 503 contrôlée | Service préservé pour les autres |

## 6. Runbooks (§8.4)
**R1 — Perte du primaire PostgreSQL** (automatique ; l'exploitant vérifie)
1. Le réplica constate que le primaire est injoignable depuis `FAILOVER_AFTER` s (10 par défaut) et se promeut (`docker compose logs db` : lignes `[failover]`). Il crée aussi les slots de réplication manquants.
2. Les applications se reconnectent seules au nouveau primaire ; vérifier `scripts/status.sh`.
3. Quand l'ancienne VM revient (`docker compose up -d`), son conteneur `db` détecte que l'autre nœud a une timeline plus récente, efface sa base périmée et se reconstruit en réplica (`[db] ancien primaire reconstruit en réplica`). Les écritures non répliquées avant la panne sont perdues (RPO).
4. Secours manuel si besoin : `scripts/promote-db.sh` (refuse si l'autre nœud répond encore comme primaire), `scripts/rebuild-replica.sh`.
5. Consigner l'incident (date, durée, données éventuellement perdues).

**R2 — Restauration depuis sauvegarde** (sur le primaire) : `scripts/restore.sh <helpdesk|shop> <fichier.dump>` (vérifie la somme de contrôle, demande confirmation). Puis vérifier les applications.

**R3 — Perte de la VIP** : `ip addr` sur chaque VM ; `docker compose logs keepalived` ; relancer `docker compose restart keepalived haproxy`. Vérifier que le réseau autorise VRRP (protocole 112) et l'IP virtuelle (pas de NAT).

**R4 — Reconstruction d'une VM** : cloner/réinstaller, copier `.env` et `ca/`, `scripts/setup.sh vm2`, `scripts/firewall.sh`, `docker compose up -d --build`.

## 7. Sauvegarde et restauration (§8.4)
- `scripts/backup.sh` : `pg_dump -Fc` des deux bases + rôles, somme SHA-256, rétention `BACKUP_KEEP_DAYS` (14 j). À planifier chaque nuit **sur VM2** (copie prise sur le réplica, hors de la machine primaire).
- `scripts/test-restore.sh` : restaure la dernière sauvegarde dans un PostgreSQL jetable et compare les contenus. **Mensuel**, résultat archivé comme preuve.
- Limite connue : les sauvegardes restent sur VM2 ; une copie hors site (autre site/stockage objet) est recommandée.

## 8. Exercices et preuves (§8.5)
`scripts/drill.sh <app|lb|node|db>` provoque la panne, sonde le service via la VIP chaque seconde et génère une fiche dans `drills/` (nb de sondes, échecs, durée d'indisponibilité, journal brut).
Calendrier proposé : S1/S2 chaque trimestre ; S3/S4 semestriel ; test de restauration mensuel.
**Les fiches produites par vos exercices sont vos preuves** ; ce dépôt n'en contient pas : à exécuter sur votre infrastructure.

## 9. Surveillance et évaluation (§9)
Prometheus + Grafana ; alertes : `LoadBalancerInjoignable`, `InstanceApplicativeHorsService`, `ServiceIndisponible`, `CapaciteReduite`, `ErreursServeur`, `EchecsConnexionEleves`. Journal d'audit applicatif avec purge de rétention. `scripts/status.sh` donne l'état des nœuds, bases (primaire/réplica) et Redis.

## 10. Amélioration continue — PDCA (§10)
- **Plan** : BIA, objectifs RTO/RPO, scénarios (§4–5).
- **Do** : déploiement 2 VM, runbooks, sauvegardes.
- **Check** : exercices, test de restauration, alertes, revue des fiches.
- **Act** : actions correctives consignées après chaque exercice ; revue de direction annuelle.

## 11. Risques résiduels (à accepter ou traiter)
1. Réplication asynchrone : perte possible des dernières transactions (RPO > 0).
2. Bascule PostgreSQL automatique mais **à 2 nœuds sans témoin** (pas de Patroni/etcd) : une coupure réseau entre les VM, sans panne réelle, peut provoquer une promotion inutile ; à la reprise, le nœud à la timeline ancienne s'arrête et se reconstruit, et ses écritures faites pendant la coupure sont perdues. Un 3e nœud témoin supprimerait ce risque.
3. Deux VM seulement : Redis Sentinel avec 3 sondes dont 2 sur VM2 ; la perte de VM2 laisse VM1 sans quorum de Sentinel (le maître en place continue de servir mais aucun basculement automatique n'est possible). Un 3e nœud (témoin) résoudrait cela.
4. Si les deux VM sont sur le même hôte physique, un sinistre de l'hôte les emporte toutes les deux.
5. Sauvegardes non externalisées par défaut.
6. Autorité de certification locale (laboratoire) : en production, utiliser une AC reconnue.
7. Pas d'agrégation centralisée des journaux ; pas d'ACL Redis par client.

## 12. Correspondance avec ISO 22301
| Clause | Couverture |
|---|---|
| 4 Contexte, périmètre | §1 |
| 5 Leadership, rôles | §3 |
| 6 Planification, objectifs | §4, §11 |
| 7 Support (ressources, documentation) | ce document, README, scripts |
| 8.2 BIA / risques | §4, §11 |
| 8.3 Stratégie de continuité | §2, §5 |
| 8.4 Plans et procédures | §6, §7 |
| 8.5 Exercices | §8 |
| 9 Évaluation des performances | §9, §8 |
| 10 Amélioration | §10 |

## 13. Résultats mesurés lors du développement (environnement de test mono-machine)
- Bascule PostgreSQL automatique, test local sur deux instances (hors Docker) : après l'arrêt brutal du primaire, promotion du réplica ≈ 6 s plus tard (avec `FAILOVER_AFTER=6`), slots recréés, écritures acceptées ; au redémarrage l'ancien primaire s'est reconstruit seul en réplica ; un primaire périmé (timeline plus ancienne) s'arrête de lui-même. Charge faible, donc non représentatif d'une forte charge.
- Basculement Redis Sentinel : ≈ 3,3 s, session utilisateur conservée ; l'ancien maître redémarre en réplica.
- Migrations lancées en parallèle par plusieurs instances : sans conflit.
- **Non testé ici** (environnement sans démon Docker ni HAProxy ; la bascule a été testée hors Docker, voir ci-dessus) : syntaxe HAProxy, keepalived, comportement Docker multi-hôtes. Exécuter `scripts/check.sh`, puis les exercices `drill.sh` sur vos VM.
