"""Function composition through the reviewed Core compiler and system C compiler."""

import os
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from compiler.xe_ast.backend_c import AnnotatedChecker, CBackend
from compiler.xe_ast.build import compile_generated
from compiler.xe_ast.language_policy import language_profile
from compiler.xe_ast.parser import parse_source
from compiler.xe_ast.semantic import check_source
from compiler.xe_ast.source import Diagnostic, Source

FUNCTIONS = """fn inc(x: i32) -> i32 { x + 1 }
fn twice(x: i32) -> i32 { x * 2 }
"""


class CoreCompositionTests(unittest.TestCase):
    def checked(self, text):
        source = Source(text, "composition.xe")
        tree = parse_source(source.text, source.filename)
        original = deepcopy(tree)
        checker = AnnotatedChecker(source, tree)
        diagnostics = checker.check()
        self.assertEqual(diagnostics + checker.warnings, [], "\n".join(
            item.render() for item in diagnostics + checker.warnings))
        generated = CBackend(checker).generate()
        self.assertEqual(tree, original)
        return checker, generated

    def execute(self, text, expected, *, optimize=False, sanitize=False, panic=False):
        _, generated = self.checked(text)
        flags = ("-O2",) if optimize else ()
        if sanitize:
            flags += ("-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie")
        with tempfile.TemporaryDirectory(prefix="xe-composition-") as temporary:
            root = Path(temporary)
            output = root / "composition"
            compile_generated(generated, root / "composition.c", output,
                              cc=os.environ.get("CC", "gcc"), extra_flags=flags)
            result = subprocess.run([str(output)], text=True, capture_output=True, timeout=5, check=False)
        self.assertEqual(result.stdout, expected)
        self.assertEqual(result.returncode, int(panic), result.stderr)
        if panic:
            lines = result.stderr.splitlines()
            self.assertEqual(len(lines), 2, result.stderr)
            self.assertIn("stop", lines[0])
        else:
            self.assertEqual(result.stderr, "")

    def test_grouped_targets_are_transparent_in_a_call_pipe_and_arm(self):
        self.execute(FUNCTIONS + """enum Code { Value[i32], }
        fn main() -> Unit {
            let a: i32 = ((inc))(3);
            let b: i32 = 3 |> (inc);
            let c: i32 = Code::Value[3] ? { Code::Value :> (inc), };
            let p: Fn[i32 -> i32]@ = inc@;
            println("{} {} {} {}", a, b, c, (p)(3));
        }""", "4 4 4 4\n")

    def test_function_address_alias_expansion_in_type_arguments(self):
        self.execute(FUNCTIONS + """type Entry = Fn[i32 -> i32]@;
        fn[T] id(value: T) -> T { value }
        fn sum(a: i32, b: i32) -> i32 { a + b }
        fn main() -> Unit {
            let a: Entry = id[Entry](inc@);
            let b: Entry = id[Fn[i32 -> i32]@](inc@);
            let c: Entry@ = id[(Fn[i32 -> i32]@)@](a@);
            let d: Fn[(i32, i32) -> i32]@ = id[Fn[(i32, i32) -> i32]@](sum@);
            println("{} {} {} {}", a(3), b(3), (c#)(3), d(2, 2));
        }""", "4 4 4 4\n")
        for arg in ("Fn[i32 -> i32]", "Fn[i32 -> i32]@[mut]", "FnCp[i32 -> i32]"):
            with self.subTest(arg=arg):
                text = (FUNCTIONS + "fn[T] id(value:T)->T{value} fn main()->Unit{"
                        + "id[" + arg + "](inc@);}")
                self.assertEqual(check_source(text)[0].code, "XE-TYPE-0001")

    def test_generic_pipe_diagnostic_preserves_the_direct_call_boundary(self):
        text = "fn[T] id(x:T)->T{x} fn main()->Unit{let a:i32=3 |> id[i32];}"
        error = check_source(text)[0]
        self.assertEqual(error.code, "XE-CORE-0002")
        self.assertIn("泛型管道目标", error.message)

    def test_direction_precedence_and_distinct_concrete_types(self):
        text = FUNCTIONS + """type Number = i32;
        fn main() -> Unit {
            let a ⊑ FnCp[Number -> Number] = inc∘>twice∘>inc;
            let b ⊑ FnCp[i32 -> i32] = inc<∘twice<∘inc;
            let c: i32 = 3 |> inc ∘> twice |> inc;
            println("{} {} {} {} {}", a(3), b(3), c, (inc ∘> twice)(3), 3 |> twice <∘ inc);
        }"""
        checker, generated = self.checked(text)
        main = checker.tree["items"][-1]
        a, b, c, _ = main["body"]["statements"]
        self.assertEqual(a["bound"]["kind"], "CompositionSignature")
        self.assertEqual(len(a["bound"]["parameters"]), 1)
        self.assertEqual(a["value"]["left"]["kind"], "Composition")
        self.assertEqual(b["value"]["right"]["kind"], "Composition")
        self.assertEqual(c["value"]["input"]["handler"]["target"]["kind"], "Composition")
        self.assertNotIn("bound", c)
        self.assertNotEqual(checker.binding_types[id(a)], checker.binding_types[id(b)])
        self.assertTrue(checker.copyable(checker.binding_types[id(a)]))
        self.assertNotIn("closure_5f_environment", generated)
        self.assertNotIn("xe_environment", generated)
        self.execute(text, "9 9 9 8 8\n", optimize=True)

    def test_construct_once_source_order_and_flat_reverse_invocation(self):
        text = """fn one(x: i32) -> i32 { println("one"); x + 1 }
        fn two(x: i32) -> i32 { println("two"); x * 2 }
        fn three(x: i32) -> i32 { println("three"); x - 1 }
        fn make_one() -> Fn[i32 -> i32]@ { println("take one"); one@ }
        fn make_two() -> Fn[i32 -> i32]@ { println("take two"); two@ }
        fn make_three() -> Fn[i32 -> i32]@ { println("take three"); three@ }
        fn main() -> Unit {
            let h ⊑ FnCp[i32 -> i32] = (make_one() ∘> make_two()) <∘ make_three();
            let other ⊑ FnCp[i32 -> i32] = h;
            println("{} {}", h(3), other(4));
        }"""
        checker, generated = self.checked(text)
        [plan] = checker.compositions.values()
        self.assertEqual(plan.order, (2, 0, 1))
        self.assertEqual(len(plan.stages), 3)
        self.assertEqual(generated.count("const xe_closure_5f_environment"), 1)
        self.execute(text, "take one\ntake two\ntake three\nthree\none\ntwo\nthree\none\ntwo\n6 8\n")

    def test_all_four_stage_groupings_keep_the_same_execution_order(self):
        def spellings(stages):
            if len(stages) == 1:
                yield stages[0]
            for split in range(1, len(stages)):
                for first in spellings(stages[:split]):
                    for second in spellings(stages[split:]):
                        yield f"({first} ∘> {second})"
                        yield f"({second} <∘ {first})"

        # Five binary tree shapes, each with two spellings per internal
        # node. Mix known code with two captured addresses in every tree.
        chains = list(spellings(["p", "inc", "q", "offset"]))
        self.assertEqual(len(set(chains)), 5 * 2**3)
        program = FUNCTIONS + """fn begin(a: i32, b: i32) -> i32 { a * 10 - b }
        fn offset(x: i32) -> i32 { x - 5 }
        fn main() -> Unit {
            let p: Fn[(i32, i32) -> i32]@ = begin@;
            let q: Fn[i32 -> i32]@ = twice@;
        """
        for index, chain in enumerate(chains):
            program += f"""
                let c{index} ⊑ FnCp[(i32, i32) -> i32] = {chain};
                let d{index} ⊑ FnCp[(i32, i32) -> i32] = c{index};
                println("{{}} {{}}", c{index}(4, 3), d{index}(3, 2));
            """
        # Both answers follow 2 * (10*a - b + 1) - 5.
        self.execute(program + "}", "71 53\n" * len(chains), optimize=True)

    def test_hygiene_and_each_capture_occurrence_has_its_own_snapshot(self):
        self.execute(FUNCTIONS + """fn main() -> Unit {
            let __g: Fn[i32 -> i32]@ = twice@;
            let straight ⊑ FnCp[i32 -> i32] = inc ∘> __g;
            let[mut] pointer: Fn[i32 -> i32]@ = inc@;
            let original ⊑ FnCp[i32 -> i32] = pointer ∘> { pointer = twice@; pointer } ∘> pointer;
            let moved ⊑ FnCp[i32 -> i32] << original;
            pointer = inc@;
            println("{} {} {} {}", straight(3), moved(3), moved(3), pointer(3));
        }""", "8 16 16 4\n", sanitize=True)

    def test_bound_composition_is_copied_when_used_as_a_stage(self):
        self.execute(FUNCTIONS + """fn main() -> Unit {
            let[mut] fp: Fn[i32 -> i32]@ = inc@;
            let h ⊑ FnCp[i32 -> i32] = fp ∘> twice;
            let copied ⊑ FnCp[i32 -> i32] = h;
            let nested ⊑ FnCp[i32 -> i32] = inc <∘ h;
            let static ⊑ FnCp[i32 -> i32] = inc ∘> twice;
            let both ⊑ FnCp[i32 -> i32] = nested ∘> static;
            let moved ⊑ FnCp[i32 -> i32] << h;
            fp = twice@;
            println("{} {} {} {} {}", copied(3), nested(3), moved(3), static(3), both(3));
        }""", "8 9 8 8 20\n", sanitize=True)

    def test_reused_static_stage_has_no_environment_and_retains_type_identity(self):
        text = FUNCTIONS + """fn main() -> Unit {
            let h ⊑ FnCp[i32 -> i32] = inc ∘> twice;
            let copy ⊑ FnCp[i32 -> i32] = h;
            let both ⊑ FnCp[i32 -> i32] = h ∘> (copy);
            let result: i32 = 3 |> both;
            println("{} {}", result, h(3));
        }"""
        checker, generated = self.checked(text)
        h, copy, both, *_ = checker.tree["items"][-1]["body"]["statements"]
        self.assertEqual(checker.binding_types[id(h)], checker.binding_types[id(copy)])
        self.assertNotEqual(checker.binding_types[id(h)], checker.binding_types[id(both)])
        self.assertNotIn("xe_environment", generated)
        self.assertNotIn("closure_5f_environment", generated)
        self.execute(text, "18 8\n", optimize=True)

    def test_multi_parameter_addresses_and_first_executed_stage(self):
        text = FUNCTIONS + """type Small = u8;
        type Entry = Fn[(Small, bool) -> i32]@;
        fn count(n: Small, enabled: bool) -> i32 {
            println("{}", n);
            if enabled { 20 } else { 0 }
        }
        fn disabled(n: Small, enabled: bool) -> i32 { 0 }
        fn main() -> Unit {
            let[mut] fp: Entry = count@;
            let q: Entry@ = fp@;
            let h ⊑ FnCp[(u8, bool) -> i32] = fp ∘> twice;
            let nested ⊑ FnCp[(Small, bool) -> i32] = inc <∘ h;
            let saved: i32 = fp({ fp = disabled@; 250 + 5 }, { println("arg 2"); true });
            println("{} {} {} {}", saved, (q#)(7, true), nested(8, true), (twice <∘ count)(9, true));
        }"""
        checker, _ = self.checked(text)
        aliases = [node for node in checker.tree["items"] if node["kind"] == "TypeAlias"]
        signature = aliases[-1]["type"]["target"]
        self.assertEqual(signature["kind"], "CodeSignature")
        self.assertEqual(len(signature["parameters"]), 2)
        self.assertEqual(str(checker.alias_types["Entry"]), "Fn[(u8, bool) -> i32]@")
        self.execute(text, "arg 2\n255\n8\n9\n20 0 41 40\n", optimize=True)

    def test_three_arguments_preserve_order_and_stop_at_return(self):
        self.execute(FUNCTIONS + """type Entry = Fn[(bool, Tiny, i32) -> i32]@;
        type Tiny = u8;
        fn choose(enabled: bool, tag: Tiny, x: i32) -> i32 {
            println("tag {}", tag);
            if enabled { x } else { 0 }
        }
        fn run(stop: bool, fp: Entry) -> i32 {
            let h ⊑ FnCp[(bool, u8, i32) -> i32] = twice <∘ fp;
            let copy ⊑ FnCp[(bool, Tiny, i32) -> i32] = h;
            copy({ println("first"); true },
                 { println("second"); if stop { return 7; } 255 },
                 { println("third"); 21 })
        }
        fn main() -> Unit { println("{} {}", run(true, choose@), run(false, choose@)); }
        """, "first\nsecond\nfirst\nsecond\nthird\ntag 255\n7 42\n", sanitize=True)

    def test_code_addresses_and_rebinding_before_arguments(self):
        self.execute(FUNCTIONS + """type Entry = Fn[i32 -> i32]@;
        fn give(ready: bool) -> Entry { if ready { inc@ } else { twice@ } }
        fn run(entry: Entry, n: i32) -> i32 { entry(n) }
        fn main() -> Unit {
            let[mut] p: Entry = give(true);
            let q: Entry@ = p@;
            let w: Entry@[mut] = p@[mut];
            let copy: Entry = (p#)@;
            let early: i32 = p({ p = twice@; 3 });
            w# = inc@;
            let explicit: i32 = p#({ p = twice@; 3 });
            println("{} {} {} {} {}", early, explicit, (q#)(3), (q##)(3), run(copy, 3));
        }""", "4 4 6 6 4\n", optimize=True)

    def test_lifetime_of_the_address_box_and_the_code_are_distinct(self):
        self.execute(FUNCTIONS + """type Entry = Fn[i32 -> i32]@;
        fn choose() -> Entry {
            let p: Entry = inc@;
            let q: Entry@ = p@;
            q#
        }
        fn main() -> Unit { println("{}", choose()(3)); }
        """, "4\n")
        text = FUNCTIONS + """type Entry = Fn[i32 -> i32]@;
        fn escape() -> Entry@ { let p: Entry = inc@; p@ }
        fn main() -> Unit {}
        """
        self.assertEqual([item.code for item in check_source(text)], ["XE-PTR-0004"])

    def test_pipe_input_context_and_evaluation_precede_target(self):
        self.execute(FUNCTIONS + """fn index(x: u8) -> u8 { x }
        fn positive(x: u8) -> bool { x > 0 }
        fn choose(x: bool) -> i32 { if x { 40 } else { 0 } }
        fn make() -> Fn[i32 -> i32]@ { println("make"); twice@ }
        fn main() -> Unit {
            let[mut] p: Fn[i32 -> i32]@ = inc@;
            let result: i32 = { println("input"); p = twice@; 3 } |> p ∘> (make());
            let plain: i32 = { p = inc@; 3 } |> p;
            let h ⊑ FnCp[u8 -> i32] = index ∘> positive ∘> choose;
            let answer: i32 = 250 + 5 |> h |> inc;
            println("{} {} {}", result, plain, answer);
        }""", "input\nmake\n12 4 41\n")

    def test_unit_is_one_value_and_branch_handlers_keep_their_syntax(self):
        self.execute("""enum Flag { Value[bool], }
        fn before(x: i32) -> Unit { println("{}", x); }
        fn after(x: Unit) -> bool { true }
        fn evaluate(x: bool) -> i32 { if x { 42 } else { 0 } }
        fn main() -> Unit {
            let h ⊑ FnCp[i32 -> bool] = before ∘> after;
            let flag: Flag << Flag::Value[h(3)];
            let result: i32 = flag ? { Flag::Value :> evaluate, };
            let p: Fn[Unit -> bool]@ = after@;
            println("{} {}", result, p(unit));
        }""", "3\n42 true\n")

    def test_early_returns_and_panic_stop_remaining_operations(self):
        self.execute(FUNCTIONS + """fn take() -> Fn[i32 -> i32]@ { println("take"); inc@ }
        fn last() -> Fn[i32 -> i32]@ { println("last"); twice@ }
        fn run(stop: bool) -> i32 {
            let h ⊑ FnCp[i32 -> i32] = take() ∘> (if stop {
                let temporary: String << String::from("owned until return");
                return 11;
            } else { twice@ }) ∘> last();
            h(3)
        }
        fn argument_exit() -> i32 {
            let p: Fn[i32 -> i32]@ = inc@;
            p({ return 13; })
        }
        fn main() -> Unit { println("{} {} {}", run(true), run(false), argument_exit()); }
        """, "take\ntake\nlast\n11 16 13\n", sanitize=True)
        self.execute(FUNCTIONS + """fn stop(x: i32) -> i32 { println("before"); panic("stop"); x }
        fn after(x: i32) -> i32 { println("after"); x }
        fn main() -> Unit { (stop ∘> after)(3); }
        """, "before\n", panic=True)

    def test_rejected_programs(self):
        for body, code in (
            ("let h ⊑ FnCp[i32 -> i32] = inc ∘> twice <∘ inc;", "XE-PARSE-0001"),
            ("let h ⊑ FnCp[i32 -> bool] = inc ∘> twice;", "XE-COMPOSE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = truth ∘> twice;", "XE-COMPOSE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = inc@;", "XE-COMPOSE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = inc ∘> twice; let k ⊑ FnCp[i32 -> i32] << h; h(3);",
             "XE-MOVE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = inc ∘> twice; let k ⊑ FnCp[i32 -> i32] << h;"
             "let bad ⊑ FnCp[i32 -> i32] = h ∘> inc;", "XE-MOVE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = inc ∘> add;", "XE-COMPOSE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = add <∘ inc;", "XE-COMPOSE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = add ∘> inc;", "XE-COMPOSE-0001"),
            ("let h ⊑ FnCp[(i32, bool) -> i32] = add ∘> inc;", "XE-COMPOSE-0001"),
            ("let h ⊑ FnCp[(i32, i32) -> i32] = add ∘> inc; h(1, false);", "XE-TYPE-0001"),
            ("let h ⊑ FnCp[(i32, i32) -> i32] = add ∘> inc; h(1);", "XE-CALL-0001"),
            ("let h ⊑ FnCp[(i32, i32) -> i32] = add ∘> inc; 3 |> h;", "XE-CALL-0001"),
            ("let h ⊑ FnCp[i32, i32 -> i32] = add ∘> inc;", "XE-PARSE-0001"),
            ("let p: Fn[(i32, i32) -> i32]@ = add@; p(3);", "XE-CALL-0001"),
            ("let p: Fn[i32, i32 -> i32]@ = add@;", "XE-PARSE-0001"),
            ("let p: Fn[() -> i32]@;", "XE-PARSE-0001"),
            ("3 |> add ∘> inc;", "XE-CALL-0001"),
            ("let p: Fn[i32 -> i32]@ = inc@; p();", "XE-CALL-0001"),
            ("let p: Fn[i32 -> i32]@ = inc@; let q: Fn[i32 -> i32]@@ = p@; q(3);", "XE-CALL-0001"),
            ("let code: Fn[i32 -> i32];", "XE-TYPE-0001"),
            ("let p: Fn[i32 -> i32]@[mut] = inc@;", "XE-TYPE-0001"),
            ("let p: Fn[i32 -> i32]@ = inc@; p#;", "XE-TYPE-0001"),
            ("let p: Fn[i32 -> i32]@ = inc@; p# = twice;", "XE-TYPE-0001"),
            ("let p: Array[Fn[i32 -> i32]@, 1] = [inc@];", "XE-CORE-0002"),
            ("let h: FnCp[i32 -> i32];", "XE-TYPE-0001"),
            ("let h ⊑ FnCp[i32 -> i32] = inc ∘> twice; h@;", "XE-COMPOSE-0001"),
            ("let result: i32 = 3 |> inc ∘> twice(3);", "XE-PARSE-0001"),
        ):
            with self.subTest(body=body):
                diagnostics = check_source(FUNCTIONS + "fn truth(x: i32) -> bool { x > 0 }"
                                           "fn add(x: i32, y: i32) -> i32 { x + y }"
                                           f"fn main() -> Unit {{ {body} }}")
                self.assertEqual([item.code for item in diagnostics], [code])

    def test_mismatch_points_to_the_incorrect_parameter_or_result(self):
        for signature, marker, expected in (
            ("(i32, bool) -> i32", "bool", "第 2 个参数"),
            ("(i32, i32) -> u8", "u8", "实际返回 i32"),
        ):
            with self.subTest(signature=signature):
                text = (FUNCTIONS + "fn add(x: i32, y: i32) -> i32 { x + y }"
                        f"fn main() -> Unit {{ let h ⊑ FnCp[{signature}] = add ∘> twice; }}")
                [error] = check_source(text)
                self.assertEqual(error.code, "XE-COMPOSE-0001")
                self.assertEqual(text[error.start:error.end], marker)
                self.assertIn(expected, error.message)

    def test_new_tokens_are_core_only(self):
        text = FUNCTIONS + "fn main() -> Unit { (inc ∘> twice)(3); }"
        with language_profile("legacy"), self.assertRaises(Diagnostic):
            parse_source(text)
