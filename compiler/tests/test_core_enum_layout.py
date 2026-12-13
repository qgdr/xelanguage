"""Compare generated enum storage to C on the host without freezing an ABI."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from compiler.tests import test_core_enum_backend as enums
from compiler.xe_ast.backend_c import identifier
from compiler.xe_ast.build import compile_generated

LAYOUTS = """
enum Signal { Open, Closed, }
enum Token { A[i64], B[i64], C[i64], D[i64], End, }
enum Outer { Left[Token], Right[Token], }
enum Packet { First[Outer], Second[Outer], }
fn main() -> Unit { }
"""

REPLACEMENT = """
enum Entry { Left[String], Number[i64], Right[String], Empty, }
enum Packet { A[Entry], B[Entry], End, }

fn relay(item: Packet) -> Packet {
    item ? { else => whole: Packet -> whole, }
}

fn extract(item: Packet) -> String {
    item ? {
        Packet::End :> () -> String::from("end"),
        else :> entry: Entry -> entry ? {
            Entry::Number :> _ -> String::from("number"),
            Entry::Empty :> () -> String::from("empty"),
            else :> text: String -> { return text; },
        },
    }
}

fn main() -> Unit {
    let[mut] item: Packet << Packet::A[Entry::Left[String::from("old")]];
    item << Packet::B[Entry::Number[123]];
    item << Packet::End;
    item << Packet::B[Entry::Right[String::from("new")]];
    let result: String << extract(relay(item));
    println("{}", result@);
}
"""


class CoreEnumLayoutTests(unittest.TestCase):
    def test_only_one_alternative_occupies_space_at_each_level(self):
        generated = enums.CoreEnumBackendTests().generated(LAYOUTS)
        if enums.CC is None:
            self.skipTest("enum layout checks need a system C compiler")
        # Let C compute padding, tag size and alignment on this platform.
        checks = """
        typedef struct { int tag; } RefSignal;
        typedef struct { int tag; union { int64_t a, b, c, d; } value; } RefToken;
        typedef struct { int tag; union { RefToken left, right; } value; } RefOuter;
        typedef struct { int tag; union { RefOuter first, second; } value; } RefPacket;
        """
        for name in ("Signal", "Token", "Outer", "Packet"):
            concrete = identifier("type_" + name)
            for measure in ("sizeof", "_Alignof"):
                checks += (f'_Static_assert({measure}({concrete}) == {measure}(Ref{name}), '
                           f'"{name} {measure}");\n')
        with tempfile.TemporaryDirectory(prefix="xe-enum-layout-") as directory:
            root = Path(directory)
            compile_generated(generated + checks, root / "layout.c", root / "layout",
                              cc=enums.CC, extra_flags=("-O2",))

    def test_replacement_and_early_return_clean_only_the_active_member(self):
        enums.CoreEnumBackendTests().execute(REPLACEMENT, "drop:old\nnew\ndrop:new\n", trace=True)

    @unittest.skipUnless(sys.platform.startswith("linux"), "ASan no-pie acceptance is Linux-specific")
    def test_optimized_resource_replacement_under_sanitizers(self):
        if enums.CC is None:
            self.skipTest("enum replacement checks need a system C compiler")
        generated = enums.CoreEnumBackendTests().generated(REPLACEMENT)
        with tempfile.TemporaryDirectory(prefix="xe-enum-replacement-") as directory:
            root = Path(directory)
            program = root / "program"
            compile_generated(generated, root / "replacement.c", program, cc=enums.CC,
                              extra_flags=("-O2", "-fsanitize=address,undefined",
                                           "-fno-sanitize-recover=all", "-no-pie"))
            result = subprocess.run([program], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout, "new\n")
