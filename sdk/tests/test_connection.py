# SPDX-License-Identifier: Apache-2.0
"""Communication checks without an ESP32 or motors attached."""
import struct
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from aero_open_sdk.aero_hand import AeroHand, GET_POS, PING
from aero_open_sdk.gui import App


def frame(opcode, payload=b""):
    return bytes((opcode, 0)) + payload.ljust(14, b"\x00")


class FakeSerial:
    def __init__(self, replies):
        self.replies = replies
        self.pending = []
        self.writes = []

    def reset_input_buffer(self):
        self.pending.clear()

    def write(self, data):
        self.writes.append(data)
        self.pending.extend(self.replies.get(data[0], []))

    def flush(self):
        pass

    def read(self, size):
        if not self.pending:
            time.sleep(0.001)
            return b""
        chunk = self.pending.pop(0)
        if len(chunk) > size:
            self.pending.insert(0, chunk[size:])
        return chunk[:size]


class CheckCommunicationTests(unittest.TestCase):
    def make_hand(self, replies):
        # Bypass construction to exercise the real protocol with a fake port.
        hand = AeroHand.__new__(AeroHand)
        hand.ser = FakeSerial(replies)
        hand._serial_lock = threading.RLock()
        return hand

    def test_ping_ack(self):
        hand = self.make_hand({PING: [frame(PING, b"AERO")]})
        self.assertEqual(hand.verify_communication(), "PING")
        self.assertEqual(hand.ser.writes, [frame(PING)])

    def test_split_ack_after_boot_output(self):
        ack = frame(PING, b"AERO")
        hand = self.make_hand({PING: [b"[BOOT] firmware ready\r\n" + ack[:5],
                                      ack[5:9], ack[9:]]})
        self.assertEqual(hand.verify_communication(), "PING")
        self.assertEqual(hand.ser.writes, [frame(PING)])

    def test_legacy_firmware(self):
        pos = frame(GET_POS, struct.pack("<7H", *range(7)))
        hand = self.make_hand({GET_POS: [pos[:7], pos[7:]]})
        self.assertEqual(hand.verify_communication(0.02), "GET_POS")
        self.assertEqual(hand.ser.writes, [frame(PING), frame(GET_POS)])

    def test_ping_echo_is_not_ack(self):
        hand = self.make_hand({PING: [frame(PING)]})
        with self.assertRaisesRegex(TimeoutError, "no Aero Hand firmware response"):
            hand.verify_communication(0.02)

    def test_wrong_filler_and_truncated_reply_are_not_ack(self):
        ack = frame(PING, b"AERO")
        hand = self.make_hand({
            PING: [bytes((PING, 1)) + ack[2:], ack[:11]],
            GET_POS: [frame(GET_POS, b"\x01")[:9]],
        })
        with self.assertRaises(TimeoutError):
            hand.verify_communication(0.02)

    def test_silent_port_times_out(self):
        hand = self.make_hand({})
        with self.assertRaises(TimeoutError):
            hand.verify_communication(0.02)
        self.assertEqual(hand.ser.writes, [frame(PING), frame(GET_POS)])

    def test_invalid_timeout(self):
        hand = self.make_hand({})
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                hand.verify_communication(timeout)
        self.assertEqual(hand.ser.writes, [])


class GuiConnectionTests(unittest.TestCase):
    def make_app(self):
        # Exercise the actual connect/disconnect handlers without a Tk display.
        app = SimpleNamespace(
            hand=None, tx_thread=None, stop_event=threading.Event(),
            control_paused=False, port_var=Mock(), rate_spin=Mock(),
            baud_var=Mock(), set_status=Mock(), log=Mock(), _tx_loop=Mock(),
        )
        app.port_var.get.return_value = "test-port"
        app.rate_spin.get.return_value = "50"
        app.baud_var.get.return_value = 921600
        for button in ("connect", "disc", "zero", "homing", "setid", "trim",
                       "set_speed", "set_torque", "get_pos", "get_vel", "get_cur",
                       "get_temp", "get_all", "calibrate_mid"):
            setattr(app, f"btn_{button}", Mock())
        app._shutdown_serial = lambda: App._shutdown_serial(app)
        return app

    @patch("aero_open_sdk.gui.messagebox.showerror")
    @patch("aero_open_sdk.gui.threading.Thread")
    @patch("aero_open_sdk.gui.AeroHand")
    def test_verified_connection_starts_streaming(self, constructor, thread, error):
        app = self.make_app()
        hand = constructor.return_value

        def verify():
            thread.assert_not_called()
            app.btn_homing.configure.assert_not_called()
            return "PING"

        hand.verify_communication.side_effect = verify
        self.assertTrue(App.on_connect(app))
        hand.verify_communication.assert_called_once_with()
        thread.return_value.start.assert_called_once_with()
        self.assertIn("PING", app.set_status.call_args.args[0])
        error.assert_not_called()

    @patch("aero_open_sdk.gui.messagebox.showerror")
    @patch("aero_open_sdk.gui.threading.Thread")
    @patch("aero_open_sdk.gui.AeroHand")
    def test_unresponsive_port_is_closed_without_streaming(self, constructor, thread, error):
        app = self.make_app()
        hand = constructor.return_value
        hand.verify_communication.side_effect = TimeoutError("no response")
        self.assertFalse(App.on_connect(app))
        thread.assert_not_called()
        hand.close.assert_called_once_with()
        self.assertIsNone(app.hand)
        self.assertEqual(app.btn_homing.configure.call_args.kwargs["state"], "disabled")
        error.assert_called_once()

    @patch("aero_open_sdk.gui.messagebox.showerror")
    @patch("aero_open_sdk.gui.threading.Thread")
    @patch("aero_open_sdk.gui.AeroHand")
    def test_automatic_reconnect_failure_does_not_open_modal(self, constructor, thread, error):
        app = self.make_app()
        constructor.return_value.verify_communication.side_effect = TimeoutError("no response")
        self.assertFalse(App.on_connect(app, show_error=False))
        thread.assert_not_called()
        constructor.return_value.close.assert_called_once_with()
        error.assert_not_called()


if __name__ == "__main__":
    unittest.main()
