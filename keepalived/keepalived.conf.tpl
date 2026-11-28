# Généré par scripts/setup.sh  (nœud @NODE@)
global_defs {
    router_id @NODE@
    enable_script_security
    script_user root
}

vrrp_script chk_lb {
    script "/usr/local/bin/check_lb.sh"
    interval 2
    timeout 2
    fall 2
    rise 2
}

vrrp_instance VI_HOSTING {
    state BACKUP
    interface @IFACE@
    virtual_router_id @VRID@
    priority @KEEPALIVED_PRIORITY@
    advert_int 1
    unicast_src_ip @NODE_IP@       # VRRP en unicast : fonctionne sur les réseaux de VM sans multicast
    unicast_peer {
        @PEER_IP@
    }
    authentication {
        auth_type PASS
        auth_pass @VRRP_PASS@
    }
    virtual_ipaddress {
        @VIP@/@VIP_PREFIX@ dev @IFACE@
    }
    track_script {
        chk_lb
    }
    notify /usr/local/bin/notify.sh
}
