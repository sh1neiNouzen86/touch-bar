#!/usr/bin/env python3
"""Touch input has to work on Apple silicon as well as on T2 Macs."""
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

TOOL = os.path.join(os.path.dirname(os.path.dirname(__file__)), "src", "omarchy-touchbar")
loader = importlib.machinery.SourceFileLoader("touchbar_digitizer", TOOL)
spec = importlib.util.spec_from_loader("touchbar_digitizer", loader)
tb = importlib.util.module_from_spec(spec)
loader.exec_module(tb)

# /proc/bus/input/devices of a MacBookPro17,1 running Asahi Linux.
APPLE_SILICON = '''I: Bus=0000 Vendor=0000 Product=0000 Version=0000
N: Name="Apple DisplayPort HDMI/DP"
P: Phys=ALSA
H: Handlers=event0

I: Bus=001c Vendor=05ac Product=0340 Version=0000
N: Name="Apple SPI Keyboard"
P: Phys=spi3.0 (1)
H: Handlers=sysrq kbd leds event1

I: Bus=001c Vendor=05ac Product=0340 Version=0000
N: Name="Apple SPI Trackpad"
P: Phys=spi3.0 (2)
H: Handlers=mouse0 event2

I: Bus=001c Vendor=0000 Product=0000 Version=0000
N: Name="MacBookPro17,1 Touch Bar"
P: Phys=apple_z2
H: Handlers=mouse1 event3

'''

T2 = '''N: Name="Apple Inc. Apple Internal Keyboard / Trackpad"
H: Handlers=sysrq kbd leds event5

N: Name="Apple Inc. Touch Bar Display Touchpad"
H: Handlers=mouse2 event7

N: Name="Apple Inc. Touch Bar Backlight"
H: Handlers=event8

'''


def devices_file(text):
    handle = tempfile.NamedTemporaryFile("w", suffix=".devices", delete=False)
    handle.write(text)
    handle.close()
    return handle.name


class DeviceDiscovery(unittest.TestCase):
    def find(self, text, *names):
        path = devices_file(text)
        try:
            return tb.find_input_device(*names, source=path)
        finally:
            os.unlink(path)

    def test_apple_silicon_digitizer_and_keyboard(self):
        self.assertEqual(self.find(APPLE_SILICON, *tb.DIGITIZER_NAMES), "/dev/input/event3")
        self.assertEqual(self.find(APPLE_SILICON, *tb.KEYBOARD_NAMES), "/dev/input/event1")

    def test_t2_names_still_resolve(self):
        self.assertEqual(self.find(T2, *tb.DIGITIZER_NAMES), "/dev/input/event7")
        self.assertEqual(self.find(T2, *tb.KEYBOARD_NAMES), "/dev/input/event5")

    def test_unrelated_devices_are_not_the_digitizer(self):
        self.assertIsNone(self.find(APPLE_SILICON.replace("Touch Bar", "Track Bar"),
                                    *tb.DIGITIZER_NAMES))
        # Whole-name match: a longer name must not slip through the pattern.
        self.assertIsNone(self.find(APPLE_SILICON.replace(
            "MacBookPro17,1 Touch Bar", "MacBookPro17,1 Touch Bar Backlight"),
            *tb.DIGITIZER_NAMES))

    def test_missing_trailing_blank_line_is_still_parsed(self):
        self.assertEqual(self.find(APPLE_SILICON.rstrip("\n"), *tb.DIGITIZER_NAMES),
                         "/dev/input/event3")


class Backlight(unittest.TestCase):
    def test_strip_backlight_is_found_and_never_taken_for_the_screen(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("228600000.dsi.0", "apple-panel-bl"):
                os.mkdir(os.path.join(root, name))
            self.assertEqual(tb.touchbar_backlight(root),
                             os.path.join(root, "228600000.dsi.0"))
            with mock.patch.object(tb, "BACKLIGHT_ROOT", root):
                stats = tb.SystemStats()
            self.assertEqual(stats.backlight_device, "apple-panel-bl")

    def test_t2_strip_backlight(self):
        with tempfile.TemporaryDirectory() as root:
            for name in ("appletb_backlight", "intel_backlight"):
                os.mkdir(os.path.join(root, name))
            self.assertEqual(tb.touchbar_backlight(root),
                             os.path.join(root, "appletb_backlight"))

    def test_no_strip_backlight(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(tb.touchbar_backlight(root))


class AxisScale(unittest.TestCase):
    def test_fraction_is_relative_to_the_kernels_range(self):
        self.assertAlmostEqual(tb.axis_fraction(11522, (0, 23044)), 0.5)
        self.assertAlmostEqual(tb.axis_fraction(16383.5, (0, 32767)), 0.5)
        self.assertEqual(tb.axis_fraction(-5, (0, 100)), 0.0)
        self.assertEqual(tb.axis_fraction(500, (0, 100)), 1.0)

    def test_regular_files_have_no_range(self):
        with tempfile.TemporaryFile() as handle:
            self.assertIsNone(tb.read_abs_range(handle, tb.ABS_X))


class TouchLoop(unittest.TestCase):
    """Feed raw evdev events through watch_touches as if from the digitizer."""

    class Stop(Exception):
        pass

    def run_events(self, events, span):
        data = b"".join(tb.INPUT_EVENT.pack(0, 0, etype, code, value)
                        for etype, code, value in events)
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            handle.write(data)
        taps, swipes = [], []
        bar = SimpleNamespace(
            drag=None, touch_down=False, touch_released_at=0.0, last_touch=None,
            begin_drag=lambda x: None, move_drag=lambda x: None,
            end_drag=lambda: None,
            action_at_pixel=lambda x: (taps.append(x), (1, "page:next"))[1],
            handle_touch_action=lambda action: None,
            handle_swipe=swipes.append,
        )
        try:
            with mock.patch.object(tb, "find_digitizer", return_value=handle.name), \
                 mock.patch.object(tb, "read_abs_range", return_value=span), \
                 mock.patch.object(tb.sys, "stderr"), \
                 mock.patch.object(tb.time, "sleep", side_effect=self.Stop):
                with self.assertRaises(self.Stop):
                    tb.watch_touches(bar)
        finally:
            os.unlink(handle.name)
        return bar, taps, swipes

    def test_tap_lands_under_the_finger_on_apple_silicon(self):
        events = [(tb.EV_ABS, tb.ABS_MT_POSITION_X, 11522),
                  (tb.EV_KEY, tb.BTN_TOUCH, 1),
                  (tb.EV_KEY, tb.BTN_TOUCH, 0)]
        bar, taps, swipes = self.run_events(events, (0, 23044))
        self.assertEqual(len(taps), 1)
        self.assertAlmostEqual(taps[0], tb.BAR_WIDTH / 2, delta=1)
        self.assertEqual(swipes, [])
        self.assertEqual(bar.last_touch["slot"], 1)

    def test_tap_at_the_far_edge_stays_on_the_bar(self):
        events = [(tb.EV_ABS, tb.ABS_X, 23044),
                  (tb.EV_KEY, tb.BTN_TOUCH, 1),
                  (tb.EV_KEY, tb.BTN_TOUCH, 0)]
        _, taps, _ = self.run_events(events, (0, 23044))
        self.assertLess(taps[0], tb.BAR_WIDTH)

    def test_swipe_distance_scales_with_the_range(self):
        # 2304 raw units is under the old fixed 2800 threshold but a clear 10%
        # sweep of an Apple silicon bar.
        events = [(tb.EV_ABS, tb.ABS_MT_POSITION_X, 14000),
                  (tb.EV_KEY, tb.BTN_TOUCH, 1),
                  (tb.EV_ABS, tb.ABS_MT_POSITION_X, 11696),
                  (tb.EV_KEY, tb.BTN_TOUCH, 0)]
        _, taps, swipes = self.run_events(events, (0, 23044))
        self.assertEqual(swipes, ["left"])
        self.assertEqual(taps, [])

    def test_small_wobble_is_a_tap_not_a_swipe(self):
        events = [(tb.EV_ABS, tb.ABS_MT_POSITION_X, 11000),
                  (tb.EV_KEY, tb.BTN_TOUCH, 1),
                  (tb.EV_ABS, tb.ABS_MT_POSITION_X, 11300),
                  (tb.EV_KEY, tb.BTN_TOUCH, 0)]
        _, taps, swipes = self.run_events(events, (0, 23044))
        self.assertEqual(len(taps), 1)
        self.assertEqual(swipes, [])

    def test_unreadable_digitizer_is_reported_once_not_silently_swallowed(self):
        stderr = mock.MagicMock()
        calls = []

        def sleep(_):
            calls.append(1)
            if len(calls) > 2:
                raise self.Stop

        bar = SimpleNamespace(drag=None, touch_down=False)
        with mock.patch.object(tb, "find_digitizer", return_value="/dev/input/event3"), \
             mock.patch("builtins.open", side_effect=PermissionError(13, "denied")), \
             mock.patch.object(tb.sys, "stderr", stderr), \
             mock.patch.object(tb.time, "sleep", side_effect=sleep):
            with self.assertRaises(self.Stop):
                tb.watch_touches(bar)
        written = "".join(c.args[0] for c in stderr.write.call_args_list)
        self.assertEqual(written.count("cannot read /dev/input/event3"), 1)
        self.assertIn("input group", written)


if __name__ == "__main__":
    unittest.main()
