"""
IPEDS MCP server.

Exposes IPEDS (Integrated Postsecondary Education Data System) data to MCP
clients such as Claude, using the Urban Institute's Education Data Portal API
(free, no API key): https://educationdata.urban.org/

Run locally (stdio):   uv run --with "mcp[cli]" --with httpx python ipeds_server.py
Test in the Inspector: uv run --with "mcp[cli]" --with httpx mcp dev ipeds_server.py
Run as a web server:   PORT=8000 python ipeds_server.py   (MCP endpoint at /mcp)
  Hosts like Render, Railway and Fly.io set PORT automatically, which switches
  the server to HTTP mode so it can be added to Claude as a custom connector.
"""

import os
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer

API_BASE = "https://educationdata.urban.org/api/v1/college-university/ipeds"
DEFAULT_YEAR = 2022
MAX_PAGES = 10  # safety cap so one tool call can't pull the whole database

mcp = MCPServer(
    "ipeds",
    instructions="Read-only access to IPEDS college data. Use search_institutions to find a UNITID, then query_ipeds for any topic.",
)

# Every IPEDS topic on the Urban API (from Urban's endpoint list). Some need extra path
# parts after the year, passed as `disaggregation`, e.g. fall-enrollment/2024/undergraduate/race/sex/.
# Urban labels most years by the fall / start of the academic year (2023 = 2023-24).
TOPICS: dict[str, str] = {
    # Directory and characteristics
    "directory": "Institution name, location, sector, control, Carnegie class. Years 1984-2025",
    "institutional-characteristics": "Calendar system, offerings, services. Years 1984-2025",
    # Admissions
    "admissions-enrollment": "Applicants, admits, enrolled, by sex (sex=99 is total). Years 2001-2024",
    "admissions-requirements": "Test scores and admissions requirements. Years 1990-2022",
    # Cost
    "academic-year-tuition": "Tuition and fees, academic-year programs. Years 1986-2023",
    "academic-year-tuition-prof-program": "Tuition and fees for professional programs. Years 1986-2023",
    "academic-year-room-board-other": "Room, board and other costs. Years 1999-2023",
    "program-year-tuition-cip": "Tuition for program-year programs, by CIP. Years 1987-2023",
    "program-year-room-board-other": "Room, board and other costs, program-year programs. Years 1999-2023",
    # Enrollment
    "fall-enrollment": ("Fall headcount. disaggregation: [level_of_study, 'race', 'sex'] or "
                        "[level_of_study, 'age', 'sex'] (e.g. 'undergraduate'), or ['residence']. Years 1986-2024"),
    "enrollment-full-time-equivalent": "FTE enrollment. disaggregation: [level_of_study]. Years 1997-2024",
    "enrollment-headcount": "12-month unduplicated headcount. disaggregation: [level_of_study]. Years 1996-2024",
    "enrollment-headcount-detailed": "12-month headcount, detailed. disaggregation: [level_of_study]. Years 1996-2024",
    "fall-retention": "First-year retention rates. Years 2003-2024",
    "student-faculty-ratio": "Student-to-faculty ratio. Years 2009-2024",
    # Financial aid and net price
    "sfa-grants-and-net-price": "Grant aid and net price, by income level. Years 2008-2021",
    "sfa-by-living-arrangement": "Aid and cost by living arrangement. Years 2008-2021",
    "sfa-by-tuition-type": "Aid by in-state / out-of-state tuition. Years 1999-2021",
    "sfa-all-undergraduates": "Aid for all undergraduates. Years 2007-2021",
    "sfa-ftft": "Aid for first-time, full-time students. Years 1999-2021",
    # Graduation and outcomes
    "grad-rates": "Graduation rates (150% of normal time). Years 1996-2023",
    "grad-rates-200pct": "Graduation rates (200% of normal time). Years 2007-2023",
    "grad-rates-pell": "Graduation rates by Pell status. Years 2015-2023",
    "outcome-measures": "Outcome measures for all entering students. Years 2015-2023",
    # Completions
    "completers": "Number of completers. Years 2011-2025",
    "completions-cip-2": "Degrees awarded by 2-digit program (CIP). Years 1991-2022",
    "completions-cip-6": "Degrees awarded by 6-digit program (CIP). Years 1983-2023",
    # Finance, staff, libraries
    "finance": "Revenues, expenses, endowment (2023 = fiscal year ending 2024). Years 1983-2023",
    "salaries-instructional-staff": "Instructional staff salaries. Years 1984-2024",
    "salaries-noninstructional-staff": "Non-instructional staff salaries. Years 2012-2024",
    "academic-libraries": "Library collections and expenses. Years 2013-2023",
}

STATE_FIPS = {
    "AL": 1, "AK": 2, "AZ": 4, "AR": 5, "CA": 6, "CO": 8, "CT": 9, "DE": 10,
    "DC": 11, "FL": 12, "GA": 13, "HI": 15, "ID": 16, "IL": 17, "IN": 18,
    "IA": 19, "KS": 20, "KY": 21, "LA": 22, "ME": 23, "MD": 24, "MA": 25,
    "MI": 26, "MN": 27, "MS": 28, "MO": 29, "MT": 30, "NE": 31, "NV": 32,
    "NH": 33, "NJ": 34, "NM": 35, "NY": 36, "NC": 37, "ND": 38, "OH": 39,
    "OK": 40, "OR": 41, "PA": 42, "RI": 44, "SC": 45, "SD": 46, "TN": 47,
    "TX": 48, "UT": 49, "VT": 50, "VA": 51, "WA": 53, "WV": 54, "WI": 55,
    "WY": 56, "PR": 72,
}


async def _fetch(path: str, params: dict[str, Any], limit: int) -> dict[str, Any]:
    """GET an Urban API endpoint, following pagination up to `limit` rows."""
    url: str | None = f"{API_BASE}/{path.strip('/')}/"
    rows: list[dict[str, Any]] = []
    total = None
    pages = 0
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
        while url and len(rows) < limit and pages < MAX_PAGES:
            resp = await client.get(url, params=params if pages == 0 else None)
            resp.raise_for_status()
            data = resp.json()
            total = data.get("count", total)
            rows.extend(data.get("results", []))
            url = data.get("next")
            pages += 1
    return {"total_matching": total, "returned": min(len(rows), limit), "results": rows[:limit]}


def _api_error(e: Exception) -> dict[str, Any]:
    """Turn a failed request into a readable message instead of a bare tool error."""
    if isinstance(e, httpx.HTTPStatusError):
        return {
            "error": f"Urban Institute API returned {e.response.status_code} for {e.request.url}",
            "hint": "Check the year is available for this topic and that any "
                    "required disaggregation path is supplied.",
        }
    if isinstance(e, httpx.TimeoutException):
        reason = "timed out after 60 seconds"
    elif isinstance(e, httpx.ConnectError):
        reason = "refused or could not be reached"
    else:
        reason = f"failed ({type(e).__name__}: {e})"
    print(f"[ipeds] upstream request {reason}", flush=True)  # shows in Render logs
    return {
        "error": f"The connection to the Urban Institute Education Data API {reason}.",
        "hint": "The IPEDS data source may be down or blocking this server. Try again later.",
    }


def _state_to_fips(state: str | None) -> int | None:
    if not state:
        return None
    s = state.strip().upper()
    if s.isdigit():
        return int(s)
    if s not in STATE_FIPS:
        raise ValueError(f"Unknown state '{state}'. Use a 2-letter code like 'MA'.")
    return STATE_FIPS[s]


@mcp.tool()
def list_ipeds_topics() -> dict[str, str]:
    """List the IPEDS topics this server can query, with a short description of each.
    Call this first if you are unsure which topic holds the data you need."""
    return TOPICS


@mcp.tool()
async def search_institutions(
    name: str,
    state: str | None = None,
    year: int = DEFAULT_YEAR,
    limit: int = 25,
) -> dict[str, Any]:
    """Find colleges by (partial) name and get their IPEDS UNITID.

    Args:
        name: Part of the institution name, e.g. "Boston" or "Babson".
        state: Optional 2-letter state code (e.g. "MA") to narrow the search. Strongly
            recommended; without it the full national directory is scanned.
        year: Directory year.
        limit: Max matches to return.
    """
    params: dict[str, Any] = {}
    fips = _state_to_fips(state)
    if fips is not None:
        params["fips"] = fips
    try:
        data = await _fetch(f"directory/{year}", params, limit=10_000)
    except (httpx.HTTPStatusError, httpx.RequestError) as e:
        return _api_error(e)
    needle = name.lower()
    keep = ("unitid", "inst_name", "city", "state_abbr", "sector", "inst_control", "url_school")
    matches = [
        {k: r.get(k) for k in keep}
        for r in data["results"]
        if needle in str(r.get("inst_name", "")).lower()
    ]
    return {"year": year, "matches": matches[:limit], "match_count": len(matches)}


@mcp.tool()
async def get_institution(unitid: int, year: int = DEFAULT_YEAR) -> dict[str, Any]:
    """Get the full IPEDS directory record for one institution by UNITID."""
    try:
        data = await _fetch(f"directory/{year}", {"unitid": unitid}, limit=1)
    except (httpx.HTTPStatusError, httpx.RequestError) as e:
        return _api_error(e)
    if not data["results"]:
        return {"error": f"No directory record for unitid {unitid} in {year}."}
    return data["results"][0]


@mcp.tool()
async def query_ipeds(
    topic: str,
    year: int = DEFAULT_YEAR,
    disaggregation: list[str] | None = None,
    unitid: int | None = None,
    state: str | None = None,
    filters: dict[str, Any] | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Query any IPEDS topic on the Urban Institute Education Data API.

    Args:
        topic: An IPEDS topic from list_ipeds_topics, e.g. "admissions-enrollment".
        year: Data year.
        disaggregation: Path parts after the year, required by some topics.
            e.g. ["undergraduate", "race", "sex"] for fall-enrollment.
        unitid: Restrict to one institution.
        state: 2-letter state code to restrict to one state.
        filters: Extra variable filters passed as query params, e.g. {"sex": 99, "race": 99}
            (99 = total in Urban's coding).
        limit: Max rows to return.
    """
    if topic not in TOPICS:
        return {"error": f"Unknown topic '{topic}'.", "available": list(TOPICS)}
    path = "/".join([topic, str(year), *(disaggregation or [])])
    params: dict[str, Any] = dict(filters or {})
    if unitid is not None:
        params["unitid"] = unitid
    fips = _state_to_fips(state)
    if fips is not None:
        params["fips"] = fips
    try:
        return await _fetch(path, params, limit=limit)
    except (httpx.HTTPStatusError, httpx.RequestError) as e:
        return _api_error(e)


@mcp.resource("ipeds://topics")
def topics_resource() -> str:
    """Reference list of IPEDS topics."""
    return "\n".join(f"{k}: {v}" for k, v in TOPICS.items())


if __name__ == "__main__":
    if os.environ.get("PORT"):
        # Hosted: public HTTP endpoint for a Claude custom connector.
        mcp.run(
            transport="streamable-http",
            host="0.0.0.0",
            port=int(os.environ["PORT"]),
            stateless_http=True,
        )
    else:
        mcp.run()  # stdio, for Claude Desktop / Claude Code on your own machine