"""Exercise a clean repo, the shipped zipapp, collisions and repeated operations."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import build
from installer import MASTER, NAMES, ROOT


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.repo = self.home / "repo with space"
        shutil.copytree(ROOT/"layer2/eval/fixtures/existing-checkout", self.repo)
        self.archive = build(self.home/"toggle-roll.pyz")

    def invoke(self, command, *args, success=True):
        result = subprocess.run([sys.executable, "-B", str(self.archive), command,
                                 "--repo", str(self.repo), *args], capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_install_repair_shared_skills_and_clean_uninstall(self):
        initial = (self.repo/".toggle-roll/flagsmith-state.json").read_bytes()
        with ThreadPoolExecutor(2) as pool:
            installed = list(pool.map(lambda _i: self.invoke("install"), range(2)))
        self.assertTrue(all(row["status"] == "installed" for row in installed))
        self.assertEqual(self.invoke("doctor")["skills_by_agent"], {"codex": 13, "claude": 13})
        master = self.repo/".agents/skills"/MASTER
        self.assertTrue((master/"SKILL.md").samefile(self.repo/".claude/skills"/MASTER/"SKILL.md"))
        (self.repo/".agents/skills"/NAMES[0]).unlink()
        self.assertEqual(self.invoke("doctor", success=False)["status"], "needs_repair")
        self.invoke("install")
        plan = subprocess.check_output([sys.executable, "-B", ".toggle-roll/cli.py", "plan",
                                        "Roll out the new checkout to 10% of signed-in users in staging",
                                        "--format", "json"], cwd=self.repo)
        self.assertEqual([step["skill_id"] for step in json.loads(plan)["steps"]], ["flagsmith-percentage-rollout"])
        self.assertEqual(self.invoke("uninstall")["status"], "uninstalled")
        self.assertFalse(os.path.lexists(master))
        self.assertEqual((self.repo/".toggle-roll/flagsmith-state.json").read_bytes(), initial)
        self.assertEqual(self.invoke("uninstall")["status"], "already_absent")

    def test_collision_and_edited_runtime_preserved(self):
        foreign = self.repo/".agents/skills"/MASTER
        foreign.mkdir(parents=True)
        (foreign/"SKILL.md").write_text("Owned by this project.\n")
        self.assertEqual(self.invoke("install", success=False)["status"], "failed")
        self.assertFalse((self.repo/".toggle-roll/runtime").exists())
        policy = self.repo / "CLAUDE.md"
        policy.write_text("Our existing repository policy.\n")
        self.invoke("install", "--agent", "claude")
        self.assertEqual(policy.read_text(), "Our existing repository policy.\n")
        self.assertEqual(self.invoke("doctor")["skills_by_agent"], {"codex": 0, "claude": 13})
        user_file = self.repo/".toggle-roll/runtime/notes.txt"
        user_file.write_text("Notes to preserve.\n")
        self.assertEqual(self.invoke("uninstall", success=False)["status"], "failed")
        self.assertTrue(user_file.exists())
        user_file.unlink()
        self.invoke("uninstall")
        self.assertTrue((foreign/"SKILL.md").exists())

    def test_symlinked_project_config_directory_is_untouched(self):
        external = self.home/"external"
        external.mkdir()
        (self.repo/".claude").symlink_to(external, target_is_directory=True)
        self.assertEqual(self.invoke("install", success=False)["status"], "failed")
        self.assertFalse((external/"skills").exists())
        self.invoke("install", "--agent", "codex")
        self.assertEqual(self.invoke("doctor")["skills_by_agent"], {"codex": 13, "claude": 0})
        self.invoke("uninstall")
        self.assertFalse((external/"skills").exists())

    def test_unknown_empty_directory_survives_uninstall(self):
        self.invoke("install")
        local = self.repo/".toggle-roll/runtime/my-review"
        local.mkdir()
        self.invoke("uninstall", success=False)
        self.assertTrue(local.is_dir())

    def test_zip_is_reproducible(self):
        second = build(self.home/"another.pyz")
        self.assertEqual(second.read_bytes(), self.archive.read_bytes())


if __name__ == "__main__":
    unittest.main()
