#!/usr/bin/env python3
"""Option D, costed: six nested tubes driven by belts from off-axis motors.

``docs/CABINET-FIT.md`` recommends option A -- two chains of three coaxial
motors -- and lists option D as the better answer "if there is appetite for the
machining", with nobody having designed the pulleys, belt routing or bearings.
This module does the arithmetic for option D so the choice can be made on
numbers.  It designs nothing in CAD and does not touch ``build_cad.py``; it
computes the geometry, checks it against the cabinet Caleb measured, and says
which parts of it do not work.

Run it::

    python tools/drive_option_d.py
    python tools/drive_option_d.py --radial-clearance 2.0   # a bushed stack

**The short answer.**  The depth works easily -- about a third of the 229 mm
available, against option A's 226 mm, which is the whole point of option D.
The belts and pulleys are ordinary 3D-printer parts and the torques are
nowhere near anything.  What does not work is the part CABINET-FIT did not
look at and option A shares: **six tubes nested in K&S telescoping brass have
0.04 mm of radial clearance between layers, which is nowhere near enough for a
bearing of any kind.**  Tube on tube over a 100 mm overlap is a sliding
friction pair, and with no encoder anywhere, one hand dragging its neighbour is
invisible.  Fixing it means a bigger diameter step per level, which is a
different tube stack from the one the plan assumes and a different hub boss on
every hand.

UNTESTED, UNBUILT, AND NOT A DESIGN.  No part of option D exists.  This is a
feasibility study whose purpose is to be argued with before anything is cut.
"""

from __future__ import annotations

import argparse
import math

MM_PER_INCH = 25.4

# -- the cabinet, from docs/CABINET-FIT.md (Caleb measured it 2026-11-20) -----

CABINET_DEPTH_MM = 9.0 * MM_PER_INCH  # 228.6
CABINET_DEPTH_NO_BLOCK_MM = 10.0 * MM_PER_INCH  # 254.0, with the rear block off
DIAL_DIAMETER_MM = 9.75 * MM_PER_INCH  # 247.65
PLATE_WIDTH_MM = 11.0 * MM_PER_INCH  # 279.4
PLATE_HEIGHT_MM = 15.5 * MM_PER_INCH  # 393.7
#: Dial centre above the bottom of the plate, from CABINET-FIT.
DIAL_CENTRE_ABOVE_MM = 6.56 * MM_PER_INCH  # 166.6
#: Option A's depth, the number to beat.
OPTION_A_DEPTH_MM = 226.0

# -- the hands, from build_hands.py's `pointed` style (PROGRESS pushes 13-16) --

HAND_LENGTH_MM = 115.0
HAND_MASS_KG = 0.0052
#: Radius of the hand's centre of mass from the hub.  Half the length is a fair
#: estimate and an over-estimate of the torque: the boss and collar sit at the
#: pivot and the name is pierced out of the middle.
HAND_CG_RADIUS_MM = HAND_LENGTH_MM / 2.0

# -- K&S telescoping brass, which is what the plan already assumes ------------
#
# CABINET-FIT's bore cascade quotes 7.14 mm and 3.18 mm, which are 9/32 in and
# 1/8 in.  K&S round brass telescoping tube steps 1/32 in in outside diameter
# with a 0.014 in wall, and each size slides into the next.

KS_STEP_MM = MM_PER_INCH / 32.0  # 0.794
KS_WALL_MM = 0.014 * MM_PER_INCH  # 0.356
KS_SMALLEST_OD_MM = MM_PER_INCH / 8.0  # 3.175, level 6 (innermost)

#: Young's modulus for brass, GPa.  Cartridge brass is 97-110; 100 is the usual
#: working figure and the deflection below is linear in it.
BRASS_E_GPA = 100.0

# -- the belt side ------------------------------------------------------------

#: GT2 is the 3D-printer standard: 2 mm tooth pitch, widely stocked in 6 mm and
#: 9 mm widths, in closed loops and by the metre.
BELT_PITCH_MM = 2.0
BELT_WIDTH_MM = 6.0
#: 20 teeth is the commonest GT2 pulley and the smallest that does not fight
#: the belt's minimum bend radius.
PULLEY_TEETH = 20
#: Flange to flange on a typical 20T GT2 pulley with a 6 mm belt.  The number
#: that sets the depth of the stack, because each tube needs one at its own
#: depth.
PULLEY_HEIGHT_MM = 11.0
#: Air between one pulley's flange and the next.
PULLEY_GAP_MM = 2.0

#: Closed-loop GT2 lengths that are commonly stocked, in mm.  Any length is a
#: multiple of the 2 mm pitch; these are the ones sold as a stock item.
STOCK_BELT_MM = (
    100, 110, 122, 158, 160, 200, 220, 240, 260, 280, 300, 320, 360, 400,
    430, 500, 560, 610, 760, 852,
)

#: Where the six motors sit, as (angle from 12 o'clock in degrees, radius mm)
#: behind the plate.  Chosen to spread them round, to keep every one inside the
#: plate, and to put the two NEMA23s where there is most room.  Nothing has
#: been built, so this is a starting point for a layout, not the layout.
MOTOR_PLACEMENT = (
    (0.0, 95.0),
    (60.0, 95.0),
    (120.0, 85.0),
    (180.0, 85.0),
    (240.0, 85.0),
    (300.0, 85.0),
)

#: Motor frames, from the datasheets.  (name, frame mm, body length mm)
MOTOR_FRAMES = (
    ("23HS18-2004H", 57.0, 45.0),
    ("23HS18-2004H", 57.0, 45.0),
    ("17HS13-1504H", 42.0, 33.8),
    ("17HS13-1504H", 42.0, 33.8),
    ("17HS13-1504H", 42.0, 33.8),
    ("17HS13-1504H", 42.0, 33.8),
)

#: Depth taken by the dial plate, the hand bosses in front of it, and the
#: front bearing block, before any pulley.  An allowance, not a measurement.
FRONT_STACK_MM = 25.0
#: Depth behind the last pulley for its bearing and a back plate.
REAR_STACK_MM = 15.0


# -- the tube stack -----------------------------------------------------------


class Tube:
    """One of the six nested members.

    Level 1 is the outermost (Becky, the front-most hand); level 6 is the
    innermost and may be solid rod rather than tube.
    """

    def __init__(self, level, outer_mm, wall_mm, length_mm):
        self.level = level
        self.outer_mm = outer_mm
        self.wall_mm = wall_mm
        self.length_mm = length_mm

    @property
    def inner_mm(self):
        """Bore."""
        return max(0.0, self.outer_mm - 2.0 * self.wall_mm)

    def second_moment_mm4(self):
        """``I`` for a hollow round section, mm^4."""
        return math.pi * (self.outer_mm**4 - self.inner_mm**4) / 64.0

    def tip_droop_mm(self):
        """Cantilever deflection at the hand, under the hand's own weight.

        ``P L^3 / 3 E I``, with the whole hand mass as a point load at the free
        end -- an over-estimate, since the hand's mass is spread along itself
        and half of it is nearer the support than the tip.
        """
        load_n = HAND_MASS_KG * 9.81
        e_n_mm2 = BRASS_E_GPA * 1000.0
        return (
            load_n * self.length_mm**3 / (3.0 * e_n_mm2 * self.second_moment_mm4())
        )

    def gravity_torque_mnm(self):
        """Torque the drive must hold with the hand horizontal, mN.m."""
        return HAND_MASS_KG * 9.81 * (HAND_CG_RADIUS_MM / 1000.0) * 1000.0


def tube_stack(radial_clearance_mm=None, overlap_mm=100.0):
    """The six members, outermost first.

    Args:
        radial_clearance_mm: Radial space allowed between one tube's outside
            and the next one's bore.  ``None`` means K&S telescoping tube,
            whose clearance is whatever the 1/32 in step and 0.014 in wall
            leave -- which is the point of the exercise.
        overlap_mm: How far the tubes run inside each other, which sets both
            the cantilever length and the rubbing area.
    """
    if radial_clearance_mm is None:
        tubes = []
        for index in range(6):
            level = 6 - index  # build inside out, then reverse
            outer = KS_SMALLEST_OD_MM + index * KS_STEP_MM
            tubes.append(Tube(level, outer, KS_WALL_MM, overlap_mm))
        return list(reversed(tubes))

    tubes = []
    outer = KS_SMALLEST_OD_MM
    for index in range(6):
        level = 6 - index
        tubes.append(Tube(level, outer, KS_WALL_MM, overlap_mm))
        # Next size up must clear this one by radial_clearance all round, and
        # then add its own wall.
        outer = outer + 2.0 * radial_clearance_mm + 2.0 * KS_WALL_MM
    return list(reversed(tubes))


def ks_radial_clearance_mm():
    """Radial gap between consecutive K&S telescoping sizes.

    One size up is 1/32 in larger outside; its bore is that less two walls, so
    the diametral gap is the step minus two walls and the radial gap is half
    of it.
    """
    return (KS_STEP_MM - 2.0 * KS_WALL_MM) / 2.0


# -- the belt side ------------------------------------------------------------


def pulley_pitch_diameter_mm(teeth=PULLEY_TEETH):
    """GT2 pitch diameter: ``teeth * pitch / pi``."""
    return teeth * BELT_PITCH_MM / math.pi


def belt_length_mm(centre_mm, d1_mm=None, d2_mm=None):
    """Closed-loop length for two pulleys at ``centre_mm`` apart.

    ``L = 2C + pi (d1 + d2) / 2 + (d2 - d1)^2 / 4C``, the standard
    approximation, exact for equal pulleys.
    """
    d1 = pulley_pitch_diameter_mm() if d1_mm is None else d1_mm
    d2 = pulley_pitch_diameter_mm() if d2_mm is None else d2_mm
    return 2.0 * centre_mm + math.pi * (d1 + d2) / 2.0 + (d2 - d1) ** 2 / (4.0 * centre_mm)


def nearest_stock_belt(length_mm):
    """Nearest stocked closed-loop length, and the centre-distance change."""
    best = min(STOCK_BELT_MM, key=lambda value: abs(value - length_mm))
    # Changing C by dC changes L by about 2 dC for equal pulleys.
    return best, (best - length_mm) / 2.0


def pulley_stack_depth_mm():
    """Depth of six pulleys at six depths, with air between them."""
    return 6 * PULLEY_HEIGHT_MM + 5 * PULLEY_GAP_MM


def total_depth_mm():
    """Front stack, pulleys, rear stack."""
    return FRONT_STACK_MM + pulley_stack_depth_mm() + REAR_STACK_MM


def motor_envelope_depth_mm():
    """Depth from the dial to the back of the deepest motor.

    Each motor's pulley is at its tube's depth and its body runs back from
    there, so the deepest is the innermost tube's motor plus its body.
    """
    deepest_pulley = FRONT_STACK_MM + pulley_stack_depth_mm()
    longest_body = max(length for _name, _frame, length in MOTOR_FRAMES)
    return deepest_pulley + longest_body


# -- checks -------------------------------------------------------------------


class Finding:
    """One pass/fail with the numbers behind it."""

    def __init__(self, ok, title, detail):
        self.ok = ok
        self.title = title
        self.detail = detail

    def line(self):
        """One line for the report."""
        return "  [%s] %s\n       %s" % ("ok" if self.ok else "NO", self.title, self.detail)


def check_motor_layout():
    """Every motor inside the plate, and no two bodies overlapping."""
    findings = []
    positions = []
    for (angle, radius), (name, frame, _length) in zip(
        MOTOR_PLACEMENT, MOTOR_FRAMES, strict=True
    ):
        theta = math.radians(angle)
        x = radius * math.sin(theta)
        y = radius * math.cos(theta)
        positions.append((name, frame, x, y, angle, radius))

    worst = None
    for _name, frame, x, y, _angle, _radius in positions:
        half = frame / 2.0
        left = PLATE_WIDTH_MM / 2.0 - (abs(x) + half)
        up = (PLATE_HEIGHT_MM - DIAL_CENTRE_ABOVE_MM) - (y + half) if y > 0 else None
        down = DIAL_CENTRE_ABOVE_MM - (half - y) if y < 0 else None
        margins = [m for m in (left, up, down) if m is not None]
        margin = min(margins)
        worst = margin if worst is None else min(worst, margin)
    findings.append(
        Finding(
            worst > 0,
            "every motor inside the %0.0f x %0.0f mm plate" % (PLATE_WIDTH_MM, PLATE_HEIGHT_MM),
            "tightest margin %.0f mm" % worst,
        )
    )

    # Bodies at different depths cannot collide; same depth, check the gap.
    closest = None
    for index, (_n1, f1, x1, y1, _a1, _r1) in enumerate(positions):
        for _n2, f2, x2, y2, _a2, _r2 in positions[index + 1 :]:
            gap = math.hypot(x1 - x2, y1 - y2) - (f1 + f2) / 2.0
            closest = gap if closest is None else min(closest, gap)
    findings.append(
        Finding(
            closest > 0,
            "no two motor bodies overlap in plan",
            "closest pair %.0f mm apart at their frames" % closest,
        )
    )
    return findings, positions


def check_depth():
    """The whole reason for option D."""
    depth = motor_envelope_depth_mm()
    return [
        Finding(
            depth < CABINET_DEPTH_MM,
            "fits the 9 in cabinet",
            "%.0f mm of %.0f mm available; %.0f mm spare, and option A needs %.0f"
            % (depth, CABINET_DEPTH_MM, CABINET_DEPTH_MM - depth, OPTION_A_DEPTH_MM),
        )
    ]


def check_tubes(radial_clearance_mm, overlap_mm):
    """The part that decides whether option D is buildable."""
    tubes = tube_stack(radial_clearance_mm, overlap_mm)
    findings = []
    outer = tubes[0].outer_mm
    findings.append(
        Finding(
            outer < 30.0,
            "outermost tube is a sensible hub diameter",
            "%.2f mm outside, against a %.0f mm dial" % (outer, DIAL_DIAMETER_MM),
        )
    )
    worst = max(t.tip_droop_mm() for t in tubes)
    findings.append(
        Finding(
            worst < 0.5,
            "the hand does not droop visibly on its tube",
            "worst tip deflection %.3f mm over a %.0f mm cantilever, on the "
            "thinnest member" % (worst, overlap_mm),
        )
    )
    clearance = (
        ks_radial_clearance_mm() if radial_clearance_mm is None else radial_clearance_mm
    )
    findings.append(
        Finding(
            clearance >= 1.0,
            "there is radial room for a bearing between layers",
            "%.3f mm of radial clearance per layer. A PTFE sleeve wants about "
            "0.5 mm, a bronze bush 1 mm, a needle roller more. Below that it is "
            "brass rubbing on brass over %.0f mm." % (clearance, overlap_mm),
        )
    )
    return findings, tubes


# -- report -------------------------------------------------------------------

RULE = "=" * 76


def heading(text):
    """Print a section heading."""
    print("\n%s\n%s\n%s" % (RULE, text, RULE))


def report(radial_clearance_mm, overlap_mm):
    """Print the whole study.  Returns the number of failed checks."""
    print(__doc__.split("Run it::")[0].strip())

    heading("The tube stack")
    scheme = (
        "K&S telescoping brass, 1/32 in steps on a 0.014 in wall"
        if radial_clearance_mm is None
        else "%.2f mm radial clearance per layer, for a bearing" % radial_clearance_mm
    )
    print("  %s, %.0f mm overlap\n" % (scheme, overlap_mm))
    print(
        "  %-6s %-8s %-8s %-10s %-10s %s"
        % ("level", "OD mm", "bore mm", "I mm^4", "droop mm", "hand")
    )
    tube_findings, tubes = check_tubes(radial_clearance_mm, overlap_mm)
    names = ("Becky", "Evan", "Elijah", "Caleb", "Austin", "Micah")
    for tube in tubes:
        print(
            "  %-6d %-8.3f %-8.3f %-10.3f %-10.3f %s"
            % (
                tube.level,
                tube.outer_mm,
                tube.inner_mm,
                tube.second_moment_mm4(),
                tube.tip_droop_mm(),
                names[tube.level - 1],
            )
        )
    print()
    for finding in tube_findings:
        print(finding.line())

    heading("Depth, which is the whole point")
    print("  front plate, bosses and front bearing   %6.1f mm  [allowance]" % FRONT_STACK_MM)
    print(
        "  six pulleys at %.0f mm, %.0f mm apart       %6.1f mm  [computed]"
        % (PULLEY_HEIGHT_MM, PULLEY_GAP_MM, pulley_stack_depth_mm())
    )
    print("  rear bearing and back plate             %6.1f mm  [allowance]" % REAR_STACK_MM)
    print("  %38s %6.1f mm" % ("tube and pulley stack", total_depth_mm()))
    print(
        "  deepest motor body behind its pulley    %6.1f mm  [datasheet]"
        % max(length for _n, _f, length in MOTOR_FRAMES)
    )
    print("  %38s %6.1f mm" % ("total behind the dial", motor_envelope_depth_mm()))
    print()
    depth_findings = check_depth()
    for finding in depth_findings:
        print(finding.line())
    print()
    print("  The motors add no depth of their own, which is the claim")
    print("  CABINET-FIT makes for option D, and it holds: they sit beside the")
    print("  stack, not behind it. What sets the depth is six pulleys at six")
    print("  depths plus one motor body.")

    heading("Belts and pulleys")
    pitch = pulley_pitch_diameter_mm()
    print(
        "  GT2, %.0f mm pitch, %.0f mm wide, %dT both ends: pitch diameter %.2f mm,"
        % (BELT_PITCH_MM, BELT_WIDTH_MM, PULLEY_TEETH, pitch)
    )
    print("  so 1:1 and one motor turn per hand turn.\n")
    print(
        "  %-8s %-10s %-10s %-12s %-12s %s"
        % ("level", "angle", "centre mm", "belt mm", "nearest stock", "move C by")
    )
    layout_findings, positions = check_motor_layout()
    for tube, (angle, radius) in zip(tubes, MOTOR_PLACEMENT, strict=True):
        length = belt_length_mm(radius)
        stock, delta = nearest_stock_belt(length)
        print(
            "  %-8d %-10s %-10.1f %-12.1f %-12d %+.1f mm"
            % (tube.level, "%.0f deg" % angle, radius, length, stock, delta)
        )
    print()
    for finding in layout_findings:
        print(finding.line())
    print()
    print("  Six custom centre distances against a stocked-length belt is a")
    print("  false economy: GT2 is sold by the metre with crimps and idler")
    print("  tensioners for a few dollars, and an open belt with a tensioner")
    print("  makes every one of these distances free and the tension")
    print("  adjustable, which six belts will need.")

    heading("Torque, for completeness")
    print("  1:1 means the motor sees the hand's load unchanged.")
    print(
        "  holding a hand horizontal   %.2f mN.m   [computed, CG at %.0f mm]"
        % (tubes[0].gravity_torque_mnm(), HAND_CG_RADIUS_MM)
    )
    print("  belt tension to carry that  %.2f N      [computed, %.2f mm pitch radius]"
          % (tubes[0].gravity_torque_mnm() / 1000.0 / (pitch / 2000.0), pitch / 2.0))
    print("  NEMA17 holding at 0.8 A     133 mN.m    [datasheet, derated]")
    print()
    print("  So gravity on the hand is about 2% of holding torque, the same")
    print("  order as the acceleration torque tools/motion_check.py computes.")
    print("  Nothing on the belt side is close to a limit. Tooth skip under")
    print("  load is not the risk; a slack belt is.")

    heading("What this changes about the software")
    print("  Nothing, if it is kept 1:1 -- and it should be.")
    print()
    print("  docs/PROTOCOL.md states as a fact that 3200 microsteps is one")
    print("  revolution of a hand, because every hand is mounted directly on its")
    print("  motor shaft. A 1:1 belt keeps that true. Any reduction makes the")
    print("  document wrong, changes steps_per_rev for all six, and buys")
    print("  resolution the eye cannot use: one microstep is already 0.1125 deg,")
    print("  which is 0.226 mm at the tip of a 115 mm hand.")
    print()
    print("  What option D does add is a failure mode the coaxial stack does not")
    print("  have. A toothed belt that skips one tooth moves the hand by")
    print(
        "  %.1f deg -- %d microsteps -- in one event."
        % (360.0 / PULLEY_TEETH, round(3200.0 / PULLEY_TEETH))
    )
    print("  With no encoder and no home sensor, nothing detects that; it looks")
    print("  exactly like a hand that is where it says it is. Direct drive can")
    print("  only ever lose a microstep at a time. Six belts to tension is the")
    print("  cost CABINET-FIT names; six ways to lose 18 degrees at once is the")
    print("  cost it does not.")

    heading("Verdict")
    failures = [f for f in tube_findings + depth_findings + layout_findings if not f.ok]
    print("  Depth: option D works, and comfortably -- %.0f mm against option A's"
          % motor_envelope_depth_mm())
    print("  %.0f mm and the cabinet's %.0f mm. Belts, pulleys and torques are all"
          % (OPTION_A_DEPTH_MM, CABINET_DEPTH_MM))
    print("  ordinary.")
    print()
    if failures:
        print("  %d check%s failed:" % (len(failures), "" if len(failures) == 1 else "s"))
        for finding in failures:
            print("    * %s -- %s" % (finding.title, finding.detail))
        print()
    print("  The problem is the nesting, and option A has it too. Six layers of")
    print("  K&S telescoping brass leave %.3f mm of radial clearance between"
          % ks_radial_clearance_mm())
    print("  layers, which will not take a bearing of any kind, so every tube")
    print("  runs on its neighbours over the whole overlap. In an open-loop")
    print("  clock with no sensors that is the worst kind of fault: one hand")
    print("  dragging another is invisible, and it would show up as hands that")
    print("  slowly agree with each other.")
    print()
    print("  Run this again with --radial-clearance 1.0 to see what a bushed")
    print("  stack costs in hub diameter. That is the design decision option D")
    print("  actually turns on, and it is the one nobody has made.")
    print()
    print("  UNTESTED, UNBUILT, AND NOT A DESIGN. No tube has been cut, no")
    print("  pulley sourced and no belt measured. Every allowance above is")
    print("  marked as one. Argue with the numbers before buying anything.")
    return len(failures)


def main(argv=None):
    """Print the study.  Exit non-zero if a check failed."""
    parser = argparse.ArgumentParser(
        description="Feasibility arithmetic for option D, the belt-driven tube stack."
    )
    parser.add_argument(
        "--radial-clearance",
        type=float,
        default=None,
        metavar="MM",
        help="radial space per layer for a bearing; default is K&S telescoping fit",
    )
    parser.add_argument(
        "--overlap",
        type=float,
        default=100.0,
        metavar="MM",
        help="how far the tubes run inside each other, default 100",
    )
    args = parser.parse_args(argv)
    failures = report(args.radial_clearance, args.overlap)
    print()
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
