"""Paper packs for disconnected stations: two routes, a signed opening condition."""
from domain import manuals
from runtime import storage
from runtime.errors import BusinessError
from tests.workshop import BenchCase

OFFLINE={"station":"STATION-PAPER","credential":"BADGE-DEMO","craft":"CRAFT-PLEAT",
         "audience_level":1,"mins":12,"starts":"2026-12-13T09:00:00Z",
         "ends":"2026-12-13T09:20:00Z","offline":True}


class PaperTests(BenchCase):
    def setUp(self):
        super().setUp()
        for closing,action,page,booklet,caption in (
            ("PART-CLOSE-PLEAT","PART-PLEAT",10,"BOOK-CORE","Fold away the pleat proxy"),
            ("PART-CLOSE-JIG","PART-JIG",11,"BOOK-ALT","Store the tray jig after folding"),
        ):
            self.call("source-catalogue",{
                "code":closing,"booklet":booklet,"kind":"cleanup","caption":caption,
                "minutes":2,"level":1,"page":page,"follows":action})

    def book(self,**fields):
        return self.call("station-book",{**OFFLINE,**fields})

    def paper(self,code="PACK-PAPER",station="STATION-PAPER"):
        return self.call("pack-issue",{"station":station,"code":code})

    def open(self,condition="dry",revision=1,when="2026-12-13T09:00:00Z"):
        return self.call("station-advance",{"station":"STATION-PAPER","revision":revision,
                                            "state":"live","when":when,"witness":"WIT-PAPER",
                                            "condition":condition})

    def sight(self,suffix,excerpt,seen,received):
        return self.call("exposure",{"id":"SEEN-"+suffix,"pack":"PACK-PAPER","excerpt":excerpt,
                                     "board":"BOARD-PAPER","seen":seen,"received":received})

    def mark(self,suffix,selected,received):
        return self.call("decision",{"id":"USE-"+suffix,"sighting":"SEEN-"+suffix,"mark":"selected",
                                     "witness":"WIT-PAPER","selected":selected,"received":received})

    def route(self,condition):
        page=self.call("pack-inspect",{"pack":"PACK-PAPER"},"viewer")
        return {phase:page["routes"][condition][phase]["excerpt"] for phase in manuals.PARTS}

    def test_paper_page_shares_opening_and_prints_two_routes(self):
        self.book()
        result=self.paper()
        self.assertEqual(result["pack"]["mode"],"paper")
        self.assertEqual(result["pack"]["pack_count"],5)
        dry, wet=result["routes"]["dry"],result["routes"]["wet"]
        self.assertEqual(dry["setup"]["excerpt"],wet["setup"]["excerpt"])
        self.assertEqual({dry["motion"]["excerpt"],wet["motion"]["excerpt"]},{"PART-JIG","PART-PLEAT"})
        self.assertEqual(dry["cleanup"]["follows"],dry["motion"]["excerpt"])
        self.assertEqual(wet["cleanup"]["follows"],wet["motion"]["excerpt"])
        for route in (dry,wet):
            self.assertEqual([route[phase]["phase"] for phase in manuals.PARTS],list(manuals.PARTS))
            self.assertLessEqual(route["minutes"],OFFLINE["mins"])
        self.assertLessEqual(len({row["excerpt"] for row in result["fragments"]}),5)

    def test_route_that_does_not_fit_original_minutes_is_never_issued(self):
        tight={**OFFLINE,"station":"STATION-TIGHT","credential":"BADGE-NEW","mins":3,
               "starts":"2026-12-13T09:00:00Z","ends":"2026-12-13T09:03:00Z"}
        self.call("station-book",tight)
        with self.assertRaisesRegex(BusinessError,"Two complete paper routes"):
            self.paper("PACK-TIGHT","STATION-TIGHT")
        with storage.transaction(self.db,write=False) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM packs WHERE code='PACK-TIGHT'").fetchone())

    def test_offline_opening_must_sign_a_condition(self):
        self.book()
        self.paper()
        with self.assertRaisesRegex(BusinessError,"dry or wet"):
            self.open(condition=None)
        signed=self.open("dry")
        self.assertEqual(signed["condition"],"dry")
        status=self.call("station-status",{"station":"STATION-PAPER"})
        self.assertEqual(status["station"]["condition"],"dry")

    def test_condition_is_only_recorded_on_offline_stations(self):
        self.issue()
        with self.assertRaisesRegex(BusinessError,"Only an offline station"):
            self.advance(condition="dry")

    def test_only_the_signed_route_may_be_witnessed(self):
        self.book()
        self.paper()
        self.open("dry")
        dry, wet=self.route("dry"),self.route("wet")
        with self.assertRaisesRegex(BusinessError,"not on the paper route"):
            self.sight("WET",wet["motion"],"2026-12-13T09:04:00Z","2026-12-13T09:04:30Z")
        with self.assertRaisesRegex(BusinessError,"not on the paper route"):
            self.sight("WETEND",wet["cleanup"],"2026-12-13T09:14:00Z","2026-12-13T09:14:30Z")
        self.assertEqual(self.sight("SET",dry["setup"],"2026-12-13T09:04:00Z","2026-12-13T09:04:30Z")["excerpt"],
                         dry["setup"])

    def test_inspect_prints_the_page_before_and_after_the_opening(self):
        self.book()
        self.paper()
        before=self.call("pack-inspect",{"pack":"PACK-PAPER"},"viewer")
        self.assertIsNone(before["signed_condition"])
        self.assertEqual(sorted(before["routes"]),["dry","wet"])
        self.assertEqual(before["routes"]["dry"]["setup"]["page"],2)
        self.open("wet")
        after=self.call("pack-inspect",{"pack":"PACK-PAPER"},"viewer")
        self.assertEqual(after["signed_condition"],"wet")
        self.assertEqual({p:after["routes"]["wet"][p]["excerpt"] for p in manuals.PARTS},self.route("wet"))

    def test_unwalked_route_counts_as_neither_selected_nor_passed(self):
        self.book()
        self.paper()
        self.open("dry")
        route=self.route("dry")
        self.sight("SET",route["setup"],"2026-12-13T09:04:00Z","2026-12-13T09:04:30Z")
        self.mark("SET","2026-12-13T09:06:00Z","2026-12-13T09:07:00Z")
        timeline=self.call("pack-timeline",{"pack":"PACK-PAPER"})
        wet=self.route("wet")
        untracked=[row for row in timeline["rows"] if row["excerpt"] in (wet["motion"],wet["cleanup"])]
        self.assertTrue(all(row["first_seen"] is None and row["mark"] is None for row in untracked))
        self.assertEqual(timeline["awaiting_witness"],0)

    def test_late_records_still_obey_the_original_receipt_windows(self):
        self.book()
        self.paper()
        self.open("dry")
        route=self.route("dry")
        with self.assertRaisesRegex(BusinessError,"nonnegative delay window"):
            self.sight("LATE",route["setup"],"2026-12-13T09:04:00Z","2026-12-13T09:10:00Z")
        self.sight("SET",route["setup"],"2026-12-13T09:04:00Z","2026-12-13T09:04:30Z")
        with self.assertRaisesRegex(BusinessError,"nonnegative delay window"):
            self.mark("SET","2026-12-13T09:16:00Z","2026-12-13T09:31:01Z")
        self.mark("SET","2026-12-13T09:16:00Z","2026-12-13T09:31:00Z")

    def test_collection_must_follow_the_signed_route_one_per_phase(self):
        self.book()
        self.paper()
        self.open("dry")
        route=self.route("dry")
        for suffix,phase,seen in (("SET","setup","09:04"),("MOV","motion","09:08")):
            self.sight(suffix,route[phase],"2026-12-13T"+seen+":00Z","2026-12-13T"+seen+":30Z")
            self.mark(suffix,"2026-12-13T09:16:00Z","2026-12-13T09:17:00Z")
        self.call("station-advance",{"station":"STATION-PAPER","revision":2,"state":"finished",
                                     "when":"2026-12-13T09:20:00Z","witness":"WRAP-PAPER"})
        with self.assertRaisesRegex(BusinessError,"one witnessed selection per phase"):
            self.call("pack-collect",{"pack":"PACK-PAPER"})
        self.sight("END",route["cleanup"],"2026-12-13T09:14:00Z","2026-12-13T09:14:30Z")
        self.mark("END","2026-12-13T09:16:00Z","2026-12-13T09:17:00Z")
        collected=self.call("pack-collect",{"pack":"PACK-PAPER"})
        self.assertEqual(collected["condition"],"dry")
        self.assertEqual([row["phase"] for row in collected["selected"]],list(manuals.PARTS))
        self.assertEqual([row["excerpt"] for row in collected["selected"]],
                         [route[phase] for phase in manuals.PARTS])

    def test_cleanup_must_follow_a_motion_action(self):
        with self.assertRaisesRegex(BusinessError,"must follow a motion action"):
            self.call("source-catalogue",{"code":"PART-BAD","booklet":"BOOK-CORE","kind":"cleanup",
                                          "caption":"Wrong link","minutes":2,"level":1,"page":12,
                                          "follows":"PART-TABLE"})
        with self.assertRaisesRegex(BusinessError,"closing excerpt"):
            self.call("source-catalogue",{"code":"PART-BAD2","booklet":"BOOK-CORE","kind":"motion",
                                          "caption":"Not a closing","minutes":2,"level":1,"page":13,
                                          "follows":"PART-PLEAT"})

    def test_connected_station_still_gets_a_single_online_bundle(self):
        result=self.issue()
        self.assertEqual(result["pack"]["mode"],"online")
        self.assertIsNone(result["routes"])
        self.assertIsNone(result["signed_condition"])
        self.assertNotIn("PART-CLOSE-JIG",[row["excerpt"] for row in result["fragments"]])
        self.assertNotIn("PART-CLOSE-PLEAT",[row["excerpt"] for row in result["fragments"]])
