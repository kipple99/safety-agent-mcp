# ./test_mcp.py
import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PATH = str(Path(__file__).resolve().parent / "server.py")


def _extract_text(result) -> str:
    parts = []
    for item in result.content:
        parts.append(getattr(item, "text", str(item)))
    return "\n".join(parts)


async def main() -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[SERVER_PATH],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools_resp = await session.list_tools()
            tool_names = [t.name for t in tools_resp.tools]
            print(f"=== 등록된 도구 ({len(tool_names)}개) ===")
            for name in tool_names:
                print(f"- {name}")

            test_cases = [
                (
                    "1) kb_search_law (프레스 정상)",
                    "kb_search_law",
                    {"keywords": ["프레스", "방호장치", "발판"]},
                ),
                (
                    "2) kb_search_law (미등록 확인 필요)",
                    "kb_search_law",
                    {"keywords": ["황산", "MSDS"]},
                ),
                (
                    "3) calc_risk_assessment (정상 16점)",
                    "calc_risk_assessment",
                    {
                        "hazard": "2호기 프레스 방호장치 고장 상태에서 수동 투입",
                        "freq": 4,
                        "severity": 4,
                    },
                ),
                (
                    "4) calc_risk_assessment (범위 오류)",
                    "calc_risk_assessment",
                    {"hazard": "테스트", "freq": 6, "severity": 4},
                ),
                (
                    "5) register_inspection_schedule (정상 등록)",
                    "register_inspection_schedule",
                    {
                        "title": "2호기 프레스 방호장치 수리 재점검",
                        "location": "2호기 프레스",
                        "due_at": "2026-12-03 09:00",
                        "risk_score": 16,
                    },
                ),
                (
                    "6) send_kakao_alert (모의 발송)",
                    "send_kakao_alert",
                    {
                        "recipient": "현장 반장",
                        "message": "2호기 프레스 방호장치 미작동 감지. 즉시 작업 중지 후 점검 바랍니다.",
                        "risk_level": "매우 높음(16점)",
                    },
                ),
                (
                    "7) get_3d_simulation_link (지게차 시나리오)",
                    "get_3d_simulation_link",
                    {"scenario_type": "forklift_pedestrian"},
                ),
                (
                    "8) list_pending_inspections (시드 + 신규 등록 조회)",
                    "list_pending_inspections",
                    {"due_within_hours": 24, "min_risk_score": 12},
                ),
            ]

            for label, tool_name, args in test_cases:
                print(f"\n=== {label} ===")
                res = await session.call_tool(tool_name, arguments=args)
                print(_extract_text(res))


if __name__ == "__main__":
    asyncio.run(main())