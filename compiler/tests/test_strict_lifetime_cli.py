"""Core lifetime policy must reach every semantic action and the build receipt."""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from compiler.toolchain import main
from compiler.xe_ast.cli import main as flat_main
from compiler.xe_ast.language_policy import lifetime_policy, strict_lifetimes

STRICT = "--strict-lifetimes"
# The pointer target is live. Its explicit risk annotation lets us test the
# driver's build/run boundary without ever creating a dangling pointer.
ANNOTATED = "fn main()->Unit{let x:i32=1;let p:i32@[unsafe]=x@;let n:i32=p#;}"


class StrictLifetimeCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / "main.xe"
        self.source.write_text(ANNOTATED)

    def cli(self, *arguments, entry=main):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = entry([str(arg) for arg in arguments])
        return status, out.getvalue(), err.getvalue()

    def test_scoped_policy_restored_even_on_failure(self):
        self.assertFalse(strict_lifetimes())
        with lifetime_policy(True):
            with lifetime_policy(None):
                self.assertTrue(strict_lifetimes())
                with self.assertRaises(RuntimeError), lifetime_policy(False):
                    self.assertFalse(strict_lifetimes())
                    raise RuntimeError()
            self.assertTrue(strict_lifetimes())
        self.assertFalse(strict_lifetimes())

    def test_diagnostics_and_exit_code_at_both_entry_points(self):
        # Static checks only. Never build or run this invalidation example.
        self.source.write_text("fn main()->Unit{let x:i32=1;let p:i32@=x@;let y:i32<<x;let n:i32=p#;}")
        for entry, action in ((main, "check"), (main, "lint"), (flat_main, "--check")):
            for flags, expected, severity in (([STRICT], 1, "error"), ([], 0, "warning")):
                with self.subTest(action=action, flags=flags):
                    code, _, err = self.cli(*flags, action, self.source, "--diagnostic-format", "json", entry=entry)
                    self.assertEqual(code, expected, err)
                    diagnostics = json.loads(err)["diagnostics"]
                    # Do not also emit the derived unsafe-pointer diagnostic
                    # at the same location or keep a copy as a warning.
                    self.assertEqual([(d["code"], d["severity"]) for d in diagnostics],
                                     [("XE-PTR-0002", severity)])
                    self.assertFalse(strict_lifetimes())

    def test_emit_and_docs_do_not_publish_on_error(self):
        for action in ("emit-c", "doc"):
            with self.subTest(action=action):
                output = self.source.with_suffix(".out")
                output.write_text("previous")
                code, out, err = self.cli(action, STRICT, self.source, "-o", output)
                self.assertEqual(code, 1, err)
                self.assertIn("XE-PTR-0003", err)
                self.assertEqual(out, "")
                self.assertEqual(output.read_text(), "previous")

    def test_compatibility_flags_do_not_select_or_override_strict_mode(self):
        for flag in ("--check-safety", "--check-borrows"):
            for flags, expected in (([], 0), ([STRICT], 1)):
                with self.subTest(flag=flag, flags=flags):
                    code, _, err = self.cli(self.source, "--check", flag, *flags, entry=flat_main)
                    self.assertEqual(code, expected, err)
                    self.assertIn("XE-PTR-0003", err)

    def test_reject_legacy_and_commands_without_semantic_checks(self):
        for argv in (["ast"], ["fmt"], ["clean"], ["doctor"], ["test", "--compiler"],
                     ["check", "--language-profile", "legacy"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as raised:
                self.cli(STRICT, *argv)
            self.assertEqual(raised.exception.code, 2)
            self.assertFalse(strict_lifetimes())
        with self.assertRaises(SystemExit) as raised:
            self.cli(self.source, STRICT, entry=flat_main)
        self.assertEqual(raised.exception.code, 2)

    def test_run_and_test_stop_before_the_system_compiler(self):
        with patch("compiler.driver.cc_identity", side_effect=AssertionError("unexpected C compilation")):
            code, _, err = self.cli("run", self.source, STRICT)
            self.assertEqual(code, 1)
            self.assertIn("XE-PTR-0003", err)
            code, out, _ = self.cli("test", self.source, STRICT, "--message-format=json")
            self.assertEqual(code, 1)
            item = json.loads(out)["tests"][0]
            self.assertEqual(item["phase"], "compile")
            self.assertEqual(item["diagnostics"][0]["code"], "XE-PTR-0003")

    @unittest.skipUnless(shutil.which("cc"), "requires a system C compiler")
    def test_strict_test_compiles_and_runs_a_live_pointer(self):
        self.source.write_text('''fn main()->Unit {
            let[mut] value:i32 = 41;
            let p:i32@[mut] = value@[mut];
            p# = p# + 1;
            println("{}", value);
        }''')
        code, out, err = self.cli("test", self.source, STRICT, "--message-format=json")
        self.assertEqual((code, err), (0, ""), out)
        result = json.loads(out)["tests"][0]
        self.assertEqual((result["passed"], result["stdout"]), (True, "42\n"))

    @unittest.skipUnless(shutil.which("cc"), "requires a system C compiler")
    def test_warning_build_is_never_reused_to_bypass_strict_check(self):
        args = ("build", self.source, "--message-format=json")
        code, out, err = self.cli(*args)
        self.assertEqual(code, 0, err)
        self.assertTrue(Path(json.loads(out)["program"]).is_file())
        self.assertEqual(json.loads(err)["diagnostics"][0]["severity"], "warning")
        code, out, err = self.cli(*args, STRICT)
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(json.loads(err)["diagnostics"][0]["severity"], "error")

    @unittest.skipUnless(shutil.which("cc"), "requires a system C compiler")
    def test_policy_is_part_of_the_receipt_and_cache_key(self):
        self.source.write_text(ANNOTATED.replace("@[unsafe]", "@"))
        for flags, cached in (([], False), ([STRICT], False), ([STRICT], True), ([], False)):
            with self.subTest(flags=flags, cached=cached):
                code, out, err = self.cli("build", self.source, "--message-format=json", *flags)
                self.assertEqual((code, err), (0, ""))
                result = json.loads(out)
                self.assertIs(result["cached"], cached)
                receipt = json.loads(Path(result["receipt"]).read_text())
                self.assertIs(receipt["build"]["strict_lifetimes"], bool(flags))
