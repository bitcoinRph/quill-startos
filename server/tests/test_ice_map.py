from quill_server.config import Config


def test_ice_address_map_config():
    from quill_server.bot.settings import BotSettings

    assert BotSettings.resolve(Config.from_env({})).ice_address_map == ()
    config = Config.from_env({"QUILL_BOT_ICE_ADDRESS_MAP": "203.0.113.10=10.0.3.1"})
    assert BotSettings.resolve(config).ice_address_map == (("203.0.113.10", "10.0.3.1"),)


def test_ice_address_map_rejects_ambiguous_or_invalid_entries():
    import pytest
    from quill_server.bot.settings import _address_map

    assert _address_map(" 203.0.113.10 = 10.0.3.1 ") == (("203.0.113.10", "10.0.3.1"),)
    for value in (
        "0203.0.113.10=10.0.3.1",
        "203.0.113.10=010.0.3.1",
        "203.0.113.10=203.0.113.10",
        "203.0.113.10=10.0.3.1,203.0.113.10=10.0.3.2",
        "not-a-map",
    ):
        with pytest.raises(ValueError):
            _address_map(value)
