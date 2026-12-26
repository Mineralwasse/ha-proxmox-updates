"""Conservative, read-only host maintenance checks for a PVE cluster."""

import json
import re


class MaintenanceError(Exception):
    """The cluster could not be proven ready for maintenance."""


def pve_rows(external, path, *options):
    rows = json.loads(
        external(("pvesh", "get", path, "--output-format", "json", *options))
    )
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise MaintenanceError("Proxmox did not return valid inventory")
    return rows


def remaining_votes(output, peers, local_id):
    quorum = re.search(r"^Quorum:\s+(\d+)\s*$", output, re.MULTILINE)
    memberships = {}
    local_members = []
    membership = output.partition("Membership information")[2]
    for node_id, votes, is_local in re.findall(
        r"^[ \t]*(0x[0-9a-fA-F]+|\d+)[ \t]+(\d+)[ \t]+"
        r"(?:[A-Z]+(?:,[A-Z]+)*[ \t]+)?\S+([ \t]+\(local\))?[ \t]*$",
        membership,
        re.MULTILINE,
    ):
        node_id = int(node_id, 16) if node_id.startswith("0x") else int(node_id)
        if node_id in memberships:
            raise MaintenanceError("Proxmox vote membership is ambiguous")
        memberships[node_id] = int(votes)
        if is_local:
            local_members.append(node_id)
    if (
        not quorum
        or int(quorum[1]) < 1
        or local_members != [local_id]
        or not peers.keys() <= memberships.keys()
    ):
        raise MaintenanceError("Cannot establish remaining cluster votes")
    return sum(memberships[node_id] for node_id in peers), int(quorum[1])


def cluster_readiness(node, external):
    rows = pve_rows(external, "/cluster/status")
    nodes = [row for row in rows if row.get("type") == "node"]
    local = [row for row in nodes if row.get("name") == node and row.get("online") == 1]
    clusters = [row for row in rows if row.get("type") == "cluster"]
    if len(local) != 1 or len(clusters) > 1:
        raise MaintenanceError("Local Proxmox membership could not be verified")
    if not clusters and len(nodes) != 1:
        raise MaintenanceError("Cannot distinguish clustered and standalone mode")

    blockers = []
    summary = {
        "node": node,
        "mode": "cluster" if clusters else "standalone",
        "blockers": blockers,
    }
    online = [entry for entry in nodes if entry.get("online") == 1]
    if clusters:
        cluster = clusters[0]
        if cluster.get("quorate") != 1 or cluster.get("nodes") != len(nodes):
            blockers.append("Cluster quorum or membership is incomplete")
        peers = {
            row.get("nodeid"): row.get("name") for row in online if row["name"] != node
        }
        if len(peers) != len(online) - 1 or not all(
            type(key) is int and key > 0 for key in peers
        ):
            raise MaintenanceError("Invalid peer node IDs")
        if not blockers:
            votes, quorum = remaining_votes(
                external(("env", "LC_ALL=C", "pvecm", "status")),
                peers,
                local[0].get("nodeid"),
            )
            summary.update(remaining_votes=votes, required_votes=quorum)
            if votes < quorum:
                blockers.append("Remaining nodes would not retain quorum")

    resources = pve_rows(external, "/cluster/ha/status/current")
    online_names = {row["name"] for row in online}
    inactive = {"stopped", "disabled", "ignored"}
    for resource in resources:
        if resource.get("type") != "service":
            continue
        placement = resource.get("node")
        state = resource.get("crm_state")
        requested = resource.get("request_state")
        inactive_and_staying = state in inactive and (
            requested is None or requested in inactive
        )
        stable_remote = (
            state == "started" and placement != node and placement in online_names
        )
        if not (inactive_and_staying or stable_remote):
            blockers.append("An HA resource is local, moving or has an uncertain state")
            break

    for entry in online:
        name = entry.get("name")
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}", name
        ):
            raise MaintenanceError("Invalid cluster node name")
        tasks = pve_rows(
            external, f"/nodes/{name}/tasks", "--source", "active", "--limit", "500"
        )
        if len(tasks) >= 500 or any(
            not isinstance(task.get("type"), str) for task in tasks
        ):
            blockers.append("Active task list could not be completely checked")
            break
        if any(
            "migrat" in task["type"].lower() or "relocat" in task["type"].lower()
            for task in tasks
        ):
            blockers.append("A migration or relocation is active")
            break
    return summary
