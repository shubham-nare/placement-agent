"""One call to the local `claude` CLI (`claude -p`), so the agent runs on the user's Claude plan
with no API key. Callers catch `LLMError` and fall back to something that needs no LLM.
"""

import shutil
import subprocess


class LLMError(RuntimeError):
    pass


def ask_claude(prompt: str, timeout: int = 120) -> str:
    claude = shutil.which("claude")
    if not claude:
        raise LLMError("the claude CLI is not installed")
    try:
        result = subprocess.run([claude, "-p", prompt], capture_output=True, text=True,
                                encoding="utf-8", timeout=timeout)
    except (subprocess.SubprocessError, OSError) as exc:
        raise LLMError(f"the claude CLI failed: {exc}") from exc
    answer = result.stdout.strip()
    if result.returncode != 0 or not answer:
        raise LLMError(f"the claude CLI returned nothing usable (exit code {result.returncode})")
    return answer
