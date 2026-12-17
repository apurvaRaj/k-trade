"""deploy/nginx: the dashboard's public front (ADR-0027) keeps the login, TLS and GET-only rules."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NGINX = ROOT / "deploy" / "nginx"


def _read(name: str) -> str:
    return (NGINX / name).read_text(encoding="utf-8")


def test_https_site_requires_login_and_only_reads() -> None:
    conf = _read("algot-dashboard-https.conf")
    assert "auth_basic_user_file /etc/nginx/algot-dashboard.htpasswd;" in conf
    assert "limit_except GET HEAD {\n            deny all;" in conf
    assert "limit_req zone=algot_dashboard" in conf
    assert "proxy_pass http://127.0.0.1:8080;" in conf  # the dashboard stays on loopback
    assert 'proxy_set_header Authorization "";' in conf  # the password stops at nginx
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in conf
    assert "Strict-Transport-Security" in conf
    assert "ssl_reject_handshake on;" in conf  # bare IP or other names get nothing
    assert conf.count("server_tokens off;") == 1
    assert "@DOMAIN@" in conf


def test_port_80_serves_only_the_challenge_and_a_redirect() -> None:
    conf = _read("algot-dashboard-http.conf")
    assert "location /.well-known/acme-challenge/" in conf
    assert "return 301 https://$host$request_uri;" in conf
    assert "return 444;" in conf
    assert "proxy_pass" not in conf


def test_fail2ban_watches_failed_logins() -> None:
    jail = _read("fail2ban-algot.conf")
    assert "[nginx-http-auth]" in jail
    assert "enabled  = true" in jail
    assert "logpath  = /var/log/nginx/error.log" in jail


def test_installer_keeps_the_password_out_of_logs_and_registers_no_email() -> None:
    script = _read("install.sh")
    assert "--register-unsafely-without-email" in script
    assert "htpasswd -B -i -c" in script  # bcrypt, password on stdin, not argv
    assert "$notify" not in script  # notify.sh writes every message to the journal
    assert "-K -" in script
    assert 'chmod 0600 "$host_dir/dashboard-web-password"' in script


def test_installer_refuses_a_bad_domain() -> None:
    for bad in ("", "x", "evil;rm -rf /", "-a.duckdns.org"):
        res = subprocess.run(  # noqa: S603
            [str(NGINX / "install.sh"), bad], capture_output=True, text=True, check=False
        )
        assert res.returncode == 64, bad


def test_dashboard_still_binds_to_loopback_in_compose() -> None:
    compose = (ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"--host", "127.0.0.1", "--port", "8080"' in compose
