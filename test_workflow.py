import json
from pathlib import Path
from unittest import TestCase
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock
import api as a
import projects as p

examples = Path(__file__).parent / "examples"


def example(name):
    return (examples / name).read_text("utf8")


edge_il = """LDP X0
ORF X2
PLS M0
LD X1
ALT M1
LD M0
CNT C0 K2
LD X3
RST C0
LD M1
TMR T0 K20 K10
LD X3
RST T0
LD X2
PLF M2"""
scans = [dict(X0=i % 2 == 0, X1=i % 6 < 3, X2=i % 4 == 1, X3=i % 12 == 10) for i in range(48)]


class LanguageTests(TestCase):
    def test_edges_and_reset(self):
        trace = a.simulate_il(edge_il, scans, scan_ms=100)["trace"]
        for name in ["ST", "C", "FBD", "LD"]:
            src = a.translate_program(edge_il, "IL", name)["source"]
            il = a.translate_program(src, name)["il"]
            self.assertEqual(trace, a.simulate_il(il, scans, scan_ms=100)["trace"])

    def test_branch(self):
        st = "(*模式*) IF X0 THEN\n D0:=5; M0:=TRUE;\nELSIF X1 THEN D0:=8; ELSE M0:=FALSE; END_IF;"
        c = "/*模式*/ if(X0){D0=5; M0=true;} else if(X1){D0=8;}else{M0=false;}"
        for name, code in [("ST", st), ("C", c)]:
            il = a.translate_program(code, name)["il"]
            result = a.simulate_il(il, [dict(X0=True, X1=True), dict(X0=False), dict(X1=False)])
            self.assertEqual(
                [(t["words"]["D0"], t["coils"]["M0"]) for t in result["trace"]],
                [(5, True), (8, True), (8, False)],
            )

    def test_st_blocks(self):
        st = """PROGRAM test VAR T0:TON; C0:CTU; END_VAR
        T0(IN := X0, PT := T#300ms);
        C0(CU := X2, R := X1, PV := 2);
        M0 := C0.Q AND T0.Q;
        END_PROGRAM"""
        il = a.translate_program(st, "ST")["il"]
        tr = a.simulate_il(
            il, [dict(X0=True, X2=True), dict(X2=False), dict(X2=True), {}, dict(X1=True)], scan_ms=100
        )["trace"]
        self.assertEqual([t["coils"]["M0"] for t in tr], [False, False, False, True, False])

    def test_no_condition_overwrite(self):
        for code in [
            "IF M0 THEN M0:=FALSE; D0:=5; END_IF;",
            "IF M00 THEN M0:=FALSE; ELSE D0:=5; END_IF;",
            "T0(IN:=X0,PT:=T#0s);",
            "C0(CU:=X0,R:=C0.Q,PV:=2);",
            "(* open",
        ]:
            with self.assertRaises(ValueError):
                a.translate_program(code, "ST")

    def test_no_eval(self):
        for code in [
            "if(X0=true){M0=true;}",
            "M0 = foo(X0);",
            "M0 = X0; system(1);",
            "M0=0;while(X1){ M0=1; }",
            "M0 = X0; /* truncated",
        ]:
            with self.assertRaises(ValueError):
                a.translate_program(code, "C")

    def test_roundtrip_legacy(self):
        for name in ["latch.ld.json", "Steps.sfc.json", "Star-Delta.st", "Star-Delta.c"]:
            lang = name.split(".")[1].upper()
            self.assertTrue(a.translate_program(example(name), lang)["analysis"]["ok"])

    def test_json(self):
        for src in [
            '{"format":"LD1","format":"LD1","rungs":[]}',
            '{"format":"LD1","rungs":[{"circuit":"X0","action":"OUT M0\\nLD X2"}]}',
        ]:
            with self.assertRaises(ValueError):
                a.translate_program(src, "LD")

    def test_sfc_bad(self):
        for change in [
            {"next": "运行"},
            {"delay": {"timer": "T0", "ms": 0}},
            {"transitions": [{"next": "故障", "when": "D00=0"}]},
        ]:
            s = json.loads(example("Branch.sfc.json"))
            s["steps"][0].update(change)
            with self.assertRaises(ValueError):
                a.translate_program(json.dumps(s), "SFC")

    def test_waveform(self):
        r = a.simulate_il(
            "LD X0\nMOV ID0 D0", [dict(X0=True, ID0=-3), dict(ID0=4)], wave_signals=["X0", "D0", "ID0"]
        )
        self.assertIn("-3…4", r["svg"])
        self.assertEqual(r["trace"][0]["words"]["ID0"], -3)
        with self.assertRaises(ValueError):
            a.simulate_il("LD X0\nOUT M0", [{}], wave_signals=["X1"])

    def test_no_false_pass(self):
        with self.assertRaises(ValueError):
            a.simulate_il("LD X0\nOUT M0", [{}], interlocks=[["M0", "M9"]])


class Workflows(TestCase):
    def test_report(self):
        job = a.program_bundle(
            "; <script>alert(1)</script>\nLD X0\nOUT M0", "IL", scans=[{"X0": True}], wave_signals=["X0", "M0"]
        )
        report = Path(job["files"]["Preview.html"]).read_text("utf8")
        self.assertNotIn("<script>", report)
        self.assertIn("&lt;script&gt;", report)
        self.assertIn("波形与扫描", report)
        self.assertNotIn("file://", report)

    def test_legacy_wave(self):
        self.assertIn("<svg", a.aux.waveform([{"time_ms": 0, "coils": {"M0": True}}], ["M0"]))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        change = patch.object(p, "JOBS", self.path)
        change.start()
        self.addCleanup(change.stop)

    def test_export_six(self):
        for lang, name in [
            ("SFC", "Branch.sfc.json"),
            ("LD", "latch.ld.json"),
            ("ST", "Star-Delta.st"),
            ("C", "Star-Delta.c"),
            ("IL", "Star-Delta.il"),
            ("FBD", "Star-Delta.fbd.json"),
        ]:
            job = a.program_bundle(example(name), lang, scans=scans, scan_ms=100, comments={"X0": "启动"})
            self.assertTrue(job["ok"], job["omitted"])
            self.assertTrue(job["project_readback"])
            self.assertEqual(len(job["roundtrip"]), 4)
            self.assertTrue(all(Path(x).is_file() for x in job["files"].values()))

    def test_sfc_trace(self):
        steps = json.loads(example("Branch.scans.json"))
        j = a.program_bundle(
            example("Branch.sfc.json"), "SFC", scans=steps, scan_ms=100, wave_signals=["D0", "M0"]
        )
        out = j["project"]["output"]
        r = a.simulate_project(out, steps, scan_ms=100)
        self.assertEqual([x["words"]["D0"] for x in r["trace"]], [0, 1, 1, 1, 1, 2, 2, 0, 3, 3, 0])
        with self.assertRaises(ValueError):
            a.simulate_project(out, steps, revision="outdated")

    def test_no_project(self):
        j = a.program_bundle("M0 := X0;", "ST", "XD5-32T4", create_project=False)
        self.assertTrue(j["ok"])
        self.assertFalse(list(self.path.rglob("*.xdp")))

    def test_refuse_violation(self):
        j = a.program_bundle("M0:=X0;M1:=X0;", "ST", scans=[{"X0": True}], interlocks=[["M0", "M1"]])
        self.assertFalse(j["created"])
        self.assertFalse(list(self.path.iterdir()))

    def test_omissions(self):
        j = a.program_bundle("LD X0\nDMOV K100 D10", "IL")
        self.assertFalse(j["ok"])
        self.assertEqual(set(j["omitted"]), {"ST", "C"})

    def test_annotations(self):
        base = a.project_edit(il="; 保持\nLD X0\nOUT M0", comments={"X0": "按钮"})
        added = a.project_edit(
            path=base["output"], revision=base["sha256"], new_module="二号", il="; 备用\nLD M0\nOUT M1"
        )
        edited = a.project_edit(
            path=added["output"], revision=added["sha256"], edits=[dict(op="insert", at=1, il="LD X2\nOUT M2")]
        )
        info = a.project_read(edited["output"])
        self.assertEqual([v["network_comments"] for v in info["modules"]], [{"2": "保持"}, {"1": "备用"}])
        ref = a.project_cross_reference(edited["output"], ["X0", "M0"])["references"]
        self.assertEqual(ref["X0"]["comment"], "按钮")
        self.assertEqual(ref["M0"]["read"][0]["module"], 2)
        self.assertEqual(ref["M0"]["write"][0]["network"], 2)
        restored = a.project_restore(edited["output"])["restored"]
        self.assertEqual(a.project_read(restored)["modules"][0]["network_comments"], {"1": "保持"})

    def test_notes_mismatch(self):
        j = a.project_edit(il="; 注释\nLD X0\nOUT M0")
        Path(j["comments_file"]).write_text('{"sha256":"bad"}', "utf8")
        with self.assertRaises(ValueError):
            a.project_read(j["output"])

    def test_status(self):
        e = Mock()
        e.inspect.return_value = {"model": "PLC1:XD1-10"}
        e._errors.return_value = ["原有报错"]
        with patch("live_edit.Editor", return_value=e):
            self.assertEqual(a.editor_status()["existing_errors"], ["原有报错"])
            e.syntax.assert_not_called()
            e._run.assert_not_called()

    def test_write_preview(self):
        with patch("xdp_editor.current_page", return_value={"changed": False}) as fn:
            self.assertFalse(a.write_program_current("M0:=X0;", "ST")["changed"])
            fn.assert_called_once_with(["LD X0", "OUT M0"], False, None, "XD1-10")


class Experiments(TestCase):
    def test_registers(self):
        r = a.simulate_specialized(
            "XD1-10",
            [dict(op="REGW", args="K1 K5 D0 K2".split()), dict(op="REGR", args="K1 K5 K1 D1 K2".split())],
            {"D0": -1},
        )
        self.assertEqual(r["words"]["D1"], -1)
        self.assertEqual(r["remote"][0]["value"], 65535)

    def test_fault(self):
        r = a.simulate_specialized(
            "XD1-10",
            [
                dict(op="REGW", args="K1 K5 D0 K2".split(), fault="timeout"),
                dict(op="REGR", args="K1 K5 K1 D1 K2".split()),
            ],
            {"D0": 8, "D1": 9},
        )
        self.assertFalse(r["ok"])
        self.assertEqual(r["words"]["D1"], 9)
        self.assertEqual(r["remote"], [])

    def test_motion(self):
        r = a.simulate_specialized(
            "XD5-32T4",
            [
                dict(op="DRVI", args="K100 K50 K200 Y0 Y1".split(), samples=[0, 1, 3], start=20),
                dict(op="DRVA", args="K0 K50 K200 Y0 Y1".split(), samples=[0, 1, 3]),
            ],
        )
        self.assertEqual(r["axes"]["Y0"], 0)
        self.assertEqual(r["log"][0]["trajectory"][-1]["position"], 120)

    def test_pid(self):
        r = a.simulate_specialized(
            "XD1-10",
            [
                dict(
                    op="PID",
                    args="D0 D1 D10 D3".split(),
                    samples=[30, 47],
                    parameters=dict(kp=2, ki=0, kd=0, dt=0.1, minimum=0, maximum=10),
                )
            ],
            dict(D0=50),
        )
        self.assertEqual(r["log"][0]["mv"], [10, 6])


class NativeST(TestCase):
    def setUp(self):
        self.model = "XDH-60A32"
        self.source = "M0 := (X0 OR M0) AND NOT X1;"
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        change = patch.object(p, "JOBS", Path(tmp.name))
        change.start()
        self.addCleanup(change.stop)

    def test_model_boundaries(self):
        self.assertTrue(a.review_il("LD X43\nOUT Y27\nLD M199999\nMOV D999999 HD99999", self.model)["ok"])
        for bad in ["LD X44\nOUT Y0", "LD X0\nOUT Y30", "LD X0\nDMOV D999999 D0", "LD X0\nMOV K1 HD100000"]:
            self.assertFalse(a.review_il(bad, self.model)["ok"])
        self.assertTrue(a.review_il("LD X0\nMOV D1999999 D1", "XDH-60A64")["ok"])

    def test_case(self):
        il = a.translate_program(
            "CASE D0 OF 0: D1:=9; 1: D1:=12; ELSE D1:=-2; END_CASE;", "ST", model=self.model
        )["il"]
        r = a.simulate_il(il, [dict(D0=x) for x in (1, 2, 0)], model=self.model)
        self.assertEqual([t["words"]["D1"] for t in r["trace"]], [12, -2, 9])
        with self.assertRaises(ValueError):
            a.translate_program("CASE D0 OF 1:D1:=1;1:D1:=2;END_CASE;", "ST")

    def test_native_create(self):
        job = a.project_st_edit("RunLatch", self.source, self.model)
        r = a.project_read(job["output"])
        self.assertEqual(r["pous"]["st"][0]["source"], self.source)
        self.assertFalse(r["modules"][0]["il"])
        self.assertEqual(a.project_diff(job["snapshot"], job["output"])["files"], ["plc1/poulist.xmd"])
        self.assertFalse(job["vendor_checked"])
        self.assertTrue(a.project_cross_reference(job["output"])["pous_excluded"])

    def test_update_restore(self):
        job = a.project_st_edit("RunLatch", self.source, self.model)
        updated = a.project_st_edit(
            "RunLatch", "M1 := X2;", self.model, "replace", job["output"], job["sha256"]
        )
        self.assertEqual(a.project_read(updated["output"])["pous"]["st"][0]["source"], "M1 := X2;")
        self.assertEqual(
            a.project_read(a.project_restore(updated["output"])["restored"])["pous"]["st"][0]["source"],
            self.source,
        )
        with self.assertRaises(ValueError):
            a.project_st_edit("RunLatch", "M0 := X3;", self.model, "replace", job["output"], "stale")
        with self.assertRaises(ValueError):
            a.project_st_edit("Other", "M0 := X3;", self.model, "create", job["output"], job["sha256"])

    def test_protected(self):
        import pou

        f = {
            pou.KEY: pou.SAMPLE.read_bytes()
            .replace(b"false</IsEncrypt>", b"true</IsEncrypt>")
            .replace(b"<SourceCode />", b"<SourceCode>hidden</SourceCode>")
        }
        r = pou.summary(f)
        self.assertEqual(r["protected"], 1)
        self.assertEqual(r["st"], [])
        with self.assertRaises(ValueError):
            pou.modify(f, self.model, "Example", self.source, "replace")

    def test_deny_unsupported(self):
        for name, body, model in [
            ("RunLatch", self.source, "XD1-10"),
            ("D0", self.source, self.model),
            ("Block", "PROGRAM X END_PROGRAM", self.model),
        ]:
            with self.assertRaises(ValueError):
                a.project_st_edit(name, body, model)

    def test_template(self):
        result = a.program_bundle(
            self.source, "ST", model=self.model, scans=[dict(X0=True), dict(X0=False), dict(X1=True)]
        )
        self.assertTrue(result["ok"])
        self.assertEqual(a.project_read(result["project"]["output"])["model"], self.model)
