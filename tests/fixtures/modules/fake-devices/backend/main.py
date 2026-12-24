"""Inventory with failure modes, selected by FAKE_DEVICES_MODE at call time."""

from __future__ import annotations

import os
import time

from skyloft.sdk import ContractCallError, contracts

devices = contracts.devices
MACHINES = [
    devices.Machine(
        "alpha", "Alpha", addresses=(devices.Address("ip", "192.0.2.10"),), ssh_user="ops"
    ),
    devices.Machine("beta", "Beta"),
]


def mode() -> str:
    return os.environ.get("FAKE_DEVICES_MODE", "happy")


class Inventory:
    def list(self, caller):
        if mode() == "down":
            raise ContractCallError("unreachable", "inventory backend is down", "retry later")
        return list(MACHINES)

    def get(self, machine_id, caller):
        for machine in self.list(caller):
            if machine.id == machine_id:
                return machine
        raise ContractCallError("unknown_machine", f"no machine '{machine_id}'")

    def probe(self, machine_id, caller, *, force=False):
        self.get(machine_id, caller)
        if mode() == "timeout" and machine_id == "beta":
            time.sleep(float(os.environ.get("FAKE_DEVICES_DELAY", "1.0")))
        if mode() == "partial" and machine_id == "beta":
            return devices.DeviceFacts(machine_id, "fake", reachable=None)
        return devices.DeviceFacts(
            machine_id, "fake", True, 1.5,
            fields={"up": True, "load": 0.3, "ssh": f"ops@{machine_id}"},
        )  # fmt: skip

    def action(self, machine_id, action, caller):
        self.get(machine_id, caller)
        raise ContractCallError("unsupported_action", f"'{action}' is not supported", "use wake")


def register(ctx):
    return None  # a pure provider: no routes of its own
