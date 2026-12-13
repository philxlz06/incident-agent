"""A pretend Anthropic client for tests: replays scripted replies, no network, no cost."""
from types import SimpleNamespace as NS
import copy



def text(t):
    return NS(type="text", text=t)


def tool(name, args, id="t1"):
    return NS(type="tool_use", id=id, name=name, input=args)


class FakeClaude:
    def __init__(self, replies):
        self.replies = list(replies)     # each item: list of blocks
        self.calls = []                  # what we were sent, for asserts
        self.messages = self             # so code can call client().messages.create(...)

    async def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if kwargs.get("tool_choice") == {"type": "none"}:
            blocks = [text("ROOT CAUSE: forced guess")]
        else:
            blocks = self.replies.pop(0)
        stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
        return NS(content=blocks, stop_reason=stop, usage=NS(input_tokens=100, output_tokens=20))