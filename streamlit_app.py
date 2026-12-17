from __future__ import annotations

import base64
import os
import re
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import TypedDict

import streamlit as st
import streamlit.components.v1 as components

try:
    import fcntl
except ImportError:  # pragma: no cover - Streamlit Community Cloud runs Linux.
    fcntl = None


APP_DIR = Path(__file__).resolve().parent
AUTOMATION_SCRIPT = APP_DIR / "singlife_travel_claim.py"
FAVICON_PATH = APP_DIR / "assets" / "favicon.png"
RUN_TIMEOUT_SECONDS = 10 * 60
# Keep in sync with MAX_SUBMIT_COUNT in singlife_travel_claim.py.
MAX_SUBMIT_COUNT = 10
POLICY_PATTERN = re.compile(r"Using policy number:\s*([^\s|]+)")
SCREENSHOT_PATTERN = re.compile(r"Failure screenshot saved to\s+(.+)$")
LIVE_SCREENSHOT_PATTERN = re.compile(r"Live screenshot:\s*(.+)$")
SUBMISSION_COMPLETED_PATTERN = re.compile(r"^Submission (\d+) of (\d+) completed\.$")


class RunResult(TypedDict):
    status: str
    scenario: str
    mode: str
    policy: str | None
    elapsed: float
    logs: list[str]
    screenshot_path: str | None
    live_screenshot: bytes | None
    live_stage: str | None
    message: str
    submissions_requested: int
    submissions_completed: int


SCENARIOS = {
    "Medical expense": {
        "id": "medical",
        "icon": "✚",
        "description": "Flu consultation in Singapore",
        "detail": "Default claim: S$250.00",
    },
    "Flight delay": {
        "id": "flight_delay",
        "icon": "✈",
        "description": "AV222 or SQ957 delayed departure",
        "detail": "Choose the flight after selecting this scenario",
    },
    "Baggage damage": {
        "id": "baggage",
        "icon": "▣",
        "description": "Two lost or damaged items",
        "detail": "Default: S$75.00 per item",
    },
}

FLIGHT_OPTIONS = {
    "AV222": {
        "label": "AV222 · Colombia · 24/02/2026",
        "scheduled": "24/02/2026 · 10:30 PM",
        "actual": "25/02/2026 · 2:15 AM",
    },
    "SQ957": {
        "label": "SQ957 · Singapore · 08/09/2026 → 09/09/2026",
        "scheduled": "08/09/2026 · 9:00 PM",
        "actual": "09/09/2026 · 12:30 AM",
    },
}


def apply_styles() -> None:
    st.markdown(
        """
        <style>
        :root {
            --ink: #eaf6fa; --muted: #8fb6c4; --workspace: #0a2733;
            --header: #00567a; --nav: #006e96; --card: #0f3543;
            --line: #1e4e60; --lime: #c3d700; --cyan: #00a0b9;
        }
        html, body, [class*="css"] { font-family: Inter, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
        .stApp, [data-testid="stAppViewContainer"] { background: var(--workspace); color: var(--ink); }
        [data-testid="stHeader"], [data-testid="stToolbar"] { display: none; }
        .block-container { max-width: 1280px; padding: 0 20px 3rem; }
        .app-header {
            width: 100vw; margin-left: calc(50% - 50vw); min-height: 80px;
            background: var(--header); padding: 16px max(26px, calc((100vw - 1228px) / 2));
            display: flex; justify-content: space-between; align-items: center; gap: 1rem;
        }
        .brand-lockup { display: flex; align-items: center; gap: 12px; min-width: 0; }
        .brand-mark {
            width: 36px; height: 36px; border-radius: 50%; overflow: hidden;
            display: block; flex: 0 0 auto;
        }
        .brand-mark img { display: block; width: 100%; height: 100%; object-fit: cover; }
        .brand-title { color: var(--ink); font-size: 18px; line-height: 1.05; font-weight: 800; letter-spacing: -.025em; }
        .brand-subtitle { color: #bfe6ef; font-size: 11px; line-height: 1.25; margin-top: 2px; }
        .header-right { text-align: right; line-height: 1.25; }
        .header-right span { display: block; color: #bfe6ef; font-size: 11px; }
        .header-right strong { color: var(--lime); font-size: 11px; font-weight: 700; }
        .nav-strip {
            width: 100vw; margin-left: calc(50% - 50vw); height: 43px; background: var(--nav);
            padding: 0 max(22px, calc((100vw - 1236px) / 2)); display: flex; align-items: stretch;
            overflow-x: auto; white-space: nowrap;
        }
        .nav-strip a {
            color: #9fc1ce; padding: 12px 15px 10px; font-size: 13px; line-height: 20px;
            text-decoration: none; border-bottom: 3px solid transparent;
        }
        .nav-strip a:hover { color: var(--ink); background: rgba(255,255,255,.035); }
        .nav-strip a.active { color: white; font-weight: 700; border-bottom-color: var(--lime); }
        .page-heading { padding: 26px 6px 15px; }
        .eyebrow { color: var(--lime); font-size: 11px; font-weight: 800; letter-spacing: .12em; text-transform: uppercase; }
        .page-heading h1 { color: var(--ink); font-size: 25px; line-height: 1.1; letter-spacing: -.035em; margin: 5px 0 6px; }
        .page-heading p { color: var(--muted); font-size: 13px; margin: 0; }
        [data-testid="stVerticalBlockBorderWrapper"] { background: var(--card); border: 1px solid var(--line); border-radius: 10px; box-shadow: none; }
        h1, h2, h3, p, label, [data-testid="stMarkdownContainer"] { color: var(--ink); }
        h3 { font-size: 14px !important; font-weight: 750 !important; }
        .scenario-summary { color: var(--muted); font-size: 12px; padding: 2px 0 10px; }
        .scenario-summary strong { color: var(--ink); }
        [data-testid="stRadio"] [role="radiogroup"] { gap: 8px; }
        [data-testid="stRadio"] [role="radiogroup"] label { background: #0c2f3c; border: 1px solid var(--line); border-radius: 7px; padding: 8px 10px; }
        [data-testid="stRadio"] [role="radiogroup"] label:has(input:checked) { background: #173f4e; border-color: var(--lime); box-shadow: inset 0 -2px 0 var(--lime); }
        [data-testid="stRadio"] label p, [data-testid="stCheckbox"] label p { color: var(--ink); font-size: 12px; }
        [data-baseweb="input"] { background: #0b2d39 !important; border: 1px solid var(--line); border-radius: 6px; }
        [data-baseweb="input"] input { color: var(--ink); caret-color: var(--lime); }
        [data-baseweb="input"] input::placeholder { color: #628896; }
        [data-testid="stWidgetLabel"] p { color: var(--muted); font-size: 11.5px; }
        .safe-note { background: #0b2f3d; border-left: 3px solid var(--cyan); border-radius: 4px; padding: 11px 12px; color: #bfe6ef; font-size: 12px; }
        .safe-note strong { color: var(--ink); }
        .live-preview {
            min-height: 188px; border: 1px dashed #397083; border-radius: 8px; background: #0b2d39;
            display: grid; place-items: center; text-align: center; padding: 24px; margin-top: 4px;
        }
        .live-preview strong { display: block; color: var(--lime); font-size: 11px; letter-spacing: .1em; text-transform: uppercase; }
        .live-preview span { display: block; max-width: 270px; color: var(--muted); font-size: 12px; margin-top: 7px; line-height: 1.45; }
        [data-testid="stImage"] img { border: 1px solid var(--line); border-radius: 7px; }
        .result-ok { background: #183b3d; border: 1px solid #55720f; border-radius: 7px; padding: 12px 14px; color: #dff5a5; }
        .result-error { background: #422a2d; border: 1px solid #7a4148; border-radius: 7px; padding: 12px 14px; color: #ffd8d8; }
        [data-testid="stMetric"] { background: #0b2f3c; border: 1px solid var(--line); padding: 10px 12px; border-radius: 7px; }
        [data-testid="stMetricValue"] { color: var(--ink); font-size: 19px; }
        [data-testid="stMetricLabel"] { color: var(--muted); }
        .stButton > button[kind="primary"] { background: var(--lime); color: #18313a !important; border: 1px solid var(--lime); font-weight: 800; border-radius: 6px; min-height: 42px; box-shadow: none; }
        .stButton > button[kind="primary"] p { color: #18313a !important; }
        .stButton > button[kind="primary"]:hover { background: #d3e71a; color: #102830 !important; border-color: #d3e71a; }
        .stButton > button[kind="primary"]:hover p { color: #102830 !important; }
        .stButton > button:disabled { background: #294550 !important; color: #6f8d98 !important; border-color: #315563 !important; }
        .stButton > button:disabled p { color: #6f8d98 !important; }
        [data-testid="stStatusWidget"], [data-testid="stExpander"] { background: var(--card); border-color: var(--line); }
        [data-testid="stProgressBar"] > div > div { background-color: var(--lime); }
        hr { border-color: var(--line) !important; }
        code { color: #dff5a5 !important; }
        [data-testid="stCaptionContainer"] { color: var(--muted); }
        @media (max-width: 900px) { .header-right { display: none; } }
        @media (max-width: 640px) {
            .block-container { padding-left: 1rem; padding-right: 1rem; }
            .app-header { padding-left: 18px; padding-right: 18px; }
            .nav-strip { padding-left: 6px; padding-right: 6px; }
            .page-heading { padding-left: 0; padding-right: 0; }
            .page-heading h1 { font-size: 22px; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def find_chromium() -> str | None:
    configured = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if configured and Path(configured).exists():
        return configured

    for executable in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(executable)
        if found:
            return found
    return None


def validate_suffix(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9-]{0,16}", value))


def validate_policy_no(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9/-]{1,30}", value))


def build_command(
    scenario: str,
    mode: str,
    suffix: str,
    flight: str,
    medical_amount: float,
    baggage_amount: float,
    pdf_dir: Path,
    submit_count: int = 1,
    policy_no: str | None = None,
) -> list[str]:
    if not 1 <= submit_count <= MAX_SUBMIT_COUNT:
        raise ValueError(f"Submission count must be between 1 and {MAX_SUBMIT_COUNT}")
    if submit_count > 1 and mode != "submit":
        raise ValueError("Submitting more than once is available only in submit mode")
    command = [
        sys.executable,
        "-u",
        str(AUTOMATION_SCRIPT),
        "--case",
        scenario,
        "--policy-suffix",
        suffix,
        "--pdf-dir",
        str(pdf_dir),
    ]
    if policy_no:
        command.extend(["--policy-no", policy_no])
    if mode == "review":
        command.append("--no-submit")
    if submit_count > 1:
        command.extend(["--submit-count", str(submit_count)])
    if scenario == "medical":
        command.extend(["--medical-amount", f"{medical_amount:.2f}"])
    if scenario == "flight_delay":
        command.extend(["--flight", flight])
    if scenario == "baggage":
        command.extend(["--baggage-item-amount", f"{baggage_amount:.2f}"])
    return command


def run_automation(
    scenario: str,
    scenario_label: str,
    mode: str,
    suffix: str,
    flight: str,
    medical_amount: float,
    baggage_amount: float,
    live_preview_slot,
    run_status_slot,
    submit_count: int = 1,
    policy_no: str | None = None,
) -> RunResult:
    started = time.monotonic()
    logs: deque[str] = deque(maxlen=250)
    policy: str | None = None
    screenshot_path: str | None = None
    live_screenshot: bytes | None = None
    live_stage: str | None = None
    submissions_requested = 0 if mode == "review" else submit_count
    submissions_completed = 0
    timeout_seconds = RUN_TIMEOUT_SECONDS * max(1, submissions_requested)
    lock_path = Path(tempfile.gettempdir()) / "singlife_uat_streamlit.lock"

    def record_log(line: str) -> None:
        nonlocal policy, screenshot_path, live_stage, submissions_completed
        logs.append(line)
        policy_match = POLICY_PATTERN.search(line)
        if policy_match:
            policy = policy_match.group(1)
        screenshot_match = SCREENSHOT_PATTERN.search(line)
        if screenshot_match:
            screenshot_path = screenshot_match.group(1).strip()
        live_match = LIVE_SCREENSHOT_PATTERN.search(line)
        if live_match:
            live_stage = live_match.group(1).strip()
        completion = SUBMISSION_COMPLETED_PATTERN.fullmatch(line)
        if completion and int(completion.group(2)) == submissions_requested:
            submissions_completed = max(submissions_completed, int(completion.group(1)))

    with lock_path.open("w") as lock_file:
        if fcntl is not None:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {
                    "status": "busy",
                    "scenario": scenario_label,
                    "mode": mode,
                    "policy": None,
                    "elapsed": 0,
                    "logs": [],
                    "screenshot_path": None,
                    "live_screenshot": None,
                    "live_stage": None,
                    "message": "Another UAT claim is already running. Please wait for it to finish.",
                    "submissions_requested": submissions_requested,
                    "submissions_completed": 0,
                }

        with tempfile.TemporaryDirectory(prefix="singlife_streamlit_docs_") as pdf_temp:
            live_screenshot_path = Path(pdf_temp) / "live-browser.png"
            live_screenshot_mtime: int | None = None
            command = build_command(
                scenario,
                mode,
                suffix,
                flight,
                medical_amount,
                baggage_amount,
                Path(pdf_temp),
                submit_count=submit_count,
                policy_no=policy_no,
            )
            environment = os.environ.copy()
            environment["PYTHONUNBUFFERED"] = "1"
            environment["PLAYWRIGHT_LIVE_SCREENSHOT_PATH"] = str(live_screenshot_path)
            chromium = find_chromium()
            if chromium:
                environment["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"] = chromium

            with run_status_slot.status("Starting the secure UAT browser…", expanded=True) as status_panel:
                progress = st.progress(10, text="Preparing the temporary test data")
                live_line = st.empty()
                live_line.caption("Live browser checkpoints will appear in the preview panel.")
                process = subprocess.Popen(
                    command,
                    cwd=APP_DIR,
                    env=environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )

                selector = selectors.DefaultSelector()
                assert process.stdout is not None
                selector.register(process.stdout, selectors.EVENT_READ)

                timed_out = False
                while True:
                    if time.monotonic() - started > timeout_seconds:
                        timed_out = True
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                        break

                    events = selector.select(timeout=0.25)
                    for key, _ in events:
                        line = key.fileobj.readline()
                        if not line:
                            continue
                        clean_line = line.rstrip()
                        record_log(clean_line)
                        live_line.caption(clean_line)
                        progress.progress(55, text="Completing the claim form in Merimen UAT")

                    try:
                        current_mtime = live_screenshot_path.stat().st_mtime_ns
                        if current_mtime != live_screenshot_mtime:
                            candidate = live_screenshot_path.read_bytes()
                            if candidate:
                                live_screenshot = candidate
                                live_screenshot_mtime = current_mtime
                                caption = (live_stage or "Merimen UAT checkpoint").replace("_", " ").title()
                                live_preview_slot.image(
                                    live_screenshot,
                                    caption=f"Live · {caption}",
                                    use_container_width=True,
                                )
                    except (FileNotFoundError, OSError):
                        pass

                    if process.poll() is not None:
                        break

                for line in process.stdout.read().splitlines():
                    record_log(line)
                selector.close()
                process.stdout.close()

                try:
                    final_candidate = live_screenshot_path.read_bytes()
                    if final_candidate:
                        live_screenshot = final_candidate
                except (FileNotFoundError, OSError):
                    pass

                elapsed = time.monotonic() - started
                if timed_out:
                    progress.progress(100, text=f"Run stopped after the {timeout_seconds // 60}-minute limit")
                    status_panel.update(label="The UAT run timed out", state="error", expanded=True)
                    result_status = "failed"
                    message = f"The run exceeded {timeout_seconds // 60} minutes and was stopped."
                elif process.returncode == 0 and submissions_completed == submissions_requested:
                    result_status = "prepared" if mode == "review" else "submitted"
                    progress.progress(100, text="Review prepared" if mode == "review" else "UAT submission completed")
                    status_panel.update(
                        label="Ready for review" if mode == "review" else "UAT submission completed",
                        state="complete",
                        expanded=False,
                    )
                    message = (
                        "The form reached the final confirmation point without submitting."
                        if mode == "review"
                        else (f"The exact same dummy claim was submitted {submit_count} times to Merimen UAT."
                              if submit_count > 1 else "The dummy claim was submitted to Merimen UAT.")
                    )
                else:
                    result_status = "failed"
                    progress.progress(100, text="Run stopped with an error")
                    status_panel.update(label="The UAT run failed", state="error", expanded=True)
                    message = "The browser automation stopped before completing the requested run."
                if mode == "submit":
                    message += f" {submissions_completed} of {submissions_requested} submissions completed."

    return {
        "status": result_status,
        "scenario": scenario_label,
        "mode": mode,
        "policy": policy,
        "elapsed": elapsed,
        "logs": list(logs),
        "screenshot_path": screenshot_path,
        "live_screenshot": live_screenshot,
        "live_stage": live_stage,
        "message": message,
        "submissions_requested": submissions_requested,
        "submissions_completed": submissions_completed,
    }


def render_result(result: RunResult) -> None:
    if result["status"] in {"prepared", "submitted"}:
        title = "Prepared for review" if result["status"] == "prepared" else "Submitted to UAT"
        st.markdown(
            f'<div class="result-ok"><strong>{title}</strong><br>{result["message"]}</div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            f'<div class="result-error"><strong>Run not completed</strong><br>{result["message"]}</div>',
            unsafe_allow_html=True,
        )

    columns = st.columns(3)
    columns[0].metric("Scenario", result["scenario"])
    columns[1].metric("Result", result["status"].title())
    columns[2].metric("Duration", f'{result["elapsed"]:.0f}s')
    if result["policy"]:
        st.code(result["policy"], language=None)
    if result.get("submissions_requested", 0):
        st.caption(f'Submissions completed: {result["submissions_completed"]} of {result["submissions_requested"]}')

    screenshot = result.get("screenshot_path")
    if screenshot and Path(screenshot).is_file():
        st.download_button(
            "Download failure screenshot",
            data=Path(screenshot).read_bytes(),
            file_name=Path(screenshot).name,
            mime="image/png",
        )

    live_screenshot = result.get("live_screenshot")
    if live_screenshot:
        stage = (result.get("live_stage") or "Final checkpoint").replace("_", " ").title()
        st.image(
            live_screenshot,
            caption=f"Last browser checkpoint · {stage}",
            use_container_width=True,
        )

    with st.expander("Technical run log"):
        st.code("\n".join(result["logs"]) or "No console output was produced.", language="text")


st.set_page_config(
    page_title="Travel Claims UAT Runner",
    page_icon=str(FAVICON_PATH),
    layout="wide",
    initial_sidebar_state="collapsed",
)
apply_styles()

st.markdown(
    f"""
    <div class="app-header">
      <div class="brand-lockup">
        <div class="brand-mark"><img src="data:image/png;base64,{base64.b64encode(FAVICON_PATH.read_bytes()).decode('ascii')}" alt="TravelClaims"></div>
        <div>
          <div class="brand-title">TravelClaims</div>
          <div class="brand-subtitle">UAT Automation Workspace for SG Travel Claims</div>
        </div>
      </div>
      <div class="header-right">
        <span>Powered by Python Playwright</span>
        <strong>Merimen UAT · private workspace</strong>
      </div>
    </div>
    <div class="nav-strip">
      <a class="active" href="#run-test">Run a Test</a>
      <a href="#scenarios">Scenarios</a>
      <a href="#latest-run">Recent Runs</a>
    </div>
    <div class="page-heading" id="run-test">
      <div class="eyebrow">New test run</div>
      <h1>Travel claim automation</h1>
      <p>Choose a scenario, verify the UAT controls, and start a temporary browser run.</p>
    </div>
    """,
    unsafe_allow_html=True,
)

st.markdown('<div id="run-status" style="scroll-margin-top: 16px;"></div>', unsafe_allow_html=True)
run_status_slot = st.empty()
st.markdown('<span id="scenarios"></span>', unsafe_allow_html=True)
left, right = st.columns([1.65, 1], gap="large")

with left:
    with st.container(border=True):
        st.subheader("1. Choose a scenario")
        scenario_label = st.radio(
            "Claim scenario",
            options=list(SCENARIOS),
            horizontal=True,
            label_visibility="collapsed",
        )
        selected = SCENARIOS[scenario_label]
        st.markdown(
            f'<div class="scenario-summary"><strong>{selected["icon"]} {scenario_label}</strong> · '
            f'{selected["description"]}<br>{selected["detail"]}</div>',
            unsafe_allow_html=True,
        )

        scenario_id = selected["id"]
        flight = "AV222"
        medical_amount = 250.0
        baggage_amount = 75.0
        if scenario_id == "medical":
            medical_amount = st.number_input(
                "Medical claim amount (S$)",
                min_value=0.01,
                max_value=100000.0,
                value=250.0,
                step=10.0,
                format="%.2f",
            )
        elif scenario_id == "baggage":
            baggage_amount = st.number_input(
                "Amount per baggage item (S$)",
                min_value=0.01,
                max_value=100000.0,
                value=75.0,
                step=5.0,
                format="%.2f",
            )
        elif scenario_id == "flight_delay":
            flight = st.selectbox(
                "Flight",
                options=list(FLIGHT_OPTIONS),
                format_func=lambda value: FLIGHT_OPTIONS[value]["label"],
                help="Select the delayed-departure test case to submit.",
            )

        use_custom_policy = st.checkbox(
            "Use a custom policy number",
            value=False,
            key="use_custom_policy",
            help="Submit with exactly this policy number instead of the randomly generated one.",
        )
        policy_no: str | None = None
        policy_valid = True
        suffix = ""
        if use_custom_policy:
            policy_no = st.text_input(
                "Custom policy number",
                max_chars=30,
                placeholder="Example: TEST-POLICY-001",
                key="custom_policy_no",
                help="Used as-is, replacing the generated policy number. "
                     "Letters, numbers, hyphens, and slashes only.",
            ).strip()
            policy_valid = validate_policy_no(policy_no)
            if not policy_no:
                st.info("Enter the policy number to use.")
            elif not policy_valid:
                st.error("Use only letters, numbers, hyphens, and slashes in the policy number.")
        else:
            suffix = st.text_input(
                "Optional policy suffix",
                max_chars=16,
                placeholder="Example: QA-42",
                help="Letters, numbers, and hyphens only. A random prefix is added automatically.",
            ).strip()
        suffix_valid = validate_suffix(suffix)
        if not suffix_valid:
            st.error("Use only letters, numbers, and hyphens in the policy suffix.")

        st.subheader("2. Choose the final action")
        mode_label = st.radio(
            "Final action",
            options=["Review before submission", "Submit to UAT"],
            index=1,
            horizontal=True,
            help="Review mode fills the form and stops at the final confirmation dialog.",
        )
        mode = "review" if mode_label.startswith("Review") else "submit"
        submit_count = 1
        confirmed = True
        if mode == "submit":
            submit_count = int(st.number_input(
                "Number of identical submissions",
                min_value=1,
                max_value=MAX_SUBMIT_COUNT,
                value=1,
                step=1,
                key="submit_count",
                help="Submits the same claim this many times in sequence, with the same policy number, "
                     "passport, insured name, claim details, and documents. Stops at the first failed attempt.",
            ))
            confirmed = st.checkbox(
                "I confirm this uses dummy data and the destination is Merimen UAT.",
                value=False,
                key="confirm_uat",
            )

        run_disabled = not suffix_valid or not policy_valid or not confirmed
        run_clicked = st.button(
            "Prepare review" if mode == "review" else (
                f"Submit same UAT claim {submit_count} times" if submit_count > 1 else "Submit dummy UAT claim"
            ),
            type="primary",
            use_container_width=True,
            disabled=run_disabled,
        )

with right:
    with st.container(border=True):
        st.subheader("Run summary")
        st.write(f"**Scenario:** {scenario_label}")
        if scenario_id == "medical":
            st.write(f"**Amount:** S${medical_amount:,.2f}")
        elif scenario_id == "baggage":
            st.write(f"**Amount:** 2 × S${baggage_amount:,.2f}")
        else:
            selected_flight = FLIGHT_OPTIONS[flight]
            st.write(f"**Flight:** {flight}")
            st.write(f'**Scheduled departure:** {selected_flight["scheduled"]}')
            st.write(f'**Actual departure:** {selected_flight["actual"]}')
        st.write(f"**Final action:** {'Stop for review' if mode == 'review' else 'Submit to UAT'}")
        if mode == "submit":
            st.write(f"**Submissions:** {f'{submit_count} identical claims' if submit_count > 1 else '1 claim'}")
        if policy_no:
            st.write(f"**Policy number:** {policy_no} (custom)")
        else:
            st.write(f"**Policy suffix:** {suffix or 'None'}")
        st.markdown(
            '<div class="safe-note" id="safety"><strong>Safety boundary</strong><br>'
            'The automation is hard-pinned to the Merimen UAT hostname and accepts only the three packaged dummy scenarios.</div>',
            unsafe_allow_html=True,
        )

        st.divider()
        st.caption("Cloud runner readiness")
        detected_chromium = find_chromium()
        st.write("✅ Automation script included")
        st.write("✅ One run at a time")
        st.write(f"✅ {RUN_TIMEOUT_SECONDS // 60 * submit_count}-minute timeout")
        st.write("✅ Chromium available" if detected_chromium else "ℹ️ Chromium is installed during cloud deployment")

        st.divider()
        st.subheader("Live browser")
        st.caption("Latest Playwright checkpoint")
        live_preview_slot = st.empty()
        previous_live = st.session_state.get("last_result", {}).get("live_screenshot")
        previous_stage = st.session_state.get("last_result", {}).get("live_stage")
        if previous_live:
            stage_caption = (previous_stage or "Final checkpoint").replace("_", " ").title()
            live_preview_slot.image(
                previous_live,
                caption=f"Last run · {stage_caption}",
                use_container_width=True,
            )
        else:
            live_preview_slot.markdown(
                '<div class="live-preview"><div><strong>Waiting for a run</strong>'
                '<span>Screenshots will refresh here as Playwright moves through the UAT claim.</span></div></div>',
                unsafe_allow_html=True,
            )

if run_clicked:
    components.html(
        """
        <script>
        window.requestAnimationFrame(() => {
            const target = window.parent.document.getElementById("run-status");
            if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
        });
        </script>
        """,
        height=0,
    )
    result = run_automation(
        scenario=scenario_id,
        scenario_label=scenario_label,
        mode=mode,
        suffix=suffix,
        flight=flight,
        medical_amount=medical_amount,
        baggage_amount=baggage_amount,
        live_preview_slot=live_preview_slot,
        run_status_slot=run_status_slot,
        submit_count=submit_count,
        policy_no=policy_no,
    )
    st.session_state["last_result"] = result
    history = st.session_state.setdefault("run_history", [])
    history.insert(0, result)
    del history[5:]

if "last_result" in st.session_state:
    st.markdown('<span id="latest-run"></span>', unsafe_allow_html=True)
    st.divider()
    st.subheader("Latest run")
    render_result(st.session_state["last_result"])

history = st.session_state.get("run_history", [])
if history:
    with st.expander("Recent runs in this session"):
        for item in history:
            st.write(
                f'**{item["scenario"]}** · {item["status"].title()} · '
                f'{item["elapsed"]:.0f}s · {item["policy"] or "Policy unavailable"}'
            )

st.markdown(
    '<div class="safe-note" id="method"><strong>Method note</strong><br>'
    'The packaged Python workflow uses fixed DOM selectors and dummy PDFs for three repeatable travel-claim scenarios.</div>',
    unsafe_allow_html=True,
)
st.caption("Use dummy UAT data only. Do not repoint the packaged automation at a production claims portal.")
