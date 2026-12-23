"""Regression tests use copies, fakes or local loopback only."""

import unittest, json
from pathlib import Path
from unittest.mock import patch, Mock
from tempfile import TemporaryDirectory
import api as a, projects as p, live_edit

LATCH = "LD X0\nOR M0\nANI X1\nOUT M0"
SEQ = dict(
    steps=[
        dict(name="idle", next="on", when="X0"),
        dict(name="on", outputs=["M0"], next="end", when="X2"),
        dict(name="end", outputs=["M1"]),
    ],
    state="D0",
    shadow="D1",
    reset="X1",
)


def run(il, scans=None, **kw):
    return a.simulate_il(il, scans or [{}], **kw)["trace"]


class Engine(unittest.TestCase):
    def test_limits(self):
        for code in [
            "LD X5\nOUT M0",
            "LD X0\nOUT M8000",
            "LD X0\nDMOV K5 D7999",
            "LD X0\nTMR T576 K1 K10",
            "LD X8\nOUT M0",
            "LD X0\nCNT C576 K4",
        ]:
            self.assertFalse(a.review_il(code)["ok"], code)
        self.assertTrue(a.review_il("LD X15\nOUT Y11", "XD3-24")["ok"])

    def test_counter(self):
        il = "LD X0\nCNT C0 K2\nLD X1\nRST C0\nLD C0\nOUT M0"
        t = run(il, [{"X0": True}, {}, {"X0": False}, {"X0": True}, {"X1": True}])
        self.assertEqual([r["coils"]["M0"] for r in t], [False, False, False, True, False])

    def test_zero_aliases(self):
        with self.assertRaises(ValueError):
            run(LATCH, [{"X0": True, "X00": False}])

    def test_timer_register(self):
        t = run("LD X0\nTMR T0 D0 K10", [{"X0": True, "D0": 2}, {}, {}])
        self.assertEqual([r["coils"]["T0"] for r in t], [False, False, True])

    def test_timer_accumulating(self):
        t = run(
            "LD X0\nTMR_A T0 K2 K10\nLD X1\nRST T0",
            [{"X0": True}, {}, {"X0": False}, {"X0": True}, {}, {"X1": True}],
        )
        self.assertEqual([f["coils"]["T0"] for f in t], [False] * 4 + [True, False])

    def test_edges(self):
        t = run(
            "LDP X0\nOUT M0\nLDF X0\nOUT M1\nLD X0\nALT M2", [{"X0": True}, {}, {"X0": False}, {"X0": True}]
        )
        self.assertEqual([list(r["coils"].values()) for r in t], [[1, 0, 1], [0, 0, 1], [0, 1, 1], [1, 0, 0]])

    def test_logic(self):
        t = run("LD X0\nOR X1\nLD X2\nORI X3\nANB\nOUT M0", [{"X1": True}, {"X3": True}])
        self.assertEqual([r["coils"]["M0"] for r in t], [1, 0])

    def test_math(self):
        t = run(
            "LD SM0\nDMOV K123456 D0\nLD SM0\nDADD D0 K1 D2\nLD SM0\nMUL K300 K500 HD0\nLD SM0\nDIV K-11 K3 D4\nLD> D2 K0\nOUT M1"
        )[-1]
        self.assertEqual(t["words"], dict(D0=-7616, D1=1, D2=-7615, D3=1, D4=-3, D5=-2, HD0=18928, HD1=2))
        self.assertFalse(t["coils"]["M1"])
        with self.assertRaises(ValueError):
            run("LD SM0\nDIV K10 K0 D0")

    def test_shift(self):
        t = run(
            "LD X0\nLSL D0 K2\nLD X0\nSFTL X1 M0 K4 K1",
            [{"X0": True, "X1": True}, {}],
            initial={"D0": 2, "M0": True},
        )
        self.assertEqual(t[-1]["words"]["D0"], 8)
        self.assertTrue(t[-1]["coils"]["M1"])

    def test_subprograms(self):
        il = "LD X0\nCALL P3\nFEND\nP3\nLD SM0\nINC D0\nSRET\nEND"
        self.assertEqual(run(il, [{}, dict(X0=True), {}])[-1]["words"]["D0"], 2)
        self.assertFalse(a.review_il(il.replace("INC D0", "CALL P3"))["ok"])
        self.assertFalse(a.review_il("LD X0\nCALL P0")["ok"])

    def test_set_reset(self):
        self.assertFalse(a.review_il("LD X0\nSET M0\nLD X1\nSET M0\nLD X2\nRST M0")["ok"])

    def test_faults(self):
        r = a.simulate_il(
            "LD X0\nOUT M0\nLD X1\nOUT M1",
            [{"X0": True}, {"force": {"M1": True}}, {"force": {"M1": None}}],
            interlocks=[["M0", "M1"]],
            stalls=[dict(when="M0", until="X2", max_scans=2)],
            wave_signals=["M0", "M1"],
        )
        self.assertEqual(r["violation_count"], 2)
        self.assertIn("<svg", r["svg"])

    def test_reboot(self):
        t = run("LD X0\nSET M0\nLD X0\nSET HM0", [{"X0": True}, {"inputs": {"X0": False}, "power_cycle": True}])
        self.assertEqual(t[-1]["coils"], {"M0": False, "HM0": True})

    def test_long(self):
        r = a.simulate_il(LATCH, [{}] * 12000, trace_limit=32)
        self.assertTrue(r["truncated"])
        self.assertEqual(r["trace"][-1]["scan"], 12000)

    def test_alloc(self):
        self.assertEqual(
            a.allocate_addresses("LD X0\nDMOV K2 D0", {"D": 2}, reserved=["D3"])["free"]["D"], ["D4", "D5"]
        )

    def test_legacy_limits(self):
        il = "\n".join("LD X0\nOUT M%d" % i for i in range(90))
        self.assertEqual(a.prepare_editor_paste(il)["count"], 180)

    def test_comments(self):
        self.assertTrue(a.diff_il(LATCH, LATCH + " ;备注")["changed"])

    def test_order(self):
        self.assertTrue(a.review_il("LD M1\nOUT M0\nLD X0\nOUT M1")["previous_scan"])


class Languages(unittest.TestCase):
    def test_boolean(self):
        for name, s in [("ST", "M0 := (X0 OR M0) AND NOT X1;"), ("C", "M0 = (X0 || M0) && !X1;")]:
            r = a.translate_program(s, name, "LD")
            self.assertEqual(r["il"], LATCH)
            self.assertIn("<svg", r["svg"])
        for x in ["ST", "C"]:
            self.assertIn("M0", a.translate_program(LATCH, "IL", x)["source"])

    def test_function_blocks(self):
        f = a.translate_program(LATCH, "IL", "FBD")
        self.assertEqual(a.translate_program(f["source"], "FBD")["il"], LATCH)
        with self.assertRaises(ValueError):
            a.translate_program('[{"nodes":{"a":["NOT","a"]},"root":"a","action":"OUT M0"}]', "FBD")

    def test_sequence(self):
        x = a.translate_program(json.dumps(SEQ), "SFC")
        self.assertTrue(x["analysis"]["ok"])
        t = run(x["il"], [{}, dict(X0=True, X2=True), {}, dict(X1=True)])
        self.assertEqual([v["words"]["D0"] for v in t], [0, 1, 2, 0])

    def test_reject_unsafe_input(self):
        with self.assertRaises(ValueError):
            a.translate_program("M0 = system(X0);", "C")
        with self.assertRaises(ValueError):
            a.translate_program("M0 := X1; WHILE X0 DO M0 := X1;", "ST")

    def test_st_words(self):
        self.assertEqual(run(a.translate_program("D0 := 10; D2 := D0 + 1;", "ST")["il"])[-1]["words"]["D2"], 11)


class OfflineProjects(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        tmp = patch.object(p, "JOBS", Path(d.name))
        tmp.start()
        self.addCleanup(tmp.stop)

    def test_edit(self):
        init = a.project_edit(il=LATCH, comments={"X1": "停止"})
        out = a.project_edit(
            path=init["output"],
            revision=init["sha256"],
            edits=[
                dict(op="append", il="LD M0\nOUT M1"),
                dict(op="insert", at=2, il="LD X0\nOUT M2"),
                dict(op="replace", at=2, il="LD X1\nOUT M2"),
                dict(op="delete", at=2),
                dict(op="comment", at=1, text="自锁"),
            ],
        )
        r = a.project_read(out["output"])
        self.assertEqual(r["modules"][0]["il"].strip(), LATCH + "\nLD M0\nOUT M1")
        self.assertEqual(r["comments"]["X1"], "停止")
        self.assertIn("自锁", Path(out["network_notes"]).read_text(encoding="utf8"))
        self.assertEqual(p.restore(out["output"])["sha256"], init["sha256"])
        with self.assertRaises(ValueError):
            a.project_edit(path=init["output"], revision="bad", edits=[{"op": "delete", "at": 1}])

    def test_module(self):
        f = a.project_edit(il=LATCH)
        g = a.project_edit(path=f["output"], revision=f["sha256"], new_module="工位2", il="LD X2\nOUT M1")
        self.assertEqual(len(a.project_read(g["output"])["modules"]), 2)

    def test_file_guards(self):
        with self.assertRaises(ValueError):
            p.local("//server/test.xdp")
        with self.assertRaises(ValueError):
            p.restore(str(p.TEMPLATES / "XD1-10.xdp"))

    def test_editor_error(self):
        mock = Mock()
        mock.syntax.side_effect = ValueError("操作数个数错误")
        with patch.object(live_edit, "Editor", return_value=mock):
            self.assertFalse(live_edit.capture(True)["ok"])
            mock._run.assert_not_called()


class Engineering(unittest.TestCase):
    def test_analog(self):
        self.assertEqual(
            a.engineering_model(
                "scale", dict(raw_min=0, raw_max=4000, out_min=0, out_max=100), [-1, 2000, 5000]
            )["values"],
            [0, 50, 100],
        )

    def test_pid(self):
        self.assertEqual(
            a.engineering_model(
                "pid", dict(kp=1, ki=0, kd=0, dt=0.1, target=50, minimum=0, maximum=10), [0, 44, 55]
            )["values"],
            [10, 6, 0],
        )

    def test_motion(self):
        r = a.engineering_model("motion", dict(distance=-10, speed=5, acceleration=5), [0, 1, 4])
        self.assertEqual(r["values"][-1]["position"], -10)
        with self.assertRaises(ValueError):
            a.specialized_instruction("DRVI", ["K100", "K200", "K100", "Y0", "Y1"], "XD1-10")

    def test_special(self):
        for op, args in [
            ("PID", "D0 D10 HD0 D100"),
            ("REGR", "K1 K10 K10 D20 K2"),
            ("REGW", "K1 K500 D1 K2"),
            ("DRVI", "K100 K50 K200 Y0 Y1"),
        ]:
            self.assertTrue(a.specialized_instruction(op, args.split(), "XD5-32T4")["offline_only"])

    def test_modbus(self):
        self.assertTrue(a.device_monitor("self_test")["loopback"])
        self.assertTrue(a.device_monitor("status")["read_only"])

    def test_no_hardware(self):
        with self.assertRaises(ValueError):
            a.device_monitor("watch", [])
        import transfer

        with self.assertRaises(ValueError):
            transfer.binding(None, "other", "")


class MoreCoverage(unittest.TestCase):
    def test_interlock_search(self):
        res = a.check_interlocks("LD X0\nOUT M0\nLD X1\nOUT M1", [["M0", "M1"]], depth=2)
        self.assertTrue(res["conflict"])
        res = a.check_interlocks("LD X0\nOUT M0\nLD X1\nANI M0\nOUT M1", [["M0", "M1"]], depth=2)
        self.assertEqual(res["trials"], 16)
        self.assertFalse(res["conflict"])

    def test_multiple_module_collision(self):
        with TemporaryDirectory() as folder, patch.object(p, "JOBS", Path(folder)):
            init = a.project_edit(il=LATCH)
            with self.assertRaises(ValueError):
                a.project_edit(
                    path=init["output"], revision=init["sha256"], new_module="工位2", il="LD X1\nOUT M0"
                )
            diff = a.project_diff(init["snapshot"], init["output"])
            self.assertIn("plc1/ladmodules.xmd", diff["files"])

    def test_source_decoding(self):
        from ladder_decode import decode
        from xml.etree.ElementTree import fromstring

        root = fromstring(
            "<LadNodes><CompressLadNodes>0:0,2,2,LD X3,1,2,3,ANI X4,3,0,22,OUT M4,\n1:0,1,2,OR M4,</CompressLadNodes><CompressLines>0:2,10,\n1:1,1,</CompressLines></LadNodes>"
        )
        self.assertEqual(decode(root), "LD X3\nOR M4\nANI X4\nOUT M4")
        root.find("CompressLines").text = "1:1,10,"
        self.assertIsNone(decode(root))

    def test_live_preview_no_file_io(self):
        editor = Mock()
        editor.inspect.return_value = dict(
            mode="il", steps="步数:8", model="PLC1:XD1-10", values=LATCH.splitlines()
        )
        with (
            patch.object(live_edit, "Editor", return_value=editor),
            patch.object(live_edit, "file_command") as save,
        ):
            info = a.edit_current_program([dict(op="append", il="LD X2\nOUT M1")])
            self.assertIn("OUT M1", info["after"])
            with self.assertRaises(ValueError):
                a.edit_current_program([], apply=True, expected_revision=info["revision"])
            save.assert_not_called()

    def test_live_roundtrip_fake(self):
        editor = Mock()
        editor.inspect.return_value = dict(
            mode="il", steps="步数:8", model="PLC1:XD1-10", values=LATCH.splitlines()
        )
        editor._errors.return_value = []
        with patch.object(live_edit, "Editor", return_value=editor):
            self.assertEqual(a.read_current_program()["il"], LATCH)

    def test_operator_preflight_no_command(self):
        import transfer

        with (
            TemporaryDirectory() as folder,
            patch.object(p, "JOBS", Path(folder)),
            patch.object(transfer, "JOBS", Path(folder)),
        ):
            init = a.project_edit(il=LATCH)
            editor = Mock()
            editor.inspect.return_value = dict(
                title="信捷PLC编程工具软件 - " + init["output"], model="PLC1:XD1-10", steps="步数:8"
            )
            editor.native.side_effect = [
                [dict(name=k, state=v, role=12) for k, v in [("下载用户程序", 0), ("撤销", 1), ("重做", 1)]],
                [dict(name="机型")],
            ]
            with patch.object(transfer, "Editor", return_value=editor):
                plan = a.prepare_transfer("download", init["output"])
                self.assertFalse(plan["command_sent"])
                editor._run.assert_not_called()

    def test_identification(self):
        from plc_io.simulator import running_simulator
        from plc_io.service import PlcService
        from plc_io.config import Settings

        with running_simulator() as srv:
            srv.memory.areas["holding_registers"][:3] = [0x5844, 0x312D, 0x3130]
            service = PlcService(Settings(port=srv.server_address[1]))
            with patch.object(a.aux, "_device", service), patch("pathlib.Path.is_file", return_value=True):
                service.connect()
                try:
                    self.assertEqual(
                        a.device_monitor("identify", [{"area": "holding_registers", "address": 0, "count": 3}])[
                            "reported_label"
                        ],
                        "XD1-10",
                    )
                    self.assertEqual(
                        a.device_monitor(
                            "watch", [{"area": "holding_registers", "address": 0}], samples=2, interval=0.1
                        )["completed_samples"],
                        2,
                    )
                finally:
                    service.disconnect()


class SourceRoundtrip(unittest.TestCase):
    def test_generated(self):
        for il in [
            LATCH,
            "LD X0\nTMR T0 K5 K100\nLD T0\nOUT M0",
            a.translate_program(json.dumps(SEQ), "SFC")["il"],
        ]:
            for language in ["C", "ST"]:
                code = a.translate_program(il, "IL", language)["source"]
                translated = a.translate_program(code, language)["il"]
                scans = [{}, dict(X0=True), dict(X2=True)] + [{}] * 15
                self.assertEqual(run(il, scans, scan_ms=100), run(translated, scans, scan_ms=100))

    def test_reject_non_code(self):
        for lang in ("ST", "C"):
            with self.assertRaises(ValueError):
                a.translate_program("M0 := call(X0);", lang)
