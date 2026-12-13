from app.config import Settings


def test_default_simulation_sizing_profile_matches_current_trial_limits():
    settings = Settings(_env_file=None)

    assert settings.simulation_starting_balance_usdt == 5_000
    assert settings.max_position_notional_usdt == 800
    assert settings.max_open_positions == 5
    assert settings.max_same_direction_positions == 4
    assert settings.max_same_structure_positions == 5
