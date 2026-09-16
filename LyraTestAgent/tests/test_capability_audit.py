from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.capability_audit import audit_capabilities


class CapabilityAuditTests(unittest.TestCase):
    def test_audit_distinguishes_reusable_tests_from_partial_source_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            methods = root / "methods.jsonl"
            symbols = root / "symbols.jsonl"
            methods.write_text(
                json.dumps(
                    {
                        "id": "Pickup.cpp::PickUpRifle",
                        "run_filter": "PickUpRifle",
                        "semantic_terms": ["item_pickup", "ammo"],
                    }
                ),
                encoding="utf-8",
            )
            symbols.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "symbol": "ULyraEquipmentManagerComponent",
                                "module": "LyraGame",
                                "header": "Source/LyraGame/Equipment/Manager.h",
                                "functions": ["UnequipItem", "RemoveEntry"],
                            }
                        ),
                        json.dumps(
                            {
                                "symbol": "UPickupableStatics",
                                "module": "LyraGame",
                                "header": "Source/LyraGame/Inventory/IPickupable.h",
                                "functions": ["AddPickupToInventory"],
                            }
                        ),
                    ]
                ),
                encoding="utf-8",
            )
            report = audit_capabilities(methods, symbols)
        by_key = {item["capability"]: item for item in report["capabilities"]}
        self.assertEqual(by_key["item_pickup"]["evidence_status"], "reference_with_extras")
        self.assertEqual(by_key["item_pickup"]["reference_methods"][0]["extra_semantics"], ["ammo"])
        self.assertEqual(by_key["weapon_drop"]["evidence_status"], "partial_source_only")
