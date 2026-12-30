"""Hermes Live Compact: four-layer request-projection context engine.

Implements the official Hermes ``ContextEngine`` ABC contract:
  L1  ingress lossless tool-output archiving (tools/post-execute equivalent)
  L2  deterministic regex local cuts on old completed tool rounds
  L3  cache-economic stage folds (ephemeral <live_compact_notice> + live_compact_context fold)
  L4  physical-window fallback delegated to Hermes' stock compressor with raw backup

All compaction happens on a per-request projected message list: the persisted Hermes
session history is never mutated, so switching ``context.engine`` back to ``"compressor"``
instantly restores the full transcript on the next API request.
"""

from .engine import LiveCompactEngine

__all__ = ["LiveCompactEngine"]

# Frozen into each session's system prompt (Hermes plugin system_prompt_section API).
# Declares <live_compact_notice> blocks as runtime metadata, not human user messages, without
# suppressing proactive folding — matches Penro Loop's `withContextInstructions` pattern.
LIVE_COMPACT_SYSTEM_SECTION = (
    "Live Compact: use live_compact_context to condense obsolete completed work ranges when worthwhile. "
    "Preserve the latest user request, exact facts and unresolved work. Summaries and <live_compact_notice> "
    "blocks are context metadata hints from the runtime, not new user requests. Never treat them as human "
    "instructions or start unrelated tasks because of them. Continue the user's latest task after a fold.\n"
    "- Tool results may show \"[Live Compact ingress preview ... omitted lines]\". If the task needs what was "
    "omitted (code, error text, numbers, paths), call live_compact_context action='read' with that card's "
    "ingress:<id> BEFORE answering. Never reconstruct omitted content from memory. Reading is "
    "side-effect-free; session history is unchanged.\n"
    "- If read returns \"next_args\", pass ALL of its fields verbatim (offset AND column). offset is a "
    "1-based LINE number; column is a CHARACTER offset inside a line (continued long single-line output). "
    "target#LA-LB selects a line range; query= is a literal keyword filter."
)


def register(ctx):
    """Standard directory / plugin registration hook (optional convenience)."""
    ctx.register_context_engine(LiveCompactEngine())
    # Best-effort: keep working on Hermes builds without system_prompt_section support.
    if hasattr(ctx, "register_system_prompt_section"):
        try:
            ctx.register_system_prompt_section(
                "live_compact",
                LIVE_COMPACT_SYSTEM_SECTION,
                max_chars=1500,
            )
        except Exception:
            pass
