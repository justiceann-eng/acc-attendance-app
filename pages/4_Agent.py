

import os
import time

import pandas as pd
import requests
import streamlit as st
from pydantic_ai import Agent
from pydantic_ai.messages import ToolCallPart, ToolReturnPart

st.set_page_config(page_title="Attendance Agent", layout="wide")


MODELS = [
    "google:gemini-3.5-flash-lite",
    "google:gemini-3.7-flash",
    "google:gemini-3.6-flash",
    "google:gemini-3.8-flash",
]
try:
    os.environ.setdefault("GOOGLE_API_KEY", st.secrets["GOOGLE_API_KEY"])
except Exception:
    st.error("Google API key not found. Check .streamlit/secrets.toml.")


@st.cache_data(show_spinner=False)
def fetch_games(season: int, team: str) -> list[dict]:
    """Fetch regular-season games for one team and season from the CFBD API."""
    response = requests.get(
        "https://api.collegefootballdata.com/games",
        params={"year": season, "team": team, "seasonType": "regular"},
        headers={"Authorization": f"Bearer {st.secrets['CFBD_API_KEY']}"},  # TODO: match your secret name
        timeout=15,
    )
    response.raise_for_status()
    return response.json()


def home_attendances(season: int, team: str) -> list[int]:
    """Attendance numbers for the team's HOME games in a season (skips missing values)."""
    games = fetch_games(season, team)
    # TODO: check these field names against your Lab 3 output ("homeTeam", "attendance")
    return [g["attendance"] for g in games if g.get("homeTeam") == team and g.get("attendance")]


def get_attendance(game: dict) -> int:
    """Return a game's attendance (used as the sort key for sorting games)."""
    return game["attendance"]


def get_team_attendance_summary(team: str, season: int) -> dict:
    """Summarize a team's home attendance for one season.

    Use this when the user asks for the average, total, or number of home games
    for a team in a given season. `team` is the school name (e.g. "Georgia Tech")
    and `season` is a 4-digit year. Returns a dict with games_counted,
    avg_attendance, total_attendance, min_attendance and max_attendance,
    or an error message if there is no data.
    """
    numbers = home_attendances(season, team)
    if not numbers:
        return {"error": f"No home attendance data for {team} in {season}."}
    return {
        "team": team,
        "season": season,
        "games_counted": len(numbers),
        "avg_attendance": round(sum(numbers) / len(numbers)),
        "total_attendance": sum(numbers),
        "min_attendance": min(numbers),
        "max_attendance": max(numbers),
    }


def get_top_attended_games(team: str, season: int, n: int = 3) -> list[dict]:
    """List a team's most-attended home games in one season.

    Use this when the user asks for the biggest crowds, best-attended games,
    or top games for a team. `n` is how many games to return (default 3).
    Returns a list of dicts with opponent, attendance and venue, sorted from
    highest to lowest attendance.
    """
    games = fetch_games(season, team)
    home_games = [g for g in games if g.get("homeTeam") == team and g.get("attendance")]
    home_games.sort(key=get_attendance, reverse=True)
    top = []
    for game in home_games[:n]:
        top.append({
            "opponent": game.get("awayTeam"),
            "attendance": game["attendance"],
            "venue": game.get("venue"),
        })
    return top


# partly AI-assisted 
def get_attendance_trend(team: str, start_season: int, end_season: int) -> list[dict]:
    """Average home attendance per season for a team between two seasons (inclusive).
    Use this when the user asks how attendance has changed over time.
    Returns a list of {"season": int, "avg_attendance": int}.
    """
    trend = []
    for season in range(start_season, end_season + 1):
        numbers = home_attendances(season, team)
        if numbers:
            trend.append({"season": season, "avg_attendance": round(sum(numbers) / len(numbers))})
    return trend


def estimate_attendance(home_team: str, away_team: str, season: int) -> dict:
    """Estimate attendance for a future home game of home_team vs away_team.
    Uses the home team's average home attendance over the 3 most recent seasons
    before `season`. Use this for 'what attendance should we expect' questions.
    Returns the estimate and the seasons it was based on.
    """
    numbers, used = [], []
    for past in range(season - 1, season - 4, -1):
        values = home_attendances(past, home_team)
        if values:
            numbers.extend(values)
            used.append(past)
    if not numbers:
        return {"error": f"No attendance data found for {home_team} before {season}."}
    return {
        "home_team": home_team,
        "away_team": away_team,
        "season": season,
        "estimated_attendance": round(sum(numbers) / len(numbers)),
        "based_on_seasons": used,
        "note": "Simple average of recent home games; does not adjust for opponent.",
    }


TOOLS = [
    get_team_attendance_summary,
    get_top_attended_games,
    get_attendance_trend,
    estimate_attendance,
]

def build_agent(model_name: str) -> Agent:
    """Create the agent for one model name (called again when we switch models)."""
    return Agent(
        model_name,
        tools=TOOLS,
        system_prompt=(
            "You help college athletic department staff analyze ACC football attendance. "
            "Always use your tools to get real numbers and never guess attendance. "
            "If a tool returns no data, say so."
        ),
    )


# Build only once per session so the agent isn't recreated on every rerun
if "model_index" not in st.session_state:
    st.session_state.model_index = 0
if "agent" not in st.session_state:
    st.session_state.agent = build_agent(MODELS[st.session_state.model_index])
if "messages" not in st.session_state:
    st.session_state.messages = []  # what we DISPLAY: {"role", "content", "steps"}
if "agent_history" not in st.session_state:
    st.session_state.agent_history = []  # what the AGENT remembers


def extract_steps(new_messages) -> list[dict]:
    """Pull tool calls and their results out of the messages from one agent run."""
    calls, steps = {}, []
    for message in new_messages:
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                calls[part.tool_call_id] = part.args
            elif isinstance(part, ToolReturnPart):
                steps.append({
                    "tool": part.tool_name,
                    "args": calls.get(part.tool_call_id),
                    "result": part.content,
                })
    return steps


def show_result(step: dict) -> None:
    """Draw one tool result as metrics, a chart, or a table (falls back to JSON)."""
    result = step["result"]
    if isinstance(result, dict) and "error" in result:
        st.warning(result["error"])
    elif isinstance(result, dict):
        if "team" in result:
            st.subheader(f"{result['team']} - {result.get('season', '')}")
        numbers = {
            key: value for key, value in result.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool) and key != "season"
        }
        if numbers:
            for column, (key, value) in zip(st.columns(len(numbers)), numbers.items()):
                column.metric(key.replace("_", " ").title(), f"{value:,}")
        if all(k in result for k in ("min_attendance", "avg_attendance", "max_attendance")):
            st.bar_chart(pd.Series({
                "Min": result["min_attendance"],
                "Average": result["avg_attendance"],
                "Max": result["max_attendance"],
            }))
        elif not numbers:
            st.json(result)
    elif isinstance(result, list) and result and isinstance(result[0], dict):
        frame = pd.DataFrame(result)
        if "season" in frame.columns and "avg_attendance" in frame.columns:
            st.line_chart(frame, x="season", y="avg_attendance")
        st.dataframe(frame, use_container_width=True)
    else:
        st.write(result)


def show_steps(steps: list[dict]) -> None:
    """Show which tools ran (Steps tab) and draw their results (Results tab)."""
    results_tab, steps_tab = st.tabs(["Result", "Steps"])
    with steps_tab:
        for number, step in enumerate(steps, start=1):
            st.markdown(f"**{number}. `{step['tool']}`**")
            st.json(step["args"] if step["args"] is not None else {})
    with results_tab:
        for step in steps:
            st.markdown(f"**{step['tool']}**")
            try:
                show_result(step)
            except Exception:
                # never let a display problem hide the data
                st.json(step["result"])


st.title("ACC Attendance Agent")
st.caption("Ask about attendance by team and season, trends, or estimates for upcoming games.")

if "latest_steps" not in st.session_state:
    st.session_state.latest_steps = []  # tool calls/results shown in the right-hand panel

# Layout (extra credit): chat on the left, results panel on the right
col_chat, col_results = st.columns([1, 1], gap="large")

with col_chat:
    chat_box = st.container(height=520, border=True)  # scrolling chat history
    prompt = st.chat_input("Ask about ACC attendance...")

with chat_box:
    for message in st.session_state.messages:
        with st.chat_message(message["role"]):
            st.write(message["content"])
            if message.get("steps"):
                st.caption("See the Results panel for more details.")

    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.write(prompt)

        with st.chat_message("assistant"):
            try:
                with st.spinner("Thinking..."):
                    total_attempts = len(MODELS) * 2  # go through the list twice
                    for attempt in range(total_attempts):
                        try:
                            result = st.session_state.agent.run_sync(
                                prompt, message_history=st.session_state.agent_history
                            )
                            break
                        except Exception as error:
                            print(f"Attempt {attempt + 1} with {MODELS[st.session_state.model_index]} failed: {repr(error)}")
                            if attempt == total_attempts - 1:
                                raise  # every try failed
                            # switch to the next model and try again
                            st.session_state.model_index = (st.session_state.model_index + 1) % len(MODELS)
                            st.session_state.agent = build_agent(MODELS[st.session_state.model_index])
                            time.sleep(1 if attempt < len(MODELS) else 4)  # wait longer on the second pass
                st.session_state.agent_history = result.all_messages()
                answer = result.output  # older pydantic-ai versions use result.data; match Lab 3
                steps = extract_steps(result.new_messages())
            except Exception as final_error:
                if "503" in str(final_error) or "high demand" in str(final_error):
                    answer = "Sorry, Gemini is very busy right now. Please wait a moment and ask again."
                else:
                    answer = "Sorry, something went wrong. Please try again."
                steps = []

            st.write(answer)
            if steps:
                st.caption("See the Results panel for more details.")
                st.session_state.latest_steps = steps

        st.session_state.messages.append({"role": "assistant", "content": answer, "steps": steps})

# Right panel is drawn AFTER the chat is handled so it shows the newest result
with col_results:
    with st.container(border=True):
        if st.session_state.latest_steps:
            show_steps(st.session_state.latest_steps)
        else:
            st.info("Tool results will appear here after you ask a question.")
