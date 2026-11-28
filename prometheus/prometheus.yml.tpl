# Généré par scripts/setup.sh — chaque VM a son Prometheus et scrute les DEUX VM (la supervision survit à la perte d'une VM)
global:
  scrape_interval: 5s
  evaluation_interval: 5s
rule_files:
  - /etc/prometheus/alerts.yml
scrape_configs:
  - job_name: haproxy
    static_configs:
      - targets: ["@VM1_IP@:8405", "@VM2_IP@:8405"]
  - job_name: helpdesk
    static_configs:
      - targets: ["@VM1_IP@:8001", "@VM1_IP@:8002", "@VM2_IP@:8003", "@VM2_IP@:8004"]
  - job_name: shop
    static_configs:
      - targets: ["@VM1_IP@:8101", "@VM2_IP@:8102"]
