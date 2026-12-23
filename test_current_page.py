"""Offline tests. Never invoke XDPPro."""

import unittest
from unittest.mock import Mock, patch
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import sys

if sys.platform == "win32":
    from xdp_editor import run, revision
    from xdp_editor.project import make_copy, MAIN, LEGACY, read_archive, ladder_parts
from server import write_current_page

LINES = ["LD X0", "OR M0", "ANI X1", "OUT M0"]


@unittest.skipUnless(sys.platform == "win32", "Windows backend")
class WritePage(unittest.TestCase):
    def setUp(self):
        self.editor = Mock()
        self.state = {"steps": "步数:0", "values": [], "page": "PLC1 - 梯形图", "document": 3}
        self.editor.inspect.return_value = self.state

    def test_preview_no_save(self):
        with patch("xdp_editor.file_command") as save:
            r = run(self.editor, LINES, False, None)
            self.assertTrue(r["candidate_blank"])
            self.assertFalse(r["changed"])
            save.assert_not_called()

    def test_changed_page_or_instructions(self):
        rev = revision(self.state, LINES)
        with self.assertRaises(ValueError):
            run(self.editor, LINES[:2], True, rev)
        self.state["document"] = 4
        with self.assertRaises(ValueError):
            run(self.editor, LINES, True, rev)

    def test_existing_ladder_or_instructions(self):
        for steps, values in [("步数:8", []), ("步数:0", LINES), (None, [])]:
            self.state.update(steps=steps, values=values)
            with self.assertRaises(ValueError):
                run(self.editor, LINES, True, revision(self.state, LINES))

    def test_invalid_input(self):
        for il in (
            "LD X8\nOUT M0",
            "LD X0\nOUT M0\nLD X0\nOUT M0",
            "\n".join(f"LD X0\nOUT M{i}" for i in range(129)),
        ):
            with self.assertRaises(ValueError):
                write_current_page(il)

    def fixture(self, path, occupied=False):
        info = "<SeriableXDPProject><FileVersion>5</FileVersion><PLCCount>1</PLCCount><PLCNames><string>PLC1</string></PLCNames><XDPProVer>3.8.0b</XDPProVer></SeriableXDPProject>"
        body = "<LadNodes_InstList>true</LadNodes_InstList><InstList/><LadNodes><CompressLadNodes/></LadNodes>"
        with ZipFile(path, "x") as z:
            z.writestr("prjinfo.xmd", info)
            z.writestr(
                MAIN,
                "<root><LadModuleInfos><LadModuleInfo><ID>1</ID><Caption>梯形图</Caption>"
                + body
                + "</LadModuleInfo></LadModuleInfos></root>",
            )
            if occupied:
                body = body.replace("<CompressLadNodes/>", "<CompressLadNodes>LD X1</CompressLadNodes>")
            z.writestr(LEGACY, "<legacy>" + body + "</legacy>")
            z.writestr("other", "unchanged")

    def test_format_and_no_overwrite(self):
        with TemporaryDirectory() as tmp:
            src, dest = Path(tmp) / "before.xdp", Path(tmp) / "converted.xdp"
            self.fixture(src)
            old = src.read_bytes()
            make_copy(src, dest, LINES)
            self.assertEqual(old, src.read_bytes())
            files = read_archive(dest)
            self.assertEqual(files["other"], b"unchanged")
            for _, _, module in ladder_parts(files):
                self.assertEqual(module.findtext("InstList").splitlines(), LINES)
            with self.assertRaises(FileExistsError):
                make_copy(src, dest, LINES)

    def test_legacy_occupied(self):
        with TemporaryDirectory() as tmp:
            src, dest = Path(tmp) / "input.xdp", Path(tmp) / "out.xdp"
            self.fixture(src, True)
            with self.assertRaises(ValueError):
                make_copy(src, dest, LINES)
            self.assertFalse(dest.exists())
