from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "deploy" / "scripts"
APPLY = SCRIPTS / "apply_egress_guard.sh"
INSTALL = SCRIPTS / "install_egress_guard.sh"
CHECK = SCRIPTS / "check_egress_firewall.sh"


def _write_config(path: Path, **overrides: str) -> None:
    values = {
        "EGRESS_SUBNET": "172.31.240.0/24",
        "PROXY_CORE_IP": "TAILNET_PROXY_IP",
        "PROXY_PORTS": "8080,8081",
        "DOCKER_NETWORK": "intelligence-egress",
        "BRIDGE_NAME": "br-intel-egress",
        "BACKPLANE_BRIDGE": "br-intel-back",
        "EGRESS_INTERFACE": "tailscale0",
    }
    values.update(overrides)
    path.write_text(
        "".join(f"{key}='{value}'\n" for key, value in values.items()),
        encoding="utf-8",
    )
    path.chmod(0o600)


@pytest.mark.parametrize("script", [APPLY, INSTALL, CHECK])
def test_egress_guard_shell_syntax(script: Path) -> None:
    subprocess.run(["sh", "-n", str(script)], check=True)


def test_egress_guard_accepts_production_defaults(tmp_path: Path) -> None:
    config = tmp_path / "guard.conf"
    _write_config(config)

    completed = subprocess.run(
        ["sh", str(APPLY), "validate", str(config)],
        check=True,
        capture_output=True,
        text=True,
    )

    assert "configuration OK" in completed.stdout


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("EGRESS_SUBNET", "172.31.240.1/24"),
        ("EGRESS_SUBNET", "2001:db8::/64"),
        ("PROXY_CORE_IP", "example.invalid"),
        ("PROXY_PORTS", "0,8080"),
        ("PROXY_PORTS", "8080,8080"),
        ("DOCKER_NETWORK", "network;touch-bad"),
        ("BRIDGE_NAME", "bridge-name-is-too-long"),
        ("BACKPLANE_BRIDGE", "backplane;bad"),
        ("EGRESS_INTERFACE", "tailscale interface"),
        ("BACKPLANE_BRIDGE", "br-intel-egress"),
        ("EGRESS_INTERFACE", "br-intel-egress"),
    ],
)
def test_egress_guard_rejects_invalid_configuration(
    tmp_path: Path, key: str, value: str
) -> None:
    config = tmp_path / "guard.conf"
    _write_config(config, **{key: value})

    completed = subprocess.run(
        ["sh", str(APPLY), "validate", str(config)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode != 0


def test_egress_guard_rejects_group_writable_root_config(tmp_path: Path) -> None:
    config = tmp_path / "guard.conf"
    _write_config(config)
    config.chmod(0o620)

    completed = subprocess.run(
        ["sh", str(APPLY), "validate", str(config)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode != 0
    assert "mode must be exactly 0600" in completed.stderr


def test_native_guard_is_early_and_binds_allow_to_tailscale() -> None:
    source = APPLY.read_text(encoding="utf-8")

    assert (
        "add chain inet $NFT_TABLE $NFT_FORWARD_CHAIN "
        "{ type filter hook forward priority -150; policy accept; }"
    ) in source
    assert (
        "add chain inet $NFT_TABLE $NFT_INPUT_CHAIN "
        "{ type filter hook input priority -150; policy accept; }"
    ) in source
    assert (
        'iifname "$BRIDGE_NAME" ip saddr $EGRESS_SUBNET '
        'oifname "$EGRESS_INTERFACE" ip daddr $PROXY_CORE_IP tcp dport'
    ) in source
    assert (
        'iifname "$BRIDGE_NAME" counter reject with icmpx type admin-prohibited'
        in source
    )
    assert (
        '-s "$EGRESS_SUBNET" -d "$PROXY_CORE_IP/32" -o "$EGRESS_INTERFACE"'
        in source
    )


def test_guard_has_source_fallback_backplane_and_host_input_policy() -> None:
    source = APPLY.read_text(encoding="utf-8")

    assert "intelligence-egress-allow-source-fallback" in source
    assert "intelligence-egress-reject-source-fallback" in source
    assert (
        'iifname "$BACKPLANE_BRIDGE" oifname "$BACKPLANE_BRIDGE" '
        'counter accept comment "intelligence-backplane-same-bridge"'
    ) in source
    assert "intelligence-backplane-reject-out" in source
    assert "intelligence-backplane-reject-in" in source
    assert "intelligence-host-allow-replies" in source
    assert "intelligence-host-reject-new" in source
    assert '-m conntrack --ctstate ESTABLISHED,RELATED -j RETURN' in source
    assert '-m conntrack --ctstate NEW -j REJECT' in source


def test_docker_defense_uses_dispatch_egress_and_host_chains() -> None:
    source = APPLY.read_text(encoding="utf-8")

    assert 'iptables -w 5 -I DOCKER-USER 1 -j "$IPTABLES_DISPATCH_CHAIN"' in source
    assert '-i "$BRIDGE_NAME" -j "$IPTABLES_EGRESS_CHAIN"' in source
    assert '-s "$EGRESS_SUBNET" -j "$IPTABLES_EGRESS_CHAIN"' in source
    assert '-i "$BACKPLANE_BRIDGE" -o "$BACKPLANE_BRIDGE" -j RETURN' in source
    assert '-i "$BACKPLANE_BRIDGE" -j REJECT' in source
    assert '-o "$BACKPLANE_BRIDGE" -j REJECT' in source
    assert 'iptables -w 5 -I INPUT 1 -i "$BRIDGE_NAME"' in source
    assert 'iptables -w 5 -I INPUT 1 -i "$BACKPLANE_BRIDGE"' in source


def test_guard_has_no_stale_undefined_chain_variables() -> None:
    source = APPLY.read_text(encoding="utf-8")

    assert "$NFT_CHAIN" not in source
    assert "$IPTABLES_CHAIN" not in source


def test_network_is_created_with_fixed_bridge_ipv6_off_and_icc_off() -> None:
    source = APPLY.read_text(encoding="utf-8")

    assert '--opt "com.docker.network.bridge.name=$BRIDGE_NAME"' in source
    assert '--opt "com.docker.network.bridge.enable_icc=false"' in source
    assert '"com.docker.network.bridge.enable_icc"' in source
    assert '[ "$actual_icc" = false ]' in source


def test_remove_is_scoped_to_exact_owned_jumps_and_chains() -> None:
    source = APPLY.read_text(encoding="utf-8")

    assert "delete_exact_rule_all DOCKER-USER -j" in source
    assert 'delete_exact_rule_all INPUT -i "$BRIDGE_NAME"' in source
    assert 'delete_owned_chain "$IPTABLES_DISPATCH_CHAIN"' in source
    assert "iptables -w 5 -F DOCKER-USER" not in source
    assert "iptables -w 5 -F INPUT" not in source


def test_systemd_ordering_reasserts_guard_after_every_docker_start() -> None:
    source = INSTALL.read_text(encoding="utf-8")

    assert "After=local-fs.target nftables.service" in source
    assert "Before=network-pre.target docker.service" in source
    assert "Requires=intelligence-egress-guard.service" in source
    assert "After=intelligence-egress-guard.service" in source
    assert "ExecStartPost=$INSTALL_HELPER apply-docker $CONFIG_PATH" in source
    assert "systemctl restart intelligence-egress-guard.service" in source
    assert "systemctl restart docker" not in source


def test_installer_persists_all_policy_inputs_as_root_owned_config() -> None:
    source = INSTALL.read_text(encoding="utf-8")

    for key in (
        "EGRESS_SUBNET",
        "PROXY_CORE_IP",
        "PROXY_PORTS",
        "DOCKER_NETWORK",
        "BRIDGE_NAME",
        "BACKPLANE_BRIDGE",
        "EGRESS_INTERFACE",
    ):
        assert f'printf "{key}=' in source
    assert 'install -o root -g root -m 0600' in source
    assert 'stat -c \'%u:%g:%a\'' in source


def test_checker_covers_route_network_native_and_iptables_layers() -> None:
    source = CHECK.read_text(encoding="utf-8")

    assert "[BACKPLANE_BRIDGE [EGRESS_INTERFACE]]" in source
    assert 'ip -4 route get "$proxy_core_ip"' in source
    assert '"com.docker.network.bridge.enable_icc"' in source
    assert "nft_input_chain=input_guard" in source
    assert "iptables_dispatch_chain=INTELLIGENCE-DISPATCH" in source
    assert "iptables_host_chain=INTELLIGENCE-HOST-GUARD" in source


def test_guard_scripts_are_executable() -> None:
    for path in (APPLY, INSTALL, CHECK):
        assert os.access(path, os.X_OK), path
