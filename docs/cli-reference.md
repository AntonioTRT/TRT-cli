# TRT CLI Reference

Every `trt` command, its options, output and exit codes, for TRT-CLI 1.0.0 (Version 1.0.0 milestone,
2026-11-26). Installation and first steps: [README](../README.md).

## Contents

- [Workflow and help levels](#workflow-and-help-levels)
- [Concepts](#concepts)
- [Board discovery](#board-discovery): `discover`, `boards`
- [Board management](#board-management): `board info`, `board hwid`, `board mode`, `board update`, queries, `board capabilities`
- [Monitoring](#monitoring): `listen`, `board listen`
- [Development (STM32)](#development-stm32): `list-modes`, `build`, `flash`, `stm32 test`
- [Information](#information): `help`, `version`, `update`
- [Hidden commands](#hidden-commands)
- [Exit codes](#exit-codes)
- [Files and environment](#files-and-environment)

---

## Workflow and help levels

```text
trt discover            find the boards on the serial ports
trt boards              address, mode, HWID read / expected, status
trt board info 201      one board in detail
trt board hwid 201      which daughter board is connected
trt board mode 201      which mode is installed
trt board update 201    if MISMATCH: build, flash, reboot, verify
trt boards              confirm MATCH
trt listen              monitor the running board (Ctrl+C)
```

| Command | Shows |
|---|---|
| `trt` | Quick Start: the five workflow commands |
| `trt --help` | All visible commands grouped: Board Discovery, Board Management, Monitoring, Development, Information, each with a usage example |
| `trt help` | Full reference: concepts, reading MATCH / MISMATCH, typical workflow, heartbeat, commands |
| `trt help boards` | Only the available modes with their HWID, and the board commands |
| `trt <command> --help` | Options of one command |

---

## Concepts

| Term | Identifies | Example |
|---|---|---|
| **Address** (board address) | The TRT node: how the CLI reaches a board, the number in every board command (`ADDRESS`). Not a hardware identifier. | `201` |
| **HWID** | The daughter board: 4-bit family code read from ID pins at boot, shown as the pin pattern (bit 3 ... bit 0). | `0010` (= 2) |
| **Board ID** | The carrier board, to select its profile. **Future**: not implemented (planned: ADC resistor divider). | - |
| **Mode ID** | The firmware: mode `mode_<ID>_<name>`, the ID is the HWID the mode is written for, common to all platforms. | `mode_0002_analog` |

HWID codes (TRT_CHAINING_SPEC_v0.1, decision D-09) and modes:

| HWID | Mode | | HWID | Meaning |
|---|---|---|---|---|
| `0000` | `mode_0000_base` (Base Mode) | | `0001` | Self-describing module (descriptor), no mode |
| `0010` | `mode_0002_analog` | | `1000`-`1011` | Reserved families |
| `0011` | `mode_0003_keypad` | | `1100` | `mode_0012_blink` (experimental, never production) |
| `0100` | `mode_0004_encoder` | | `1101` | Experimental / custom |
| `0101` | `mode_0005_display_i2c` | | `1110` | Factory test fixture |
| `0110` | `mode_0006_display_spi` | | `1111` | Fault / invalid |
| `0111` | `mode_0007_led` | | | |

**Base Mode (`0000`)** is the TRT recovery and maintenance runtime contained in every firmware image
(discovery, information, HWID, heartbeat, update). A carrier without daughter board reads HWID `0000`
and runs Base Mode alone.

**Status** compares *HWID read from the hardware* with *the mode ID of the installed mode*:

| Status | Meaning | Action |
|---|---|---|
| `MATCH` | `0010 / 0010`: the mode fits the hardware | None |
| `MISMATCH` | `0010 / 0000`: the mode is for other hardware | `trt board update <address>` |
| `NO MODE` | `0010 / ----`: the firmware reports no `mode_<ID>_*` name (older image, Arduino/ESP32 sketch) | `trt board update <address>` (STM32) |
| `NO HWID` | `---- / ...`: the firmware cannot read the HWID | One-time bootstrap, see [board update](#trt-board-update) |

---

## Board discovery

### trt discover

Scans every serial port (115200 baud, 8N1), identifies TRT boards and prints the `trt boards` table.
The connection of each board (address, port, baud rate) is saved for later board commands.

```text
  Discovery complete.  Found 1 board(s).

Connected Boards
Addr  Transport  Name           Firmware       Mode              HWID         Status
201   COM9       am-modulation  0.1.0 #000001  mode_0002_analog  0010 / 0010  MATCH
HWID: read from hardware / expected by the installed mode
```

With no board: `Found 0 board(s).` Discovery first sends PING + INFO; firmware without PING is found
by a second probe (BOARD_VERSION, FW_VERSION, CAPABILITIES, BUILD_ID).

**Chained boards.** For every STM32 board found, discovery also reads its chain table (CHAIN_TOPOLOGY
`0x0021`) and probes each board chained behind it over I2C, through the master's port. Such a board is
listed with Transport `I2C` and saved as reachable through the master's port, so every board command
works for it (`trt board info 202`, `trt board hwid 202`, ...): the CLI sends the request to the master
with address 202, and the master forwards it over I2C. Details: TRT-core `docs/chaining.md`.

```text
Addr  Transport  Name           Firmware       Mode            HWID         Status
201   COM9       am-modulation  0.1.0 #000001  mode_0000_base  0000 / 0000  MATCH
202   I2C        am-modulation  0.1.0 #000001  mode_0000_base  0000 / 0000  MATCH
```

### trt boards

Rescans and prints the board table. Columns: `Addr` (address), `Transport` (the board's serial port,
or `I2C` for a board chained behind a master), `Name`, `Firmware` (version `#build`), `Mode`, `HWID`
(read / expected), `Status`. Every board that needs action gets a line
below the table, e.g. `Board 201: update required. Run trt board update 201`.

---

## Board management

All board commands take the board `ADDRESS` (shown by `trt boards`, decimal `201` or hex `0xC9`) and,
except `capabilities` and `listen`, `--port / -p COMx` to skip the saved connection and discovery.

### trt board info

```powershell
trt board info 201 [--port COM9]
```

```text
+------------------------ Board 201 -------------------------+
|   Address        201                                       |
|   Name           am-modulation (STM32)                     |
|   Firmware       0.1.0  build 000001                       |
|   Mode           mode_0002_analog                          |
|   HWID           0010 / 0010  (read 2 / expected 2)        |
|   Status         MATCH  mode matches the hardware          |
+------------------------------------------------------------+
+------------- Details -------------+
|   Port            COM9            |
|   Revision        STM32L073RZ     |
|   Protocol        1               |
|   Serial          am-modulation   |
|   Capabilities    SYSTEM          |
+-----------------------------------+
```

The status block has the same values as the board's row in `trt boards`; the Details panel exists only
here.

### trt board hwid / trt board mode

```powershell
trt board hwid 201        #   201  hwid: 2
trt board mode 201        #   201  mode: mode_0002_analog
```

`hwid` sends HWID (`0x000B`); `mode` sends ACTIVE_MODE (`0x000A`). `trt board active-program` is a
hidden alias of `mode`.

### trt board led-on / led-off / led-pwm / led-status / reset (mode_0013_ledctl)

```powershell
trt board led-on 201          #   201  ACK  LED on
trt board led-off 201         #   201  ACK  LED off
trt board led-pwm 201 50      #   201  ACK  LED pwm 50 %
trt board led-status 201      #   201  ACK  LED level 50 % (pwm)
trt board reset 201           #   201  ACK  reset: saved LED state cleared, LED off, board rebooting
```

Real commands to the NUCLEO-L476RG running `mode_0013_ledctl` (HWID 1101), sent as MODE_COMMAND (`0x0030`,
payload: mode ID 13, op, argument). The LED state survives software resets and is cleared by `reset`.
On a MISMATCH the mode does not start, so it neither restores nor clears the state; installing the mode
again on the same board restores a state saved earlier (`trt board reset` clears it).
Exit 2 with a message when the board answers NACK: `not executed ... MISMATCH` (HWID is not 13, or another
mode is installed) or `invalid command or argument` (e.g. `led-pwm 201 101`: the board, not the CLI,
rejects values above 100). Exit 1: no answer. `trt board reset` on any other board is still refused
(TRT-Core has no reset command). Details: TRT-core `docs/modes.md`.

### trt board hwid-pins

```powershell
trt board hwid-pins [--platform stm32|arduino|esp32] [--core-dir PATH]   # development only; no address, no board
```

Prints which pins carry the HWID on a platform (default `stm32`: bit 3 = D6/PB10, bit 2 = D5/PB4,
bit 1 = D4/PB5, bit 0 = D3/PB3), the read order, and the rules (VCC = 1, GND or open = 0, read once at
boot with 3 identical samples). **The pins are not stored in TRT-CLI.** They are read from the
`// @hwid-pins:` tag in TRT-core `boards/<platform>/runtime/<platform>_board_profile.h` (TRT-core is found
next to TRT-CLI, or give `--core-dir`). A platform added to TRT-core works with no CLI change. Tags and how
to define a platform: TRT-core `docs/hwid-and-firmware-update.md`, "Platform metadata tags". Exit 1 if the
platform or its tag is missing.

### trt board update

```powershell
trt board update 201 [--check] [--port COM9] [--project-dir PATH]
trt board update 201 --force <mode> [--port COM9] [--project-dir PATH]
```

1. Reads HWID, installed mode and board family over one serial connection.
2. Picks the mode `mode_<HWID>_*` from the TRT-core STM32 project.
3. `MATCH`: prints `No update required.`, exit 0.
4. Otherwise (or with `--check`, which stops here with exit 1): builds the mode, flashes it over
   ST-LINK with verify and reset, waits up to 20 s for the board to answer, re-reads and verifies.

The image is built for the board found on the ST-LINK (L073RZ or L476RG, read from the chip). With
several boards connected, the ST-LINK behind the board's own COM port is used (its serial number), so
detection and flashing reach that board. A chained board (e.g. 202) is never flashed through its master:
update stops with exit 1 (connect its own ST-LINK and use `trt flash stm32`).

**`--force <mode>`** installs that mode instead of the one the HWID selects, e.g.
`trt board update 201 --force mode_0013_ledctl`: same build, flash, reboot and verification (the board
must report the requested mode), then HWID and MATCH / MISMATCH are printed. It skips only the HWID-based
choice, not the safety: on a MISMATCH the firmware does not start the mode and runs Base Mode only (TRT-core
`docs/modes.md`, MATCH / MISMATCH). A mode ID outside the HWID range (`mode_0016_siggen`) runs without a
HWID check. An unknown mode name exits 2 with the list of modes; `--force` with `--check` exits 2.
Exit 0 after a verified forced install, MATCH or MISMATCH. `trt board update 201` (no `--force`) is the way
back to the HWID's mode.

```text
  Board             201 (STM32, COM9)
  HWID              0010 / 0000  MISMATCH  (read / expected)
  Installed mode    mode_0000_base
  Required mode     mode_0002_analog

  MISMATCH - update required: mode_0000_base -> mode_0002_analog.
  ... build and flash output ...
  Waiting for the board to reboot...
  Board             201 (STM32, COM9)
  HWID              0010 / 0010  MATCH  (read / expected)
  Installed mode    mode_0002_analog
  Required mode     mode_0002_analog
  Updated and verified: mode_0002_analog is active.
```

| Exit | Meaning |
|---|---|
| 0 | MATCH, or updated and verified |
| 1 | Not MATCH with `--check`; no mode for the HWID (`No mode for HWID n`); non-STM32 board; build, flash or verification failure |
| 2 | The firmware does not report a HWID; the bootstrap commands are printed |

Bootstrap of a board whose firmware predates HWID support:

```powershell
trt build stm32 mode_0000_base
trt flash stm32
trt discover
trt board update 201
```

Requires the TRT-core repository and the STM32 tools (see [Development](#development-stm32)).
Supports STM32 boards only.

### Single-value queries

```powershell
trt board <query> <address> [--port COMx]
trt board <address> <query>          # same, address first (e.g. trt board 101 mode)
```

| Query | Source | Example value |
|---|---|---|
| `id` | address in the reply frame | `201` |
| `name` | INFO field 0x01 | `am-modulation` |
| `type` | INFO field 0x06 (family) | `STM32` |
| `revision` | BOARD_VERSION | `STM32L073RZ` |
| `version` | FW_VERSION | `0.1.0` |
| `build-id` | BUILD_ID | `000001` |
| `runtime` | RUNTIME | `RUNNING` |
| `uptime` | UPTIME | `00:01:23.456 (83456 ms)` |
| `hwid` | HWID | `2` |
| `mode` | ACTIVE_MODE | `mode_0002_analog` |
| `transport` | the host's connection (no firmware query) | `serial (COM9, 115200 baud)` |

Output: `  201  version: 0.1.0`. A query the firmware does not support prints `unsupported` and exits
with 2; other failures exit with 1.

### trt board read

```powershell
trt board read 101 A0                # or: trt board 101 read A0
```

The latest reading of an analog input, as published by the mode running on the board (ANALOG_READ
`0x000C`). Inputs `A0`..`A7`.

```text
  101  A0: 512  (raw reading from the board's mode)
```

The value is the raw count the mode measured (STM32: 12-bit ADC, 0..4095 for 0..3.3 V; Arduino Uno:
10-bit, 0..1023; no conversion to volts, the reference voltage is not reported). `unsupported` (exit 2):
the installed mode publishes no analog input (e.g. Base Mode). `not available` (exit 2): the mode does
not publish that input. A name other than `A0`..`A7` is refused before anything is sent (exit 1).
STM32 mode `mode_0008_analog_read` (daughter-board HWID `1000`) publishes A0 (PA0):

```powershell
trt board update 201                 # HWID 1000 -> installs mode_0008_analog_read
trt board 201 mode                   # mode_0008_analog_read
trt board 201 read A0                # 201  A0: 2048
```

### trt board capabilities

```powershell
trt board capabilities 201
```

Lists the capabilities the board advertised at discovery (`SYSTEM`, `GPIO`, `DAC`, ...).

---

## Monitoring

### trt listen / trt board listen

```powershell
trt listen                 # all boards on all serial ports
trt board listen 201       # one board
```

A live table, one row per board and port, until Ctrl+C:

```text
                         TRT heartbeat monitor
┌───────┬───────────┬──────┬──────────────────────────────────────────┐
│ Board │ Transport │ HWID │ Message                                  │
├───────┼───────────┼──────┼──────────────────────────────────────────┤
│ 201   │ COM9      │ 1000 │ HEARTBEAT  POWER-ON  A0=3409             │
│ 202   │ I2C 0x10  │ 0000 │ BEAT                                     │
└───────┴───────────┴──────┴──────────────────────────────────────────┘
                              open: COM9
```

Message holds, in this order:

| Part | Shows |
|---|---|
| beat | `HEARTBEAT` (the board itself) or `BEAT` (a chained board, reported by its master). Red. |
| system | System messages: `POWER-ON`, `HWID CHANGED`, other events. Yellow; disappears after 10 s. |
| mode | Values the running mode sends (event `0x9005` MODE_VALUE, about once per second), shown **raw**, exactly as sent: `A0=3409` is the ADC count, not volts. Cyan. Today: STM32 `mode_0008_analog_read` sends A0. |

Every part has the same life: **bright** when it arrives, its normal colour while it keeps coming, **dark
grey** once it stops (2.5 s without an update), then it **disappears** (beat and mode values after 5 s,
a system message after 10 s).

**The same message by COM port or by I2C.** A chained board (202) has no serial port: its master
reports its BEAT and, after each beat, reads its A0 over I2C and sends it in 202's name. So 202 shows
`BEAT  A0=3409` exactly as 201 shows `HEARTBEAT  A0=3409`, and `trt board read 202 A0` answers through
the master.

- **HEARTBEAT**: every TRT-Core board sends HEARTBEAT (event `0x9001`, FLAGS `0x02`) about once per
  second on its own serial port. It confirms that the firmware and TRT-Core are running and that the
  board -> PC link works; use it after flashing or rewiring. It does **not** prove that the board
  receives commands: heartbeats with failing commands mean the board is not receiving (reset it, or
  reflash with `trt board update`).
- **BEAT**: a board chained behind a master over I2C (address x02..x09, e.g. 202). It has no serial port
  of its own; its master checks it once per second over I2C and sends a heartbeat in its name each time
  it answers. Transport shows its I2C address (`I2C 0x10`).
- **Colour**: see above (bright, normal, dark grey, gone). A row leaves the table after 5 s without
  frames.
- `POWER-ON` (System): the first heartbeat after a board started (or, for a BEAT, after the master
  assigned the address again). `HWID CHANGED`: the board read a different HWID while running.
- Two boards with the same address on different ports (two unchained STM32 boards are both 201) are two
  rows.

**Ports come and go.** `trt listen` keeps running with no board (empty table, caption *waiting for a
board*), opens serial ports that appear (checked every second) and closes ports whose board was
unplugged; their rows fade and leave the table. A board plugged into another port appears there.

**What it sends.** One PING to each board when its port opens, and again when the board restarts
(heartbeat sequence 1). A chain master starts checking its I2C port only after the PC talked to it, so
this makes the BEAT of a chained board appear by itself. The reply is not shown. With **two** boards on
USB this makes both of them masters (as `trt boards` does): for a chain, keep only the master on USB.

### trt listen-verbose

```powershell
trt listen-verbose         # every frame from every board, one plain line each (Ctrl+C to stop)
```

No table: time since start, port, board address, sequence number and the decoded frame, plus a line
when a port opens or closes. Same port following and wake-up PING as `trt listen`. STM32 boards that
chain over I2C (TRT-Core `kChainLinkEvents`) also report each frame on the I2C link (event `0x9004`
CHAIN_LINK):

```text
 time [s]  port   board  seq    frame
    0.002  COM9    ---    port opened
    0.011  COM9     201  #1     I2C master port 1 sent PING board broadcast: ok
    0.021  COM9     201  #2     I2C master port 1 received ACK board 202: ok
    0.026  COM9     201  #3     I2C master port 1 sent CHAIN_ASSIGN_ID board broadcast: ok
    0.036  COM9     201  #4     I2C master port 1 received ACK board 202: ok
    0.284  COM9     201  #5     HEARTBEAT HWID=0000
    1.102  COM9     201  #25    I2C master port 1 sent HWID board 202: ok
    1.112  COM9     201  #26    I2C master port 1 received DATA board 202: ok
    1.117  COM9     202  #3     BEAT HWID=0000
```

| Line | Meaning |
|---|---|
| `sent PING board broadcast` + `received ACK board 202` + `CHAIN_ASSIGN_ID` | The master found a board on I2C and gave it address 202. |
| `sent HWID board 202` + `received DATA board 202` + `BEAT` | Once per second while the chain is up. |
| `NO ACK (nothing answers I2C address 0x10)` | No board listening on the master's I2C port: wiring, or the other board is a master too (both on USB). |
| `NO REPLY (timeout)` | The chained board took the request but did not answer within 100 ms. |
| `received ACK board 201` after `sent ... board 202` | The chained board restarted; the master assigns 202 again. |
| `port closed (disconnected)` | Board unplugged; listening goes on. |

Every board command handles heartbeats on the same line automatically: event frames and late replies
to earlier requests are skipped, and a request lost to a heartbeat collision is sent again (up to two
more times). `No TRT response received ... after 3 attempts (only event frames)` therefore means the
board is alive but not answering. Other events print as
`EVENT 0x<id> payload=<hex>`. Stop with Ctrl+C before running other commands: a serial port can be open
in one program only (`trt listen` holds every port it found).

---

## Development (STM32 and Arduino)

These commands use the STM32CubeIDE project in the TRT-core repository
(`TRT-core/TRT-stm32/am modulation`). It is found when TRT-core is cloned next to TRT-CLI or when the
command runs inside TRT-core; otherwise pass `--project-dir PATH` (the TRT-stm32 folder or the project).

Requirements: `trt flash stm32` and `trt build stm32` need STM32CubeProgrammer (`STM32_Programmer_CLI`),
Arm GNU Toolchain (`arm-none-eabi-gcc`) and CMake (`cmake`); `ninja` is used if present. Install them and
add them to `PATH`. Validated workflow of `trt flash stm32`: build, flash, verify, reset, wait for startup,
verify mode/HWID state. When they are not on `PATH`, the CLI uses the copies bundled with STM32CubeIDE in its default
install folder: `C:\ST\STM32CubeIDE_*` (Windows), `/opt/st/stm32cubeide_*` or `~/st/stm32cubeide_*`
(Linux), `/Applications/STM32CubeIDE.app` (macOS).

Arduino: `trt list-modes arduino`, `trt build arduino` and `trt flash arduino` use the shared TRT-core
runtime and PlatformIO (see [Arduino](#arduino-development) below). ESP32 has a platform implementation in
TRT-core but no `trt build` / `trt flash` / `trt list-modes` command yet (planned).

### trt list-modes stm32

```powershell
trt list-modes stm32 [HWID] [--project-dir PATH]
```

Without `HWID`, prints one table row per mode file (`Sources/modes/mode_<ID>_<name>.c`):

```text
MODE   HWID     HEX   NAME
0002   0b0010   0x02  Analog
0007   0b0111   0x07  LED
```

With a `HWID`, shows that mode and what it does: `trt list-modes stm32 0x02`. Accepted forms:
`0x02` (hex), `0b0010` (binary), `0010` (pin pattern, as `trt boards` prints it) and `0002` (the mode
number from the file name; plain digits other than 0/1 are decimal). Exit 1 if no mode has that HWID,
2 if the text is not a HWID. Exit 1 if no mode file is found. `trt list-programs` is a hidden alias.

The description comes from the mode itself: the `const char mode_description[] = "...";` constant near
the top of its `mode_<ID>_<name>.c` (TRT-core; adjacent string literals are joined). Edit it there and
both `trt list-modes stm32 <HWID>` and `trt help boards` show the new text. A new mode file appears in the table and the lookup with no CLI change.

### trt build stm32

```powershell
trt build stm32 <mode> [--board nucleo-l073rz|nucleo-l476rg] [--project-dir PATH]
```

Builds one mode with TRT-Core included in `build/<mode>/` (CubeIDE's `Debug/` is untouched) with
`-DACTIVE_MODE=MODE_<ID>_<NAME>`, stores `artifacts/<mode>/<mode>.elf` and records it in
`artifacts/latest.json`. Never flashes. An unknown name lists the available modes.
`--board` selects the board profile (default `nucleo-l073rz`; `nucleo-l476rg` builds and artifacts live
under `build/<board>/` and `artifacts/<board>/`).

### trt flash stm32

```powershell
trt flash stm32 [<mode>] [--upgrade] [--board <profile>] [--port COMx] [--project-dir PATH]
trt flash stm32 --platformio [--port COMx] [--project-dir PATH]
```

Installs over ST-LINK (`STM32_Programmer_CLI -c port=SWD -w <elf> -v -rst`: write, verify, reset):
- no mode: **Base Mode** (`mode_0000_base`), the manufacturing, first-programming and recovery image;
- `--upgrade`: Base Mode, then reads the HWID and installs and verifies the matching mode;
- `<mode>`: that mode (development); cannot be combined with `--upgrade`.

The image is built first when it is missing or older than its sources. `--board` selects the board profile
(default: detected from the ST-LINK target, else `nucleo-l073rz`).
`--platformio` builds and uploads the legacy PlatformIO project (`TRT-stm32/src`, address 2) with
`python -m platformio`; `--port` applies only there.

### Arduino development

```powershell
trt list-modes arduino [HWID] [--project-dir PATH]
trt build arduino <mode> [--board uno] [--project-dir PATH]
trt flash arduino <board> [<mode>] [--port COMx] [--project-dir PATH]
```

Arduino modes are `mode_<ID>_<name>.ino` files under `TRT-arduino/modes` in the TRT-core repository
(`--project-dir` is the TRT-core root). `build` and `flash` call PlatformIO through TRT-core's
`tools/upload.py`; `<board>` / `--board` is the PlatformIO board ID (`uno` validated). `flash arduino`
uploads the previously built image and defaults to `mode_0000_base`.

### trt stm32 test

```powershell
trt stm32 test [--port COMx] --board-id 201
```

Sends the six TRT V0.1 commands (PING, FW_VERSION, BOARD_VERSION, INFO, STATUS, CAPABILITIES) at
115200 baud, checks every reply and prints a table ending with
`All six protocol commands completed successfully.` Without `--port` it tries every serial port.
`--board-id` defaults to `0x0002` (legacy PlatformIO firmware); the current STM32 firmware answers as
201, so pass `--board-id 201` (otherwise: `Response board id is 0x00C9; expected 0x0002`).

---

## Information

### trt help, trt --help, trt

See [Workflow and help levels](#workflow-and-help-levels). Help text is plain ASCII and fits an
80-column terminal.

`trt help boards` shows only two things:

- **Available modes**: every STM32 mode in TRT-core (`Sources/modes/mode_<ID>_<name>.c`) with its HWID as
  the pin pattern (`0010`) and its `mode_description` constant, the same source as `trt list-modes stm32`.
  A new mode file appears automatically. Without a TRT-core checkout it says so and still lists the commands.
- **Board commands**: `trt discover`, `trt boards` and every visible `trt board` command, with the
  description `trt --help` / `trt board --help` shows. They are read from the command tree, so a changed
  description or a new command appears here too; hidden commands (simulated ones, `reset`) stay hidden.

### trt version

```text
 TRT CLI
 Version:  1.0.0
```

### trt update

Updates **the TRT-CLI program itself**, not a board (board firmware: `trt board update`).

```powershell
trt update               # check (default)
trt update --check       # same
trt update --install     # check and install if an update exists
```

Today it reports the installed version and install method (pip, pipx, uv); checking GitHub releases
(`AntonioTRT/TRT-cli`) is not implemented yet, so it always ends with `No update available.`

---

## Hidden commands

Callable, but not shown by `trt`, `trt --help`, `trt help` or `trt board --help`:

| Command | Status |
|---|---|
| `trt list-programs ...`, `trt board active-program <address>` | Aliases of `trt list-modes`, `trt board mode` |
| `trt lcd info / reset / clear / write "<text>"` | Simulated: prints `(mock: no hardware connected)` |
| `trt led on / off / blink / brightness <n> / color <r> <g> <b>` | Simulated |
| `trt board gpio list / read / write ...`, `pwm`, `adc`, `dac`, `i2c`, `spi`, `debug`, `modules`, `reset`, `reboot` | Simulated (mock board IDs such as `board0` only). With a real board address (`201`) they refuse with exit code 2 and send nothing: TRT-Core has no such commands yet. To restart a board: reset button, power cycle, or `trt flash stm32`. |
| `trt board status <address>` | Reads the discovery cache (always `ready`); use `trt boards` / `trt board info` |
| `trt protocol info / version` | Outdated placeholder describing an earlier protocol design; the implemented protocol is TRT-core V0.1 |

---

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success (for `board update`: MATCH or updated and verified) |
| 1 | Failure: transport error, board not found, build/flash error, `board update --check` not MATCH |
| 2 | The firmware does not support the requested query (`unsupported`), or `board update` on firmware without HWID; usage errors from the command parser |

---

## Files and environment

| Item | Purpose |
|---|---|
| `%USERPROFILE%\.trt\boards.json` (`~/.trt/boards.json`) | Saved connections (address -> port, baud rate) from `trt discover` |
| `TRT_CLI_BOARD_CACHE` | Use another file for the saved connections |
| `TRT-core/TRT-stm32/am modulation/build/`, `artifacts/` | Build output of `trt build stm32` (git-ignored) |
