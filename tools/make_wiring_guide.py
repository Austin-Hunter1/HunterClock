#!/usr/bin/env python3
"""Generate the final-hookup guide: the last fifteen wires, for someone else to run.

Austin's dad is doing the last step of the motor wiring: all three boards are
built and the drivers' current limits are set, and what is left is fifteen free
wire ends from the driver board landing in the Freenove breakout the Pico sits
in.  Twelve STEP/DIR, one shared ENABLE, one 3V3 and one GND.

This script writes ``docs/final-hookup.html`` and renders
``docs/final-hookup.pdf`` from it.  It is a generator rather than a hand-written
page for one reason: the pin map is imported from ``firmware/pico/main.py``, the
same table the firmware drives its pins from, so the guide cannot tell him to
land GP2 somewhere the firmware does not use it.  :func:`check` fails the build
if the two ever disagree.

    python tools/make_wiring_guide.py            # html + pdf
    python tools/make_wiring_guide.py --no-pdf   # html only

UNTESTED ON HARDWARE as a procedure: the pin numbers are the firmware's own and
the warnings come from ``docs/build-board.html``, but nobody has followed these
steps with a meter in their hand.  It is written as instructions to follow, not
as a record of anything observed.
"""

from __future__ import annotations

import argparse
import html
import sys
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PICO_DIR = REPO_ROOT / "firmware" / "pico"
for _p in (str(PICO_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import main as firmware  # noqa: E402  (firmware/pico/main.py)

from tools.bench import CHANNELS, MICROSTEPS_PER_REV  # noqa: E402

OUT_HTML = REPO_ROOT / "docs" / "final-hookup.html"
OUT_PDF = REPO_ROOT / "docs" / "final-hookup.pdf"

#: The wire colours actually used on the bench.  (name, fill, dark text?)
#: White and grey get an outline or they vanish on paper.
COLOURS = {
    "blue": ("blue", "#1f5b9e", False),
    "white": ("white", "#ffffff", True),
    "purple": ("purple", "#6b3fa0", False),
    "grey": ("grey", "#9aa5b0", True),
    "green": ("green", "#2a7d4f", False),
    "orange": ("orange", "#cc6a15", False),
    "yellow": ("yellow", "#e3b505", True),
}

#: STEP/DIR colours alternate by driver: odd drivers blue/white, even drivers
#: purple/grey, with STEP the first of each pair.  Six drivers, two colour
#: pairs, so each colour is used three times -- see the warning in the guide.
PAIR_ODD = ("blue", "white")
PAIR_EVEN = ("purple", "grey")

#: Pico physical pins that are not ours to touch, with why.
PIN_3V3_EN = 37
PIN_3V3_OUT = 36
PIN_GND = 38


def check():
    """Fail loudly if this guide and the firmware disagree about a pin."""
    assert len(CHANNELS) == len(firmware.STEP_DIR_PINS) == 6
    for ch, _person, _driver, _motor, step, _sp, direction, _dp in CHANNELS:
        assert (step, direction) == firmware.STEP_DIR_PINS[ch], ch
    assert firmware.ENABLE_PIN == 14, firmware.ENABLE_PIN
    # Every signal is on the Pico's pin-1-to-20 side; the two power wires are
    # on the other.  The guide leans on that, so assert it.
    for _ch, _p, _d, _m, _s, step_pin, _dd, dir_pin in CHANNELS:
        assert step_pin <= 20 and dir_pin <= 20
    assert PIN_3V3_OUT > 20 and PIN_GND > 20


def enable_pin_number():
    """Physical pin for GP14, the shared ENABLE."""
    return 19  # GP14; see the table in firmware/pico/main.py


# -- the wire list ------------------------------------------------------------


class Wire:
    """One of the fifteen.

    Args:
        number: 1-15, the order the guide lands them in.
        what: Short name, e.g. ``"Driver 1 STEP"``.
        gp: Breakout silkscreen label, e.g. ``"GP2"``.
        pin: Pico physical pin number.
        far_end: Where the other end already is, for the meter check.
        beeps_on: What continuity proves it is this wire.
        colour: Key into :data:`COLOURS` -- the colour of the actual wire.
        kind: ``"signal"``, ``"enable"``, ``"power"`` or ``"gnd"``.
        danger: True when getting this one wrong damages something.
    """

    def __init__(self, number, what, gp, pin, far_end, beeps_on, kind,
                 colour=None, danger=False):
        self.colour = colour
        self.number = number
        self.what = what
        self.gp = gp
        self.pin = pin
        self.far_end = far_end
        self.beeps_on = beeps_on
        self.kind = kind
        self.danger = danger


def wire_list():
    """The fifteen wires, in the order the guide lands them."""
    wires = [
        Wire(
            1,
            "Ground (the star point)",
            "GND",
            PIN_GND,
            "the power board's GND rail",
            "the GND rail on the power board and on the driver board, and both "
            "GND pins of every driver",
            "gnd",
            colour="green",
            danger=True,
        ),
        Wire(
            2,
            "3.3 V logic supply",
            "3V3(OUT)",
            PIN_3V3_OUT,
            "the driver board's +3V3 rail",
            "the +3V3 rail, every driver's VDD pin, and the five bridged pins "
            "(MS1, MS2, MS3, RESET, SLEEP) on every driver",
            "power",
            colour="yellow",
            danger=True,
        ),
        Wire(
            3,
            "ENABLE, all six drivers",
            "GP14",
            enable_pin_number(),
            "the ENABLE pin of all six drivers, daisy-chained",
            "the ENABLE pin of ALL SIX drivers. That is how you know you have "
            "the right wire: it is the only one that beeps on all six",
            "enable",
            colour="orange",
        ),
    ]
    number = 4
    for ch, person, driver, _motor, step_gp, step_pin, dir_gp, dir_pin in CHANNELS:
        step_colour, dir_colour = PAIR_ODD if driver % 2 else PAIR_EVEN
        wires.append(
            Wire(
                number,
                "Driver %d STEP (%s)" % (driver, person),
                "GP%d" % step_gp,
                step_pin,
                "driver %d, STEP pin (row N+6)" % driver,
                "driver %d's STEP pin only" % driver,
                "signal",
                colour=step_colour,
            )
        )
        wires.append(
            Wire(
                number + 1,
                "Driver %d DIR (%s)" % (driver, person),
                "GP%d" % dir_gp,
                dir_pin,
                "driver %d, DIR pin (row N+7)" % driver,
                "driver %d's DIR pin only" % driver,
                "signal",
                colour=dir_colour,
            )
        )
        number += 2
        assert ch == driver - 1
    return wires


# -- the Pico pinout card -----------------------------------------------------

#: Every Pico pin, 1-40, as (label, kind).  kind drives the colour.
#: From the RP2040 Pico datasheet pinout; only the ones this build uses are
#: described, the rest are named and dimmed.
PICO_PINS = {
    1: ("GP0", "unused"),
    2: ("GP1", "unused"),
    3: ("GND", "gndpin"),
    4: ("GP2", "signal"),
    5: ("GP3", "signal"),
    6: ("GP4", "signal"),
    7: ("GP5", "signal"),
    8: ("GND", "gndpin"),
    9: ("GP6", "signal"),
    10: ("GP7", "signal"),
    11: ("GP8", "signal"),
    12: ("GP9", "signal"),
    13: ("GND", "gndpin"),
    14: ("GP10", "signal"),
    15: ("GP11", "signal"),
    16: ("GP12", "signal"),
    17: ("GP13", "signal"),
    18: ("GND", "gndpin"),
    19: ("GP14", "enable"),
    20: ("GP15", "unused"),
    21: ("GP16", "unused"),
    22: ("GP17", "unused"),
    23: ("GND", "gndpin"),
    24: ("GP18", "unused"),
    25: ("GP19", "unused"),
    26: ("GP20", "unused"),
    27: ("GP21", "unused"),
    28: ("GND", "gndpin"),
    29: ("GP22", "unused"),
    30: ("RUN", "unused"),
    31: ("GP26", "unused"),
    32: ("GP27", "unused"),
    33: ("AGND", "gndpin"),
    34: ("GP28", "unused"),
    35: ("ADC_VREF", "unused"),
    36: ("3V3(OUT)", "power"),
    37: ("3V3_EN", "forbidden"),
    38: ("GND", "gnd"),
    39: ("VSYS", "unused"),
    40: ("VBUS", "unused"),
}


def pin_notes(wires):
    """Pin number -> (what to land on it, colour key), for the pinout card."""
    notes = {}
    for wire in wires:
        if wire.kind == "signal":
            notes[wire.pin] = (wire.what, wire.colour)
        elif wire.kind == "enable":
            notes[wire.pin] = ("ENABLE \u2014 all six drivers", wire.colour)
        elif wire.kind == "power":
            notes[wire.pin] = ("3.3 V to the driver board", wire.colour)
        elif wire.kind == "gnd":
            notes[wire.pin] = ("GND to the power board", wire.colour)
    notes[PIN_3V3_EN] = ("NEVER CONNECT", None)
    return notes


def swatch(colour_key, x, y, w=22, h=13):
    """A colour chip, outlined so white and grey survive on paper."""
    _name, fill, _dark = COLOURS[colour_key]
    return (
        '<rect class="sw" x="%s" y="%s" width="%s" height="%s" rx="2.5" '
        'style="fill:%s"/>' % (x, y, w, h, fill)
    )


def pinout_svg(wires):
    """The hero diagram: the Pico with every pin named and the used ones called out."""
    notes = pin_notes(wires)
    rows, row_h = 20, 29
    top = 74
    body_x, body_w = 392, 224
    height = top + rows * row_h + 92
    width = 1015

    def y_of(pin):
        if pin <= 20:
            return top + (pin - 0.5) * row_h
        return top + (40 - pin + 0.5) * row_h

    # The drawing only uses x=82..930 of the nominal width; cropping the empty
    # margins makes everything ~18% larger for the same page width, which
    # matters because this is the one page that gets printed and squinted at.
    out = [
        '<svg viewBox="20 0 %d %d" role="img" '
        'aria-label="Raspberry Pi Pico pinout showing the fifteen connections">'
        % (width - 30, height),
        "<title>Pico pinout for the final hookup</title>",
    ]
    # body + USB tab
    out.append(
        '<rect class="body" x="%d" y="%d" width="%d" height="%d" rx="10"/>'
        % (body_x, top - 30, body_w, rows * row_h + 44)
    )
    out.append(
        '<rect class="usb" x="%d" y="%d" width="56" height="20" rx="3"/>'
        % (body_x + body_w / 2 - 28, top - 40)
    )
    out.append(
        '<text class="usbt" x="%d" y="%d" text-anchor="middle">USB</text>'
        % (body_x + body_w / 2, top - 44)
    )
    # Vertical, down the gap between the two pin columns, so it cannot collide
    # with the pads however long the board's name is.  One line only: the
    # caption above the diagram already says which breakout it sits in.
    mid_x = body_x + body_w / 2
    mid_y = top + rows * row_h / 2
    out.append(
        '<text class="boardname" x="%d" y="%d" text-anchor="middle" '
        'transform="rotate(-90 %d %d)">Raspberry Pi Pico</text>'
        % (mid_x, mid_y + 5, mid_x, mid_y)
    )

    for pin in range(1, 41):
        label, kind = PICO_PINS[pin]
        y = y_of(pin)
        left = pin <= 20
        entry = notes.get(pin)
        note, colour_key = entry if entry else (None, None)
        cls = kind
        pad_x = body_x + 9 if left else body_x + body_w - 9 - 50
        # The pin pad carries the wire's own colour, so the picture and the
        # bundle on the bench look the same.
        if colour_key:
            _name, fill, dark = COLOURS[colour_key]
            pad_fill = ' style="fill:%s"' % fill
            num_fill = ' style="fill:%s"' % ("#16202a" if dark else "#ffffff")
        else:
            pad_fill = num_fill = ""
        out.append(
            '<rect class="pad %s" x="%d" y="%d" width="50" height="20" rx="3"%s/>'
            % (cls, pad_x, y - 10, pad_fill)
        )
        out.append(
            '<text class="padn %s" x="%d" y="%d" text-anchor="middle"%s>%d</text>'
            % (cls, pad_x + 25, y + 5, num_fill, pin)
        )
        lab_x = body_x - 9 if left else body_x + body_w + 9
        anchor = "end" if left else "start"
        out.append(
            '<text class="silk %s" x="%d" y="%d" text-anchor="%s">%s</text>'
            % (cls, lab_x, y + 5, anchor, html.escape(label))
        )
        if note:
            # swatch, then the callout
            if colour_key:
                sw_x = body_x - 104 if left else body_x + body_w + 92
                out.append(swatch(colour_key, sw_x, y - 7))
                text_x = body_x - 112 if left else body_x + body_w + 120
                name = COLOURS[colour_key][0]
                label_text = "%s \u2014 %s" % (note, name)
            else:
                text_x = body_x - 92 if left else body_x + body_w + 92
                label_text = "\u2718 %s" % note
            out.append(
                '<line class="lead %s" x1="%d" y1="%d" x2="%d" y2="%d"/>'
                % (
                    cls,
                    body_x - 84 if left else body_x + body_w + 84,
                    y,
                    body_x - 92 if left else body_x + body_w + 92,
                    y,
                )
            )
            out.append(
                '<text class="note %s" x="%d" y="%d" text-anchor="%s">%s</text>'
                % (cls, text_x, y + 5, anchor, html.escape(label_text))
            )
    # legend: the colour code itself, on two rows so the chips stay big
    legend_y = top + rows * row_h + 36
    rows_of_items = (
        (
            ("blue", "STEP, drivers 1 / 3 / 5"),
            ("white", "DIR, drivers 1 / 3 / 5"),
            ("purple", "STEP, drivers 2 / 4 / 6"),
            ("grey", "DIR, drivers 2 / 4 / 6"),
        ),
        (
            ("orange", "ENABLE, all six drivers"),
            ("yellow", "3.3 V logic"),
            ("green", "GND"),
        ),
    )
    for row_index, items in enumerate(rows_of_items):
        x = 70
        y = legend_y + row_index * 26
        for key, text in items:
            out.append(swatch(key, x, y - 11, 22, 14))
            out.append(
                '<text class="leg" x="%d" y="%d">%s</text>'
                % (x + 29, y, html.escape(text))
            )
            x += 40 + len(text) * 7.6
    out.append("</svg>")
    return "\n".join(out)


def topology_svg():
    """Where the fifteen wires run, and what is already done."""
    return """<svg viewBox="0 0 980 290" role="img" aria-label="The fifteen wires between the breakout and the driver board">
<title>What is left to connect</title>
<rect class="box done" x="24" y="44" width="200" height="130" rx="8"/>
<text class="bt" x="124" y="76" text-anchor="middle">Power board</text>
<text class="bs" x="124" y="98" text-anchor="middle">12 V in, bulk caps,</text>
<text class="bs" x="124" y="114" text-anchor="middle">star ground</text>
<text class="tagok" x="124" y="146" text-anchor="middle">BUILT</text>

<rect class="box done" x="390" y="24" width="210" height="250" rx="8"/>
<text class="bt" x="495" y="56" text-anchor="middle">Driver board</text>
<text class="bs" x="495" y="78" text-anchor="middle">6 &#215; A4988, caps,</text>
<text class="bs" x="495" y="94" text-anchor="middle">motor headers,</text>
<text class="bs" x="495" y="110" text-anchor="middle">Vref already set</text>
<text class="tagok" x="495" y="142" text-anchor="middle">BUILT</text>
<text class="bs" x="495" y="178" text-anchor="middle">15 wires soldered in,</text>
<text class="bs" x="495" y="194" text-anchor="middle">free ends waiting</text>

<rect class="box todo" x="762" y="44" width="196" height="130" rx="8"/>
<text class="bt" x="860" y="76" text-anchor="middle">Pico + breakout</text>
<text class="bs" x="860" y="98" text-anchor="middle">Freenove universal</text>
<text class="bs" x="860" y="114" text-anchor="middle">breakout, USB to the Pi</text>
<text class="tagtodo" x="860" y="146" text-anchor="middle">YOUR JOB</text>

<path class="w12 hot" d="M224 86 H390"/>
<text class="wl" x="307" y="76" text-anchor="middle">12 V</text>
<path class="w12 gndw" d="M224 132 H390"/>
<text class="wl" x="307" y="150" text-anchor="middle">GND</text>

<path class="wire sig" d="M600 92 C 680 92, 690 100, 762 100"/>
<text class="wl" x="681" y="78" text-anchor="middle">12 &#215; STEP / DIR</text>
<text class="bs" x="681" y="94" text-anchor="middle">blue &#183; white &#183; purple &#183; grey</text>
<path class="wire enw" d="M600 128 H762"/>
<text class="wl" x="681" y="120" text-anchor="middle">1 &#215; ENABLE &#183; orange</text>
<path class="wire pwrw" d="M600 166 C 680 166, 690 142, 762 142"/>
<text class="wl" x="681" y="182" text-anchor="middle">1 &#215; 3.3 V &#183; yellow</text>
<path class="wire gnew" d="M600 206 C 690 206, 700 160, 762 160"/>
<text class="wl" x="681" y="222" text-anchor="middle">1 &#215; GND &#183; green</text>

<text class="bs" x="681" y="262" text-anchor="middle">fifteen free ends, one screw terminal each</text>
<text class="bs" x="307" y="262" text-anchor="middle">already connected &#8212; leave alone</text>
</svg>"""


# -- the page ------------------------------------------------------------------

STYLE = """
:root{
  --bg:#ffffff; --panel:#ffffff; --sunk:#f1f4f7;
  --fg:#16202a; --muted:#5c6c7a; --rule:#d2dae1;
  --brass:#9a6a1c; --signal:#1f5b9e; --hot:#a82e1b; --ok:#2a6b48;
  --purple:#6b3fa0;
  --font-sans:"IBM Plex Sans",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --font-mono:"IBM Plex Mono",ui-monospace,"SF Mono",Menlo,Consolas,monospace;
  color-scheme:light;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:var(--font-sans);
  font-size:17.5px;line-height:1.62;-webkit-text-size-adjust:100%}
.wrap{max-width:60rem;margin:0 auto;padding:2.2rem 16px 4rem}
h1,h2,h3{font-weight:600;text-wrap:balance;line-height:1.2;margin:0}
h1{font-size:clamp(1.9rem,5vw,2.5rem);letter-spacing:-.02em}
h2{font-size:clamp(1.25rem,3.2vw,1.55rem);margin-top:2.6rem;padding-top:1rem;
  border-top:1px solid var(--rule)}
h3{font-size:1.02rem;margin-top:1.5rem}
p,ul,ol{margin:.8rem 0}
ul,ol{padding-left:1.35rem}
li{margin:.35rem 0}
a{color:var(--signal)}
.lede{font-size:1.18rem;color:var(--muted);max-width:46rem;margin-top:.6rem}
.eyebrow{font-family:var(--font-mono);font-size:.78rem;letter-spacing:.14em;
  text-transform:uppercase;color:var(--brass);margin-bottom:.45rem}
code,.m{font-family:var(--font-mono);font-size:.92em}
code{background:var(--sunk);padding:.1em .35em;border-radius:3px}
pre{background:var(--sunk);border:1px solid var(--rule);border-radius:5px;
  padding:.8rem 1rem;overflow-x:auto;font-family:var(--font-mono);font-size:.95rem;
  line-height:1.55}
pre code{background:none;padding:0}
.scroll{overflow-x:auto;margin:1rem 0}
table{border-collapse:collapse;width:100%;font-size:.95rem}
th,td{text-align:left;padding:.42rem .6rem;border-bottom:1px solid var(--rule);
  vertical-align:top}
th{font-family:var(--font-mono);font-size:.74rem;letter-spacing:.08em;
  text-transform:uppercase;color:var(--muted);font-weight:500;
  border-bottom:1.5px solid var(--fg)}
td.n{font-family:var(--font-mono);font-variant-numeric:tabular-nums;white-space:nowrap}
td.blank{background:var(--sunk);min-width:4.5rem}
tbody tr.sep td{border-top:1.5px solid var(--rule)}
.card{background:var(--panel);border:1px solid var(--rule);border-radius:6px;
  padding:1rem 1.2rem;margin:1.1rem 0}
.card h3{margin-top:0}
.warn{border-left:4px solid var(--hot);background:#fdf5f3}
.note{border-left:4px solid var(--brass);background:#fdfaf4}
.good{border-left:4px solid var(--ok);background:#f4faf6}
.stop{border:2px solid var(--hot);background:#fdf5f3;border-radius:6px;
  padding:1rem 1.2rem;margin:1.3rem 0}
.stop h3{color:var(--hot)}
.step{border:1px solid var(--rule);border-radius:6px;margin:1.3rem 0;overflow:hidden;
  break-inside:avoid}
.step>.head{background:var(--sunk);padding:.6rem 1.1rem;border-bottom:1px solid var(--rule);
  display:flex;gap:.8rem;align-items:baseline}
.step>.head .num{font-family:var(--font-mono);font-weight:600;color:var(--brass);
  font-size:.95rem;white-space:nowrap}
.step>.head .ttl{font-weight:600;font-size:1.08rem}
.step>.head .when{margin-left:auto;font-family:var(--font-mono);font-size:.78rem;
  color:var(--muted);white-space:nowrap}
.step>.body{padding:.3rem 1.1rem 1rem}
.toc{background:var(--sunk);border:1px solid var(--rule);border-radius:6px;
  padding:.9rem 1.2rem;margin:1.8rem 0}
.toc ol{margin:.3rem 0}
.toc a{text-decoration:none}
.foot{margin-top:3rem;padding-top:1rem;border-top:1px solid var(--rule);
  color:var(--muted);font-size:.86rem}
.dia{margin:1.3rem 0}
.dia svg{display:block;width:100%;height:auto}
.key{display:flex;flex-wrap:wrap;gap:.3rem 1rem;font-size:.9rem;color:var(--muted)}
/* pinout card */
svg .body{fill:#2a3742;stroke:#1b2630;stroke-width:1.5}
svg .usb{fill:#9aa7b2;stroke:#6d7b87}
svg .usbt{font-family:var(--font-mono);font-size:10px;fill:var(--muted)}
svg .boardname{font-family:var(--font-sans);font-size:15.5px;font-weight:600;fill:#dfe7ee}
svg .boardsub{font-family:var(--font-sans);font-size:10.5px;fill:#9fb0bf}
svg .pad{fill:#4a5a67;stroke:none}
svg .pad.forbidden{fill:var(--hot)}
svg .padn{font-family:var(--font-mono);font-size:13px;font-weight:600;fill:#e9eff4}
svg .padn.unused,svg .padn.gndpin{fill:#c3cdd6}
svg .silk{font-family:var(--font-mono);font-size:13.5px;fill:var(--fg)}
svg .silk.unused,svg .silk.gndpin{fill:#9aa7b2}
svg .silk.signal,svg .silk.enable,svg .silk.power,svg .silk.gnd{font-weight:600}
svg .silk.forbidden{fill:var(--hot);font-weight:600}
svg .note{font-family:var(--font-sans);font-size:14px;fill:var(--fg)}
svg .note.forbidden{fill:var(--hot);font-weight:700}
svg .note.enable,svg .note.power,svg .note.gnd{font-weight:600}
svg .lead{stroke:var(--rule);stroke-width:1}
svg .lead.forbidden{stroke:var(--hot)}
svg .sw{stroke:#5c6c7a;stroke-width:1}
.chip{display:inline-block;width:1.15em;height:.8em;border-radius:2px;
  border:1px solid #5c6c7a;margin-right:.4em;vertical-align:-1px}
td.swatchcell{white-space:nowrap}
.care{display:inline-block;margin-left:.4em;padding:0 .4em;border-radius:3px;
  background:var(--hot);color:#fff;font-size:.72rem;font-weight:600;
  letter-spacing:.03em;vertical-align:1px}
svg .leg{font-family:var(--font-sans);font-size:13px;fill:var(--muted)}
/* topology */
svg .box{fill:var(--panel);stroke-width:1.5}
svg .box.done{stroke:var(--rule)} svg .box.todo{stroke:var(--signal);stroke-width:2.5}
svg .bt{font-family:var(--font-sans);font-size:15px;font-weight:600;fill:var(--fg)}
svg .bs{font-family:var(--font-sans);font-size:12px;fill:var(--muted)}
svg .tagok{font-family:var(--font-mono);font-size:11.5px;letter-spacing:.12em;fill:var(--ok)}
svg .tagtodo{font-family:var(--font-mono);font-size:11.5px;letter-spacing:.12em;
  fill:var(--signal);font-weight:600}
svg .wl{font-family:var(--font-mono);font-size:11.5px;fill:var(--muted)}
svg .wire,svg .w12{fill:none;stroke-width:2.6;stroke-linecap:round}
svg .w12{stroke-width:3.4}
svg .sig{stroke:var(--signal)} svg .gndw{stroke:#444} svg .hot{stroke:var(--hot)}
/* the five wires still to run, in the colours they actually are */
svg .enw{stroke:#cc6a15} svg .pwrw{stroke:#c9a004} svg .gnew{stroke:#2a7d4f}
@media print{
  @page{size:letter;margin:14mm 12mm}
  /* The pinout card is the page that gets printed and squinted at, and it is
     a wide drawing. On a portrait page its labels come out around 6pt; its
     own landscape page buys 40% and makes them comfortable. */
  @page land{size:letter landscape;margin:10mm}
  .landscape{page:land;break-before:page;break-after:page;margin:0}
  body{font-size:11.5pt}
  .wrap{max-width:none;padding:0}
  /* Only the two sections worth having start cleanly get their own page: the
     worksheet, which gets torn out and carried to the bench, and the steps.
     Breaking before every heading left half-empty pages. */
  h2{break-after:avoid}
  h2#worksheet,h2#steps{break-before:page;margin-top:0;padding-top:0;border-top:0}
  h3{break-after:avoid}
  .step,.card,.stop,table,pre,.dia{break-inside:avoid}
  .toc{break-inside:avoid}
  a{color:var(--fg);text-decoration:none}
  tbody tr:hover{background:none}
}
"""


def esc(text):
    """HTML-escape."""
    return html.escape(str(text))


def wire_table(wires):
    """The worksheet: one row per wire, with the colour code and boxes to tick."""
    rows = []
    for wire in wires:
        classes = ["sep"] if wire.number == 4 else []
        danger = '<span class="care">care</span>' if wire.danger else ""
        name, fill, _dark = COLOURS[wire.colour]
        chip = (
            '<span class="chip" style="background:%s"></span>%s' % (fill, esc(name))
        )
        rows.append(
            '<tr class="%s">'
            '<td class="n">%d</td>'
            "<td>%s%s</td>"
            '<td class="n swatchcell">%s</td>'
            '<td class="n"><strong>%s</strong></td>'
            '<td class="n">%d</td>'
            "<td>%s</td>"
            '<td class="blank"></td><td class="blank"></td>'
            "</tr>"
            % (
                " ".join(classes),
                wire.number,
                esc(wire.what),
                danger,
                chip,
                esc(wire.gp),
                wire.pin,
                esc(wire.far_end),
            )
        )
    return (
        '<div class="scroll"><table>'
        "<thead><tr>"
        "<th>#</th><th>What it is</th><th>Wire colour</th>"
        "<th>Breakout terminal</th>"
        "<th>Pico pin</th><th>Where its other end already is</th>"
        "<th>Landed</th><th>Tug&nbsp;tested</th>"
        "</tr></thead><tbody>%s</tbody></table></div>" % "".join(rows)
    )


def identify_table(wires):
    """What continuity proves each wire is the one you think it is."""
    rows = []
    for wire in wires:
        name, fill, _dark = COLOURS[wire.colour]
        rows.append(
            '<tr><td class="n">%d</td>'
            '<td class="n swatchcell"><span class="chip" style="background:%s"></span>%s</td>'
            '<td class="n"><strong>%s</strong></td><td>%s</td></tr>'
            % (wire.number, fill, esc(name), esc(wire.gp), esc(wire.beeps_on))
        )
    return (
        '<div class="scroll"><table>'
        "<thead><tr><th>#</th><th>Colour</th><th>Goes to</th>"
        "<th>Your meter beeps between this free end and&hellip;</th></tr></thead>"
        "<tbody>%s</tbody></table></div>" % "".join(rows)
    )


def trouble_table():
    """What to do when it does not work."""
    rows = (
        (
            "Nothing happens at all. No motor moves on any channel.",
            "ENABLE is one wire for all six. Meter GP14 (pin 19) to GND with the "
            "drivers enabled: it must read near 0 V, not 3.3 V. If it reads 3.3 V "
            "the firmware has not enabled them yet — the bench tool does that "
            "for you, so check it printed <em>drivers enabled</em>. If it reads "
            "0 V and still nothing moves, check the 12 V is actually on and that "
            "VMOT has it.",
        ),
        (
            "<code>bench.py info</code> says <em>no reply</em>.",
            "The Pico is not running the firmware. Unplug and replug the USB, "
            "then try again. If it still says nothing, the firmware needs "
            "re-flashing — that is Austin's job, not a wiring fault.",
        ),
        (
            "One motor buzzes or shudders and does not turn.",
            "One coil is wired the wrong way round, or a motor lead has come "
            "adrift. <strong>Power the 12 V off first.</strong> The pairs are "
            "RED with RED/WHITE and GREEN with GREEN/WHITE; each pair reads "
            "about 1.5 &#8486; across itself and open to the other pair.",
        ),
        (
            "The wrong hand moves when you test a channel.",
            "Two STEP/DIR wires are swapped. Harmless, and easy to find: run "
            "<code>wiggle</code> on each channel in turn and write down which "
            "motor actually moves. Then swap the pairs that are crossed. Nothing "
            "is damaged by this.",
        ),
        (
            "It turns, but the wrong way.",
            "Expected on some channels, and not a fault. Note which ones and "
            "tell Austin — the software has a direction setting per hand.",
        ),
        (
            "It turns, but the full revolution comes up short of the mark.",
            "Lost steps. Re-run the check with <code>--speed 200 --accel 400</code>. "
            "If that fixes it, say so — it means the motor cannot keep up at "
            "the bench speed and the software limit wants lowering.",
        ),
        (
            "A driver or a motor gets hot enough to be uncomfortable.",
            "<strong>Pull the 12 V out.</strong> Warm is normal; too hot to keep a "
            "finger on is not. Do not carry on. Tell Austin which channel.",
        ),
        (
            "Smoke, a smell, or a pop.",
            "<strong>Pull the 12 V out and the USB out.</strong> Stop for the day. "
            "Nothing else needs doing and nothing is made better by trying again.",
        ),
    )
    return (
        '<div class="scroll"><table>'
        "<thead><tr><th>What you see</th><th>What to do</th></tr></thead><tbody>%s</tbody>"
        "</table></div>"
        % "".join("<tr><td>%s</td><td>%s</td></tr>" % (a, b) for a, b in rows)
    )


def steps_html():
    """The procedure, as numbered cards."""
    steps = [
        (
            "0",
            "Before you touch anything",
            "5 min",
            """
<p>Three things must be true, and they stay true until the guide says otherwise:</p>
<ul>
  <li>the <strong>12&nbsp;V supply is unplugged from the wall</strong> — not switched off
      at a power strip, unplugged;</li>
  <li><strong>no motor is plugged into the driver board;</strong></li>
  <li>the <strong>USB cable from the Pico is unplugged</strong> too, for now.</li>
</ul>
<p>What you want on the bench:</p>
<ul>
  <li>the small screwdriver that came with the Freenove board;</li>
  <li>a multimeter that beeps for continuity;</li>
  <li>masking tape and a pen, for labelling the fifteen wires;</li>
  <li>the computer that talks to the Pico, with this project on it.</li>
</ul>
<p>Good light, and somewhere to put the board down flat. The whole job is about
an hour, and most of that is step 2.</p>
""",
        ),
        (
            "1",
            "Read these four rules once",
            "2 min",
            """
<div class="stop">
<h3>The four that break things</h3>
<ol>
  <li><strong>Never put a wire in the terminal marked 3V3_EN.</strong> It is pin 37,
      and on the board it sits <em>right between</em> the two terminals you do use
      — 3V3(OUT) at pin 36 and GND at pin 38. A wire there switches the Pico's
      3.3&nbsp;V regulator off and nothing works until it comes out. It is the single
      easiest mistake to make on this job, which is why it is rule one.</li>
  <li><strong>Never put 12&nbsp;V on any terminal of the Pico or the breakout.</strong>
      The Pico is powered by its USB cable and nothing else. 12&nbsp;V on a 3.3&nbsp;V
      or 5&nbsp;V terminal destroys it instantly.</li>
  <li><strong>Never plug or unplug a motor while the 12&nbsp;V is on.</strong> The coil
      has nowhere to dump its energy and it kills the driver chip. This is the
      commonest way these boards die. Power down, change the motor, power up.</li>
  <li><strong>ENABLE is one wire for all six drivers.</strong> There is no way to switch
      on just one channel. When the drivers are on, every motor that is plugged in
      is energised and will get warm.</li>
</ol>
</div>
<p>Getting a STEP or DIR wire in the wrong hole, by contrast, breaks nothing at all.
The worst that happens is that the wrong hand moves, and step 9 finds that in
seconds. So take your care over the three power wires and relax about the
twelve signal ones.</p>
""",
        ),
        (
            "2",
            "Identify all fifteen wires, and label them",
            "30 min",
            """
<p>Fifteen free ends are hanging off the driver board, and the colour code gets
you most of the way: green is ground, orange is ENABLE, yellow is the 3.3&nbsp;V,
and of the twelve signal wires the blues and purples are STEP while the whites and
greys are DIR.</p>
<p>What the colours <em>cannot</em> tell you is which driver a wire belongs to,
because each colour is used three times. That is what the meter is for, and the
quickest way is by pairs rather than by wires.</p>
<p>Set the meter to continuity &mdash; the setting with the
<span class="m">\u2022)))</span> symbol that beeps when the probes touch each
other. Then, for each driver in turn:</p>
<ol>
  <li>put one probe on that driver's <strong>STEP</strong> pin;</li>
  <li>touch the other probe to each blue wire (or each purple, for the
      even-numbered drivers) until one beeps;</li>
  <li>that is the pair. Its DIR partner is the white (or grey) wire running
      alongside it from the same place on the board &mdash; confirm it against the
      driver's DIR pin, which takes two seconds;</li>
  <li>write the driver number on a tape flag and wrap it round both wires.</li>
</ol>
<p>The three coloured wires are worth one confirming beep each, because it costs
nothing and they are the three that matter. The <strong>orange</strong> ENABLE wire
is the only one in the whole bundle that beeps on <em>all six</em> drivers' ENABLE
pins. The <strong>yellow</strong> 3.3&nbsp;V wire beeps on every driver's VDD pin
<em>and</em> on the little five-pin wire bridges. The <strong>green</strong> ground
beeps on the GND rail of both boards.</p>
<p>Half an hour here saves the kind of mistake that stays hidden &mdash; a pair
swapped now is invisible until a hand points the wrong way next month.</p>
""",
        ),
        (
            "3",
            "Land the ground wire first",
            "2 min",
            """
<p>Wire 1, into the terminal marked <strong>GND</strong> — Pico pin 38.</p>
<p>Ground goes first because it is the reference every other signal is measured
against. The Pico tells a driver &ldquo;step now&rdquo; by pulling a wire from 3.3&nbsp;V
down towards ground; if the two boards do not share a ground, there is no
&ldquo;down&rdquo; to pull it to and nothing works, however perfect the other fourteen
wires are.</p>
<p>The breakout has several terminals marked GND and electrically they are all the
same. Use the one nearest pin 38 so the pinout card keeps matching the board.</p>
<p><strong>How to land a wire:</strong> back the screw out until you can see the hole,
push about 6&nbsp;mm of bare wire all the way in so no bare metal shows outside,
then tighten until it is firm. Firm, not forced — these are small brass screws.
Then tug the wire gently. If it moves, it was not tight.</p>
""",
        ),
        (
            "4",
            "Land the 3.3 V wire — and mind its neighbour",
            "3 min",
            """
<p>Wire 2, into the terminal marked <strong>3V3(OUT)</strong> — Pico pin 36.</p>
<div class="stop">
<h3>Check the label twice before you tighten this one</h3>
<p>Pin 37 next door is <strong>3V3_EN</strong>. The names differ by three characters and
the terminals are 2.5&nbsp;mm apart. 3V3(OUT) is the one that <em>supplies</em>
3.3&nbsp;V; 3V3_EN switches the regulator off if anything is connected to it. Read
the silkscreen, not the position, and read it twice.</p>
</div>
<p>This one wire powers the logic side of all six drivers — their VDD pins and the
bridges that set them to sixteenth-stepping. The Pico's regulator can supply
300&nbsp;mA and six drivers want well under 100&nbsp;mA between them, so one wire is
plenty.</p>
""",
        ),
        (
            "5",
            "Land the ENABLE wire",
            "2 min",
            """
<p>Wire 3, into the terminal marked <strong>GP14</strong> — Pico pin 19.</p>
<p>This is the wire that lets the Pico turn all six drivers on and off together.
It is the last of the three that matter; from here on, a mistake costs you a
minute rather than a part.</p>
""",
        ),
        (
            "6",
            "Land the twelve STEP and DIR wires",
            "15 min",
            """
<p>Wires 4 to 15, one driver at a time. Do driver 1 completely, tick both rows,
then driver 2, and so on. Working in pairs down the table means a miscount shows
up as one wire left over rather than as twelve wires off by one.</p>
<p>The terminals run in order, which helps: GP2 and GP3 are driver&nbsp;1, GP4 and
GP5 are driver&nbsp;2, and so on up to GP12 and GP13 for driver&nbsp;6. In every
pair the <em>lower</em> number is STEP and the <em>higher</em> is DIR &mdash; which
is also blue or purple first, then white or grey.</p>
<p>A quick sanity check as you go: going down the row, the colours should repeat
<strong>blue, white, purple, grey, blue, white, purple, grey</strong> and so on. If
two of the same colour end up next to each other, a pair has been crossed.</p>
<p>Skip the terminals marked GND as you pass them — there are several down that
side of the board and none of them is wanted here.</p>
""",
        ),
        (
            "7",
            "Check your work with no power anywhere",
            "10 min",
            """
<p>Still nothing plugged in. The meter does all of this, and it is the cheapest
ten minutes in the job.</p>
<ol>
  <li><strong>Tug every one of the fifteen wires.</strong> Any that moves, re-do.</li>
  <li><strong>Look at the terminal next to pin 36 once more.</strong> Pin 37, 3V3_EN,
      must be empty.</li>
  <li><strong>3.3&nbsp;V to ground must be open.</strong> One probe on the 3V3(OUT)
      terminal, one on a GND terminal: the meter must <em>not</em> beep. If it does,
      something is shorted and finding it now saves a Pico.</li>
  <li><strong>12&nbsp;V to ground must be open.</strong> Same test on the driver board's
      +12V and GND rails. Must not beep.</li>
  <li><strong>Count the wires in the breakout: there should be exactly fifteen.</strong>
      Thirteen down the signal side, two on the other.</li>
</ol>
<p>If any of these is wrong, stop and send Austin a photo. Nothing is broken yet
and that is worth keeping.</p>
""",
        ),
        (
            "8",
            "USB only — first contact",
            "5 min",
            """
<p>Plug the Pico's USB cable into the computer. <strong>Leave the 12&nbsp;V
unplugged.</strong> Nothing can move: there is no motor power and no motor.</p>
<p>On the computer, in the project folder, run:</p>
<pre><code>python tools/bench.py info</code></pre>
<p>You are looking for four things in what it prints:</p>
<ul>
  <li><span class="m">protocol 1</span> — it is talking;</li>
  <li><span class="m">channels 6</span> — it knows about six motors;</li>
  <li><span class="m">drivers&nbsp;&nbsp;released</span> — nothing is energised, which is
      what you want before the 12&nbsp;V goes in;</li>
  <li>a list of six names, Becky to Micah, all at 0.</li>
</ul>
<p>It also prints the channel map — which name is on which driver and which pins
— which is handy to have on screen for the next steps.</p>
<p>If it says it cannot find the Pico or gets no reply, see the last section. Do
not go on to the 12&nbsp;V until this step works.</p>
""",
        ),
        (
            "9",
            "12 V on, still no motors",
            "5 min",
            """
<p>Plug the 12&nbsp;V supply in. Still no motors connected.</p>
<ul>
  <li>Measure each driver's <strong>VMOT</strong> pin against ground. All six should read
      about 12&nbsp;V.</li>
  <li>Measure each driver's <strong>VDD</strong> pin. All six should read about
      3.3&nbsp;V.</li>
  <li>Leave it alone for a minute, then feel each driver and each capacitor with
      the back of a finger. Everything should be cool or barely warm. Anything
      actually hot — pull the 12&nbsp;V out and stop.</li>
</ul>
<div class="card note">
<h3>The current limits are already set</h3>
<p>Austin says Vref was set on all six drivers before this guide, so there is
nothing to adjust. If you want to confirm one: logic on, 12&nbsp;V off, motor
disconnected, and measure between the little trim-pot screw and ground. On an
A4988 with an R100 sense resistor, 0.8&nbsp;A reads 0.64&nbsp;V. Do not turn the
pot.</p>
</div>
""",
        ),
        (
            "10",
            "One motor, and the first turn",
            "10 min",
            """
<p><strong>Unplug the 12&nbsp;V.</strong> Plug the first motor — Becky's, the big
NEMA&nbsp;23 on driver&nbsp;1 — into driver 1's four-pin header. Then plug the
12&nbsp;V back in.</p>
<p>Put a flag of masking tape on the motor shaft so you can see which way round it
is, and run:</p>
<pre><code>python tools/bench.py check --ch 0</code></pre>
<p>It will walk you through five small moves and ask after each one whether the
motor did it. Answer honestly — a <span class="m">n</span> is far more useful than a
hopeful <span class="m">y</span>. The five are:</p>
<ol>
  <li><strong>one full step, 1.8&deg;.</strong> Barely visible. The shaft should twitch,
      and it should not sit still buzzing.</li>
  <li><strong>the same step back.</strong> This is the direction wire being tested: it
      should return, not carry on the same way.</li>
  <li><strong>a quarter turn.</strong> Now it is obvious. Your tape flag should end up a
      clean 90&deg; round.</li>
  <li><strong>a quarter turn back.</strong> The flag should land where it started.</li>
  <li><strong>one full revolution.</strong> This is the one that matters. The flag must
      come back to exactly where it was. If it stops short, the motor is missing
      steps — see the last section.</li>
</ol>
<p>It finishes by putting the motor back to where it started and releasing the
drivers, so the motor goes slack and stops holding. If it prints
<em>did everything asked of it</em>, that channel is done.</p>
<p>It is worth knowing what this does <em>not</em> prove: nothing in this clock measures
where a hand really is. The Pico counts the pulses it sent out and believes the
hand followed them. The full revolution against your tape flag is the only check
that it actually did — which is why that step is in there and why answering it
accurately matters.</p>
""",
        ),
        (
            "11",
            "The other five, one at a time",
            "30 min",
            """
<p>For each of the remaining five:</p>
<ol>
  <li><strong>unplug the 12&nbsp;V;</strong></li>
  <li>plug the next motor into the next driver;</li>
  <li>plug the 12&nbsp;V back in;</li>
  <li>run the check for that channel.</li>
</ol>
<p>Channel numbers, in order:</p>
<pre><code>python tools/bench.py check --ch 1    # Evan,   driver 2, NEMA 23
python tools/bench.py check --ch 2    # Elijah, driver 3, NEMA 17
python tools/bench.py check --ch 3    # Caleb,  driver 4, NEMA 17
python tools/bench.py check --ch 4    # Austin, driver 5, NEMA 17
python tools/bench.py check --ch 5    # Micah,  driver 6, NEMA 17</code></pre>
<p>Powering down between each is tedious and it is the rule that keeps the
drivers alive. Six power cycles is cheaper than one dead driver.</p>
<p>If you would rather check which motor is on which channel before testing it,
this rocks one channel back and forth a few times so you can watch for it:</p>
<pre><code>python tools/bench.py wiggle --ch 2</code></pre>
<p>And this is the panic button at any point — it stops everything and releases
all six drivers:</p>
<pre><code>python tools/bench.py off</code></pre>
""",
        ),
        (
            "12",
            "What to tell Austin",
            "5 min",
            """
<p>For each of the six channels, one line: did it pass, which way did it turn, and
anything you had to change. The direction matters — some channels turning
backwards is expected and the software corrects for it, but only if it is written
down.</p>
<p>Then run this once at the end and send him what it prints:</p>
<pre><code>python tools/bench.py pos</code></pre>
<p>The number next to <span class="m">late</span> is the one he will want: it should be
0, and if it is not, the Pico is struggling to keep up and he needs to know.</p>
<p>Finally: <strong>unplug the 12&nbsp;V</strong> when you stop for the day. Leaving a
clock's drivers energised overnight does nothing useful and warms six motors for
no reason.</p>
""",
        ),
    ]
    out = []
    for num, title, when, body in steps:
        out.append(
            '<div class="step"><div class="head">'
            '<span class="num">Step %s</span><span class="ttl">%s</span>'
            '<span class="when">%s</span></div>'
            '<div class="body">%s</div></div>' % (num, esc(title), esc(when), body)
        )
    return "\n".join(out)


def build_html():
    """The whole page."""
    check()
    wires = wire_list()
    today = date.today().isoformat()
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Final Wiring: Pico to the Six Drivers</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap">
<style>%(style)s</style>
</head>
<body>
<div class="wrap">

<div class="eyebrow">Weasley Clock &middot; bench instructions &middot; %(today)s</div>
<h1>Final Wiring: the last fifteen wires</h1>
<p class="lede">All three boards are built and the drivers' current limits are set.
What is left is fifteen free wire ends from the driver board landing in fifteen
screw terminals on the Pico's breakout board &mdash; and then the first motor turns.
No soldering. About an hour.</p>

<div class="card good">
<h3>You cannot break this by getting a signal wire wrong</h3>
<p>Twelve of the fifteen wires are STEP and DIR signals. Put one in the wrong
terminal and the wrong hand moves, which the test in step&nbsp;10 shows you in
seconds and which costs nothing to fix. Only three wires &mdash; ground, 3.3&nbsp;V,
and the empty terminal next to them &mdash; can damage anything. Step&nbsp;1 is about
those three.</p>
</div>

<div class="card">
<h3>The colour code, in one place</h3>
<div class="scroll"><table style="min-width:0">
<tbody>
<tr><td class="swatchcell"><span class="chip" style="background:#1f5b9e"></span><strong>blue</strong></td>
    <td>STEP &mdash; drivers 1, 3, 5</td>
    <td class="swatchcell"><span class="chip" style="background:#6b3fa0"></span><strong>purple</strong></td>
    <td>STEP &mdash; drivers 2, 4, 6</td></tr>
<tr><td class="swatchcell"><span class="chip" style="background:#ffffff"></span><strong>white</strong></td>
    <td>DIR &mdash; drivers 1, 3, 5</td>
    <td class="swatchcell"><span class="chip" style="background:#9aa5b0"></span><strong>grey</strong></td>
    <td>DIR &mdash; drivers 2, 4, 6</td></tr>
<tr><td class="swatchcell"><span class="chip" style="background:#2a7d4f"></span><strong>green</strong></td>
    <td>ground &mdash; one wire</td>
    <td class="swatchcell"><span class="chip" style="background:#cc6a15"></span><strong>orange</strong></td>
    <td>ENABLE &mdash; one wire, all six drivers</td></tr>
<tr><td class="swatchcell"><span class="chip" style="background:#e3b505"></span><strong>yellow</strong></td>
    <td>3.3&nbsp;V logic &mdash; one wire</td>
    <td colspan="2" style="color:var(--muted)">Blue and purple are always STEP.
        White and grey are always DIR.</td></tr>
</tbody></table></div>
<p style="margin-bottom:0"><strong>Green, orange and yellow appear once each</strong>
&mdash; those three you can trust on sight. The other four colours are each used
three times, so they tell you <em>what</em> a wire is but not <em>which driver</em>
it belongs to. Step&nbsp;2 sorts that out with a meter.</p>
</div>

<div class="toc">
<strong>The order of it</strong>
<ol>
<li><a href="#what">What is left to do</a></li>
<li><a href="#pinout">The pinout card</a> &mdash; the one picture to keep open</li>
<li><a href="#worksheet">The wire list</a> &mdash; print this and tick it off</li>
<li><a href="#identify">Proving which wire is which</a></li>
<li><a href="#steps">The steps</a>, 0 to 12</li>
<li><a href="#trouble">When it does not work</a></li>
</ol>
</div>

<h2 id="what">What is left to do</h2>
<p>Three boards, and only one connection missing. The 12&nbsp;V side is finished
and the driver board is finished; the fifteen wires that carry signals between
the Pico and the drivers are soldered in at the driver end and loose at the other.
Those loose ends are the job.</p>
<div class="dia">%(topology)s</div>
<p>The counts: <strong>twelve</strong> STEP/DIR wires, two per driver.
<strong>One</strong> ENABLE, shared by all six. <strong>One</strong> 3.3&nbsp;V to power
the drivers' logic. <strong>One</strong> ground. Fifteen.</p>

<h2 id="pinout">The pinout card</h2>
<p>This is the picture to keep open while you work. Every terminal on the Pico is
here; the fifteen that get a wire are coloured, everything else is greyed out and
stays empty. The number in each pad is the physical pin number, which runs 1 to 20
down the left-hand side starting next to the USB socket, then 21 to 40 back up the
right.</p>
<p>The Freenove board prints the pin name next to every terminal. <strong>Match by
the printed name, not by counting terminals</strong> &mdash; that is the habit that
keeps you out of trouble on pin 37.</p>
<div class="dia landscape">%(pinout)s</div>
<div class="card note">
<h3>Two things the picture is telling you</h3>
<p><strong>All thirteen signal wires are down one side.</strong> Pins 4 to 19, the left
side as you look at the Pico with its USB socket at the top. The two power wires
are the only ones on the other side. If you find yourself reaching across the
board for a STEP wire, something is wrong.</p>
<p><strong>The forbidden terminal is between the two you want.</strong> 3V3(OUT) at
pin&nbsp;36, 3V3_EN at pin&nbsp;37, GND at pin&nbsp;38 &mdash; in that order, next to
each other. That is not a coincidence of the drawing; that is the real board.</p>
</div>

<h2 id="worksheet">The wire list</h2>
<p>Fifteen rows, in the order to do them. The last two columns are blank on
purpose: tick one when the wire is in and tightened, and the other when you have
tugged it and it held.</p>
%(worksheet)s
<p class="key"><span>One revolution of a hand is %(usteps)d microsteps &mdash; 200 full
steps at sixteenth-stepping, with the hand straight on the motor shaft.</span></p>

<h2 id="identify">Proving which wire is which</h2>
<div class="card warn">
<h3>The colours narrow it down to three. They do not identify a wire.</h3>
<p>There are six drivers and two colour pairs, so each colour is used
<strong>three times</strong>. A blue wire is the STEP of driver&nbsp;1,
driver&nbsp;3 <em>or</em> driver&nbsp;5, and nothing about the wire itself says
which. Same for white, purple and grey.</p>
<p>Only three wires are unique: <strong>green</strong> is ground,
<strong>orange</strong> is ENABLE and <strong>yellow</strong> is the 3.3&nbsp;V.
Those three you can trust on sight &mdash; and they happen to be the three where a
mistake costs a part, which is a convenient accident.</p>
</div>
<p>So the meter still has a job, but a smaller one than it looks. You do not have
to identify twelve wires: you have to work out which <em>driver</em> each pair of
wires goes to, which is six checks, and then the colour tells you which of that
pair is STEP and which is DIR. Blue and purple are always STEP; white and grey are
always DIR.</p>
<p>With the meter on continuity, each free end beeps against exactly one thing.
This is the table for step&nbsp;2.</p>
%(identify)s

<h2 id="steps">The steps</h2>
%(steps)s

<h2 id="trouble">When it does not work</h2>
%(trouble)s

<div class="card warn">
<h3>None of this has been done before</h3>
<p>No motor has ever been turned by this clock's electronics. The pin numbers in
this guide come straight out of the firmware that will be running on the Pico, and
the warnings come from the build notes for the boards, so they are as right as
paper can be &mdash; but these are instructions to follow, not a record of a job
anybody has finished. If something here does not match the board in front of you,
the board is right and this page is wrong. Stop and ask.</p>
</div>

<div class="foot">
Weasley Clock &middot; generated by <span class="m">tools/make_wiring_guide.py</span> on
%(today)s &middot; pin map taken from <span class="m">firmware/pico/main.py</span>.
Companion to <strong>Driver Board Build</strong> and <strong>Circuit Diagram Rev. 2</strong>,
which have the schematic and the soldering.
</div>

</div>
</body>
</html>
""" % {
        "style": STYLE,
        "today": today,
        "topology": topology_svg(),
        "pinout": pinout_svg(wires),
        "worksheet": wire_table(wires),
        "identify": identify_table(wires),
        "steps": steps_html(),
        "trouble": trouble_table(),
        "usteps": MICROSTEPS_PER_REV,
    }


def build_artifact_html():
    """The same guide, shaped for publishing as a claude.ai Artifact.

    Artifacts wrap the file in their own document skeleton, so this drops the
    doctype/head/body wrapper, and the side gutter has to clear a phone's
    system bars.  The page stays light-only on purpose: the colour chips have
    to read as the actual wire colours, and white and grey do not survive being
    re-themed.
    """
    page = build_html()
    body = page[page.index("<body>") + len("<body>"):page.index("</body>")]
    style = STYLE.replace(
        ".wrap{max-width:60rem;margin:0 auto;padding:2.2rem 16px 4rem}",
        ".wrap{max-width:60rem;margin:0 auto;padding-block:2.2rem 4rem;"
        "padding-left:max(16px,env(safe-area-inset-left,0px));"
        "padding-right:max(16px,env(safe-area-inset-right,0px))}",
    )
    return (
        "<title>Last Fifteen Wires</title>\n"
        '<meta name="claude:viewport-fit-sides" content="cover">\n'
        '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
        "family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:"
        'wght@400;500;600;700&display=swap">\n'
        "<style>%s</style>\n%s" % (style, body)
    )


def render_pdf(html_path, pdf_path):
    """Print the page to PDF with the bundled headless Chromium."""
    import subprocess

    script = """
const {chromium} = require('playwright');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto('file://%s', {waitUntil: 'load'});
  await page.emulateMedia({media: 'print'});
  await page.waitForTimeout(1200);
  await page.pdf({path: '%s', format: 'Letter', printBackground: true,
                  margin: {top: '14mm', bottom: '14mm', left: '12mm', right: '12mm'}});
  await browser.close();
})();
""" % (html_path, pdf_path)
    result = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise RuntimeError("PDF render failed:\n%s" % (result.stderr or result.stdout))


def main(argv=None):
    """Write the HTML, and the PDF unless asked not to."""
    parser = argparse.ArgumentParser(description="Generate the final-hookup guide.")
    parser.add_argument("--no-pdf", action="store_true", help="skip the PDF")
    parser.add_argument(
        "--artifact",
        metavar="PATH",
        help="also write the Artifact-shaped variant of the page to PATH",
    )
    args = parser.parse_args(argv)

    OUT_HTML.parent.mkdir(parents=True, exist_ok=True)
    OUT_HTML.write_text(build_html(), encoding="utf-8")
    print("wrote %s (%.1f kB)" % (OUT_HTML, OUT_HTML.stat().st_size / 1000))
    if args.artifact:
        target = Path(args.artifact)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(build_artifact_html(), encoding="utf-8")
        print("wrote %s (%.1f kB)" % (target, target.stat().st_size / 1000))
    if not args.no_pdf:
        render_pdf(OUT_HTML, OUT_PDF)
        print("wrote %s (%.1f kB)" % (OUT_PDF, OUT_PDF.stat().st_size / 1000))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
