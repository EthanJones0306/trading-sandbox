import pytest

from sandbox.agents import REGISTRY, BuyAndHold, MeanReversion, RandomAgent, SMACrossover, make_agent


def test_registry_builds_every_agent_with_defaults():
    assert set(REGISTRY) == {
        "buy_and_hold", "random", "sma_crossover", "mean_reversion", "dual_momentum", "inverse_vol",
        "sma_trend", "rsi_reversion", "bollinger_reversion", "macd_trend", "risk_parity", "vol_target_trend",
        "btc_regime", "alt_season", "xs_momentum", "breakout", "levered_trend", "pairs", "hedged_momentum", "basis_trade", "news_trader", "leveraged_hold",
    }
    for key, factory in REGISTRY.items():
        assert make_agent(key).name == factory().name == factory.__name__


@pytest.mark.parametrize(
    "spec, cls",
    [
        ("buy_and_hold", BuyAndHold),
        ("random", RandomAgent),
        ("sma_crossover", SMACrossover),
        ("mean_reversion", MeanReversion),
    ],
)
def test_plain_key_gives_default_agent(spec, cls):
    agent = make_agent(spec)
    assert type(agent) is cls
    assert agent.name == cls.__name__


def test_params_are_parsed_and_named():
    agent = make_agent("sma_crossover:fast=10,slow=30")
    assert (agent.fast, agent.slow) == (10, 30)
    assert isinstance(agent.fast, int)
    assert agent.name == "SMACrossover(fast=10,slow=30)"


def test_name_uses_signature_order_and_tolerates_spaces():
    agent = make_agent(" sma_crossover : slow = 30 , fast = 10 ")
    assert agent.name == "SMACrossover(fast=10,slow=30)"


def test_float_params():
    agent = make_agent("mean_reversion:entry_z=-1.5,window=30")
    assert (agent.window, agent.entry_z, agent.exit_z) == (30, -1.5, 0.0)
    assert agent.name == "MeanReversion(window=30,entry_z=-1.5)"
    random_agent = make_agent("random:seed=4,trade_prob=0.2")
    assert (random_agent.seed, random_agent.trade_prob) == (4, 0.2)
    assert random_agent.name == "RandomAgent(seed=4,trade_prob=0.2)"


def test_variants_are_distinguishable():
    assert make_agent("sma_crossover:fast=5,slow=20").name != make_agent("sma_crossover").name


def test_unknown_key_lists_valid_keys():
    with pytest.raises(ValueError) as error:
        make_agent("momentum")
    for key in REGISTRY:
        assert key in str(error.value)


def test_unknown_param_lists_valid_params_and_keys():
    with pytest.raises(ValueError) as error:
        make_agent("sma_crossover:fats=10")
    message = str(error.value)
    assert "fast" in message and "slow" in message and "buy_and_hold" in message


@pytest.mark.parametrize(
    "spec",
    [
        "sma_crossover:fast",  # no value
        "sma_crossover:=10",  # no name
        "sma_crossover:fast=",  # empty value
        "sma_crossover:fast=ten",  # not a number
        "sma_crossover:fast=10,fast=12",  # repeated
        "sma_crossover:name=x",  # name is not a parameter
        "buy_and_hold:fast=10",  # takes no parameters
        "mean_reversion:entry_z=nan",  # not finite
        "sma_crossover:fast=10.5",  # float for an int window
        "sma_crossover:fast=30,slow=10",  # agent's own validation
    ],
)
def test_bad_specs_raise_value_error(spec):
    with pytest.raises(ValueError):
        make_agent(spec)
