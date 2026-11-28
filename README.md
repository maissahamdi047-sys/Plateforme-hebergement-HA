# Plateforme d'hébergement — 2 VM, HA et SMCA

HelpDesk + NeoBoutique (Flask, sans JavaScript, volontairement minimaux), derrière HAProxy + keepalived, PostgreSQL 16 (réplication, **bascule automatique**), Redis + Sentinel, Prometheus/Grafana. Alignement ISO 22301 : voir `docs/SMCA.md`.

## Les deux applications (essentiel client + admin)
| | Client | Admin |
|---|---|---|
| **HelpDesk** | créer un compte, ouvrir un ticket, suivre l'état, échanger des messages | voir tous les tickets, répondre, changer le statut (ouvert / en cours / résolu), gérer les comptes (rôle, mot de passe) |
| **NeoBoutique** | parcourir le catalogue (recherche, catégorie), panier, commande (paiement à la livraison), suivre ou annuler ses commandes | gérer les produits (prix, stock, remise), suivre les commandes et leur statut |

Comptes de démo (mot de passe `SEED_PASSWORD` dans `.env`) : `admin` et `client`. Chaque page affiche en bas **« Servi par appN · vmN »** : c'est ce qui rend la bascule visible quand on rafraîchit la page.

## Architecture
```
 Clients ──► VIP (keepalived) ──► HAProxy (VM1 ou VM2)
                                     ├─► helpdesk : app1,app2 (VM1)  app3,app4 (VM2)
                                     └─► shop     : shop1 (VM1)      shop2 (VM2)
 PostgreSQL : primaire VM1 ⇄ réplica VM2 (bascule AUTOMATIQUE ≈ 10 s : db/failover.sh)
 Redis      : maître VM1 / réplica VM2, Sentinel ×3 (1 sur VM1, 2 sur VM2)
```

## Prérequis
- 2 VM Linux avec Docker + Docker Compose, firewalld, `openssl`.
- Réseau **ponté (bridged) ou host-only**, pas NAT : les VM doivent se voir entre elles et la VIP doit être libre dans le même sous-réseau. Idéalement sur deux hôtes physiques différents.
- Exemple : VM1 `192.168.1.11`, VM2 `192.168.1.12`, VIP `192.168.1.10`.

## Déploiement
Sur **VM1** :
```bash
unzip hosting-platform.zip && cd hosting-platform
scripts/setup.sh vm1 192.168.1.11 192.168.1.12 192.168.1.10
scripts/check.sh              # valide compose, HAProxy, keepalived
scripts/firewall.sh
docker compose up -d --build
scp -r .env ca user@192.168.1.12:~/hosting-platform/   # après avoir copié le dossier du projet sur VM2
```
Sur **VM2** (projet copié, `.env` et `ca/` déjà reçus) :
```bash
scripts/setup.sh vm2
scripts/check.sh
scripts/firewall.sh
docker compose up -d --build
```
Vérifier : `scripts/status.sh` sur chaque VM (bases, Redis, instances, VIP).

## Accès
- Sur le poste client, dans le fichier hosts : `192.168.1.10 helpdesk.lab.local shop.lab.local grafana.lab.local stats.lab.local` puis, pour les stats de chaque nœud, `192.168.1.11 vm1.lab.local` et `192.168.1.12 vm2.lab.local` (Windows : `C:\Windows\System32\drivers\etc\hosts`, en administrateur).
- Importer `ca/lab-ca.crt` dans les autorités de confiance du navigateur (sinon avertissement de certificat).
- https://helpdesk.lab.local — https://shop.lab.local — https://grafana.lab.local — https://stats.lab.local (nœud qui porte la VIP) — par nœud : `https://vm1.lab.local:8404`, `https://vm1.lab.local:3000` (idem vm2).
- Mots de passe : dans `.env` (`SEED_PASSWORD` pour les comptes de démo `admin` et `client` des deux applications ; `GRAFANA_PASSWORD` ; `STATS_AUTH`). Ne jamais publier `.env`.

## Exploitation
| Besoin | Commande |
|---|---|
| État | `scripts/status.sh` |
| Sauvegarde (VM2, cron) | `scripts/backup.sh` |
| Test de restauration | `scripts/test-restore.sh` |
| Restaurer | `scripts/restore.sh <helpdesk|shop> <fichier>` |
| Promouvoir le réplica (secours manuel) | `scripts/promote-db.sh` |
| Reconstruire un réplica (secours manuel) | `scripts/rebuild-replica.sh` |
| Exercice de panne | `scripts/drill.sh <app|lb|node|db>` |

## Démo (sujet : avantages du Load Balancer)
1. Ouvrir le HelpDesk, montrer l'en-tête `X-LB-Node` (curl -skI) et les stats HAProxy : répartition sur 4 instances.
2. `drill.sh app` sur une VM : aucune coupure visible, instance marquée DOWN puis UP.
3. `drill.sh lb` sur la VM porteuse de la VIP : la VIP passe à l'autre VM en quelques secondes.
4. `drill.sh node` sur **n'importe quelle VM** (même VM1, qui porte la VIP et la base primaire) : pendant la bascule la page affiche « Bascule en cours… » et se rafraîchit seule ; puis le pied de page passe à l'autre VM. Au retour de la VM, sa base se reconstruit seule en réplica.
5. Grafana : alertes `CapaciteReduite`. Montrer la fiche générée dans `drills/`.

## Tests
`tests/run.sh` (PostgreSQL et Redis locaux requis ; voir `.github/workflows/ci.yml`).

## Limites connues
Voir `docs/SMCA.md` §11. Notamment : réplication asynchrone, bascule PostgreSQL automatique mais à 2 nœuds sans témoin (une coupure réseau entre les VM peut déclencher une promotion inutile), pas de paiement en ligne (paiement à la livraison).
