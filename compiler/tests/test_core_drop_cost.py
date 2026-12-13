"""Move permission stays static even when an owned type needs no runtime cleanup."""
import unittest

from compiler.tests import test_core_struct_backend as structs
from compiler.xe_ast.backend_c import identifier
from compiler.xe_ast.semantic import check_source

POINT = "struct Point { x:i32, }\n"

PLAIN = POINT + """struct Pair { first:Point, second:Point, }
enum Item { Data[i32], Empty, }
fn relay(value:Item)->Item { value }
fn main()->Unit {
    let[mut] i:i32 = 0;
    while i < 3 {
        let pair:Pair << Pair {
            .first << Point { .x = i; };
            .second << Point { .x = 1; };
        };
        let item:Item << relay(Item::Data[pair.first.x + pair.second.x]);
        i = item ? {
            Item::Data :> n:i32 -> n,
            Item::Empty :> () -> 3,
        };
    }
    println("{}", i);
}"""

MIXED = POINT + """enum Item { Plain[i32], Text[String], Empty, }
struct Record { point:Point, item:Item, }
fn main()->Unit {
    let outer:String << String::from("outer");
    let plain:Item << Item::Plain[7];
    let record:Record << Record {
        .point << Point { .x = 1; };
        .item << Item::Text[String::from("inside")];
    };
    let last:String << String::from("last");
    println("done");
}"""


class CoreDropCostTests(unittest.TestCase):
    def assert_no_cleanup_tracking(self, text):
        # Inspect generated C before host optimization. A successful run alone
        # cannot distinguish no cleanup from repeatedly scanning empty slots.
        generated = structs.CoreStructBackendTests().generated(text)
        for label in ("live", "init_order", "scope_epoch", "selected"):
            self.assertNotIn(identifier(label) + "_", generated)

    def test_plain_struct_and_enum_remain_move_only_without_cleanup_scans(self):
        self.assert_no_cleanup_tracking(PLAIN)
        structs.CoreStructBackendTests().execute(PLAIN, "3\n")

    def test_empty_resource_array_and_array_of_plain_values_need_no_flags(self):
        self.assert_no_cleanup_tracking(POINT + """fn main()->Unit {
            let empty:Array[String,0] << [];
            let points:Array[Point,2] << [Point { .x = 1; }, Point { .x = 2; }];
        }""")

    def test_nonowning_fields_do_not_recurse_through_pointer_targets(self):
        self.assert_no_cleanup_tracking("""struct Node { next:Node@, text:String@, }
        fn inspect(value:Node)->Unit {}
        fn main()->Unit {}""")

    def test_no_cleanup_does_not_grant_copy_or_allow_use_after_move(self):
        for statement, code in (
            ("let q:Point = p;", "XE-OWN-0001"),
            ("let q:Point << p; let x:i32 = p.x;", "XE-MOVE-0001"),
        ):
            with self.subTest(statement=statement):
                errors = check_source(POINT + "fn main()->Unit { let p:Point << Point { .x = 1; }; "
                                      + statement + " }", "drop-cost.xe")
                self.assertTrue(errors)
                self.assertEqual(errors[0].code, code, errors[0].render())

    def test_resources_inside_mixed_objects_keep_their_cleanup_order(self):
        structs.CoreStructBackendTests().execute(
            MIXED, "done\ndrop:last\ndrop:inside\ndrop:outer\n", trace=True)

    def test_partial_constructor_skips_plain_field_but_drops_initialized_resource(self):
        text = POINT + """struct Packet { head:String, point:Point, tail:String, }
        fn early()->Unit {
            let packet:Packet << Packet {
                .head << String::from("first");
                .point << Point { .x = 1; };
                .tail << { return; };
            };
        }
        fn main()->Unit { early(); println("done"); }"""
        structs.CoreStructBackendTests().execute(text, "drop:first\ndone\n", trace=True)
