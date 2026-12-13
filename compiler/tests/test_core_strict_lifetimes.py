"""Unsafe examples stop at static analysis. Only SAFE runs on the backend."""
import unittest

from compiler.tests import test_core_enum_backend as backend
from compiler.xe_ast.backend_c import AnnotatedChecker, CBackend, lower_to_c
from compiler.xe_ast.language_policy import lifetime_policy
from compiler.xe_ast.parser import parse_source
from compiler.xe_ast.source import Diagnostic, Source

SAFE = """fn choose(a:i32@, b:i32@, limit:i32)->i32@ {
    let[mut] p:i32@=a;
    let[mut] i:i32=0;
    while i < limit {
        i=i+1;
        if i==1 { p=b; continue; }
        break;
    }
    p
}
fn main()->Unit {
    let[mut] a:i32=0;
    let p:i32@[mut]=a@[mut];
    let q:i32@[mut]=p;
    let r:i32@[mut]@=p@;
    q#=41;
    p#=r##+1;
    let b:i32=7;
    println("{} {}",choose(a@,b@,0)#,choose(a@,b@,2)#);
}"""


class StrictLifetimeTests(unittest.TestCase):
    def analyze(self, text, strict):
        with lifetime_policy(strict):
            checker = AnnotatedChecker(Source(text), parse_source(text))
            checker.check()
            return checker

    def risk(self, text, code="XE-PTR-0002"):
        ordinary = self.analyze(text, False)
        strict = self.analyze(text, True)
        self.assertEqual(ordinary.diagnostics, [], text)
        self.assertEqual(strict.warnings, [], text)
        self.assertIn(code, [d.code for d in ordinary.warnings], text)
        self.assertTrue(all(d.severity == "warning" for d in ordinary.warnings))
        self.assertTrue(all(d.severity == "error" for d in strict.diagnostics))
        self.assertEqual([(d.code, d.start, d.end) for d in ordinary.warnings],
                         [(d.code, d.start, d.end) for d in strict.diagnostics])
        with self.assertRaises(Diagnostic):
            CBackend(strict).generate()

    def clean(self, text):
        for strict in (False, True):
            checker = self.analyze(text, strict)
            self.assertEqual(checker.diagnostics + checker.warnings, [], text)

    def test_read_the_stored_pointer_after_its_target_moves(self):
        for prefix, read in (
            ("let p:i32@=x@;", "p#"),
            ("let p:i32@=x@;let q:i32@@=p@;", "q##"),
            ("let p:i32@=x@;let q:i32@@=p@;let r:i32@@@=q@;", "r###"),
            ("let a:Array[i32@,1]=[x@];let q:i32@@=a⟦0⟧@;", "q##"),
            ("let p:i32@=x@;let q:i32@@=p@;", "(q#)#"),
            ("let p:i32@=x@;let z:i32@=y@;let q:i32@@=if b {z@} else {p@};", "q##"),
        ):
            with self.subTest(read=read, prefix=prefix):
                self.risk("fn f(b:bool)->Unit{let x:i32=1;let y:i32=0;" + prefix
                          + "let moved:i32 << x;let n:i32=" + read + ";}")

    def test_nonreaching_move_does_not_taint_other_arms(self):
        for body in (
            "if b {let y:i32 << x;return;} let n:i32=p#;",
            "if b {let y:i32 << x;} else {let n:i32=p#;}",
            "if b {let n:i32=p#;} else {let y:i32 << x;}",
            "let y:i32 << x; x=2; let n:i32=p#;",
            "let y:i32 << x; p=z@; let n:i32=q##;",
            "let y:i32 << x; {let other:i32@=z@;let n:i32=other#;};",
        ):
            with self.subTest(body=body):
                self.clean("fn f(b:bool)->Unit{let[mut] x:i32=1;let z:i32=0;"
                           "let[mut] p:i32@=x@;let q:i32@@=p@;" + body + "}")
        self.risk("fn f(b:bool)->Unit{let x:i32=1;let p:i32@=x@;"
                  "if b {let y:i32 << x;} let n:i32=p#;}")

    def test_indirect_store_checks_after_rhs(self):
        self.risk("""fn f()->Unit{let[mut] x:i32=1;let p:i32@[mut]=x@[mut];
            p#={let y:i32 << x; 2};}""")
        self.risk("""fn f()->Unit{
            let[mut] a:Array[i32,1]=[1];
            let w:View[i32@[mut]]=a⟨..⟩[@[mut]];
            w⟦0⟧#={let b:Array[i32,1] << a; 2};
        }""")
        self.risk("""fn f()->Unit{
            let a:Array[i32,1]=[1];let p:Array[i32,1]@=a@;
            let n:i32=p#⟦{let b:Array[i32,1] << a; 0}⟧;
        }""")
        self.clean("""fn f()->Unit{let[mut] x:i32=1;let p:i32@[mut]=x@[mut];
            p#={let y:i32 << x; return; 2};}""")

    def test_unresolved_projection_and_annotated_access(self):
        for text in (
            "fn f(p:i32@@)->i32@{p#}",
            "fn f(p:i32@[unsafe])->i32{p#}",
            "struct S{a:i32,} fn f(p:S@[unsafe])->i32{p.a}",
            "fn f(p:String@[unsafe])->String{p.clone()}",
            "fn read(p:i32@)->i32{p#} fn f(p:i32@[unsafe])->i32{read(p)}",
        ):
            with self.subTest(text=text):
                self.risk(text, "XE-PTR-0003")

    def test_call_arguments_and_generic_instance(self):
        self.risk("""fn receive(p:String@, s:String)->Unit{}
            fn f()->Unit{let s:String << String::from("s");receive(s@,s);}""")
        self.risk("""fn[T] read(p:T@@)->T@{p#}
            fn f(q:i32@@)->i32@{read[i32](q)}""", "XE-PTR-0003")

    def test_only_paths_entering_the_call_can_use_pending_arguments(self):
        preamble = """fn call(p:i32@,a:i32)->Unit{}
            fn f(b:bool)->Unit{let x:i32=42;"""
        self.clean(preamble + "call(x@,{let t:i32 << x; return; 1});}")
        self.clean(preamble + "call(x@,{if b {let t:i32 << x;return;} 1});}")
        self.risk(preamble + "call(x@,{if b {let t:i32 << x;} 1});}")

    def test_loop_sources_reach_a_fixed_point_before_return(self):
        for tail in (
            "while k<2 { if k==1 {return p;} p=x@; k=k+1; } s",
            "while k<2 { k=k+1; if k==1 {p=x@; break;} } p",
            "while k<2 { k=k+1; if k==1 {p=x@; continue;} } p",
            "while k<3 { p=q; q=r; r=x@; k=k+1; } p",
            "while k<3 { k=k+1; while true {p=q;break;} q=x@; } p",
        ):
            text = """fn f(s:i32@)->i32@{
                let x:i32=0;let[mut] p:i32@=s;let[mut] q:i32@=s;let[mut] r:i32@=s;
                let[mut] k:i32=0;""" + tail + "}"
            for strict in (False, True):
                with self.subTest(tail=tail, strict=strict):
                    errors = self.analyze(text, strict).diagnostics
                    self.assertEqual([e.code for e in errors], ["XE-PTR-0004"])

    def test_backedge_is_not_an_exit_and_return_does_not_reach_loop_successor(self):
        for tail in (
            "while k<3 {k=k+1;if k==1 {continue;} p=x@;return s;} p",
            "while true {k=k+1;if k==1 {p=x@;continue;} p=s;break;} p",
        ):
            self.clean("fn f(s:i32@)->i32@{let x:i32=0;let[mut] p:i32@=s;"
                       "let[mut] k:i32=0;" + tail + "}")

    def test_hard_errors_do_not_depend_on_the_mode(self):
        for body, code in (
            ("let x:i32;let n:i32=x;", "XE-INIT-0001"),
            ("let x:i32=1;let y:i32 << x;let n:i32=x;", "XE-MOVE-0001"),
            ("let x:i32=1;let p:i32@=x@;p#=2;", "XE-MUT-0001"),
            ("let p:i32@={let x:i32=1;x@};", "XE-PTR-0004"),
        ):
            for strict in (False, True):
                with self.subTest(body=body, strict=strict):
                    errors = self.analyze("fn f()->Unit{" + body + "}", strict).diagnostics
                    self.assertEqual([e.code for e in errors], [code])

    def test_safe_program_keeps_identical_generated_code_and_alias_semantics(self):
        self.clean(SAFE)
        default_c = lower_to_c(SAFE)
        with lifetime_policy(True):
            self.assertEqual(lower_to_c(SAFE), default_c)
            backend.CoreEnumBackendTests().execute(SAFE, "42 7\n", sanitize=True)
