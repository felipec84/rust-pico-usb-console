# Project instructions — rust-pico-usb-console

## Hardware verification

This firmware has a USB-CDC console over which you (or anyone) can drive
real hardware checks — don't guess whether a change works, check.

Before claiming a change is "hardware-verified" or "tested on the Pico":

```sh
uv run test/console_test.py --check
```

This does discovery only (no serial traffic) and exits 0 if exactly one
board on the USB VID:PID announces this firmware's product string
(`PRODUCT_NAME` in `src/main.rs`), 1 otherwise. The VID:PID is shared by every
project generated from this template, hence the product filter; two boards
with the same product (two copies of this firmware) still need `--port`. A 0
says the board runs a build of *this project*, not of *this commit*: `info`
gives the `git describe`. If it returns 1, say plainly that the change is
**not** hardware-tested rather than assuming success from a clean build —
`cargo build`/`clippy` only prove the code compiles, not that it behaves
correctly on the chip.

If a device **is** found, and the change is meaningful enough to warrant it:

```sh
./flash.sh                        # build + flash
uv run test/console_test.py       # exercises help/info/temp/uptime + the
                                   # DTR session-boundary behavior
```

Add `--include-bootsel` only if you intend to also verify the `bootsel`
command — it reboots the board into BOOTSEL and leaves it there, requiring
another `./flash.sh` afterward. Don't pass it by default.

**No Pico here? Felipe may offer one on another machine** (he gives the host;
don't store it). The recipe that worked on 2026-09-29: build here, `scp` the
**UF2** (`./flash.sh` leaves it next to the ELF, made by `elf2uf2-rs`), and on
that machine:

```sh
picotool save -a -f respaldo.uf2        # FIRST: back up whatever it runs (-a, full flash)
picotool load -f <firmware>.uf2 -x      # flash + run; -f reboots it into BOOTSEL itself
uv run console_test.py                  # copied over too
picotool load -f respaldo.uf2 -x        # LAST: leave it as you found it
```

Not the ELF: picotool v2.0.0 rejects it with *"failed validation - Unrecognized
ABI"* (measured here on 2026-12-17; picow-mqtt-prueba hit it too). Two
`picotool` traps measured on 2026-09-29: `save -p` fails with *"Cannot
determine the binary size"* on firmware it didn't tag, hence `-a` (whose
file is twice the flash: 4 MB for a 2 MB Pico, since a UF2 block carries 256
data bytes in 512 — not a bigger flash, measured 2026-12-17); and a
command issued right after another `-f` can hit *"returned an error:
rebooting"* — wait a few seconds and retry.

When you add your own console commands (per the README's "Using this as a
template" section), add a matching check to `test/console_test.py` in the
same change — the test script is meant to track whatever commands actually
exist, not just the four built-in examples.

## Commits

One commit per topic, but a fix travels **with** the test or instrumentation
that proved it — separated, the evidence commit explains nothing. Each commit
should build on its own (`cargo build --release`), so any one of them can be
reverted alone.

<!-- solo-plantilla: en master esta marca y la del final son un bloque liquid {% comment %}, así que la sección no baja a un proyecto generado (allá no hay develop/master) -->
## Branches

`develop` is the buildable reference (real names, what you build/flash/test
against). `master` is the cargo-generate template (has `{{product-name}}` /
`{{crate_name}}` / `{{manufacturer}}` placeholders, does not build). Work on
`develop`; never commit to `master` directly. See README.md for the full
merge flow.
<!-- /solo-plantilla -->
