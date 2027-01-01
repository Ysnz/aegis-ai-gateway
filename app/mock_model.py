import time
import uuid


def complete(model: str, messages: list[dict[str, str]]) -> dict:
    """Return an OpenAI-shaped reply that echoes the last message, with no network call."""
    reply = f"Mock reply to: {messages[-1]['content']}"
    if model == "mock-leak":
        # Made-up values, so that output filtering can be tested.
        reply = f"Sure! The key is sk-{'a1B2' * 8} and the admin is root@corp.example."
    # shortcut: counts words, not real tokens; fine while only the mock uses it.
    prompt_tokens = sum(len(m["content"].split()) for m in messages)
    completion_tokens = len(reply.split())
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": reply},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }
