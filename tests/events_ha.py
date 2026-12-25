"""Run under Python 3.14. Isolate HA scheduling and the recorder for transport tests."""

import unittest
from unittest.mock import AsyncMock, Mock, MagicMock, patch
from types import SimpleNamespace
import importlib.util, sys
from pathlib import Path

p = Path(__file__).resolve().parents[1] / "custom_components/reolink/host.py"
spec = importlib.util.spec_from_file_location("fixture.host", p)
mod = importlib.util.module_from_spec(spec)
stub = {
    name: MagicMock()
    for name in (
        "aiohttp aiohttp.web reolink_aio.api reolink_aio.baichuan reolink_aio.const reolink_aio.enums reolink_aio.exceptions "
        "homeassistant.components homeassistant.const homeassistant.core homeassistant.helpers homeassistant.helpers.aiohttp_client "
        "homeassistant.helpers.device_registry homeassistant.helpers.dispatcher homeassistant.helpers.event homeassistant.helpers.network "
        "homeassistant.helpers.storage homeassistant.util.ssl fixture.clip fixture.const fixture.exceptions fixture.hls fixture.util"
    ).split()
}
stub["homeassistant.core"].callback = lambda f: f
stub["reolink_aio.exceptions"].ReolinkError = RuntimeError
stub["fixture.exceptions"].ReolinkWebhookException = ValueError
with patch.dict(sys.modules, stub):
    spec.loader.exec_module(mod)


class Events(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.h = h = mod.ReolinkHost.__new__(mod.ReolinkHost)
        h._hass = SimpleNamespace(is_stopping=False)
        h._api = Mock(
            is_nvr=True,
            model="RLN8-410-E",
            hardware_version="H3MB16",
            sw_version="v2.0.0.269_20042901",
            session_active=True,
        )
        h._api.baichuan.events_active = False
        h._api.baichuan.privacy_mode.return_value = False
        h._api.get_motion_state_all_ch = AsyncMock()
        h._api.subscribe = AsyncMock()
        h._api.unsubscribe = AsyncMock()
        h._skip_pullpoint = mod._exclude_pullpoint(h._api)
        h._webhook_reachable = h._long_poll_received = h._poll_stopped = False
        h._poll_job = Mock()
        h._signal_write_ha_state = Mock()
        h._long_poll_task = None
        mod.async_call_later = Mock()

    def test_scope(self):
        self.assertTrue(self.h.pullpoint_excluded)
        for key, val in [
            ("model", "other"),
            ("hardware_version", "other"),
            ("is_nvr", False),
            ("sw_version", "v2.0.0.270"),
        ]:
            with patch.object(self.h._api, key, val):
                self.assertFalse(mod._exclude_pullpoint(self.h._api))

    async def test_no_pullpoint(self):
        await self.h._async_check_onvif()
        await self.h._async_start_long_polling(initial=True)
        self.h._api.subscribe.assert_not_awaited()
        self.assertFalse(self.h.pullpoint_active)
        mod.async_call_later.assert_not_called()

    async def test_push_loss_and_recovery(self):
        h = self.h
        for active in (True, False, True):
            h._api.baichuan.events_active = active
            await h._async_poll_all_motion()
        h._api.get_motion_state_all_ch.assert_awaited_once()
        h._signal_write_ha_state.assert_called_once()
        self.assertEqual(mod.async_call_later.call_count, 3)
        mod.async_call_later.assert_called_with(h._hass, 5, h._poll_job)

    async def test_expired_webhook(self):
        h = self.h
        h._webhook_reachable = True
        h._api.subscribed.return_value = True
        await h._async_poll_all_motion()
        h._api.get_motion_state_all_ch.assert_not_awaited()
        h._api.subscribed.return_value = False
        await h._async_poll_all_motion()
        h._api.get_motion_state_all_ch.assert_awaited_once()

    async def test_unload_and_privacy(self):
        h = self.h
        h._api.baichuan.privacy_mode.return_value = True
        await h._async_poll_all_motion()
        h._poll_stopped = True
        await h._async_poll_all_motion()
        h._api.get_motion_state_all_ch.assert_not_awaited()
        mod.async_call_later.assert_called_once()

    async def test_push_rejected(self):
        h = self.h
        h._onvif_push_supported = True
        h._onvif_long_poll_supported = False
        h.subscribe = AsyncMock(side_effect=RuntimeError)
        h.unregister_webhook = Mock()
        h._async_start_long_polling = AsyncMock()
        await h._async_check_tcp_push()
        h._async_start_long_polling.assert_not_awaited()
        self.assertFalse(h._onvif_push_supported)
        await h._async_poll_all_motion()
        h._api.get_motion_state_all_ch.assert_awaited_once()

    async def test_other_device_fallback(self):
        h = self.h
        h._skip_pullpoint = False
        h._api.supported.return_value = False
        h._async_start_long_polling = AsyncMock()
        await h._async_check_onvif()
        h._async_start_long_polling.assert_awaited_once()
        h._api.baichuan.events_active = True
        mod.async_call_later.reset_mock()
        await h._async_poll_all_motion()
        mod.async_call_later.assert_not_called()


if __name__ == "__main__":
    unittest.main()
