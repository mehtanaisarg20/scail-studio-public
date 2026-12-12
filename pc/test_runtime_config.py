import json
import tempfile
import unittest
from pathlib import Path

from pc.runtime_config import load_runtime_config, valid_comfyui, valid_wan2gp


class RuntimeConfigTests(unittest.TestCase):
    def test_saved_paths_are_resolved_relative_to_the_repository(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "pc").mkdir()
            cfg = root / "pc" / "runtime-config.json"
            cfg.write_text(json.dumps({"studioRoot": str(root), "dataRoot": "state", "wan2gpRoot": "engine"}), encoding="utf-8")
            result = load_runtime_config(cfg)
            self.assertEqual(root / "state", result["dataRoot"])
            self.assertEqual(root / "engine", result["wan2gpRoot"])

    def test_environment_overrides_machine_local_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cfg = root / "runtime.json"
            cfg.write_text(json.dumps({"dataRoot": "old"}), encoding="utf-8")
            result = load_runtime_config(cfg, {"SCAIL_DATA_ROOT": str(root / "new")})
            self.assertEqual(root / "new", result["dataRoot"])

    def test_runtime_validators_require_real_engine_entrypoints(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "wgp.py").touch()
            (root / "shared").mkdir()
            (root / "shared" / "api.py").touch()
            python = root / "python.exe"
            python.touch()
            self.assertTrue(valid_wan2gp(root, python))
            self.assertFalse(valid_comfyui(root))
            (root / "main.py").touch()
            self.assertTrue(valid_comfyui(root))


if __name__ == "__main__":
    unittest.main()
