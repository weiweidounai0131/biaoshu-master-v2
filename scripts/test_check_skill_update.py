import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import check_skill_update as updater


class SkillUpdateCheckTests(unittest.TestCase):
    def test_defaults_and_release_config_only_use_github_v2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            default = updater._load_update_config(Path(tmp))
        shipped = updater._load_update_config(Path(updater.__file__).resolve().parents[1])
        repository = "https://github.com/weiweidounai0131/biaoshu-master-v2"
        self.assertEqual(default["repository"], repository + ".git")
        self.assertEqual(shipped["repository"], repository)
        for config in (default, shipped):
            self.assertEqual(config["gitcode_repository"], "")
            self.assertEqual(config["version_urls"], [
                "https://api.github.com/repos/weiweidounai0131/biaoshu-master-v2/contents/skill-version.json?ref=main",
                repository + "/raw/refs/heads/main/skill-version.json",
            ])
            self.assertEqual(config["download_urls"], [repository + "/archive/refs/heads/main.zip"])
            self.assertEqual(config["download_url"], config["download_urls"][0])

    def test_contents_api_payload_is_decoded(self) -> None:
        manifest = {"schema_version": 1, "version": "0.1.5"}
        encoded = base64.b64encode(json.dumps(manifest).encode("utf-8")).decode("ascii")
        response = MagicMock()
        response.read.return_value = json.dumps({"encoding": "base64", "content": encoded}).encode("utf-8")
        response.__enter__.return_value = response

        with patch.object(updater.urllib_request, "urlopen", return_value=response):
            data, reason = updater._fetch_json("https://api.github.com/repos/example/repo/contents/skill-version.json?ref=main")

        self.assertIsNone(reason)
        self.assertEqual(data, manifest)

    def test_explicit_gitcode_repository_derives_optional_fallback_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / updater.UPDATE_CONFIG_NAME).write_text(
                json.dumps({"gitcode_repository": "https://gitcode.com/example/repo.git"}),
                encoding="utf-8",
            )
            config = updater._load_update_config(directory)
        self.assertEqual(
            config["version_urls"][-1],
            "https://api.gitcode.com/api/v5/repos/example/repo/contents/skill-version.json?ref=main",
        )
        self.assertEqual(
            config["download_urls"][-1],
            "https://raw.gitcode.com/example/repo/archive/refs/heads/main.zip",
        )

    def test_remote_version_falls_back_to_gitcode(self) -> None:
        github_url = "https://api.github.com/repos/example/repo/contents/skill-version.json?ref=main"
        gitcode_url = "https://api.gitcode.com/api/v5/repos/example/repo/contents/skill-version.json?ref=main"

        def fake_fetch(url: str):
            if "github.com" in url:
                return None, "network_unreachable"
            return {"version": "0.1.8"}, None

        with patch.object(updater, "_fetch_json", side_effect=fake_fetch):
            version, url, errors = updater._fetch_remote_version([github_url, gitcode_url])

        self.assertEqual(version, "0.1.8")
        self.assertEqual(url, gitcode_url)
        self.assertEqual(errors, [{"url": github_url, "reason": "network_unreachable"}])


if __name__ == "__main__":
    unittest.main()
