"""Offline regression tests for the ST example. No editor or PLC commands."""

import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import api
import projects
import transfer


class StarDelta(unittest.TestCase):
    model = "XDH-60A32"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(projects, "JOBS", Path(tmp.name)))
        self.source = (Path(__file__).parent / "examples/FB_StarDelta.st").read_text("utf8")
        job = api.project_st_edit("FB_StarDelta", self.source, self.model)
        self.path = job["output"]
        self.project = api.project_read(self.path)
        (block,) = self.project["pous"]["st"]
        il = api.translate_program(block["source"], "ST", model=self.model)["il"]
        # The simulator models SM0..3. Only the test harness maps SM12 to virtual X2.
        self.assertNotIn("X2", il)
        self.il, count = re.subn(r"\bSM12\b", "X2", il)
        self.assertEqual(count, 2)

    def simulate(self, stop=610, phase=0, held=False, cycle=False, stuck=False):
        steps = []
        for i in range(stop + 31):
            step = dict(
                inputs=dict(
                    X0=i == 1 or (held and i < 7) or stop <= i <= stop + 6 or i == stop + 10,
                    X1=i == stop,
                    X2=(i + phase) % 10 < 5,
                )
            )
            if cycle and i == stop:
                step["power_cycle"] = True
            if stuck and i in (200, stop):
                step["force"] = {"M1": True if i == 200 else None}
            steps.append(step)
        result = api.simulate_il(self.il, steps, scan_ms=10, model=self.model, interlocks=[["M1", "M2"]])
        self.assertTrue(result["ok"])
        self.assertFalse(result["truncated"])
        trace = result["trace"]
        for frame in trace[stop : stop + 10]:
            self.assertFalse(any(frame["coils"][a] for a in ("M0", "M1", "M2")))
            self.assertEqual(frame["words"]["D0"], 0)
        for frame in trace[stop + 10 :]:
            self.assertTrue(frame["coils"]["M0"] and frame["coils"]["M1"])
        return [frame["coils"] for frame in trace[:stop]]

    def test_native_roundtrip(self):
        (block,) = self.project["pous"]["st"]
        self.assertEqual(
            (block["name"], block["type"], block["source"]), ("FB_StarDelta", "FunctionBlock", self.source)
        )
        self.assertFalse(self.project["modules"][0]["il"])
        self.assertFalse(any(a.startswith("Y") for a in api.review_il(self.il, self.model)["written"]))

    def test_ten_clock_phases(self):
        for phase in range(10):
            with self.subTest(phase=phase):
                bits = self.simulate(phase=phase)
                off = next(i for i in range(1, len(bits)) if not bits[i]["M1"])
                delta = next(i for i, b in enumerate(bits) if b["M2"])
                self.assertIn(off - 1, range(500, 510))
                self.assertEqual(delta - off, 50)
                self.assertTrue(all(not b["M1"] and not b["M2"] for b in bits[off:delta]))
                self.assertTrue(all(b["M2"] for b in bits[delta:]))

    def test_stop_and_restart(self):
        self.assertTrue(self.simulate(stop=250)[-1]["M1"])
        gap = self.simulate(stop=525)[-1]
        self.assertFalse(gap["M1"] or gap["M2"])
        self.assertTrue(self.simulate(cycle=True)[-1]["M2"])

    def test_held_start_and_stuck_star(self):
        self.assertFalse(any(b["M0"] for b in self.simulate(stop=25, held=True)))
        self.assertFalse(any(b["M2"] for b in self.simulate(stuck=True)))

    def test_uncompiled_pou_blocks_transfer_ticket(self):
        editor = Mock()
        editor.inspect.return_value = dict(
            title="信捷PLC编程工具软件 - " + self.path, model="PLC1:" + self.model
        )
        for direction in ("upload", "download"):
            with self.assertRaisesRegex(ValueError, "POU"):
                transfer.binding(editor, direction, self.path)
        editor.menu.assert_not_called()
