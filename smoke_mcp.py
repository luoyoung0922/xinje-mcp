import asyncio
import json
from pathlib import Path
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    root = Path(__file__).resolve().parent
    args = json.loads((root / "examples" / "example.json").read_text(encoding="utf-8"))
    async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(root / "server.py")])) as (
        rx,
        tx,
    ):
        async with ClientSession(rx, tx) as session:
            info = await session.initialize()
            assert info.serverInfo.name == "xinje-xdppro"
            tools = {t.name for t in (await session.list_tools()).tools}
            caps=(await session.call_tool("capabilities",{})).structuredContent
            assert caps["version"]=="0.5.1" and len(tools)==29
            assert set(caps["templates"]) >= {"XD1-10","XDH-60A32"}
            assert tools >= {
                "project_st_edit", "program_bundle", "write_program_current",
                "draft_ladder",
                "review_il",
                "simulate_il",
                "diff_il",
                "verify_scenario",
                "prepare_editor_paste",
                "write_current_page",
            }

            async def call(name, args):
                r = await session.call_tool(name, args)
                assert not r.isError, r
                return r.structuredContent

            draft = await call("draft_ladder", args)
            il = draft["instruction_list"]
            check = await call("review_il", {"il": il})
            assert check["ok"] and set(check["written"]) == {"M0", "Y0"}
            sim = await call("simulate_il", {"il": il, "scans": [{"X0": True}, {"X1": True}]})
            assert sim["trace"][-1]["coils"]["Y0"] is False
            diff = await call("diff_il", {"before": il, "after": il.replace("ANI X1", "AND X1")})
            assert "+AND X1" in diff["diff"]
            bad = await session.call_tool("simulate_il", {"il": il, "scans": [{"X0": "false"}]})
            assert bad.isError
            recipe = json.loads((root / "examples" / "scenario.json").read_text(encoding="utf-8"))
            timer_il = (root / "examples" / "timer_latch.il").read_text(encoding="utf-8").strip()
            built = await call(
                "draft_ladder",
                {
                    "rungs": [
                        {"branches": [["X0"]], "coil": "T0", "action": "TMR", "ticks": 2, "base_ms": 100},
                        {"branches": [["T0"]], "coil": "M0", "action": "SET"},
                        {"branches": [["X1"]], "coil": "M0", "action": "RST"},
                    ]
                },
            )
            assert built["instruction_list"] == timer_il
            checked = await call("verify_scenario", {"il": timer_il, **recipe})
            assert checked["passed"] and checked["assertions"] == 10
            paste = await call("prepare_editor_paste", {"il": timer_il})
            assert paste["ok"] and paste["count"] == 6 and "\r\n" in paste["text"]
            assert not (await call("prepare_editor_paste", {"il": "LD X8\nOUT M0"}))["ok"]
            print(
                f"MCP {info.protocolVersion}: {len(tools)} tools; timer/latch: {checked['assertions']} assertions OK"
            )
            print("M0:", [f["coils"]["M0"] for f in checked["trace"]])


if __name__ == "__main__":
    asyncio.run(main())
