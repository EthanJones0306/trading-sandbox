"""Claude's paper accounts trade Claude's journal, and the free model's accounts never do."""
import re
from pathlib import Path

from sandbox.names import run_title

COMPOSE = (Path(__file__).parent.parent / "docker-compose.yml").read_text()


def service(name: str) -> str:
    """The text of one service in docker-compose.yml, without its comments."""
    block = re.search(rf"^  {name}:\n((?:    .*\n|\n)+)", COMPOSE, re.M).group(1)
    return re.sub(r"(?m)(^|\s)#.*", "", block)


def test_each_model_has_its_own_journal_sessions_and_prices():
    claude, free = service("live-claude"), service("live")
    assert "SANDBOX_RESEARCH_JOURNAL: /app/data/research/shadow-journal.jsonl" in claude
    assert "/app/data/live-claude" in claude and "/app/data/market-claude.db" in claude
    assert "SANDBOX_RESEARCH_JOURNAL" not in free
    assert "claude" not in free
    # The journal Claude's accounts read is the one the research service writes.
    assert '"--shadow-journal", "/app/data/research/shadow-journal.jsonl"' in service("research")


def test_claudes_accounts_never_get_an_llm_key():
    assert ".env" not in service("live-claude") and "ANTHROPIC" not in service("live-claude")


def test_the_dashboard_tells_the_two_models_apart():
    for claude, free in (("live-claude-crypto", "live-news"), ("live-claude-stocks", "live-stocks")):
        assert "Claude" in " ".join(run_title(claude))
        assert "free AI model" in run_title(free)[1]
