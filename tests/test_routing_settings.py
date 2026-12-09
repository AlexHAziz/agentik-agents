#!/usr/bin/python3
"""Routing settings: zero-cloud defaults, a CLI-written sha256 sidecar, tamper detection.

    python3 tests/test_routing_settings.py [Class]

Every case works in a temp directory; nothing reads the real user settings file.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "routing"))
from agentik_routing import settings as S  # noqa: E402
from agentik_routing.__main__ import main  # noqa: E402

ENV = "AGENTIK_ROUTING_SETTINGS"


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        saved = os.environ.pop(ENV, None)
        self.addCleanup(lambda: os.environ.pop(ENV, None))
        if saved is not None:
            self.addCleanup(lambda: os.environ.__setitem__(ENV, saved))

    def sidecar(self, p):
        return p.with_name(p.name + ".sha256")

    def test_missing_file_gives_zero_cloud_defaults(self):
        self.assertEqual(S.load_settings(self.tmp / "none.json"), S.Settings())

    def test_round_trip(self):
        p = self.tmp / "s.json"
        s = S.Settings(5.0, True, frozenset({"claude-sonnet"}), True)
        S.save_settings(p, s)
        self.assertEqual(S.load_settings(p), s)
        self.assertTrue(self.sidecar(p).exists())

    def test_hand_edit_is_tampered(self):
        p = self.tmp / "s.json"
        S.save_settings(p, S.Settings())
        p.write_text(json.dumps({"cloud_enabled": True}))
        with self.assertRaises(S.SettingsTampered) as cm:
            S.load_settings(p)
        self.assertIn("python3 -m agentik_routing settings accept", str(cm.exception))

    def test_missing_sidecar_is_tampered(self):
        p = self.tmp / "s.json"
        p.write_text(json.dumps({"cloud_enabled": True}))
        with self.assertRaises(S.SettingsTampered):
            S.load_settings(p)

    def test_accept_blesses_a_hand_edit(self):
        p = self.tmp / "s.json"
        S.save_settings(p, S.Settings())
        p.write_text(json.dumps({"cloud_enabled": True}))
        S.accept_settings(p)
        self.assertIs(S.load_settings(p).cloud_enabled, True)

    def test_bad_values_rejected(self):
        bad = [
            {"paid_budget_usd": -1},
            {"paid_budget_usd": "5"},
            {"paid_budget_usd": True},
            {"cloud_enabled": "yes"},
            {"approved_paid_models": "x"},
            {"approved_paid_models": [1]},
            {"snapshot_push": 1},
            {"bogus": 1},
        ]
        for i, doc in enumerate(bad):
            with self.subTest(doc=doc):
                p = self.tmp / ("b%d.json" % i)
                p.write_text(json.dumps(doc))
                with self.assertRaises(S.SettingsError) as cm:
                    S.accept_settings(p)
                self.assertNotIsInstance(cm.exception, S.SettingsTampered)
                # a matching sidecar must not rescue an invalid file
                S._write_sidecar(p)
                with self.assertRaises(S.SettingsError) as cm:
                    S.load_settings(p)
                self.assertNotIsInstance(cm.exception, S.SettingsTampered)

    def test_non_object_and_bad_json_rejected(self):
        for i, text in enumerate(["[]", "{not json"]):
            p = self.tmp / ("j%d.json" % i)
            p.write_text(text)
            with self.assertRaises(S.SettingsError):
                S.accept_settings(p)

    def test_env_override(self):
        os.environ[ENV] = str(self.tmp / "x.json")
        self.assertEqual(S.settings_path(), self.tmp / "x.json")

    def test_cli_set_and_show(self):
        p = self.tmp / "cli.json"
        os.environ[ENV] = str(p)
        self.assertEqual(main(["settings", "set", "paid_budget_usd", "2.5"]), 0)
        self.assertEqual(main(["settings", "set", "approved_paid_models", "b,a"]), 0)
        self.assertEqual(main(["settings", "set", "cloud_enabled", "true"]), 0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["settings", "show"]), 0)
        shown = json.loads(out.getvalue())
        self.assertEqual(shown["paid_budget_usd"], 2.5)
        self.assertEqual(shown["approved_paid_models"], ["a", "b"])
        self.assertIs(shown["cloud_enabled"], True)
        self.assertEqual(S.load_settings(p).paid_budget_usd, 2.5)

    def test_cli_errors_return_2(self):
        os.environ[ENV] = str(self.tmp / "e.json")
        for argv in (["settings", "set", "bogus", "1"],
                     ["settings", "set", "cloud_enabled", "yes"],
                     ["settings", "set", "paid_budget_usd", "-1"],
                     ["settings"], []):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(main(argv), 2)
                self.assertEqual(len(err.getvalue().strip().splitlines()), 1)

    def test_cli_accept_after_hand_edit(self):
        p = self.tmp / "a.json"
        os.environ[ENV] = str(p)
        S.save_settings(p, S.Settings())
        p.write_text(json.dumps({"snapshot_push": True}))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["settings", "show"]), 2)
        self.assertIn("settings accept", err.getvalue())
        self.assertEqual(main(["settings", "accept"]), 0)
        self.assertIs(S.load_settings(p).snapshot_push, True)

    # -- per-model toggles and the approval threshold -------------------------------------
    def test_defaults_include_toggles_and_threshold(self):
        s = S.Settings()
        self.assertEqual(s.disabled_models, frozenset())
        self.assertEqual(s.ask_above_usd, 5.0)

    def test_round_trip_disabled_and_threshold(self):
        p = self.tmp / "s.json"
        S.save_settings(p, S.Settings(disabled_models=frozenset({"claude-opus-5-5"}),
                                      ask_above_usd=2.5))
        s = S.load_settings(p)
        self.assertEqual(s.disabled_models, frozenset({"claude-opus-5-5"}))
        self.assertEqual(s.ask_above_usd, 2.5)

    def test_ask_above_usd_must_be_finite_positive(self):
        for bad in (0, -1, float("inf"), True, "5"):
            with self.subTest(bad=bad):
                with self.assertRaises(S.SettingsError):
                    S._parse(json.dumps({"ask_above_usd": bad}).encode())

    def test_disabled_models_must_be_list_of_names(self):
        for bad in ("x", [""], [1], {"a": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(S.SettingsError):
                    S._parse(json.dumps({"disabled_models": bad}).encode())

    def test_cli_disable_enable(self):
        p = self.tmp / "t.json"
        os.environ[ENV] = str(p)
        self.assertEqual(main(["settings", "disable", "never-pooled-model"]), 0)
        self.assertIn("never-pooled-model", S.load_settings(p).disabled_models)
        self.assertEqual(main(["settings", "enable", "never-pooled-model"]), 0)
        self.assertNotIn("never-pooled-model", S.load_settings(p).disabled_models)

    def test_cli_enable_unknown_is_noop_success(self):
        p = self.tmp / "u.json"
        os.environ[ENV] = str(p)
        self.assertEqual(main(["settings", "enable", "not-disabled"]), 0)
        self.assertEqual(S.load_settings(p).disabled_models, frozenset())

    def test_cli_set_ask_above_usd(self):
        p = self.tmp / "a2.json"
        os.environ[ENV] = str(p)
        self.assertEqual(main(["settings", "set", "ask_above_usd", "3"]), 0)
        self.assertEqual(S.load_settings(p).ask_above_usd, 3.0)

    def test_cli_show_lists_disabled_sorted(self):
        os.environ[ENV] = str(self.tmp / "sh.json")
        main(["settings", "disable", "b"]); main(["settings", "disable", "a"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["settings", "show"]), 0)
        self.assertEqual(json.loads(out.getvalue())["disabled_models"], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
