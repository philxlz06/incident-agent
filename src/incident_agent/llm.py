"""The agent's connection to the real Claude. Only the agent-worker uses this."""
import os

from anthropic import AsyncAnthropic

MODEL = os.environ.get("AGENT_MODEL", "claude-haiku-5-5")
_client = None


def client():
    """Create the client on first use, so importing this file never needs the key (tests stay free)."""
    global _client
    if _client is None:
        _client = AsyncAnthropic()      # reads ANTHROPIC_API_KEY from the environment
    return _client


async def ping(prompt):
    """Smoke test: one tiny call, print the answer and the token usage."""
    resp = await client().messages.create(
        model=MODEL,
        max_tokens=200,
        messages=[{"role": "user", "content": prompt}],
    )
    print(resp.content[0].text)
    print(f"tokens: in={resp.usage.input_tokens} out={resp.usage.output_tokens}")


if __name__ == "__main__":
    import asyncio
    import sys
    asyncio.run(ping(" ".join(sys.argv[1:]) or "Say hi in 5 words"))