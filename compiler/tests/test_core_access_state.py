"""State at the actual read or write, after evaluating nested expressions.

All invalidation examples are static probes. Only the valid programs with
live owners, whole-array reinitialization or early exit run on the C backend.
"""
import unittest

from compiler.tests import test_core_access_backend as access_backend
from compiler.xe_ast.parser import parse_source
from compiler.xe_ast.semantic import Checker, check_source
from compiler.xe_ast.source import Source

ARRAY = "let[mut] a: Array[i32, 2] = [1, 2];"
MOVE = "let b: Array[i32, 2] << a;"


class CoreAccessStateTests(unittest.TestCase):
    def rejected(self, body, code, preamble=""):
        text = preamble + "fn main() -> Unit {" + body + "}"
        errors = check_source(text, "access-state.xe")
        self.assertEqual([error.code for error in errors], [code], text)

    def execute(self, text, expected):
        access_backend.CoreAccessBackendTests().execute(text, expected)

    def test_readonly_pointer_never_inherits_first_initialization_permission(self):
        sources = (
            "let x: i32 = 1; let p: i32@ = x@;",
            "let[mut] x: i32 = 1; let w: i32@[mut] = x@[mut]; let p: i32@ = w;",
        )
        for source in sources:
            for move in ("", "let y: i32 << x;", "if false { let y: i32 << x; }"):
                with self.subTest(source=source, move=move):
                    self.rejected(source + move + "p# = 9;", "XE-MUT-0001")

    def test_indirect_invalidation_risk_remains_a_warning(self):
        # The policy for raw pointer risks is independent of write permission.
        # Do not build or run this program.
        text = """fn main() -> Unit {
            let[mut] x: i32 = 1;
            let p: i32@[mut] = x@[mut];
            let y: i32 << x;
            p# = 9;
        }"""
        source = Source(text, "pointer-warning.xe")
        checker = Checker(source, parse_source(text, source.filename))
        self.assertEqual(checker.check(), [])
        self.assertIn("XE-PTR-0002", [warning.code for warning in checker.warnings])

    def test_selector_cannot_move_owner_before_read_write_or_address(self):
        for statement in ("let n: i32 = a⟦{%s 0}⟧;", "(a)⟦{%s 0}⟧ = 1;",
                          "let p: i32@ = a⟦{%s 0}⟧@;", "a⟦if true { 0 } else { %s 1 }⟧;"):
            with self.subTest(statement=statement):
                self.rejected(ARRAY + statement % MOVE, "XE-MOVE-0001")

    def test_view_construction_requires_its_owner_after_both_endpoints(self):
        for interval in ("{%s 0}..1", "0..{%s 2}", "0..={%s 1}"):
            for modifier in ("[@]", "[@[mut]]"):
                with self.subTest(interval=interval, modifier=modifier):
                    self.rejected(ARRAY + "a⟨" + interval % MOVE + "⟩" + modifier + ";", "XE-MOVE-0001")

    def test_write_requires_live_parent_after_every_reaching_rhs(self):
        for rhs in ("{%s 9}", "if true { 9 } else { %s 9 }", "{ if false { %s } 9 }"):
            with self.subTest(rhs=rhs):
                self.rejected(ARRAY + "((a)⟦0⟧) = " + rhs % MOVE + ";", "XE-MOVE-0001")

    def test_nested_array_and_field_paths_still_require_the_root(self):
        self.rejected("""let[mut] a: Array[Array[i32, 2], 1] = [[1, 2]];
            (a⟦0⟧)⟦1⟧ = { let b: Array[Array[i32, 2], 1] << a; 9 };""", "XE-MOVE-0001")
        self.rejected("""let[mut] a: Array[Cell, 1] = [Cell { .n = 1; }];
            a⟦0⟧.n = { let b: Array[Cell, 1] << a; 9 };""", "XE-MOVE-0001",
                      "struct Cell { n: i32, } impl Copy for Cell {}")

    def test_rhs_join_uses_current_binding_for_delayed_initialization(self):
        self.rejected("let n: i32; n = if true { 1 } else { n = 1; 2 };", "XE-MUT-0001")
        self.execute("""fn main() -> Unit {
            let n: i32;
            n = if true { 1 } else { 2 };
            println("{}", n);
        }""", "1\n")

    def test_reinitializing_the_entire_array_restores_the_same_storage(self):
        self.execute("""fn main() -> Unit {
            let[mut] a: Array[i32, 2] = [1, 2];
            let n: i32 = a⟦{ let b: Array[i32, 2] << a; a = [3, 4]; 1 }⟧;
            a⟦{ println("index"); 0 }⟧ = {
                let c: Array[i32, 2] << a;
                a = [5, 6];
                9
            };
            println("{} {} {}", n, a⟦0⟧, a⟦1⟧);
        }""", "index\n4 9 6\n")

    def test_return_during_location_skips_rhs_and_returning_rhs_skips_write(self):
        self.execute("""fn locate() -> i32 {
            let[mut] a: Array[i32, 2] = [1, 2];
            a⟦{ let b: Array[i32, 2] << a; return 7; }⟧ = { println("unreached"); 9 };
        }
        fn replace(exit: bool) -> i32 {
            let[mut] a: Array[i32, 2] = [1, 2];
            a⟦0⟧ = if exit { let b: Array[i32, 2] << a; return 8; } else { 9 };
            a⟦0⟧
        }
        fn main() -> Unit {
            println("{} {} {}", locate(), replace(true), replace(false));
        }""", "7 8 9\n")

    def test_captured_view_or_pointer_does_not_depend_on_its_old_box(self):
        self.execute("""fn main() -> Unit {
            let a: Array[i32, 2] = [10, 20];
            let v: View[i32@] = a⟨..⟩[@];
            let p: Array[i32, 2]@ = a@;
            let first: i32 = v⟦{ let w: View[i32@] << v; 0 }⟧#;
            let last: i32 = p#⟦{ let q: Array[i32, 2]@ << p; 1 }⟧;
            println("{} {}", first, last);
        }""", "10 20\n")


if __name__ == "__main__":
    unittest.main()
