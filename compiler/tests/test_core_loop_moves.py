"""An outer owner can be consumed when no path returns to this while header."""
import unittest

from compiler.tests import test_core_enum_backend as enums
from compiler.xe_ast.semantic import check_source

HELPERS = """fn discard(s:String)->Unit { unit }
fn receive(s:String, n:i32)->Unit { println("unexpected {}", n); }
"""

ONCE = HELPERS + """fn once(ready:bool)->Unit {
    let s:String << String::from("once");
    while ready { discard(s); break; }
    println("after");
}
fn main()->Unit {
    once(true);
    once(false);
    let s:String << String::from("pending");
    while true { receive(s, { break; 0 }); }
    println("done");
}"""


class CoreLoopMoveTests(unittest.TestCase):
    def rejected(self, body, code):
        text = HELPERS + """fn test(ready:bool)->Unit {
            let s:String << String::from("s");
        """ + body + "}"
        errors = check_source(text, "loop-move.xe")
        self.assertTrue(errors, text)
        self.assertEqual(errors[0].code, code, errors[0].render())

    def test_zero_or_one_iteration_and_unfinished_arguments_drop_exactly_once(self):
        enums.CoreEnumBackendTests().execute(
            ONCE, "drop:once\nafter\nafter\ndrop:once\ndrop:pending\ndone\n", trace=True)

    def test_ordinary_arguments_and_break_cleanup_with_default_sanitizers(self):
        enums.CoreEnumBackendTests().execute(ONCE, "after\nafter\ndone\n", sanitize=True)

    def test_every_possible_break_and_false_exit_contributes_to_the_read(self):
        for loop in (
            "while true { discard(s); break; }",
            "while ready { discard(s); break; }",
            "while true { if ready { discard(s); break; } break; }",
            "while true { if ready { break; } discard(s); break; }",
            "while { discard(s); ready } { return; }",
            "while true { receive(s, { break; 0 }); }",
            "while true { while true { discard(s); break; } break; }",
        ):
            with self.subTest(loop=loop):
                self.rejected(loop + 'println("{}", s@);', "XE-MOVE-0001")

    def test_return_does_not_move_the_owner_on_the_break_path(self):
        text = HELPERS + """fn choose(ready:bool)->Unit {
            let s:String << String::from("s");
            while true {
                if ready { discard(s); return; }
                break;
            }
            println("{}", s@);
        }
        fn main()->Unit { choose(true); choose(false); }"""
        enums.CoreEnumBackendTests().execute(text, "drop:s\ns\ndrop:s\n", trace=True)

    def test_condition_effects_precede_both_exits_and_rebuilding_is_path_sensitive(self):
        text = HELPERS + """fn choose(ready:bool)->Unit {
            let[mut] s:String << String::from("old");
            while { discard(s); ready } {
                s << String::from("new");
                break;
            }
            println("{}", s@);
        }
        fn main()->Unit { choose(true); choose(false); }"""
        self.assertEqual(check_source(text)[0].code, "XE-MOVE-0001")
        # A literal true condition leaves only the break exit.
        rebuilt = text.replace("while { discard(s); ready } {", "while (true) { discard(s);")
        enums.CoreEnumBackendTests().execute(rebuilt, "drop:old\nnew\ndrop:new\n" * 2, trace=True)

    def test_backedges_still_reject_moving_the_same_outer_owner(self):
        for loop in (
            "while ready { discard(s); }",
            "while true { discard(s); continue; }",
            "while true { discard(s); if ready { continue; } break; }",
            "while { discard(s); ready } { continue; }",
            "while true { receive(s, { continue; 0 }); }",
            "while ready { while true { discard(s); break; } }",
            "while true { while true { discard(s); break; } continue; }",
        ):
            with self.subTest(loop=loop):
                self.rejected(loop, "XE-MOVE-0003")

    def test_fresh_owner_each_outer_iteration_and_inner_continue_target(self):
        text = HELPERS + """fn main()->Unit {
            let[mut] i:i32 = 0;
            while i < 2 {
                let s:String << String::from("fresh");
                while true { discard(s); break; }
                i = i + 1;
            }
            let last:String << String::from("last");
            while true {
                while i < 3 { i = i + 1; continue; }
                discard(last);
                break;
            }
            println("{}", i);
        }"""
        enums.CoreEnumBackendTests().execute(text, "drop:fresh\ndrop:fresh\ndrop:last\n3\n", trace=True)

    def test_dead_body_or_later_argument_cannot_create_a_backedge(self):
        text = HELPERS + """fn main()->Unit {
            let s:String << String::from("once");
            while false { discard(s); }
            while true {
                discard(s);
                receive({ break; String::from("dead") }, { continue; 0 });
            }
            println("after");
        }"""
        enums.CoreEnumBackendTests().execute(text, "drop:once\nafter\n", trace=True)

    def test_branch_handler_exit_keeps_the_correct_moved_state_and_target(self):
        for jump, expected in (("break", "XE-MOVE-0001"), ("continue", "XE-MOVE-0003")):
            with self.subTest(jump=jump):
                text = HELPERS + """enum E { A, B, }
                fn test(e:E)->Unit {
                    let s:String << String::from("s");
                    while true {
                        e ? {
                            E::A :> () -> { discard(s); JUMP; },
                            E::B :> () -> { break; },
                        };
                    }
                    println("{}", s@);
                }""".replace("JUMP", jump)
                self.assertEqual(check_source(text)[0].code, expected)

    def test_explicit_copy_transfer_invalidates_the_direct_source(self):
        self.rejected("let n:i32 = 1; while true { let other:i32 << n; break; }"
                      'println("{}", n);', "XE-MOVE-0001")
