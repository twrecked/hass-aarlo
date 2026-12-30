"""Config flow: the user picks where Arlo sends a code and types it in.

`ArloLogin` is replaced by a scripted fake, so no Arlo network access.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pyaarlo import LoginStep

from homeassistant.exceptions import ConfigEntryAuthFailed

from custom_components.aarlo import async_login, config_flow
from custom_components.aarlo.config_flow import AarloFlowHandler

EMAIL = {"factorId": "fid-email", "factorType": "EMAIL", "factorNickname": "home@example.com"}
PHONE = {"factorId": "fid-sms", "factorType": "SMS", "factorNickname": "***-1234"}
PUSH = {"factorId": "fid-push", "factorType": "PUSH", "factorNickname": "Pixel 9"}

USER_INPUT = {
    "username": "user@example.com",
    "password": "synthetic-password",
    "tfa_type": "CODE",
    "add_aarlo_prefix": True,
}
CODE_ENTRY = {
    "username": "user@example.com",
    "password": "synthetic-password",
    "tfa_type": "none",
    "tfa": "none",
    "tfa_manual_code": True,
}


def make_login(start=LoginStep.NEEDS_FACTOR, choose=LoginStep.AWAITING_CODE,
               codes=(LoginStep.SUCCESS,), factors=(EMAIL, PHONE, PUSH), last_error=None):
    return SimpleNamespace(
        factors=list(factors),
        last_error=last_error,
        start=AsyncMock(return_value=start),
        choose_factor=AsyncMock(return_value=choose),
        submit_code=AsyncMock(side_effect=codes),
        close=AsyncMock(),
    )


def make_flow(source="user", entry_data=None):
    flow = AarloFlowHandler()
    flow.hass = SimpleNamespace(data={})
    flow.context = {"source": source}
    entry = SimpleNamespace(entry_id="e1", data=entry_data or {}, options={}) if entry_data else None
    flow._get_entry = MagicMock(return_value=entry)
    flow._async_current_entries = MagicMock(return_value=[])
    flow.async_update_reload_and_abort = MagicMock(return_value={"type": "abort"})
    return flow


@pytest.fixture(autouse=True)
def options():
    with (
        patch.object(config_flow, "BlendedCfg") as cfg,
        patch.object(config_flow.PyaarloCfg, "create_options", return_value={}),
    ):
        cfg.return_value.async_load_and_merge = AsyncMock()
        yield


def use(login):
    return patch.object(config_flow, "ArloLogin", return_value=login)


@pytest.mark.asyncio
async def test_setup_with_a_wrong_then_right_code():
    login = make_login(codes=(LoginStep.AWAITING_CODE, LoginStep.SUCCESS))
    flow = make_flow()
    with use(login):
        result = await flow.async_step_user(USER_INPUT)
        assert result["step_id"] == "choose_factor"
        # Push has no code to type in.
        selector = next(iter(result["data_schema"].schema.values()))
        assert [o["value"] for o in selector.config["options"]] == ["fid-email", "fid-sms"]
        login.choose_factor.assert_not_awaited()

        result = await flow.async_step_choose_factor({"factor_id": "fid-sms"})
        assert result["step_id"] == "enter_code"
        assert result["description_placeholders"] == {"factor": "***-1234 (SMS)"}

        result = await flow.async_step_enter_code({"code": "000000"})
        assert result["errors"] == {"base": "wrong_code"}
        result = await flow.async_step_enter_code({"code": " 123456 "})

    assert result["type"] == "create_entry"
    login.submit_code.assert_awaited_with("123456")
    assert result["title"] == "Aarlo for user@example.com"
    assert result["data"]["tfa"] == "none"
    assert result["data"]["tfa_manual_code"] is True
    login.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_trusted_browser_needs_no_code():
    login = make_login(start=LoginStep.SUCCESS)
    with use(login):
        result = await make_flow().async_step_user(USER_INPUT)
    assert result["type"] == "create_entry"
    login.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("last_error, error", [
    ("login failed: 401 - None", "invalid_auth"),
    ("login rate limited: retry in 300s", "rate_limited"),
    ("login failed: all connection attempts failed", "cannot_connect"),
    (None, "cannot_connect"),
])
async def test_failed_login_shows_the_form_again(last_error, error):
    login = make_login(start=LoginStep.FAILED, last_error=last_error)
    with use(login):
        result = await make_flow().async_step_user(USER_INPUT)
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    login.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_push_only_account_has_nowhere_to_send_a_code():
    with use(make_login(factors=(PUSH,))):
        result = await make_flow().async_step_user(USER_INPUT)
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "no_code_factors"}


@pytest.mark.asyncio
async def test_expired_code_goes_back_to_the_choice():
    with use(make_login(codes=(LoginStep.FAILED,))):
        flow = make_flow()
        await flow.async_step_user(USER_INPUT)
        await flow.async_step_choose_factor({"factor_id": "fid-email"})
        result = await flow.async_step_enter_code({"code": "123456"})
    assert result["step_id"] == "choose_factor"
    assert result["errors"] == {"base": "code_failed"}


@pytest.mark.asyncio
async def test_code_that_cannot_be_sent():
    with use(make_login(choose=LoginStep.FAILED)):
        flow = make_flow()
        await flow.async_step_user(USER_INPUT)
        result = await flow.async_step_choose_factor({"factor_id": "fid-email"})
    assert result["step_id"] == "choose_factor"
    assert result["errors"] == {"base": "send_code_failed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("script, code_sent", [
    ({"codes": (LoginStep.FAILED,), "last_error": "login failed: finish failed: 400 - Too many requests"}, True),
    ({"choose": LoginStep.FAILED,
      "last_error": "login failed: start failed: 400 - Too many unsuccessful push attempts"}, False),
])
async def test_rate_limit_ends_the_flow(script, code_sent):
    with use(make_login(**script)):
        flow = make_flow()
        await flow.async_step_user(USER_INPUT)
        result = await flow.async_step_choose_factor({"factor_id": "fid-email"})
        if code_sent:
            result = await flow.async_step_enter_code({"code": "123456"})
    assert result["type"] == "abort"
    assert result["reason"] == "rate_limited"


@pytest.mark.asyncio
async def test_reauth_keeps_the_password_when_left_empty():
    flow = make_flow("reauth", CODE_ENTRY)
    with use(make_login()):
        result = await flow.async_step_reauth(CODE_ENTRY)
        assert result["step_id"] == "reauth_code"
        await flow.async_step_reauth_code({})
        await flow.async_step_choose_factor({"factor_id": "fid-email"})
        await flow.async_step_enter_code({"code": "123456"})
    kwargs = flow.async_update_reload_and_abort.call_args.kwargs
    assert kwargs == {"data": CODE_ENTRY, "reason": "reauth_successful"}


@pytest.mark.asyncio
async def test_reconfigure_from_push_to_code():
    flow = make_flow("reconfigure", {"username": "u", "password": "p", "tfa_type": "push", "tfa": "push"})
    with use(make_login()):
        await flow.async_step_reconfigure(USER_INPUT)
        flow.async_update_reload_and_abort.assert_not_called()
        await flow.async_step_choose_factor({"factor_id": "fid-email"})
        await flow.async_step_enter_code({"code": "123456"})
    kwargs = flow.async_update_reload_and_abort.call_args.kwargs
    assert kwargs["reason"] == "reconfigure_successful"
    assert kwargs["data"]["tfa"] == "none"
    assert kwargs["data"]["tfa_manual_code"] is True


@pytest.mark.asyncio
async def test_reconfigure_from_code_to_push_drops_the_flag():
    flow = make_flow("reconfigure", CODE_ENTRY)
    await flow.async_step_reconfigure({**USER_INPUT, "tfa_type": "PUSH"})
    data = flow.async_update_reload_and_abort.call_args.kwargs["data"]
    assert data["tfa"] == "push"
    assert "tfa_manual_code" not in data


@pytest.mark.asyncio
async def test_expired_trust_asks_for_a_code_without_retrying():
    arlo = SimpleNamespace(
        is_connected=False,
        last_error="login failed: 2fa: no none factor, this account has: SMS",
        retry_after=0,
        stop=AsyncMock(),
    )
    with (
        patch("pyaarlo.PyArlo.create", AsyncMock(return_value=arlo)) as create,
        patch("custom_components.aarlo.PyaarloCfg.create_options", return_value={}),
        pytest.raises(ConfigEntryAuthFailed),
    ):
        await async_login(SimpleNamespace(), {"tfa_manual_code": True})
    create.assert_awaited_once()
    arlo.stop.assert_awaited_once()
