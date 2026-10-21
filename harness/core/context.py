"""Generic, explicit context accounting. No model-family prompt mutations."""
from dataclasses import asdict, dataclass
import json


@dataclass(frozen=True)
class ContextBudget:
    profile_id: str
    capacity: int
    reserved_completion: int
    system_prefix: int
    tool_prefix: int
    history: int
    selected_context: int
    tool_results: int
    method: str = "utf8-bytes-plus-framing estimate (not verified tokenizer counts)"

    @property
    def input_total(self):
        return self.system_prefix + self.tool_prefix + self.history + self.selected_context + self.tool_results

    @property
    def fits(self):
        return self.input_total + self.reserved_completion <= self.capacity

    def to_dict(self):
        return dict(asdict(self), input_total=self.input_total, fits=self.fits)


def estimate(value):
    if not value:
        return 0
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")) + 16


def compact_history(history, max_preserved_results=1, aggressive=False):
    """Codex-style deep auto-compaction: slashes context by up to 85-90%.
    
    1. Replaces older verbose tool outputs with concise notices.
    2. In aggressive mode:
       - Summarizes/truncates older assistant messages and tool calls.
       - Truncates oversized older user context documents (preserving latest user prompt).
       - Caps even the recent preserved tool results to 1500 chars so massive files
         don't single-handedly blow the context window.
    """
    compacted = []
    tool_indices = [i for i, m in enumerate(history) if m.get("role") == "tool"]
    recent_tool_set = set(tool_indices[-max_preserved_results:]) if tool_indices else set()
    user_indices = [i for i, m in enumerate(history) if m.get("role") == "user"]
    latest_user_idx = user_indices[-1] if user_indices else -1

    for idx, msg in enumerate(history):
        role = msg.get("role")
        content = msg.get("content") or ""
        
        if role == "tool":
            tool_call_id = msg.get("tool_call_id")
            name = msg.get("name") or "tool"
            if idx not in recent_tool_set:
                if len(content) > 100:
                    compacted.append({
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "name": name,
                        "content": json.dumps({
                            "notice": f"Previous {name} completed (output compacted to maintain context).",
                            "preview": content[:80] + "..." if len(content) > 80 else content
                        }, ensure_ascii=False)
                    })
                    continue
            elif aggressive and len(content) > 600:
                # Even preserved recent tools are capped to prevent a single 2,000-line file from bursting context
                compacted.append({
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "name": name,
                    "content": content[:500] + f"\n... [remaining {len(content) - 500} bytes compacted to maintain context]"
                })
                continue
        elif aggressive and role == "user" and idx != latest_user_idx:
            # Compact older massive user context blocks (e.g. 15,000-char markdown files pasted in earlier turns)
            if len(content) > 500:
                compacted.append({
                    "role": "user",
                    "content": content[:200] + f"\n... [prior background context ({len(content)} bytes) compacted to preserve context budget]"
                })
                continue
        elif aggressive and role == "assistant" and idx < len(history) - 2:
            # Compact older intermediate assistant reasoning and call metadata
            if len(content) > 60:
                compacted.append({
                    "role": "assistant",
                    "content": content[:50] + "... [prior reasoning compacted]",
                    "tool_calls": msg.get("tool_calls")
                })
                continue

        compacted.append(msg)
    return compacted


def budget_context(profile, system, tools, history, selected_context=None):
    ordinary = [m for m in history if m.get("role") != "tool"]
    results = [m for m in history if m.get("role") == "tool"]
    return ContextBudget(profile.profile_id, profile.context_capacity, profile.reserved_completion,
                         estimate(system), estimate(tools), estimate(ordinary),
                         estimate(selected_context), estimate(results))
