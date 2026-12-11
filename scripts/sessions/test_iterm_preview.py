import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

source = Path(__file__).resolve().parents[2] / "apps/mac/Sources/FleetApp/Resources/iterm-preview.py"
spec = importlib.util.spec_from_file_location("preview", source)
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)


class PreviewTest(unittest.IsolatedAsyncioTestCase):
    def test_cells_keep_source_width_and_padding(self):
        line = MagicMock()
        line.string_at.side_effect = ["中", "", "A", "\x00", IndexError()]
        line.style_at.return_value = None
        row = preview.line_runs(line, ([], 1, 2))
        self.assertEqual(row, [dict(fg=1, bg=2, bold=False, cells=["中", "", "A", " "])])

    async def test_final_notification_survives_slow_draw_and_stop_unsubscribes(self):
        callback = None
        async def subscribe(conn, action, session):
            nonlocal callback
            callback = action
            return "handle"
        notices = types.SimpleNamespace(async_subscribe_to_screen_update_notification=subscribe,
                                        async_unsubscribe=AsyncMock())
        session = MagicMock()
        session.async_get_profile = AsyncMock()
        session.async_get_line_info = AsyncMock(return_value=types.SimpleNamespace(overflow=2))
        screen = MagicMock(number_of_lines=0)
        screen.windowed_coord_range.coordRange.start.y = 12
        screen.cursor_coord.y = 15
        session.async_get_screen_contents = AsyncMock(return_value=screen)
        frames = asyncio.Queue()
        sub = preview.Subscription(session, "A")
        with patch.dict(sys.modules, iterm2=types.SimpleNamespace(notifications=notices)), \
                patch.object(preview, "palette", return_value=([], 1, 2)), \
                patch.object(preview, "emit", side_effect=lambda _, **v: frames.put_nowait(v)):
            task = asyncio.create_task(sub.stream())
            try:
                first = await asyncio.wait_for(frames.get(), 1)
                self.assertEqual((first["top"], first["cursorY"]), (12, 3))
                for _ in range(4):
                    await callback(None, None)
                await asyncio.sleep(0)
                self.assertEqual(session.async_get_screen_contents.await_count, 1)
                sub.drawn.set()
                await asyncio.wait_for(frames.get(), 1)
                self.assertEqual(session.async_get_screen_contents.await_count, 2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            notices.async_unsubscribe.assert_awaited_once_with(session.connection, "handle")

    async def test_switch_before_subscription_reply_releases_old_handle(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def subscribe(*_args):
            entered.set()
            await release.wait()
            return "old-handle"
        notices = types.SimpleNamespace(async_subscribe_to_screen_update_notification=subscribe,
                                        async_unsubscribe=AsyncMock())
        session = MagicMock()
        session.async_get_screen_contents = AsyncMock()
        with patch.dict(sys.modules, iterm2=types.SimpleNamespace(notifications=notices)):
            task = asyncio.create_task(preview.Subscription(session, "old").stream())
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            notices.async_unsubscribe.assert_awaited_once_with(session.connection, "old-handle")
            session.async_get_screen_contents.assert_not_awaited()

    def test_resolve_session_matches_short_prefix_and_stripped_uuid_uniquely(self):
        import uuid
        u1 = str(uuid.UUID(int=(0xA1B2C3D4 << 96) + 1)).upper()
        u2 = str(uuid.UUID(int=(0xF9E8D7C6 << 96) + 2)).upper()
        s1 = types.SimpleNamespace(session_id="w0t1p0:" + u1)
        s2 = types.SimpleNamespace(session_id="w0t2p0:" + u2)
        app = types.SimpleNamespace(
            get_session_by_id=lambda wanted: s1 if wanted == s1.session_id else None,
            windows=[types.SimpleNamespace(tabs=[types.SimpleNamespace(sessions=[s1, s2])])],
        )
        self.assertIs(preview.resolve_session(app, s1.session_id), s1)
        self.assertIs(preview.resolve_session(app, u1.lower()), s1)
        self.assertIs(preview.resolve_session(app, u1[:8]), s1)
        self.assertIsNone(preview.resolve_session(app, u1[:4]))

        dup = types.SimpleNamespace(session_id="w1t0p0:" + str(uuid.UUID(int=(0xA1B2C3D4 << 96) + 99)).upper())
        app.windows[0].tabs[0].sessions.append(dup)
        self.assertIsNone(preview.resolve_session(app, u1[:8]))
