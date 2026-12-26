"""Read-only cluster checks with representative PVE responses."""

import json
import runpy
import unittest
from pathlib import Path

CHECKS = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "proxmox-agent/maintenance.py")
)
cluster_readiness = CHECKS["cluster_readiness"]

NODES = [
    {"type": "node", "name": f"pve{index}", "nodeid": index, "online": 1}
    for index in (1, 2, 3)
]
QUORUM = """Votequorum information
Quorum:           2
Membership information
    Nodeid      Votes Name
0x00000001          1 10.1.1.1 (local)
0x00000002          1 10.1.1.2
0x00000003          1 10.1.1.3
"""


def simulate(*, status=None, resources=(), tasks=None, quorum=QUORUM):
    def command(argv):
        if argv[0] == "env":
            return quorum
        return json.dumps(
            {
                "/cluster/status": status
                if status is not None
                else [{"type": "cluster", "nodes": 3, "quorate": 1}, *NODES],
                "/cluster/ha/status/current": resources,
            }.get(argv[2], (tasks or {}).get(argv[2], []))
        )

    return cluster_readiness("pve1", command)


class MaintenanceTests(unittest.TestCase):
    def test_quorum_remains_after_local_vote_is_removed(self):
        result = simulate()
        self.assertEqual(result["blockers"], [])
        self.assertEqual((result["remaining_votes"], result["required_votes"]), (2, 2))

    def test_offline_peer_and_local_ha_or_remote_migration(self):
        status = [
            {"type": "cluster", "nodes": 3, "quorate": 1},
            *NODES[:2],
            dict(NODES[2], online=0),
        ]
        result = simulate(
            status=status,
            resources=[{"type": "service", "node": "pve1", "crm_state": "started"}],
            tasks={"/nodes/pve2/tasks": [{"type": "qmigrate"}]},
        )
        self.assertEqual(len(result["blockers"]), 3)

    def test_standalone_checks_local_active_tasks(self):
        result = simulate(
            status=NODES[:1], tasks={"/nodes/pve1/tasks": [{"type": "vzmigrate"}]}
        )
        self.assertEqual(result["mode"], "standalone")
        self.assertIn("A migration or relocation is active", result["blockers"])

    def test_qdevice_column_does_not_count_arbitrator_votes(self):
        quorum = QUORUM.replace("1 10.", "1 A,V,NMW 10.") + "0x00000000 1 Qdevice\n"
        self.assertEqual(simulate(quorum=quorum)["remaining_votes"], 2)

    def test_inconsistent_local_membership_blocks_maintenance(self):
        quorum = QUORUM.replace("10.1.1.1 (local)", "10.1.1.1").replace(
            "10.1.1.2", "10.1.1.2 (local)"
        )
        with self.assertRaises(CHECKS["MaintenanceError"]):
            simulate(quorum=quorum)

    def test_unknown_votes_block_maintenance(self):
        with self.assertRaises(CHECKS["MaintenanceError"]):
            simulate(quorum="Missing data")
