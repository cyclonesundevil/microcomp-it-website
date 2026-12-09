"""Run the lab's fixed Lean programs and let Gemini choose a repair from known steps."""

import asyncio
import os
from pathlib import Path
import re
import subprocess
import tempfile
from time import monotonic

from quart import Blueprint, current_app, jsonify, request
from requests import RequestException

from proof_lab_runtime import RUNTIME_LEAN, lean_command, needs_provisioning, provision_runtime


proof_lab = Blueprint("proof_lab", __name__, url_prefix="/api/proof-lab")
PROOFS = Path(__file__).with_name("proof_lab")
CHALLENGES = {"sqrt": "SqrtTwo.lean", "bridges": "Bridges.lean", "booking": "Booking.lean"}
SQRT_STEPS = {
    "direct": "exact squared",
    "arithmetic": "omega",
    "apply": "apply even_of_square_eq_double\n    exact squared",
    "parity": "exact even_of_square_eq_double a (b * b) squared",
}
CHECKS = {"sqrt": {*SQRT_STEPS, "trace", "search"}, "bridges": {"verify"}, "booking": {"verify"}}
LEAN_LOCK = asyncio.Lock()
AGENT_LOCK = asyncio.Lock()
lean_results = {}
agent_result = None
runtime_setup_pending = False
runtime_setup_attempted_at = None


def _run_lean(filename, source):
    executable = lean_command()
    with tempfile.TemporaryDirectory(prefix="microcomp-lean-") as workspace:
        Path(workspace, filename).write_text(source, encoding="utf-8")
        run = subprocess.run(
            [executable, filename],
            cwd=workspace,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    diagnostic = (run.stdout + run.stderr).strip()
    if run.returncode and not re.search(r"(?m)^" + re.escape(filename) + r":\d+:\d+: error:", diagnostic):
        raise RuntimeError("Lean exited without a proof diagnostic")
    if run.returncode == 0 and re.search(
        r"(?m)^.*\bwarning:.*\bsorry\b|depends on axioms:.*\bsorryAx\b", diagnostic
    ):
        raise RuntimeError("Lean reported an incomplete proof")
    return {
        "accepted": run.returncode == 0,
        "diagnostic": diagnostic[:4500],
        "source": source,
    }


async def _warm_runtime():
    global runtime_setup_pending
    try:
        await asyncio.to_thread(provision_runtime)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, RequestException) as error:
        current_app.logger.warning("Proof lab runtime provisioning failed (%s)", type(error).__name__)
    else:
        current_app.logger.info("Proof lab Lean runtime is ready")
    finally:
        runtime_setup_pending = False


def _start_runtime_if_needed():
    global runtime_setup_pending, runtime_setup_attempted_at
    if not needs_provisioning() or RUNTIME_LEAN.is_file():
        return False
    now = monotonic()
    if not runtime_setup_pending and (runtime_setup_attempted_at is None or now - runtime_setup_attempted_at >= 30):
        runtime_setup_pending = True
        runtime_setup_attempted_at = now
        current_app.add_background_task(_warm_runtime)
    return True


async def _check(challenge, step, graph=None):
    filename = CHALLENGES[challenge]
    source = (PROOFS / filename).read_text(encoding="utf-8")
    if graph is not None:
        mask, prediction = graph
        expected = str(prediction).lower()
        source += (
            f"\ntheorem checked_configuration : hasRoute (chooseBridges {mask}) = {expected} := by decide\n"
            "#print axioms checked_configuration\n"
        )
    elif challenge == "sqrt" and step == "trace":
        for line in ("  intro squared", "    exact even_of_square_eq_double", "  have scaled", "  rw [lowest]"):
            position = source.index(line)
            indent = " " * (len(line) - len(line.lstrip()))
            source = source[:position] + indent + "trace_state\n" + source[position:]
        source += "\n#print axioms sqrtTwoIrrational\n"
    elif challenge == "sqrt":
        source = source.replace(SQRT_STEPS["parity"], SQRT_STEPS[step], 1)
    # Finite inputs make repeated checks free. Include the source so local edits invalidate results.
    async with LEAN_LOCK:
        key = (challenge, step, graph)
        result = lean_results.get(key)
        if result is None or result["source"] != source:
            result = await asyncio.to_thread(_run_lean, filename, source)
            lean_results[key] = result
        return result


async def _search_sqrt():
    attempts = []
    for step in ("direct", "arithmetic", "apply", "parity"):
        result = await _check("sqrt", step)
        attempts.append({"step": step, "tactic": SQRT_STEPS[step],
                         "accepted": result["accepted"], "diagnostic": result["diagnostic"]})
        if result["accepted"]:
            return {**result, "attempts": attempts, "step": step}
    return {**result, "attempts": attempts, "step": step}


async def _agent_step(rejected):
    global agent_result
    async with AGENT_LOCK:
        if agent_result is not None and agent_result[0] == rejected and monotonic() < agent_result[2]:
            return agent_result[1]

        result = {"step": "parity", "agent": "guided"}
        api_key = os.getenv("GEMINI_API_KEY")
        if api_key and os.getenv("PROOF_LAB_AI_ENABLED", "1") == "1":
            from google import genai
            from google.genai import types

            choices = "\n".join(f"{name}: {tactic}" for name, tactic in SQRT_STEPS.items())
            prompt = (
                "Choose the next Lean tactic for a : Nat, b : Nat, "
                "squared : a * a = 2 * (b * b), goal 2 ∣ a. "
                "The lemma even_of_square_eq_double takes x, k and a proof of x * x = 2 * k. "
                f"Lean rejected the first attempt with:\n{rejected}\n"
                f"Return precisely one step ID from these options:\n{choices}"
            )
            try:
                async with genai.Client(
                    api_key=api_key, http_options=types.HttpOptions(timeout=8000)
                ).aio as client:
                    response = await asyncio.wait_for(
                        client.models.generate_content(
                            model=os.getenv("PROOF_LAB_GEMINI_MODEL", "gemini-2.5-flash"),
                            contents=prompt,
                            config=types.GenerateContentConfig(
                                temperature=0, max_output_tokens=64,
                                response_mime_type="text/x.enum",
                                response_schema={"type": "STRING", "enum": list(SQRT_STEPS)},
                                thinking_config=types.ThinkingConfig(thinking_budget=0),
                            ),
                        ),
                        timeout=10,
                    )
                step = (response.text or "").strip()
                if step in SQRT_STEPS:
                    result = {"step": step, "agent": "gemini"}
            except Exception as error:
                # The proof remains interactive when the model provider is unavailable.
                current_app.logger.warning(
                    "Proof lab model unavailable (%s, status %s)",
                    type(error).__name__, getattr(error, "code", "unknown"),
                )
        expires_at = float("inf") if result["agent"] == "gemini" else monotonic() + 60
        agent_result = (rejected, result, expires_at)
        return result


@proof_lab.post("/check")
async def check_proof():
    data = await request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) not in (
        {"challenge", "step"}, {"challenge", "step", "mask", "expected"},
    ):
        return jsonify(error="Choose a proof and a step from the lab."), 400
    challenge, step = data["challenge"], data["step"]
    if not isinstance(challenge, str) or not isinstance(step, str):
        return jsonify(error="Choose a proof and a step from the lab."), 400
    graph = None
    if (challenge, step) == ("bridges", "configuration"):
        mask, prediction = data.get("mask"), data.get("expected")
        if type(mask) is not int or not 0 <= mask < 128 or type(prediction) is not bool:
            return jsonify(error="Choose a seven-bit bridge mask and a Boolean prediction."), 400
        graph = (mask, prediction)
    elif set(data) != {"challenge", "step"} or (
        step not in CHECKS.get(challenge, ()) and (challenge, step) != ("sqrt", "agent")
    ):
        return jsonify(error="Choose a proof and a step from the lab."), 400

    if _start_runtime_if_needed():
        return jsonify(error="Lean is starting. Please try again shortly."), 503, {"Retry-After": "5"}

    try:
        if graph is not None:
            return jsonify(**await _check(challenge, step, graph), step=step)
        if step == "search":
            return jsonify(**await _search_sqrt())
        if step == "agent":
            rejected = await _check("sqrt", "direct")
            if rejected["accepted"]:
                raise RuntimeError("Expected the introductory step to fail")
            proposal = await _agent_step(rejected["diagnostic"])
            result = await _check("sqrt", proposal["step"])
            return jsonify(**result, **proposal)
        return jsonify(**await _check(challenge, step), step=step)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        current_app.logger.warning("Lean %s check failed (%s)", challenge, type(error).__name__)
        return jsonify(error="The Lean checker is temporarily unavailable."), 503
