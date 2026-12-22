"""Lifecycle regressions using synthetic data and no Arlo network access."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.aarlo import async_unload_entry
from custom_components.aarlo.config_flow import AarloFlowHandler
from custom_components.aarlo.const import (
    COMPONENT_CONFIG,
    COMPONENT_DATA,
    COMPONENT_SERVICES,
)


def make_hass(data, unload_ok=True):
    return SimpleNamespace(
        data=data,
        config_entries=SimpleNamespace(
            async_unload_platforms=AsyncMock(return_value=unload_ok)
        ),
        async_add_executor_job=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_unload_stops_client_before_removing_data():
    client = MagicMock()
    data = {COMPONENT_DATA: client, COMPONENT_CONFIG: {}, COMPONENT_SERVICES: {}}
    hass = make_hass(data)

    async def do_stop(logout=True):
        assert data[COMPONENT_DATA] is client

    client.stop = AsyncMock(side_effect=do_stop)
    assert await async_unload_entry(hass, SimpleNamespace(title="Test"))
    client.stop.assert_awaited_once_with(logout=True)
    assert data == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [[], [COMPONENT_CONFIG], [COMPONENT_SERVICES],
                                    [COMPONENT_CONFIG, COMPONENT_SERVICES]])
async def test_unload_without_client_cleans_remaining_runtime_data(remaining):
    data = {key: {} for key in remaining}
    data["unrelated"] = "preserve"
    hass = make_hass(data)

    assert await async_unload_entry(hass, SimpleNamespace(title="Test"))
    assert data == {"unrelated": "preserve"}
    hass.async_add_executor_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_unload_with_client_and_missing_metadata():
    client = MagicMock()
    client.stop = AsyncMock()
    hass = make_hass({COMPONENT_DATA: client})
    assert await async_unload_entry(hass, SimpleNamespace(title="Test"))
    client.stop.assert_awaited_once_with(logout=True)
    assert hass.data == {}


@pytest.mark.asyncio
async def test_failed_platform_unload_preserves_runtime():
    client = MagicMock()
    client.stop = AsyncMock()
    data = {COMPONENT_DATA: client, COMPONENT_CONFIG: {}, COMPONENT_SERVICES: {}}
    hass = make_hass(data, unload_ok=False)
    original = data.copy()

    assert not await async_unload_entry(hass, SimpleNamespace(title="Test"))
    assert data == original
    client.stop.assert_not_awaited()


@pytest.mark.asyncio
async def test_stop_error_is_not_hidden_and_preserves_runtime():
    client = MagicMock()
    client.stop = AsyncMock(side_effect=RuntimeError("stop failed"))
    data = {COMPONENT_DATA: client, COMPONENT_CONFIG: {}, COMPONENT_SERVICES: {}}
    hass = make_hass(data)
    original = data.copy()

    with pytest.raises(RuntimeError, match="stop failed"):
        await async_unload_entry(hass, SimpleNamespace(title="Test"))
    assert data == original


@pytest.mark.asyncio
async def test_repeated_unload_stops_client_only_once():
    client = MagicMock()
    client.stop = AsyncMock()
    hass = make_hass({COMPONENT_DATA: client, COMPONENT_CONFIG: {}, COMPONENT_SERVICES: {}})
    entry = SimpleNamespace(title="Test")
    assert await async_unload_entry(hass, entry)
    assert await async_unload_entry(hass, entry)
    client.stop.assert_awaited_once_with(logout=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["user", "import"])
@pytest.mark.parametrize("state", ["setup_error", "setup_retry", "not_loaded", "failed_unload"])
async def test_existing_entry_blocks_duplicate_even_without_runtime(step, state):
    flow = AarloFlowHandler()
    flow.hass = SimpleNamespace(data={})
    existing = SimpleNamespace(state=state)
    user_input = {
        "username": "test@example.invalid",
        "password": "synthetic-test-password",
        "tfa_type": "NONE",
        "add_aarlo_prefix": True,
    }
    with (
        patch.object(flow, "_async_current_entries", return_value=[existing]),
        patch("custom_components.aarlo.config_flow.UpgradeCfg.create_file_config",
              new_callable=AsyncMock) as write_config,
        patch("custom_components.aarlo.config_flow.UpgradeCfg.create_flow_data",
              return_value={"username": "test@example.invalid"}),
        patch("custom_components.aarlo.config_flow.UpgradeCfg.create_flow_options",
              return_value={}),
    ):
        result = await getattr(flow, f"async_step_{step}")(user_input)
    assert result["type"] == "abort"
    assert result["reason"] == "single_instance_allowed"
    write_config.assert_not_awaited()


@pytest.mark.asyncio
async def test_first_user_flow_still_shows_form():
    flow = AarloFlowHandler()
    flow.hass = SimpleNamespace(data={})
    with patch.object(flow, "_async_current_entries", return_value=[]):
        result = await flow.async_step_user()
    assert result["type"] == "form"
    assert result["step_id"] == "user"


@pytest.mark.asyncio
async def test_first_import_still_creates_entry():
    flow = AarloFlowHandler()
    flow.hass = SimpleNamespace(data={})
    with (
        patch.object(flow, "_async_current_entries", return_value=[]),
        patch("custom_components.aarlo.config_flow.UpgradeCfg.create_file_config",
              new_callable=AsyncMock) as write_config,
        patch("custom_components.aarlo.config_flow.UpgradeCfg.create_flow_data",
              return_value={"username": "test@example.invalid"}),
        patch("custom_components.aarlo.config_flow.UpgradeCfg.create_flow_options",
              return_value={}),
    ):
        result = await flow.async_step_import({})
    assert result["type"] == "create_entry"
    write_config.assert_awaited_once()


@pytest.mark.asyncio
async def test_reauth_step_shows_form():
    flow = AarloFlowHandler()
    flow.hass = SimpleNamespace(data={})
    entry = SimpleNamespace(
        entry_id="test_entry_1",
        data={"username": "user@example.com", "password": "old_password", "tfa": "push"},
    )
    flow.context = {"entry_id": "test_entry_1"}
    with patch.object(flow, "_get_entry", return_value=entry):
        result = await flow.async_step_reauth({})
    assert result["type"] == "form"
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == "user@example.com"


@pytest.mark.asyncio
async def test_reauth_confirm_updates_entry_and_aborts():
    flow = AarloFlowHandler()
    entry = SimpleNamespace(
        entry_id="test_entry_1",
        data={"username": "user@example.com", "password": "old_password"},
    )
    flow.hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_update_entry=MagicMock(),
            async_reload=AsyncMock(),
        ),
    )
    with (
        patch.object(flow, "_get_entry", return_value=entry),
        patch.object(flow, "async_update_reload_and_abort", return_value={"type": "abort", "reason": "reauth_successful"}) as mock_abort,
    ):
        result = await flow.async_step_reauth_confirm({"password": "new_password"})

    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    mock_abort.assert_called_once_with(
        entry,
        data={"username": "user@example.com", "password": "new_password"},
        reason="reauth_successful",
    )


@pytest.mark.asyncio
async def test_reconfigure_step_shows_form_with_existing_values():
    flow = AarloFlowHandler()
    flow.hass = SimpleNamespace(data={})
    entry = SimpleNamespace(
        entry_id="test_entry_1",
        data={"username": "user@example.com", "password": "old_password", "tfa": "push"},
    )
    with patch.object(flow, "_get_entry", return_value=entry):
        result = await flow.async_step_reconfigure()
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    assert result["description_placeholders"]["username"] == "user@example.com"


@pytest.mark.asyncio
async def test_reconfigure_step_updates_credentials_and_aborts():
    flow = AarloFlowHandler()
    entry = SimpleNamespace(
        entry_id="test_entry_1",
        data={"username": "old@example.com", "password": "old_password", "tfa": "push"},
    )
    flow.hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_update_entry=MagicMock(),
            async_reload=AsyncMock(),
        ),
    )
    reconfig_input = {
        "username": "new@example.com",
        "password": "new_password",
        "tfa_type": "PUSH",
        "add_aarlo_prefix": True,
    }
    with (
        patch.object(flow, "_get_entry", return_value=entry),
        patch.object(flow, "async_update_reload_and_abort", return_value={"type": "abort", "reason": "reconfigure_successful"}) as mock_abort,
    ):
        result = await flow.async_step_reconfigure(reconfig_input)

    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    mock_abort.assert_called_once()
    saved_data = mock_abort.call_args[1]["data"]
    assert saved_data["username"] == "new@example.com"
    assert saved_data["password"] == "new_password"
    assert saved_data["tfa"] == "push"


@pytest.mark.asyncio
async def test_rate_limit_hands_retry_to_home_assistant():
    from custom_components.aarlo import async_login
    from homeassistant.exceptions import ConfigEntryNotReady

    client = MagicMock(is_connected=False, retry_after=300, stop=AsyncMock())
    with (
        patch("pyaarlo.PyArlo.create", AsyncMock(return_value=client)) as create,
        patch("asyncio.sleep", AsyncMock()) as sleep,
        pytest.raises(ConfigEntryNotReady, match="300s"),
    ):
        await async_login(MagicMock(), {"username": "user@example.com", "password": "test"})
    create.assert_awaited_once()
    client.stop.assert_awaited_once()
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_async_login_bad_credentials_raises_auth_failed():
    from custom_components.aarlo import async_login
    from homeassistant.exceptions import ConfigEntryAuthFailed

    mock_hass = MagicMock()
    mock_client = MagicMock()
    mock_client.is_connected = False
    mock_client.last_error = "login failed: 401 - {'meta': {'code': 400, 'error': 9015, 'message': 'Password not correct'}}"
    mock_client.stop = AsyncMock()

    with (
        patch("pyaarlo.PyArlo.create", AsyncMock(return_value=mock_client)),
        patch("homeassistant.components.persistent_notification.async_create"),
    ):
        with pytest.raises(ConfigEntryAuthFailed) as exc_info:
            await async_login(mock_hass, {"username": "user@example.com", "password": "bad_password"})

        assert "Password not correct" in str(exc_info.value) or "9015" in str(exc_info.value)
    mock_client.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_async_remove_config_entry_device():
    from custom_components.aarlo import async_remove_config_entry_device
    from custom_components.aarlo.const import COMPONENT_DATA, COMPONENT_DOMAIN

    mock_client = MagicMock()
    mock_client.lookup_device_by_id = lambda dev_id: "camera_obj" if dev_id == "ACTIVE_CAM" else None
    hass = SimpleNamespace(data={COMPONENT_DATA: mock_client})

    # 1. Device entry that is still active on account (deletion should be blocked)
    active_entry = MagicMock()
    active_entry.identifiers = {(COMPONENT_DOMAIN, "ACTIVE_CAM")}
    can_remove_active = await async_remove_config_entry_device(hass, MagicMock(), active_entry)
    assert can_remove_active is False

    # 2. Device entry that is no longer on account (e.g. "parking" - deletion should be allowed)
    orphaned_entry = MagicMock()
    orphaned_entry.identifiers = {(COMPONENT_DOMAIN, "ORPHANED_CAM")}
    orphaned_entry.name = "parking"
    orphaned_entry.id = "dev_123"
    can_remove_orphaned = await async_remove_config_entry_device(hass, MagicMock(), orphaned_entry)
    assert can_remove_orphaned is True


@pytest.mark.asyncio
async def test_async_remove_entry(tmp_path):
    import asyncio
    import os
    from custom_components.aarlo import async_remove_entry

    storage_dir = tmp_path / ".aarlo"
    storage_dir.mkdir(parents=True, exist_ok=True)
    session_file = storage_dir / "user_test_com.session"
    session_file.write_text("dummy_session")
    cookies_file = storage_dir / "user_test_com.cookies"
    cookies_file.write_text("dummy_cookies")

    hass = SimpleNamespace(
        config=SimpleNamespace(path=lambda p: str(tmp_path / p)),
        async_add_executor_job=lambda func: asyncio.to_thread(func),
    )
    entry = MagicMock()
    entry.data = {"username": "user@test.com"}

    await async_remove_entry(hass, entry)

    assert not session_file.exists()
    assert not cookies_file.exists()


@pytest.mark.asyncio
async def test_setup_entry_restricted_access_issue_and_warning():
    from custom_components.aarlo import async_setup_entry
    from unittest.mock import MagicMock, AsyncMock, patch

    mock_dev_restricted = MagicMock()
    mock_dev_restricted.name = "Front Light"
    mock_dev_restricted.device_id = "LIGHT-01"
    mock_dev_restricted.is_shared = True
    mock_dev_restricted.has_access_rights = False
    mock_dev_restricted.user_role = "GUEST"

    mock_dev_ok = MagicMock()
    mock_dev_ok.name = "Back Camera"
    mock_dev_ok.device_id = "CAM-01"
    mock_dev_ok.is_shared = False
    mock_dev_ok.has_access_rights = True
    mock_dev_ok.user_role = "ADMIN"

    mock_arlo = MagicMock()
    mock_arlo.is_connected = True
    mock_arlo.name = "ARLO"
    mock_arlo.device_id = "ARLO"
    mock_arlo.model_id = "ARLO CONTROLLER"
    mock_arlo.devices = []
    mock_arlo.all_devices = [mock_dev_restricted, mock_dev_ok]
    mock_arlo.cameras = []
    mock_arlo.base_stations = []

    hass = MagicMock()
    hass.data = {}
    hass.async_add_executor_job = AsyncMock(return_value="{}")
    entry = MagicMock()
    entry.data = {"username": "test@example.com"}
    entry.options = {}
    entry.entry_id = "test_entry_id"

    with patch("custom_components.aarlo.async_login", return_value=mock_arlo):
        with patch("custom_components.aarlo._async_get_or_create_momentary_device_in_registry", new_callable=AsyncMock):
            with patch.object(hass.config_entries, "async_forward_entry_setups", new_callable=AsyncMock):
                with patch("homeassistant.helpers.issue_registry.async_create_issue") as mock_create_issue:
                    with patch("homeassistant.helpers.issue_registry.async_delete_issue") as mock_delete_issue:
                        result = await async_setup_entry(hass, entry)
                        assert result is True

                        mock_create_issue.assert_called_once()
                        call_args = mock_create_issue.call_args[0]
                        assert call_args[2] == "restricted_access_LIGHT-01"

                        mock_delete_issue.assert_called_once()
                        del_args = mock_delete_issue.call_args[0]
                        assert del_args[2] == "restricted_access_CAM-01"
