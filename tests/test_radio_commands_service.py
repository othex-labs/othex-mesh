from unittest.mock import AsyncMock, MagicMock

import pytest
from meshcore import EventType

from app import keystore
from app.routers.radio import RadioConfigUpdate, RadioSettings
from app.services.radio_commands import (
    KeystoreRefreshError,
    PathHashModeUnsupportedError,
    RadioCommandRejectedError,
    RadioNotConfirmedError,
    apply_radio_config_update,
    import_private_key_and_refresh_keystore,
)


def _radio_result(event_type=EventType.OK, payload=None):
    result = MagicMock()
    result.type = event_type
    result.payload = payload or {}
    return result


def _mock_meshcore_with_info():
    mc = MagicMock()
    mc.self_info = {
        "adv_lat": 10.0,
        "adv_lon": 20.0,
    }
    mc.commands = MagicMock()
    mc.commands.set_name = AsyncMock()
    mc.commands.set_coords = AsyncMock()
    mc.commands.set_tx_power = AsyncMock()
    mc.commands.set_radio = AsyncMock()
    mc.commands.set_path_hash_mode = AsyncMock(return_value=_radio_result())
    mc.commands.send_device_query = AsyncMock(
        return_value=_radio_result(payload={"path_hash_mode": 1})
    )
    mc.commands.set_advert_loc_policy = AsyncMock(return_value=_radio_result())
    mc.commands.set_multi_acks = AsyncMock(return_value=_radio_result())
    mc.commands.send_appstart = AsyncMock()
    mc.commands.import_private_key = AsyncMock(return_value=_radio_result())
    return mc


class TestTheLog:
    @pytest.mark.asyncio
    async def test_a_save_does_not_log_the_name_or_the_place(self, caplog):
        """The log goes into the support snapshot."""
        with caplog.at_level("DEBUG"):
            await apply_radio_config_update(
                _mock_meshcore_with_info(),
                RadioConfigUpdate(name="Hilltop", lat=12.3456, lon=65.4321),
                path_hash_mode_supported=True,
                set_path_hash_mode=MagicMock(),
                sync_radio_time_fn=AsyncMock(),
            )
        assert "Setting the radio's name" in caplog.text
        for told in ("Hilltop", "12.3456", "65.4321"):
            assert told not in caplog.text


class TestApplyRadioConfigUpdate:
    @pytest.mark.asyncio
    async def test_updates_requested_fields_and_refreshes_info(self):
        mc = _mock_meshcore_with_info()
        sync_radio_time_fn = AsyncMock()
        set_path_hash_mode = MagicMock()
        update = RadioConfigUpdate(
            name="NodeUpdated",
            lat=1.23,
            tx_power=17,
            radio=RadioSettings(freq=910.525, bw=62.5, sf=7, cr=5),
            path_hash_mode=1,
        )

        await apply_radio_config_update(
            mc,
            update,
            path_hash_mode_supported=True,
            set_path_hash_mode=set_path_hash_mode,
            sync_radio_time_fn=sync_radio_time_fn,
        )

        mc.commands.set_name.assert_awaited_once_with("NodeUpdated")
        mc.commands.set_coords.assert_awaited_once_with(lat=1.23, lon=20.0)
        mc.commands.set_tx_power.assert_awaited_once_with(val=17)
        mc.commands.set_radio.assert_awaited_once_with(freq=910.525, bw=62.5, sf=7, cr=5)
        mc.commands.set_path_hash_mode.assert_awaited_once_with(1)
        set_path_hash_mode.assert_called_once_with(1)
        sync_radio_time_fn.assert_awaited_once_with(mc)
        mc.commands.send_appstart.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_updates_advert_location_source(self):
        mc = _mock_meshcore_with_info()

        await apply_radio_config_update(
            mc,
            RadioConfigUpdate(advert_location_source="current"),
            path_hash_mode_supported=True,
            set_path_hash_mode=MagicMock(),
            sync_radio_time_fn=AsyncMock(),
        )

        mc.commands.set_advert_loc_policy.assert_awaited_once_with(1)
        mc.commands.send_appstart.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_updates_multi_acks_enabled(self):
        mc = _mock_meshcore_with_info()

        await apply_radio_config_update(
            mc,
            RadioConfigUpdate(multi_acks_enabled=True),
            path_hash_mode_supported=True,
            set_path_hash_mode=MagicMock(),
            sync_radio_time_fn=AsyncMock(),
        )

        mc.commands.set_multi_acks.assert_awaited_once_with(1)
        mc.commands.send_appstart.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_raises_when_radio_rejects_multi_acks(self):
        mc = _mock_meshcore_with_info()
        mc.commands.set_multi_acks = AsyncMock(
            return_value=_radio_result(EventType.ERROR, {"error": "nope"})
        )

        with pytest.raises(RadioCommandRejectedError):
            await apply_radio_config_update(
                mc,
                RadioConfigUpdate(multi_acks_enabled=False),
                path_hash_mode_supported=True,
                set_path_hash_mode=MagicMock(),
                sync_radio_time_fn=AsyncMock(),
            )

        mc.commands.send_appstart.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_raises_when_radio_rejects_advert_location_source(self):
        mc = _mock_meshcore_with_info()
        mc.commands.set_advert_loc_policy = AsyncMock(
            return_value=_radio_result(EventType.ERROR, {"error": "nope"})
        )

        with pytest.raises(RadioCommandRejectedError):
            await apply_radio_config_update(
                mc,
                RadioConfigUpdate(advert_location_source="off"),
                path_hash_mode_supported=True,
                set_path_hash_mode=MagicMock(),
                sync_radio_time_fn=AsyncMock(),
            )

        mc.commands.send_appstart.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rejects_unsupported_path_hash_mode(self):
        mc = _mock_meshcore_with_info()
        update = RadioConfigUpdate(name="Other", tx_power=5, path_hash_mode=1)

        with pytest.raises(PathHashModeUnsupportedError):
            await apply_radio_config_update(
                mc,
                update,
                path_hash_mode_supported=False,
                set_path_hash_mode=MagicMock(),
                sync_radio_time_fn=AsyncMock(),
            )

        mc.commands.set_path_hash_mode.assert_not_awaited()
        mc.commands.set_name.assert_not_awaited()  # and nothing of the rest is saved
        mc.commands.set_tx_power.assert_not_awaited()
        mc.commands.send_appstart.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_raises_when_radio_rejects_path_hash_mode(self):
        mc = _mock_meshcore_with_info()
        mc.commands.set_path_hash_mode = AsyncMock(
            return_value=_radio_result(EventType.ERROR, {"error": "nope"})
        )
        mc.commands.send_device_query.return_value = _radio_result(payload={"path_hash_mode": 0})
        update = RadioConfigUpdate(path_hash_mode=1)
        set_path_hash_mode = MagicMock()

        with pytest.raises(RadioCommandRejectedError):
            await apply_radio_config_update(
                mc,
                update,
                path_hash_mode_supported=True,
                set_path_hash_mode=set_path_hash_mode,
                sync_radio_time_fn=AsyncMock(),
            )

        set_path_hash_mode.assert_called_once_with(0)  # what the radio still uses
        mc.commands.send_appstart.assert_not_awaited()


def _takes_the_key(key: bytes):
    """A radio that says who it is with the key it was given."""
    from app.decoder import derive_public_key

    mc = _mock_meshcore_with_info()
    mc.self_info["public_key"] = "ab" * 32

    async def appstart():
        mc.self_info["public_key"] = derive_public_key(key).hex()
        return _radio_result(EventType.SELF_INFO, dict(mc.self_info))

    mc.commands.send_appstart = AsyncMock(side_effect=appstart)
    return mc


class TestImportPrivateKeyAndRefreshKeystore:
    @pytest.mark.asyncio
    async def test_rejects_radio_error(self):
        mc = _takes_the_key(b"\xaa" * 64)
        mc.commands.import_private_key = AsyncMock(
            return_value=_radio_result(EventType.ERROR, {"error_code": 5})
        )
        export_fn = AsyncMock(return_value=True)

        with pytest.raises(RadioCommandRejectedError):
            await import_private_key_and_refresh_keystore(
                mc,
                b"\xaa" * 64,
                export_and_store_private_key_fn=export_fn,
            )

        export_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_retries_keystore_refresh_once(self):
        mc = _takes_the_key(b"\xaa" * 64)
        export_fn = AsyncMock(side_effect=[False, True])

        await import_private_key_and_refresh_keystore(
            mc,
            b"\xaa" * 64,
            export_and_store_private_key_fn=export_fn,
        )

        mc.commands.import_private_key.assert_awaited_once_with(b"\xaa" * 64)
        assert export_fn.await_count == 2

    @pytest.mark.asyncio
    async def test_raises_when_keystore_refresh_fails_twice(self):
        mc = _takes_the_key(b"\xaa" * 64)
        export_fn = AsyncMock(return_value=False)

        with pytest.raises(KeystoreRefreshError):
            await import_private_key_and_refresh_keystore(
                mc,
                b"\xaa" * 64,
                export_and_store_private_key_fn=export_fn,
            )

        assert export_fn.await_count == 2


SEED_OLD, SEED_NEW = b"\x11" * 64, b"\x22" * 64


class TestWhoTheRadioIsAfterAKeyImport:
    """Othex: nothing that waits for "the same radio" may go on with the new identity."""

    @staticmethod
    def _radio(answer, *, takes, asked=True):
        """A radio with the old key; ``takes``: which key it has after the import."""
        from app.decoder import derive_public_key

        mc = _mock_meshcore_with_info()
        old = derive_public_key(SEED_OLD).hex()
        mc.self_info["public_key"] = old
        seen = {}

        async def import_key(_key):
            seen["during"] = mc.self_info.get("public_key"), keystore.get_private_key()
            if isinstance(answer, Exception):
                raise answer
            return answer

        async def appstart():
            if not asked:
                return _radio_result(EventType.ERROR, {"reason": "no_event_received"})
            mc.self_info["public_key"] = derive_public_key(takes).hex()
            return _radio_result(EventType.SELF_INFO, dict(mc.self_info))

        mc.commands.import_private_key = AsyncMock(side_effect=import_key)
        mc.commands.send_appstart = AsyncMock(side_effect=appstart)
        return mc, old, derive_public_key(SEED_NEW).hex(), seen

    @pytest.fixture(autouse=True)
    def _keys(self, monkeypatch):
        self.noted = AsyncMock()
        monkeypatch.setattr("app.othex.radios.manager.note_main_radio", self.noted)
        before = keystore.get_private_key()
        keystore.set_private_key(SEED_OLD)
        yield
        keystore.clear_keys()
        if before is not None:
            keystore.set_private_key(before)

    async def _run(self, mc):
        export = AsyncMock(return_value=True)
        await import_private_key_and_refresh_keystore(
            mc, SEED_NEW, export_and_store_private_key_fn=export
        )
        export.assert_awaited()

    async def test_the_new_identity_is_known_right_away(self):
        mc, old, new, seen = self._radio(_radio_result(EventType.OK), takes=SEED_NEW)
        await self._run(mc)
        assert seen["during"] == (None, None)
        assert mc.self_info["public_key"] == new != old
        self.noted.assert_awaited_once_with(mc)

    async def test_a_refusal_changes_nothing(self):
        mc, old, _new, _ = self._radio(
            _radio_result(EventType.ERROR, {"error_code": 5}), takes=SEED_OLD
        )
        with pytest.raises(RadioCommandRejectedError):
            await self._run(mc)
        assert mc.self_info["public_key"] == old
        assert keystore.get_private_key() == SEED_OLD
        self.noted.assert_not_awaited()

    @pytest.mark.parametrize(
        "answer",
        [
            _radio_result(EventType.ERROR, {"reason": "no_event_received"}),
            TimeoutError(),
        ],
    )
    @pytest.mark.parametrize("taken", [True, False])
    async def test_no_answer_asks_who_it_is(self, answer, taken):
        mc, old, new, _ = self._radio(answer, takes=SEED_NEW if taken else SEED_OLD)
        if taken:
            await self._run(mc)
            assert mc.self_info["public_key"] == new
            return
        with pytest.raises(RadioCommandRejectedError):
            await self._run(mc)
        assert mc.self_info["public_key"] == old
        assert keystore.get_private_key() == SEED_OLD

    async def test_a_radio_that_does_not_say_who_it_is_stays_unknown(self):
        mc, _old, _new, _ = self._radio(_radio_result(EventType.OK), takes=SEED_NEW, asked=False)
        with pytest.raises(RadioNotConfirmedError):
            await self._run(mc)
        assert "public_key" not in mc.self_info
        assert keystore.get_private_key() is None

    @pytest.mark.parametrize("answer", [_radio_result(EventType.OK), TimeoutError()])
    async def test_neither_key_is_not_a_success(self, answer):
        mc, old, new, _ = self._radio(answer, takes=b"\x33" * 64)
        with pytest.raises(RadioNotConfirmedError):
            await self._run(mc)
        assert mc.self_info["public_key"] not in (old, new)
        self.noted.assert_awaited_once_with(mc)  # it is another radio, and known as that
        assert keystore.get_private_key() is None

    async def test_an_ok_from_a_radio_that_kept_its_old_key_is_not_a_success(self):
        mc, old, _new, _ = self._radio(_radio_result(EventType.OK), takes=SEED_OLD)
        with pytest.raises(RadioNotConfirmedError, match="still uses its old one"):
            await self._run(mc)
        assert mc.self_info["public_key"] == old
        assert keystore.get_private_key() == SEED_OLD  # its messages stay readable
