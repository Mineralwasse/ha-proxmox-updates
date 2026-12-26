"""Exercise the shipped agent and Home Assistant client together on loopback."""

import asyncio
import json
import runpy
import ssl
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from pathlib import Path

import pytest
from aiohttp import ClientSession, TCPConnector
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from custom_components.proxmox_updates.agent_client import AgentClient, AgentError
from custom_components.proxmox_updates.const import API_VERSION

ROOT = Path(__file__).resolve().parents[1]
AGENT_PATH = ROOT / "proxmox-agent/agent.py"
INSTALLER_PATH = ROOT / "proxmox-agent/installer.py"


def test_release_artifacts_agree_on_versions():
    agent = runpy.run_path(str(AGENT_PATH))
    installer = runpy.run_path(str(INSTALLER_PATH))
    manifest = json.loads((ROOT / "custom_components/proxmox_updates/manifest.json").read_bytes())
    assert agent["API_VERSION"] == installer["API_VERSION"] == API_VERSION
    assert agent["AGENT_VERSION"] == manifest["version"]


def local_tls(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-loopback")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(minutes=10))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    cert_path = tmp_path / "loopback.pem"
    key_path = tmp_path / "loopback.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.touch(mode=0o600)
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert_path, key_path)
    return server_tls, ssl.create_default_context(cafile=cert_path)


def test_tls_status_and_job_roundtrip(tmp_path):
    agent_module = runpy.run_path(str(AGENT_PATH))
    settings = agent_module["Settings"].from_env({
        "API_TOKEN": "synthetic-reading-key",
        "API_WRITE_TOKEN": "synthetic-maintenance-key",
        "STATE_FILE": str(tmp_path / "status.json"),
    })
    agent = agent_module["Agent"](replace(settings, port=0))
    finish = threading.Event()

    def check(progress):
        progress("Checking synthetic fixture")
        if not finish.wait(timeout=10):
            raise AssertionError("Test did not release its operation")
        guests = [agent_module["Target"]("lxc", vmid, f"Synthetic {vmid}") for vmid in ("100", "101")]
        checked_at = agent_module["now_iso"]()
        with agent.lock:
            agent.last_check = checked_at
            agent.inventory_generation = "7caeb31f3df74a23876f97217b6817a5"
            for guest in guests:
                agent.targets[guest.route] = guest
                agent.cache["lxcs"][guest.identifier] = {
                    "checked_at": checked_at, "supported": True, "available": True,
                    "inspection_state": "current", "update_available": True, "updates": 1,
                }
        return {"checked_targets": 2}

    def apply_batch(targets, _progress):
        return {"applied": sorted(target.route for target in targets)}

    agent._check = check
    agent._update_all = apply_batch
    server_tls, client_tls = local_tls(tmp_path)
    with agent_module["Server"](agent, server_tls) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"https://127.0.0.1:{server.server_port}"

        async def verify():
            async with ClientSession() as default_session:
                with pytest.raises(AgentError):
                    await AgentClient(default_session, base_url, settings.token).status()
            async with ClientSession(connector=TCPConnector(ssl=client_tls)) as session:
                reader = AgentClient(session, base_url, settings.token)
                writer = AgentClient(session, base_url, settings.write_token)
                read_status = await reader.status()
                write_status = await writer.status()
                assert read_status["agent_id"] == write_status["agent_id"]
                assert read_status["stale"] and not read_status["host"]["available"]
                assert read_status["capabilities"]["maintenance"] is False
                assert write_status["capabilities"]["maintenance"] is True
                with pytest.raises(AgentError) as forbidden:
                    await reader.start("check")
                assert forbidden.value.status == 403
                job_id = await writer.start("check")
                assert (await reader.status())["active_job"] == job_id
                with pytest.raises(AgentError) as busy:
                    await writer.start("check")
                assert busy.value.status == 409
                finish.set()
                job = await reader.wait(job_id, timeout=6)
                assert job["state"] == "succeeded"
                assert job["result"] == {"checked_targets": 2}
                await asyncio.to_thread(agent.idle.wait, 6)
                previous = read_status["inventory_generation"]
                generation = (await reader.status())["inventory_generation"]
                assert generation != previous
                with pytest.raises(AgentError) as outdated:
                    await writer.start("update", "lxc/100", inventory_generation=previous)
                assert outdated.value.status == 409
                with pytest.raises(AgentError) as changed:
                    await writer.start("update", "all", expected_targets=["lxc/100"], inventory_generation=generation)
                assert changed.value.status == 409
                batch_id = await writer.start(
                    "update", "all", expected_targets=["lxc/101", "lxc/100"], inventory_generation=generation,
                )
                batch = await reader.wait(batch_id, timeout=6)
                assert batch["state"] == "succeeded"
                assert batch["result"] == {"applied": ["lxc/100", "lxc/101"]}

        try:
            asyncio.run(verify())
        finally:
            finish.set()
            agent.idle.wait(timeout=10)
            server.shutdown()
            thread.join(timeout=2)
