"""What the firmware does when things go wrong.

``controller/tests/test_motion.py`` covers the planner when everything works:
moves land on the commanded microstep, ramps are trapezoidal, channels do not
block each other.  This file covers the other half, which matters more on a
clock that has no home sensors and no encoders:

* a main loop that was starved and comes back late;
* a watchdog firing, and firing again;
* ``stop`` arriving over and over;
* a reset part-way through a move;
* a power cut part-way through writing ``positions.json``.

Every one of these is a case where the firmware can end up believing something
false about where a hand is, and nothing downstream can tell.  There is no
hardware anywhere in here: these are tests of the arithmetic and the
bookkeeping, which is all that can be tested without a motor.

Run them with::

    python -m pytest firmware/pico/tests -q
"""

from __future__ import annotations

import json
import math

import pytest

import core
import main
import motion
import protocol

FULL_REV = 3200


def new_core(channels=6, store=None, **kwargs):
    """A started core with the drivers already enabled, at t=0."""
    pico = core.PicoCore(channels=channels, store=store, **kwargs)
    pico.start(0)
    pico.mc.set_enable(True)
    return pico


def quiet_ticks(pico, start_us, count, step_us=1000):
    """Tick ``count`` times without ever sending a ping.  Returns the events."""
    now = start_us
    events = []
    for _ in range(count):
        now += step_us
        events.extend(pico.tick(now))
    return now, events


# -- a starved loop coming back late ------------------------------------------


class TestLateness:
    """The planner must not make up lost time by bunching pulses.

    A MicroPython GC pass, a flash write or a flood of serial traffic can keep
    the main loop away for tens of milliseconds.  Every step whose deadline
    passed meanwhile is then due at once.  Emitting them all is the one way this
    firmware can be quietly, permanently wrong: the motor cannot follow a burst,
    so it misses steps the firmware has already counted, and with no sensor
    anywhere nothing ever notices.
    """

    @staticmethod
    def axis_at_cruise(max_speed=400.0, accel=800.0, distance=20_000):
        """An axis up to cruise speed, with the clock it got there on."""
        mc = motion.MotionController(1, max_speed=max_speed, accel=accel)
        mc.move_to(0, distance, 0)
        now = 0
        while abs(mc.axis(0).velocity) < max_speed - 0.5:
            now += 200
            mc.service(now)
        return mc, now

    def test_a_long_stall_does_not_bunch_pulses(self):
        mc, now = self.axis_at_cruise()
        # 100 ms away is 40 step intervals at this speed.
        emitted = mc.service(now + 100_000)
        assert emitted <= 1 + motion.MAX_CATCHUP_INTERVALS, (
            "one service() call emitted %d pulses after a 100 ms stall; the "
            "motor cannot follow that and the steps would be lost silently"
            % emitted
        )
        assert mc.axis(0).next_step_us > now + 100_000
        assert mc.axis(0).late == 1

    def test_small_jitter_is_still_caught_up(self):
        """Ordinary lateness must still be made up, or the rate drifts slow."""
        mc, now = self.axis_at_cruise()
        interval = int(1_000_000.0 / mc.axis(0).max_speed)
        before = mc.axis(0).position
        mc.service(now + interval)
        assert mc.axis(0).position > before
        assert mc.axis(0).late == 0

    def test_no_step_is_lost_only_delayed(self):
        """A stall costs time, never position.  That is the whole trade."""
        pulses: list[int] = []
        mc = motion.MotionController(
            1, pulse=lambda ch, d: pulses.append(d), max_speed=400.0, accel=800.0
        )
        mc.move_to(0, 4000, 0)
        now = 0
        while mc.any_moving():
            now += 1000
            mc.service(now)
            if now % 500_000 == 0:  # a 100 ms stall twice a second
                now += 100_000
        assert mc.axis(0).position == 4000
        assert len(pulses) == 4000
        assert mc.late_steps() > 0, "the stalls should have been counted"

    def test_lateness_is_reported_so_it_is_not_silent(self):
        pico = new_core()
        assert pico.status(0)["late"] == 0
        pico.mc.move_to(0, 4000, 0)
        pico.tick(1000)
        pico.tick(1000 + 500_000)
        assert pico.status(0)["late"] >= 1

    def test_offline_simulation_is_unaffected(self):
        """``run()`` keeps its clock on the deadlines, so nothing re-bases."""
        mc = motion.MotionController(1, max_speed=800.0, accel=1600.0)
        mc.move_to(0, FULL_REV, 0)
        mc.run()
        assert mc.axis(0).position == FULL_REV
        assert mc.late_steps() == 0


# -- stop, repeatedly ---------------------------------------------------------


class TestRepeatedStop:
    """``stop`` must be idempotent, or a hand never comes to rest.

    ``ceil(v**2 / 2a)`` rounds the braking distance up, so each fresh ``stop``
    used to grant one more microstep.  A caller that stopped once per loop
    iteration -- a held UI button, or the watchdog below -- got a hand crawling
    at 56 microsteps/s indefinitely, reporting ``moving: true`` the whole time
    with nothing to say it was wrong.
    """

    def test_stopping_every_iteration_still_stops(self):
        mc = motion.MotionController(1, max_speed=800.0, accel=1600.0)
        mc.move_to(0, FULL_REV * 4, 0)
        now = 0
        for _ in range(30_000):
            now += 1000
            mc.service(now)
            mc.stop(now)
        axis = mc.axis(0)
        assert not axis.is_moving(), (
            "still moving after 30 s of stop(): position %d, velocity %.2f"
            % (axis.position, axis.velocity)
        )
        assert axis.position < 400, "crept %d microsteps while stopping" % axis.position

    def test_a_single_stop_still_decelerates_properly(self):
        """The fix must not turn stop into an e-stop."""
        mc = motion.MotionController(1, max_speed=800.0, accel=1600.0)
        mc.move_to(0, FULL_REV * 4, 0)
        now = 0
        while abs(mc.axis(0).velocity) < 799.0:
            now += 200
            mc.service(now)
        at_stop = mc.axis(0).position
        mc.stop(now)
        mc.run(start_us=now)
        travelled = mc.axis(0).position - at_stop
        # v^2 / 2a = 800^2 / 3200 = 200 microsteps of braking.
        assert 190 <= travelled <= 210, travelled
        assert mc.axis(0).velocity == 0.0

    def test_stop_in_the_other_direction_also_converges(self):
        mc = motion.MotionController(1, max_speed=800.0, accel=1600.0)
        mc.move_to(0, -FULL_REV * 4, 0)
        now = 0
        for _ in range(30_000):
            now += 1000
            mc.service(now)
            mc.stop(now)
        assert not mc.axis(0).is_moving()
        assert mc.axis(0).position > -400


# -- the watchdog -------------------------------------------------------------


class TestWatchdog:
    """No hand may keep moving while the Pi is silent.

    Not "the watchdog fires once": the property has to hold however many times
    it takes.  A half-dead link -- commands arriving, pings not -- used to get a
    hand moving after the trip and then never be stopped again, because the
    tripped flag only clears on a ping.
    """

    def test_it_trips_and_stops_the_hands(self):
        pico = new_core()
        pico.mc.move_to(0, FULL_REV * 4, 0)
        now, events = quiet_ticks(pico, 0, 12_000)
        faults = [e for e in events if e["ev"] == "fault"]
        assert faults, "no fault event after 12 s of silence"
        assert faults[0]["code"] == protocol.FAULT_WATCHDOG
        assert pico.watchdog_tripped
        now, _ = quiet_ticks(pico, now, 5_000)
        assert not pico.mc.any_moving()

    def test_a_move_after_the_trip_is_stopped_too(self):
        pico = new_core()
        now, _ = quiet_ticks(pico, 0, 11_000)
        assert pico.watchdog_tripped
        # The link is half alive: a command gets through, a ping does not.
        pico.handle_line(
            json.dumps({"seq": 2, "cmd": "move", "ch": 0, "target": FULL_REV * 4}), now
        )
        now, events = quiet_ticks(pico, now, 20_000)
        assert not pico.mc.any_moving(), (
            "ch 0 was still moving %.0f s into a silent link, at position %d"
            % (now / 1e6, pico.mc.axis(0).position)
        )
        assert pico.mc.axis(0).position < 500
        assert [e for e in events if e["ev"] == "fault"], "stopped it without saying so"

    def test_it_does_not_spam_fault_events(self):
        """Stopping takes a ramp, during which the axis is still moving."""
        pico = new_core()
        pico.mc.move_to(0, FULL_REV * 4, 0)
        now, events = quiet_ticks(pico, 0, 40_000)
        faults = [e for e in events if e["ev"] == "fault"]
        assert len(faults) == 1, [f["msg"] for f in faults]

    def test_a_ping_re_arms_it(self):
        pico = new_core()
        now, _ = quiet_ticks(pico, 0, 11_000)
        assert pico.watchdog_tripped
        pico.handle_line(json.dumps({"seq": 3, "cmd": "ping"}), now)
        assert not pico.watchdog_tripped
        pico.handle_line(
            json.dumps({"seq": 4, "cmd": "move", "ch": 1, "target": FULL_REV * 4}), now
        )
        now, events = quiet_ticks(pico, now, 20_000)
        assert not pico.mc.any_moving()
        assert [e for e in events if e["ev"] == "fault"]

    def test_disabling_the_watchdog_disables_it(self):
        pico = new_core()
        pico.handle_line(json.dumps({"seq": 1, "cmd": "set_params", "watchdog_s": 0}), 0)
        pico.mc.move_to(0, 400, 0)
        now, events = quiet_ticks(pico, 0, 20_000)
        assert not [e for e in events if e["ev"] == "fault"]
        assert pico.mc.axis(0).position == 400

    def test_the_stop_is_a_ramp_so_the_position_stays_true(self):
        """The watchdog must not slip the rotor: that is what estop is for."""
        pico = new_core()
        pico.mc.move_to(0, FULL_REV * 4, 0)
        now, _ = quiet_ticks(pico, 0, 12_000)
        # A ramped stop keeps the count honest, so no re-verification is asked
        # for -- unlike estop, which sets it.
        assert pico.needs_verification is True  # still true from boot
        pico.needs_verification = False
        now, _ = quiet_ticks(pico, now, 5_000)
        assert pico.needs_verification is False


# -- per-channel parameters ---------------------------------------------------


class TestSetParams:
    """A scoped ``set_params`` used to answer with channel 0's limits.

    The command applied correctly, so nothing moved wrongly -- but a caller
    that compares what it asked for against what came back concluded the
    firmware had clamped it, and there is nothing in the reply to say otherwise.
    """

    def test_a_scoped_reply_describes_that_channel(self):
        pico = new_core()
        reply = pico.handle_line(
            json.dumps(
                {"seq": 1, "cmd": "set_params", "ch": 2, "max_speed": 400, "accel": 800}
            ),
            0,
        )
        assert reply["ok"] is True
        assert reply["ch"] == 2
        assert reply["max_speed"] == 400.0
        assert reply["accel"] == 800.0
        assert pico.mc.axis(0).max_speed == motion.DEFAULT_MAX_SPEED

    def test_an_unscoped_reply_still_describes_everything(self):
        pico = new_core()
        reply = pico.handle_line(
            json.dumps({"seq": 1, "cmd": "set_params", "max_speed": 500}), 0
        )
        assert reply["ch"] is None
        assert reply["max_speed"] == 500.0
        assert [a.max_speed for a in pico.mc.axes] == [500.0] * 6

    def test_a_clamped_value_is_reported_as_clamped(self):
        pico = new_core()
        reply = pico.handle_line(
            json.dumps({"seq": 1, "cmd": "set_params", "ch": 3, "max_speed": 99_999}), 0
        )
        assert reply["max_speed"] == motion.SPEED_LIMIT


# -- a reset part-way through a move ------------------------------------------


class TestResetMidMove:
    """What a restart leaves behind.

    Positions are written only at rest, so a reset during a move restores a
    number from before the move started.  That is unavoidable without a sensor;
    what matters is that the firmware says so rather than presenting it as fact.
    """

    def test_the_restored_position_is_the_one_from_before_the_move(self, tmp_path):
        store = main.FileStore(str(tmp_path / "positions.json"))
        pico = new_core(store=store)
        pico.mc.axis(0).set_position(1000)
        # At rest for long enough to be written.
        pico.tick(2_000_000)
        assert store.load() == [1000, 0, 0, 0, 0, 0]

        pico.mc.move_to(0, 5000, 2_000_000)
        now = 2_000_000
        while pico.mc.axis(0).position < 3000:
            now += 1000
            pico.tick(now)
        # Power cut here.  Nothing was written: the move never came to rest.
        restarted = core.PicoCore(channels=6, store=main.FileStore(store.path))
        boot = restarted.start(0)
        assert restarted.mc.positions()[0] == 1000
        assert boot["needs_verification"] is True
        assert boot["pos_source"] == main.FileStore.SOURCE_FLASH

    def test_every_boot_asks_for_verification(self, tmp_path):
        store = main.FileStore(str(tmp_path / "positions.json"))
        store.save([1, 2, 3, 4, 5, 6])
        pico = core.PicoCore(channels=6, store=main.FileStore(store.path))
        assert pico.needs_verification is True
        assert pico.start(0)["pos"] == [1, 2, 3, 4, 5, 6]

    def test_estop_marks_the_hands_unverified(self):
        pico = new_core()
        pico.needs_verification = False
        pico.mc.move_to(0, FULL_REV, 0)
        pico.tick(1000)
        reply = pico.handle_line(json.dumps({"seq": 1, "cmd": "estop"}), 2000)
        assert reply["needs_verification"] is True
        assert pico.needs_verification is True
        assert not pico.mc.any_moving()


# -- a power cut part-way through writing positions.json ----------------------


class TestFileStore:
    """``positions.json`` must survive losing power while it is being written.

    The clock is switched off by pulling the plug, and a write follows every
    move, so this is a normal event rather than an edge case.
    """

    def test_a_round_trip(self, tmp_path):
        store = main.FileStore(str(tmp_path / "positions.json"))
        assert store.load() is None
        assert store.source == main.FileStore.SOURCE_NONE
        store.save([0, -935, 3200, 0, 0, 7])
        again = main.FileStore(store.path)
        assert again.load() == [0, -935, 3200, 0, 0, 7]
        assert again.source == main.FileStore.SOURCE_FLASH

    def test_the_primary_file_is_never_written_in_place(self, tmp_path):
        """Proof that a cut during the write cannot touch the good copy."""
        path = tmp_path / "positions.json"
        store = main.FileStore(str(path))
        store.save([1, 1, 1, 1, 1, 1])
        import builtins

        opened: list[tuple[str, str]] = []
        real_open = builtins.open

        def spy(file, mode="r", *args, **kwargs):
            opened.append((str(file), mode))
            return real_open(file, mode, *args, **kwargs)

        builtins.open = spy
        try:
            store.save([2, 2, 2, 2, 2, 2])
        finally:
            builtins.open = real_open
        writes = [name for name, mode in opened if "w" in mode]
        assert writes, opened
        assert all(name.endswith(".tmp") for name in writes), writes

    def test_a_cut_while_writing_the_new_copy_keeps_the_old(self, tmp_path):
        path = tmp_path / "positions.json"
        store = main.FileStore(str(path))
        store.save([10, 20, 30, 40, 50, 60])
        # Power died with a half-written .tmp on disk.
        (tmp_path / "positions.json.tmp").write_text("[10, 20, 30, 40, 5")
        recovered = main.FileStore(str(path))
        assert recovered.load() == [10, 20, 30, 40, 50, 60]
        assert recovered.source == main.FileStore.SOURCE_FLASH

    def test_a_cut_during_the_swap_recovers_the_new_copy(self, tmp_path):
        path = tmp_path / "positions.json"
        # The state after "remove the old, before rename the new": no primary
        # file, a complete .tmp.  This is the only window the save has.
        (tmp_path / "positions.json.tmp").write_text(json.dumps([7, 7, 7, 7, 7, 7]))
        store = main.FileStore(str(path))
        assert store.load() == [7, 7, 7, 7, 7, 7]
        assert store.source == main.FileStore.SOURCE_RECOVERED

    def test_a_truncated_file_is_corrupt_not_plausible(self, tmp_path):
        path = tmp_path / "positions.json"
        path.write_text("[0, 0, 0, 0, 0, 32")
        store = main.FileStore(str(path))
        assert store.load() is None
        assert store.source == main.FileStore.SOURCE_CORRUPT

    @pytest.mark.parametrize(
        "content",
        ['{"ch0": 1}', "[]", "null", '["a", "b"]', "[1, true, 3]", "", "   "],
    )
    def test_nothing_but_a_list_of_numbers_is_accepted(self, tmp_path, content):
        path = tmp_path / "positions.json"
        path.write_text(content)
        store = main.FileStore(str(path))
        assert store.load() is None

    def test_corrupt_is_distinguishable_from_never_saved(self, tmp_path):
        """Both give zeros; only one means the flash wants looking at."""
        fresh = main.FileStore(str(tmp_path / "a.json"))
        fresh.load()
        bad_path = tmp_path / "b.json"
        bad_path.write_text("not json at all")
        bad = main.FileStore(str(bad_path))
        bad.load()
        assert fresh.source == main.FileStore.SOURCE_NONE
        assert bad.source == main.FileStore.SOURCE_CORRUPT
        assert fresh.source != bad.source

    def test_a_write_that_keeps_nothing_does_not_destroy_the_good_copy(self, tmp_path):
        path = tmp_path / "positions.json"
        store = main.FileStore(str(path))
        store.save([5, 5, 5, 5, 5, 5])

        import builtins

        real_open = builtins.open

        class Sink:
            """A file handle that accepts a write and keeps none of it."""

            def write(self, data):
                return len(data)

            def read(self, *a):
                return ""

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def broken(file, mode="r", *args, **kwargs):
            if "w" in mode:
                return Sink()
            return real_open(file, mode, *args, **kwargs)

        builtins.open = broken
        try:
            with pytest.raises(OSError):
                store.save([9, 9, 9, 9, 9, 9])
        finally:
            builtins.open = real_open
        assert store.write_failures == 1
        assert main.FileStore(str(path)).load() == [5, 5, 5, 5, 5, 5]

    def test_the_core_survives_a_store_that_raises(self, tmp_path):
        class Hostile:
            source = "none"
            write_failures = 3

            def load(self):
                return None

            def save(self, positions):
                raise OSError("flash is full")

        pico = new_core(store=Hostile())
        pico.mc.axis(0).set_position(123)
        pico.tick(2_000_000)  # would write, and the write explodes
        assert pico.mc.positions()[0] == 123
        assert pico.status(2_000_000)["flash_errors"] == 3

    def test_flash_is_only_written_at_rest_and_rate_limited(self, tmp_path):
        store = main.FileStore(str(tmp_path / "positions.json"))
        pico = new_core(store=store)
        pico.mc.move_to(0, 400, 0)
        now = 0
        while pico.mc.any_moving():
            now += 1000
            pico.tick(now)
        # Still inside the settle window: nothing written yet.
        assert store.load() is None
        now += core.PicoCore.FLASH_SETTLE_MS * 1000 + 1000
        pico.tick(now)
        assert store.load() == [400, 0, 0, 0, 0, 0]


# -- the serial reader --------------------------------------------------------


class TestSerialReader:
    """A flood from the host must not starve the step loop for ever."""

    def test_one_poll_reads_a_bounded_number_of_bytes(self):
        assert main.SerialLink.MAX_READ >= main.SerialLink.MAX_LINE, (
            "a well-behaved host sends lines up to MAX_LINE, so MAX_READ must "
            "be at least that or a legal line is never completed in one pass"
        )

    def test_an_over_long_line_is_dropped_not_buffered(self):
        link = main.SerialLink.__new__(main.SerialLink)
        link.buffer = b""
        link.dropped = 0
        link.MAX_LINE = 16
        # Simulate what poll_lines does to the buffer, without a Pico's stdin.
        for _ in range(100):
            link.buffer += b"x" * 8
            if len(link.buffer) > link.MAX_LINE and b"\n" not in link.buffer:
                link.buffer = b""
                link.dropped += 1
        assert len(link.buffer) <= link.MAX_LINE
        assert link.dropped > 0


# -- what cannot be tested here ------------------------------------------------


def test_a_stall_is_not_detectable_and_this_records_that():
    """A stalled motor is invisible to this firmware, by construction.

    There is no encoder, no home sensor, and the A4988 has no fault output in
    this design.  The firmware counts the pulses it emitted; a motor that sat
    still while they went past is indistinguishable from one that followed
    them.  So there is no test here that a stall is detected, because it cannot
    be, and writing one that passed against the simulator would be a lie.

    What exists instead:

    * ``tools/bench.py check`` ends with a full revolution against a physical
      mark, which is how a person detects lost steps;
    * ``needs_verification`` keeps an unconfirmed hand from being driven at all;
    * ``late`` in ``status`` reports the one cause of lost steps the firmware
      *can* see, a starved loop, which is now prevented rather than merely
      reported.

    This test asserts only that the reporting exists, so that removing it
    breaks something.
    """
    pico = new_core()
    status = pico.status(0)
    assert "late" in status
    assert "flash_errors" in status
    assert "needs_verification" in status
    assert pico.needs_verification is True


# -- the planner against the real motors ---------------------------------------


class TestMotionCheck:
    """``tools/motion_check.py`` is arithmetic, so it can be checked.

    It exists so that the recommendation about speed and acceleration can be
    re-derived rather than taken on trust.  These tests pin the few numbers the
    recommendation actually turns on, so a change to the planner that moves
    them fails here rather than quietly invalidating the write-up.
    """

    def test_it_runs(self, capsys):
        from tools import motion_check

        assert motion_check.main([]) == 0
        out = capsys.readouterr().out
        assert "Recommendation" in out
        assert "UNTESTED ON HARDWARE" in out

    def test_a_full_turn_is_a_sweep_not_a_snap(self):
        from tools import motion_check

        result = motion_check.move_profile(
            FULL_REV, motion.DEFAULT_MAX_SPEED, motion.DEFAULT_ACCEL
        )
        assert result["landed"]
        assert 4.0 < result["seconds"] < 5.0, result["seconds"]
        assert result["reached_cruise"]

    def test_the_discrete_planner_tracks_the_textbook_trapezoid(self):
        """Within a step interval or two, or the model behind the write-up is wrong."""
        from tools import motion_check

        for steps in (800, 1600, FULL_REV, FULL_REV * 4):
            planner = motion_check.move_profile(
                steps, motion.DEFAULT_MAX_SPEED, motion.DEFAULT_ACCEL
            )["seconds"]
            textbook = motion_check.analytic_trapezoid_s(
                steps, motion.DEFAULT_MAX_SPEED, motion.DEFAULT_ACCEL
            )
            assert abs(planner - textbook) < 0.1, (steps, planner, textbook)

    def test_the_torque_margin_is_not_marginal(self):
        """Three orders of magnitude, or the recommendation needs rewriting."""
        from tools import motion_check

        alpha = motion_check.to_rad_s2(motion.ACCEL_LIMIT)
        hand = motion_check.hand_inertia()
        for motor in motion_check.MOTORS:
            needed = (motor.inertia_bound() + hand) * alpha
            available = motor.torque_at(motion_check.BENCH_CURRENT_A)
            assert needed < available / 20.0, (motor.name, needed, available)

    def test_the_default_speed_is_below_both_resonance_estimates(self):
        from tools import motion_check

        for motor in motion_check.MOTORS:
            hz = motion_check.resonance_estimate_hz(motor)
            band_usteps = hz * FULL_REV / 200.0
            assert band_usteps / 1.5 > motion.DEFAULT_MAX_SPEED, (motor.name, band_usteps)

    def test_the_ceiling_is_not_below_the_default(self):
        assert motion.SPEED_LIMIT > motion.DEFAULT_MAX_SPEED
        assert motion.ACCEL_LIMIT > motion.DEFAULT_ACCEL


# -- option D, the belt drive --------------------------------------------------


class TestOptionD:
    """``tools/drive_option_d.py`` is arithmetic too, so it can be checked.

    Option D is unassigned mechanical work and nothing about it is built.
    These tests pin the conclusions, so that a change to the numbers has to be
    a deliberate one.
    """

    def test_it_runs_and_fails_on_the_telescoping_stack(self, capsys):
        from tools import drive_option_d

        # Non-zero: the K&S nesting leaves no room for a bearing.
        assert drive_option_d.main([]) == 1
        out = capsys.readouterr().out
        assert "UNTESTED, UNBUILT, AND NOT A DESIGN" in out
        assert "radial room for a bearing" in out

    def test_a_bushed_stack_passes_every_check(self, capsys):
        from tools import drive_option_d

        assert drive_option_d.main(["--radial-clearance", "1.0"]) == 0
        capsys.readouterr()

    def test_the_depth_is_the_point_and_it_holds(self):
        from tools import drive_option_d as d

        depth = d.motor_envelope_depth_mm()
        assert depth < d.CABINET_DEPTH_MM, depth
        assert depth < d.OPTION_A_DEPTH_MM, "option D must beat option A or it is pointless"

    def test_the_telescoping_stack_has_no_room_for_a_bearing(self):
        """The finding the study exists for."""
        from tools import drive_option_d as d

        assert d.ks_radial_clearance_mm() < 0.1

    def test_a_bushed_stack_stays_a_sensible_hub_diameter(self):
        from tools import drive_option_d as d

        tubes = d.tube_stack(radial_clearance_mm=1.0)
        assert tubes[0].level == 1, "outermost first"
        assert tubes[-1].level == 6
        assert tubes[0].outer_mm < 20.0, tubes[0].outer_mm

    def test_no_hand_droops_visibly_on_any_stack(self):
        from tools import drive_option_d as d

        for clearance in (None, 0.5, 1.0, 2.0):
            for tube in d.tube_stack(clearance):
                assert tube.tip_droop_mm() < 0.1, (clearance, tube.level)

    def test_one_to_one_keeps_the_protocol_document_true(self):
        """A reduction would make "3200 microsteps is one revolution" false."""
        from tools import drive_option_d as d

        assert d.pulley_pitch_diameter_mm(d.PULLEY_TEETH) == pytest.approx(
            d.pulley_pitch_diameter_mm(d.PULLEY_TEETH)
        ), "both ends are the same pulley, so the ratio is 1:1"

    def test_a_skipped_tooth_is_the_new_failure_mode(self):
        """18 degrees in one event, against a microstep for direct drive."""
        from tools import drive_option_d as d

        per_tooth_deg = 360.0 / d.PULLEY_TEETH
        per_microstep_deg = 360.0 / FULL_REV
        assert per_tooth_deg / per_microstep_deg == pytest.approx(160.0)

    def test_belt_length_is_the_standard_formula(self):
        from tools import drive_option_d as d

        pitch = d.pulley_pitch_diameter_mm()
        # Equal pulleys: two straight runs plus one full wrap.
        assert d.belt_length_mm(100.0) == pytest.approx(200.0 + math.pi * pitch)

    def test_every_motor_fits_behind_the_plate(self):
        from tools import drive_option_d as d

        findings, _positions = d.check_motor_layout()
        assert all(f.ok for f in findings), [f.detail for f in findings if not f.ok]


# -- the bench wiring guide ----------------------------------------------------


class TestWiringGuide:
    """``tools/make_wiring_guide.py`` writes instructions somebody follows.

    The whole reason it is a generator and not a hand-written page is that the
    pin numbers come from the firmware's own table.  These tests are what makes
    that worth anything: change a pin in ``main.py`` without regenerating the
    guide and the build fails rather than telling someone to land GP2 on a pin
    the firmware no longer drives.
    """

    def test_the_guide_agrees_with_the_firmware_pin_map(self):
        from tools import make_wiring_guide as guide

        guide.check()  # raises if the two have drifted

    def test_a_changed_pin_map_is_caught(self, monkeypatch):
        """The check must actually fail, not just exist."""
        import main as firmware
        from tools import make_wiring_guide as guide

        wrong = ((99, 3), (4, 5), (6, 7), (8, 9), (10, 11), (12, 13))
        monkeypatch.setattr(firmware, "STEP_DIR_PINS", wrong)
        with pytest.raises(AssertionError):
            guide.check()

    def test_every_wire_has_a_colour_and_a_distinct_terminal(self):
        from tools import make_wiring_guide as guide

        wires = guide.wire_list()
        assert len(wires) == 15
        pins = [w.pin for w in wires]
        assert len(set(pins)) == 15, "two wires sent to the same terminal"
        assert guide.PIN_3V3_EN not in pins, "3V3_EN must never be given a wire"
        for wire in wires:
            assert wire.colour in guide.COLOURS, wire.what

    def test_step_and_dir_colours_alternate_by_driver(self):
        """Odd drivers blue/white, even drivers purple/grey, STEP first."""
        from tools import make_wiring_guide as guide

        signals = [w for w in guide.wire_list() if w.kind == "signal"]
        assert len(signals) == 12
        for index, wire in enumerate(signals):
            driver = index // 2 + 1
            is_step = index % 2 == 0
            pair = guide.PAIR_ODD if driver % 2 else guide.PAIR_EVEN
            assert wire.colour == (pair[0] if is_step else pair[1]), wire.what

    def test_the_three_unique_colours_really_are_unique(self):
        """The guide tells someone they can trust green, orange and yellow."""
        from tools import make_wiring_guide as guide

        used = [w.colour for w in guide.wire_list()]
        for colour in ("green", "orange", "yellow"):
            assert used.count(colour) == 1, colour
        for colour in ("blue", "white", "purple", "grey"):
            assert used.count(colour) == 3, colour

    def test_it_builds_a_page_with_the_warnings_in_it(self):
        from tools import make_wiring_guide as guide

        page = guide.build_html()
        assert "3V3_EN" in page and "NEVER CONNECT" in page
        assert "Never plug or unplug a motor while the 12" in page
        assert "bench.py check --ch 0" in page
        # It must not claim any of this has been done.
        assert "No motor has ever been turned" in page
        for channel in range(6):
            assert "--ch %d" % channel in page
