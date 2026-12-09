"""Short-lived delivery cues from a speaker's explicit words in this conversation."""

from datetime import datetime
import re


# Only use direct disclosures. The local model still sees the conversation and can
# interpret mixed feelings; these cues never become a judgment about the owner.
_FEELINGS = {
    "欣喜": re.compile(r"^(?:好消息[，,！!。]|我(?:今天|现在)?(?:真的|真|特别|很|好|太)开心(?:了)?[！!。，,\s]*$)"),
    "关切": re.compile(r"^我(?:今天|现在|这会儿)?(?:真的|真)?(?:很|好|有点|特别|太)(?:难过|失落|累|委屈)(?:了)?[。！!，,\s]*$"),
}
_CONTINUATION = re.compile(r"^(?:那件事|这件事|刚才(?:的事|那件事)|说到刚才|我还(?:是|想).{0,12}(?:这|那)件事)")
_FADE_SECONDS = 3600


def conversation_tone(text, turn_id, when, entries):
    """Bound the influence of one source turn and forget it when the topic changes."""
    source_id, words, age = turn_id, text.strip(), 0.0
    if _CONTINUATION.match(words):
        prior = next((e for e in reversed(entries) if e["kind"] == "recent_dialogue"), None)
        if not prior or not prior.get("turn_id") or not prior.get("created_at"):
            return None
        source_id, words = prior["turn_id"], prior["user"].strip()
        age = (when - datetime.fromisoformat(prior["created_at"])).total_seconds()
    if not 0 <= age < _FADE_SECONDS:
        return None
    for tone, pattern in _FEELINGS.items():
        if pattern.match(words):
            strength = round(0.5 * (1 - age / _FADE_SECONDS), 3)
            if strength:
                return {"tone": tone, "strength": strength, "source_turn_id": source_id}
    return None
