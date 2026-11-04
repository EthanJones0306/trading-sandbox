"""Live paper trading: agents trade each new closed Binance bar with the backtest engine.

A session is a config file (data/live/<name>.json). The runner replays every bar since the
session went live, then appends bars as they close and writes results/live-<name>.json.
"""
from .config import LiveConfig, bar_open, list_names, load_config, new_config, save_config, validate_name
from .runner import run_forever
from .session import LiveSession, check_agents

__all__ = [
    "LiveConfig", "LiveSession", "bar_open", "check_agents", "list_names", "load_config", "new_config",
    "run_forever", "save_config", "validate_name",
]
