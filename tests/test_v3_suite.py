"""
Comprehensive v3.0 Verification Suite (100% Python Standard Library unittest)
Verifies Phase 1 (Detection), Phase 2 (Execution Pipeline), Phase 3 (Local AI & MCP),
and Phase 4 (CVE Auditor) plus live Windows 11 host integration.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import detection_engines
import execution_pipeline
import local_ai_advisor
import cve_auditor
import agent_bridge
import update_manager
from security_auditor import SecurityAuditor


class TestV3SoftwareUpdateManager(unittest.TestCase):
    def test_01_semver_classifier(self):
        c = execution_pipeline.SemVerClassifier
        r_maj = c.classify_bump("3.7.2", "4.0.0")
        self.assertEqual(r_maj["level"], "MAJOR")
        self.assertTrue(r_maj["is_major"])
        self.assertIn("Major", r_maj["badge"])

        r_min = c.classify_bump("0.20.1", "0.22.0")
        self.assertEqual(r_min["level"], "MINOR")
        self.assertFalse(r_min["is_major"])

        r_pat = c.classify_bump("2.56.0.4", "2.56.1")
        self.assertEqual(r_pat["level"], "PATCH")
        self.assertFalse(r_pat["is_major"])

    def test_02_electron_app_update_yml_parser(self):
        with tempfile.TemporaryDirectory() as td:
            yml = Path(td) / "app-update.yml"
            yml.write_text("provider: github\nowner: Mintplex-Labs\nrepo: anything-llm\n", encoding="utf-8")
            parsed = detection_engines.ElectronGithubScanner.parse_app_update_yml(yml)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed["owner"], "Mintplex-Labs")
            self.assertEqual(parsed["repo"], "anything-llm")

    def test_03_multi_ecosystem_canonical_discovery(self):
        tools = detection_engines.MultiEcosystemScanner.detect_tools()
        self.assertIsInstance(tools, dict)
        # Verify at least one standard tool (npm/pip) resolves via canonical path or PATH
        self.assertTrue(len(tools) >= 1, f"Expected >=1 ecosystem tool detected, got {tools}")

    def test_04_winget_com_client_engine_live(self):
        eng = detection_engines.WinGetClientEngine()
        avail = eng.is_available()
        self.assertIsInstance(avail, bool)
        if avail:
            ok, rows = eng.get_upgradable_packages(include_pinned=True)
            self.assertTrue(ok, "Microsoft.WinGet.Client is available and must return structured rows")
            self.assertIsInstance(rows, list)
            for r in rows[:3]:
                self.assertIn("id", r)
                self.assertIn("available", r)

    def test_05_exit_code_recovery_decoder_and_smoke(self):
        badge_1618, desc_1618 = execution_pipeline.ExitCodeRecovery.explain_exit_code(1618)
        self.assertIn("Busy", badge_1618)
        self.assertIn("MSI", desc_1618)

        badge_3010, _ = execution_pipeline.ExitCodeRecovery.explain_exit_code(3010)
        self.assertIn("Reboot", badge_3010)

        ok_smoke, msg_smoke = execution_pipeline.SmokeVerifier.verify_post_update(sys.executable)
        self.assertTrue(ok_smoke, msg_smoke)

    def test_06_local_ai_advisor_and_failure_diagnoser(self):
        backend = local_ai_advisor.LocalLLMClient.detect_backend()
        self.assertIn(backend["backend"], ("ollama", "lmstudio", "heuristic"))

        diag = local_ai_advisor.FailureDiagnoser.diagnose(
            "SampleApp", "Vendor.SampleApp", 1618, "Error: Another installation is already in progress."
        )
        self.assertIn("1618", diag["root_cause"] + str(diag["exit_code"]))
        self.assertTrue(len(diag["fix_command"]) >= 3)

        triage = local_ai_advisor.ChangelogTriage.summarize_update(
            "Vendor.SampleApp",
            "SampleApp",
            "1.0.0",
            "1.0.1",
            existing_notes="Fixes critical CVE-2026-12345 privilege escalation vulnerability.",
        )
        self.assertIn("Security", triage["risk_tag"])

    def test_07_cve_auditor_sorting_and_badges(self):
        auditor = cve_auditor.VulnerabilityAuditor()
        sample = [
            {"id": "ArtCraft.DesignCraft", "current": "0.20.1", "available": "0.22.0"},
            {"id": "Git.Git", "current": "2.56.0.4", "available": "2.56.1"},
        ]
        res = auditor.audit_updates_for_cves(sample)
        self.assertEqual(len(res), 2)
        for item in res:
            self.assertIn("cve_ids", item)
            self.assertIn("cve_badge", item)
            self.assertIn("is_kev", item)

    def test_08_agent_bridge_mcp_v3_annotations_and_winget_mcp(self):
        tools_l1 = agent_bridge.get_mcp_tool_definitions(1)
        names_l1 = {t["name"] for t in tools_l1}
        for req in ("get_pending_updates", "scan_multi_ecosystem", "check_cve_exposure", "summarize_changelog"):
            self.assertIn(req, names_l1)
        for t in tools_l1:
            self.assertIn("annotations", t)
            self.assertTrue(t["annotations"]["readOnlyHint"])
            self.assertFalse(t["annotations"]["destructiveHint"])

        tools_l3 = agent_bridge.get_mcp_tool_definitions(3)
        names_l3 = {t["name"] for t in tools_l3}
        self.assertIn("remediate_failed_install", names_l3)
        self.assertIn("run_policy_auto_patch", names_l3)

        native_mcp = agent_bridge.detect_native_winget_mcp()
        self.assertTrue(native_mcp is None or os.path.isfile(native_mcp))

    def test_09_live_check_winget_upgrades_v3_pipeline(self):
        inst = update_manager.scan_installed_registry_apps()
        self.assertGreater(len(inst), 10)
        upds = update_manager.check_winget_upgrades(
            inst, SecurityAuditor(), include_pinned=True, include_standalone=True, include_ecosystems=False, include_cves=True
        )
        self.assertIsInstance(upds, list)
        for u in upds:
            self.assertIn("semver_level", u)
            self.assertIn("semver_badge", u)
            self.assertIn("cve_badge", u)
            self.assertIn("trust", u)


if __name__ == "__main__":
    unittest.main(verbosity=2)
