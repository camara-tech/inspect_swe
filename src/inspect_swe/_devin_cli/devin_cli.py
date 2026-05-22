"""Devin CLI agent for Inspect AI."""

import os
import shlex
from textwrap import dedent
from typing import Literal

from inspect_ai.agent import (
    Agent,
    AgentAttempts,
    AgentState,
    agent,
    agent_with,
)
from inspect_ai.model import ChatMessageSystem
from inspect_ai.scorer import score
from inspect_ai.util import sandbox as sandbox_env
from inspect_ai.util._sandbox import ExecRemoteAwaitableOptions

from inspect_swe._util._async import is_callable_coroutine
from inspect_swe._util.centaur import CentaurOptions, run_centaur
from inspect_swe._util.messages import build_user_prompt
from inspect_swe._util.trace import trace

from .._util.agentbinary import ensure_agent_binary_installed
from .agentbinary import devin_cli_binary_source


@agent
def devin_cli(
    name: str = "Devin CLI",
    description: str = dedent("""
       Autonomous coding agent powered by Cognition's Devin, capable of
       writing, testing, debugging, and iterating on code across multiple
       languages. Runs locally in the sandbox; model calls are routed to
       Cognition's API via DEVIN_API_KEY.
    """),
    system_prompt: str | None = None,
    centaur: bool | CentaurOptions = False,
    attempts: int | AgentAttempts = 1,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    user: str | None = None,
    sandbox: str | None = None,
    version: Literal["auto", "sandbox", "stable", "latest"] | str = "auto",
) -> Agent:
    """Devin CLI agent.

    Agent that uses the [Devin CLI](https://cli.devin.ai) running in a
    sandbox.  Devin executes locally (file reads and edits happen inside the
    sandbox), while model calls are routed to Cognition's cloud API.

    A valid ``DEVIN_API_KEY`` must be set — either as a host environment
    variable or via the ``env`` parameter.

    Use the ``attempts`` option to enable additional submissions if the initial
    submission(s) are incorrect (by default, no additional attempts are
    permitted).

    Args:
        name: Agent name (used in multi-agent systems with ``as_tool()`` and
            ``handoff()``).
        description: Agent description.
        system_prompt: Additional system prompt to prepend to the task prompt.
        centaur: Run in 'centaur' mode, which makes the Devin CLI available to
            an Inspect ``human_cli()`` agent rather than running it unattended.
        attempts: Configure agent to make multiple attempts.  When specified,
            the task is scored when the agent stops; if the score is correct
            execution stops, otherwise the agent is prompted to continue.
        cwd: Working directory to run Devin within.
        env: Additional environment variables to pass to the Devin CLI process.
            Use ``{"DEVIN_API_KEY": "..."}`` to supply the key inline.
        user: User to execute the Devin CLI as.
        sandbox: Optional sandbox environment name.
        version: Version of the Devin CLI to use.  One of:

            - ``"auto"``: Use any version already in the sandbox PATH,
              otherwise download the latest.
            - ``"sandbox"``: Use the version in the sandbox (raises
              ``RuntimeError`` if not present).
            - ``"stable"`` / ``"latest"``: Download the latest promoted
              version from the Devin CDN.
            - ``"x.y.z"``: Download and use a specific Devin CLI version.
    """
    # resolve centaur
    if centaur is True:
        centaur = CentaurOptions()

    # resolve attempts
    attempts = AgentAttempts(attempts) if isinstance(attempts, int) else attempts

    async def execute(state: AgentState) -> AgentState:
        # Install the devin binary and get its path inside the sandbox.
        devin_binary = await ensure_agent_binary_installed(
            devin_cli_binary_source(), version, user, sandbox_env(sandbox)
        )

        # Collect system messages from the task state and the caller.
        system_messages = [
            m.text for m in state.messages if isinstance(m, ChatMessageSystem)
        ]
        if system_prompt is not None:
            system_messages.append(system_prompt)

        prompt, has_assistant_response = build_user_prompt(state.messages)

        # Prepend system messages to the prompt (Devin CLI has no separate
        # system-prompt flag in headless mode).
        if system_messages:
            combined_system = "\n\n".join(system_messages)
            prompt = f"{combined_system}\n\n{prompt}"

        # Resolve sandbox environment handle.
        sbox = sandbox_env(sandbox)

        # Build the environment for the Devin process.  Pull DEVIN_API_KEY
        # from the host environment so callers don't have to pass it
        # explicitly; anything in ``env`` takes precedence.
        host_api_key = os.environ.get("DEVIN_API_KEY", "")
        agent_env: dict[str, str] = {"DEVIN_API_KEY": host_api_key} | (env or {})

        # Base command — prompt is appended per-attempt below.
        cmd = [devin_binary]

        if centaur:
            await _run_devin_cli_centaur(
                options=centaur,
                devin_cmd=cmd,
                agent_env=agent_env,
                state=state,
            )
        else:
            debug_output: list[str] = []
            agent_prompt = prompt
            attempt_count = 0

            while True:
                # Build the per-attempt command: devin -p "<prompt>"
                agent_cmd = cmd + ["-p", agent_prompt]

                result = await sbox.exec_remote(
                    cmd=["bash", "-c", 'exec 0</dev/null; "$@"', "bash"] + agent_cmd,
                    options=ExecRemoteAwaitableOptions(
                        cwd=cwd,
                        env=agent_env,
                        user=user,
                        concurrency=False,
                    ),
                    stream=False,
                )

                debug_output.append(result.stdout)
                debug_output.append(result.stderr)

                if not result.success:
                    raise RuntimeError(
                        f"Error executing Devin CLI agent "
                        f"(exit {result.returncode}):\n"
                        f"stdout: {result.stdout}\n"
                        f"stderr: {result.stderr}"
                    )

                attempt_count += 1
                if attempt_count >= attempts.attempts:
                    break

                # Score this attempt.
                answer_scores = await score(state)
                if attempts.score_value(answer_scores[0].value) == 1.0:
                    break

                # Prompt for the next attempt.
                if callable(attempts.incorrect_message):
                    if not is_callable_coroutine(attempts.incorrect_message):
                        raise ValueError(
                            "The incorrect_message function must be async."
                        )
                    agent_prompt = await attempts.incorrect_message(
                        state, answer_scores
                    )
                else:
                    agent_prompt = attempts.incorrect_message

            debug_output.insert(0, "Devin CLI Debug Output:")
            trace("\n".join(debug_output))

        return state

    return agent_with(execute, name=name, description=description)


async def _run_devin_cli_centaur(
    options: CentaurOptions,
    devin_cmd: list[str],
    agent_env: dict[str, str],
    state: AgentState,
) -> None:
    instructions = (
        "Devin CLI:\n\n"
        " - You may use the Devin CLI via the 'devin' command.\n"
        " - Run 'devin -p \"<task>\"' to start a new Devin session with a prompt."
    )

    # Build .bashrc content with exported env vars and a 'devin' alias.
    agent_env_vars = [f'export {k}="{v}"' for k, v in agent_env.items()]
    alias_cmd = shlex.join(devin_cmd)
    alias_cmd = "alias devin='" + alias_cmd.replace("'", "'\\''") + "'"
    bashrc = "\n".join(agent_env_vars + ["", alias_cmd])

    await run_centaur(options, instructions, bashrc, state)
