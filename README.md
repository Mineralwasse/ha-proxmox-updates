# Proxmox LXC & Docker Updates for Home Assistant

Monitor multiple Proxmox nodes in Home Assistant and review or install supported updates through the **Proxmox Center**. The Home Assistant integration and the agent shipped together use agent API v2.

## Install or upgrade the Proxmox agent

1. On a Proxmox VE node with Python 3.11 or newer, obtain the source for the same reviewed release or commit you plan to use in Home Assistant. The installer uses the `agent.py` in that checkout.
2. From the checkout, run `bash proxmox-agent/install.sh` as root. The default installation is **monitoring only** and binds to `127.0.0.1:8099`. Use `--enable-maintenance` to create a separate maintenance key. The installer preserves existing configuration, backs up files it replaces, restarts the service, and verifies its API before reporting success.
3. For a remote Home Assistant instance, publish the local endpoint through an HTTPS reverse proxy on the same Proxmox node, restricted to the management network. Alternatively, make a root-only copy of `/opt/pve-update-agent/.env` and set `BIND_HOST`, `TLS_CERT_FILE` and `TLS_KEY_FILE` in that copy. Apply it with `bash proxmox-agent/install.sh --env-file /root/pve-agent-next.env --health-url https://pve.example.test:8099`, substituting the DNS name on the trusted certificate. For an existing direct TLS endpoint whose origin changes, supply the old TLS origin via `--previous-health-url`.
4. Install or update the custom integration from that same release using the Home Assistant Marketplace or a manual install of `custom_components/proxmox_updates`. Restart Home Assistant after copying a manual installation.
5. Under **Settings → Devices & services → Add integration**, select **Proxmox LXC & Docker Updates**. Set the agent HTTPS URL and enter `API_TOKEN` for monitoring or `API_WRITE_TOKEN` for maintenance. The keys are stored in the root-only environment file. Repeat for each node. A Home Assistant administrator can use **Proxmox Center** to switch between nodes.

### Upgrade from v1.10.x

Upgrade the agent first. Its existing `API_TOKEN` becomes read-only. To restore maintenance access, provision the separate key with `--enable-maintenance`, then use **Reconfigure** on the Home Assistant integration to change the URL and credential. Existing entity IDs are retained when their registry entries can be associated with the previous configuration. Review automations targeting legacy update-all and reboot buttons. Maintenance now uses administrator-authorized actions, and the privileged legacy buttons are retired.

Back up Home Assistant before upgrading. Keep the dated `.bak.*` files created by the installer until the new agent and integration work together. An unsuccessful installer health check restores the previous binaries and configuration. If an upgrade was accepted and you later roll back, restore the previous agent, systemd unit and Home Assistant integration as a set, then verify connectivity. Previous versions may restore the old access controls.

## Update checks and maintenance

- **APT:** The agent checks the PVE host, supported running LXC containers, and compatible Linux VMs with a working QEMU Guest Agent and APT. The preview reports the package plan. Operations that would remove packages are blocked. Guests outside the supported set cannot be updated through this integration.
- **Host maintenance:** PVE host updates have a separate `ALLOW_HOST_UPDATES=true` opt-in. The agent reports PVE updates and can preview the package plan before that opt-in. Manage PVE node reboot and cluster maintenance through Proxmox.
- **Docker Compose:** The agent discovers stack candidates in `/opt`, `/srv`, `/root` and `/home` on running LXCs. Monitoring registry digests requires Docker Compose and Buildx in the guest. Add a stack to `/opt/pve-update-agent/stacks.json` to approve it for maintenance. Updates require successful image pulls and a consistently running stack. They verify the resulting image and service health, preserve the running replica count, and retain old local images for recovery.
- **Jobs:** Check, preview, update and guest restart requests get an ID and show their actual phase and terminal result. The panel can show measurable progress when work can be counted. An action is rejected if the displayed inventory expired, and a batch applies only to the selection explicitly confirmed by its administrator. Competing actions are rejected while a job is active. A service stop waits for a running package or Compose operation to finish safely. The panel distinguishes unavailable, unchecked and stale status from a successful check with zero updates.
- **Backups:** Status includes the age of the newest matching local `vzdump` archive for a guest. Configure `BACKUP_DIR` and, to enforce a maximum age before guest maintenance, `UPDATE_MAX_BACKUP_AGE_DAYS`. Archive names are matched by guest type and VMID. After reusing a VMID, verify which guest the archive belongs to before relying on its age. Configure PBS as described below for datastore evidence and recorded verification.


### Proxmox Backup Server

Set `PBS_STORAGE_IDS` to a comma-separated list of PBS storage IDs already configured in Proxmox VE. The agent reads them through the local PVE API and uses the existing storage credentials. The panel shows PBS evidence separately from local archives. A matching VMID initially appears as unconfirmed.

Verify the current guest and the intended PBS datastore in Proxmox. In the root-only `/opt/pve-update-agent/pbs-bindings.json`, add an entry keyed by `vm/<id>` or `lxc/<id>`. Set `storage` to the PVE storage ID, copy `identity` and `storage_identity` from the guest's PBS evidence, and set `not_before` to a UTC Unix timestamp (in seconds) from which archives belong to that guest. Changes to the active guest configuration or repository invalidate the association. Vzdump lock writes and snapshot metadata are excluded from the guest fingerprint. For a guest recreated with identical settings, update `not_before` before relying on verification. Sample structure:

```json
{
  "lxc/107": {
    "storage": "my-pbs",
    "identity": "<guest identity from the panel>",
    "storage_identity": "<storage identity from the panel>",
    "not_before": 1798329600
  }
}
```

With `PBS_REQUIRE_VERIFIED=true`, maintenance requires a matching snapshot with PBS verification state `ok`; if set, `UPDATE_MAX_BACKUP_AGE_DAYS` also applies to that snapshot. The existing local-archive policy still applies when verified PBS is optional. PBS verification checks backup integrity. Application restore and data compatibility require separate validation.

### Maintenance plans and Compose rollback

Select update targets on one node and request a maintenance plan. Review the targets and package or image changes before choosing **Execute plan**. The plan is single-use, expires after 15 minutes, and is invalidated by a new inventory scan. If the update details change, the entire plan fails preflight.

Plan host maintenance separately. The agent checks remaining node votes, HA resource placement and transitions, and active migration or relocation tasks. It counts only online peer node votes and does not rely on a quorum-device vote. Unsafe or unverified cluster conditions block host updates, including native Home Assistant host updates. Coordinate host maintenance one node at a time in Proxmox. Evacuation, reboot and cluster-wide locking remain outside this agent's actions.

For an approved Compose stack with identifiable registry images, the agent stores a checkpoint with the prior image digests before applying the new images. The panel offers a separate confirmation to restore the previous images of the recorded services. A changed guest, Compose configuration, or replica count blocks an incompatible rollback. The agent verifies the restored image IDs and service health. The rollback changes images only. Check volume and database compatibility before confirming, and keep the previous digests available locally or in the registry.

Example `stacks.json` with an explicitly approved stack:

```json
{
  "example-stack": {
    "vmid": "107",
    "dir": "/opt/example-stack",
    "label": "Example Stack"
  }
}
```

Keep the agent and its state on the node it manages. Preserve `/var/lib/pve-update-agent` when reinstalling the same node so Home Assistant can reuse stable identities. For custom checks, the agent API reports its status at `GET /status` and job results at `GET /jobs/{id}`. Use the read key in the `X-API-Key` header and HTTPS from any remote machine.

## Development checks

Use an isolated development environment. The agent and installer checks use fixtures or simulated commands. They do not contact a running Proxmox node or execute host maintenance.

Home Assistant integration tests cover Core 2025.12.5 and 2026.12.3. The locked test environment below matches the release workflow and also runs a local HTTPS contract check against the actual agent and Home Assistant client.

```bash
bash -n proxmox-agent/install.sh
python3 -m unittest discover -s tests -p test_agent.py
python3 -m unittest discover -s tests -p test_installer.py
node --test tests/panel.test.cjs
uv run --python 3.14.2 --no-project --with-requirements tests/ha-requirements.txt python -m pytest -q tests
```
