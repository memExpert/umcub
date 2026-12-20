# The application side

What the application links (umcub::app), how it confirms, updates and enters the bootloader, and how to build an
application without CMake.

## Application library

```cmake
set(UMCUB_BOARD nucleo_h755zi_q)   # same configuration as the bootloader
set(UMCUB_CORE cm7)
add_subdirectory(path/to/umcub/lib/umcub_app umcub)
umcub_add_application(app IMAGE 0 VERSION 1.2.3)   # -> app.signed.bin / app.signed.hex (same signed image)
```

`umcub_add_application()` links the library, links `app` for its slot and signs it. With a linker script of your own
use the steps it is made of:

```cmake
target_link_libraries(app PRIVATE umcub::app)
umcub_app_linker_script(app IMAGE 0)        # or your own script: INCLUDE umcub_app_img0_slot0.ld
umcub_sign_image(app VERSION 1.2.3)
```

A build with applications for both cores adds `lib/umcub_app` for each; `umcub_add_application()` links each
application with its core's library (`${UMCUB_APP_LIB}`).

What the library costs the application (with `--gc-sections` only what it calls is linked): `umcub_confirm()` and
`umcub_enter_bootloader()` add 92 bytes on the Blue Pill and the Black Pill (overwrite: nothing to confirm) and
2.5 K on the H755 CM7 (swap-scratch: confirming writes the slot trailer through MCUboot's bootutil and the flash
driver). Writing an image from the application (`umcub_slot_*`) adds the rest of the flash driver.

```c
#include "umcub.h"
umcub_version_t v;
umcub_boot_version(&v);                         /* bootloader version */
const umcub_handoff_t *bi = umcub_boot_info();  /* boot reason, image versions, update transport */
umcub_confirm();                                /* swap, direct-xip-revert: otherwise reverted after reset */
umcub_enter_bootloader(0);                      /* reboot into recovery mode */

umcub_slot_writer_t w;                          /* the application writes an image itself */
umcub_slot_begin(&w, 0, UMCUB_SLOT_DEFAULT, size);   /* slot: UMCUB_CFG_APP_WRITE_SLOT or explicit */
umcub_slot_write(&w, chunk, n);
umcub_slot_finish(&w, true, false);             /* check the header, mark for a test boot */
```

The bootloader passes a `umcub_handoff_t` to the application (at `UMCUB_CFG_SHARED_RAM_ADDR`, protected by a CRC-32)
and keeps an info block in the last 256 bytes of its own flash, so the bootloader version is readable even after
the RAM was cleared.
Requests back (`umcub_enter_bootloader()`, `umcub_set_node_address()`, the update note of `umcub_slot_finish()`) go
through the same RAM; with the Cortex-M7 D-cache on, the library cleans those cache lines before the reset, so an
application may keep its caches enabled. The library runs in privileged code.

Writing from the application:
- target slot `UMCUB_SLOT_SECONDARY` (default), `UMCUB_SLOT_PRIMARY` or `UMCUB_SLOT_INACTIVE` (default in the direct-xip
  modes: the slot the application is not running from); it can be overridden per call;
- writing a slot code is running from is refused (`UMCUB_EBUSY`): the application's own, and any slot the bootloader
  started an image from according to the handoff - on dual-core parts the CM7 application cannot erase the running
  CM4 image and vice versa (`UMCUB_SLOT_INACTIVE` picks the other slot of that image); with two images and no valid
  handoff (an application not started by the bootloader) every primary slot counts as running (in the direct-xip
  modes every slot);
- in swap modes the secondary slot is refused (`UMCUB_EBUSY`) while the running image is still on test, and with
  the error when its state cannot be read: the secondary then holds the previous image, the only way back (SMP
  direct upload in recovery follows the same rule);
- if the slot is in the same flash bank as the running code, the CPU stalls during a sector erase (up to 4 s on the
  H7). Applications that write their own updates should keep the secondary slot in the other bank.

## Applications built without CMake

The bootloader builds with CMake and GCC only (it depends on GCC startup code and its own newlib stdio overrides); the
application can be a normal CubeMX / Makefile / Keil project. It needs four things from the bootloader's build tree
(`build/<x>/umcub_kconfig/`, or the same files from `python tools/host/umcub config generate --board <b> [--core c]
[--conf <fragment>]... --out <dir>`): the flash address, the library with the generated configuration, a signing step
after the build and flashing the signed image.

**1. Where to link the application.** The directory has `umcub_app_img<n>_slot<m>.ld`, the slot's `MEMORY` block with
CubeMX's region names (H7 CM7: `FLASH`, `DTCMRAM`, `RAM_D1`, `RAM_D2`, `RAM_D3`, `ITCMRAM`; otherwise `FLASH`, `RAM`),
the handoff area left out. On STM32H742, `RAM_D1` is 384 KiB, and the two non-contiguous D2 banks are `RAM_D2`
(SRAM1, 32 KiB) and `RAM_D2_SRAM2` (SRAM2, 16 KiB). Place sections in either bank explicitly; they cannot span
both. STM32H743 keeps its 512 KiB `RAM_D1` and contiguous 288 KiB `RAM_D2`.
Replace the `MEMORY { ... }` block of the project's linker script (`STM32xxxx_FLASH.ld`) with

```
INCLUDE umcub_app_img0_slot0.ld
```

and add the directory to the library paths (`-L`): the script then follows the bootloader's configuration. Signing
refuses an image whose vector table is not at the slot's `ORIGIN`, so a stale script does not go unnoticed. For other
linkers `umcub image info --board <b>` prints the values:

```
image 0 (CM7 application): slot 0x08020000 size 0x60000
  link at   ORIGIN 0x08020400  LENGTH 0x5DC00   (vector table = ORIGIN)
  GCC .ld   FLASH (rx) : ORIGIN = 0x08020400, LENGTH = 0x5DC00
  Keil      Target > IROM1: Start 0x08020400  Size 0x5DC00
...
keep free: 0x3800FF00..0x38010000 (bootloader handoff, kept over reset)
           dual-core: keep the handoff areas of both cores free (H7: 0x3800FE00..0x38010000)
```

- Keil: *Options for Target → Target*: IROM1 start/size as printed, IROM2 unchecked (or the same region in your
  scatter file).
- In any case: do not place variables in the handoff area. CubeMX projects do not use SRAM4 by default.
- VTOR is set by the bootloader. Leave `USER_VECT_TAB_ADDRESS` undefined in `system_stm32*.c` (the CubeMX default).
- Also needed:
  - a console that reacts to single keys, as the examples do, needs its RX pin pulled up and must drop bytes with a
    framing or noise error: an unconnected pin reads garbage, and sooner or later that is a key (the `b` key sends the
    application back to the bootloader);
  - the application must select the same power supply as `UMCUB_CFG_PWR_SUPPLY` (on the H7 it can only be set
    once per power-up; `HAL_PWREx_ConfigSupply` otherwise fails);
  - it must feed the watchdog if `UMCUB_CFG_WATCHDOG_MS` is set.

  The clocks are back in the reset state when the application starts, so the CubeMX `SystemClock_Config()` works
  unchanged. Until it runs the core is on the internal HSI oscillator, which is only calibrated to about 1 % at
  25 °C and drifts by several percent over temperature (more after soldering; one F411 measured -4.85 %): a UART at
  115200 baud needs the crystal (or a trimmed HSI), as the examples switch to the crystal first (`examples/bluepill_app`: 8 MHz, `examples/blackpill_app`: 25 MHz).

**2. The library.** Add one source file, `lib/umcub_app/umcub_app_all.c` (the whole library, family part included),
and these include paths (relative to the umcub checkout):

```
include
config
<build tree>/umcub_kconfig             # the generated umcub_config.h
port/<family>/include                  # e.g. port/stm32h7/include
port/include
src/image/mcuboot/include
third_party/mcuboot/boot/bootutil/include
```

CMSIS and LL headers come from the project (`Drivers/CMSIS/...`, `Drivers/STM32H7xx_HAL_Driver/Inc`); umcub's copies
in `third_party/` work as well. Defines: the device define (`STM32H755xx`) and, on dual-core parts,
`CORE_CM7` / `CORE_CM4`. CubeMX projects already have them. The
matrix build compiles this file with exactly this include list, using GCC and clang (Arm Compiler 6 is clang-based).

**3. Signing after the build.** `umcub image sign` takes the ELF / AXF (or an Intel HEX / raw `.bin`). It
checks that the image is linked at the slot origin and fits the slot, and writes `<name>.signed.bin` and
`<name>.signed.hex` next to it (and `<name>.bin`, the unsigned flat image, e.g. for `tests/hw/powerfail_test.py`). `umcub_sign_image()` in CMake runs the same tool on the ELF, so every build signs identically; the key is the configuration's.
A new key file (also one replaced under the same path), another configuration or a new signing tool relinks the
ELF, so an incremental build signs again; an IDE post-build step signs on every build anyway.

It needs Python 3 with imgtool's dependencies and esp-idf-kconfig: `pip install -r tools/requirements.txt` (on Windows `py -m pip install ...`). The tool
runs straight from the checkout as `python <umcub>/tools/host/umcub ...` (installed: `umcub ...`); Intel HEX
input and output need nothing more.

```
python <umcub>/tools/host/umcub image sign --board <build tree>/umcub_kconfig --core cm7 --image 0 --version 1.2.3 app.elf
```

Other `sign` options:
- `--key other.pem` (default: the configuration's);
- `--slot 1` (direct-xip: the slot the image is linked for);
- `--confirm` and `--pad`;
- `--depends "(1,1.0.0)"`.

In direct-xip-revert mode it also writes `<name>.confirmed.{bin,hex}`.

**4. Flashing and debugging.** Debuggers download the unsigned ELF by default. The bootloader rejects it (no image
header) and stays in recovery mode. Download the signed `.hex` instead and take only the symbols from the ELF; execution
then goes reset → bootloader → application, and breakpoints in the application work as usual. Updates through the
bootloader (`smpmgr`, `mcumgr`, `dfu-util`, CAN, UDP) use `<name>.signed.bin`.

### STM32CubeIDE managed projects

Verified on a Black Pill STM32F411CE with STM32CubeIDE 2.2 on Linux: a clean CDT managed build of
`examples/blackpill_app` (GNU Tools for STM32 14.3.rel1), signing in the project's post-build step, and an
actual CubeIDE debug launch using ST-LINK GDB Server. No CMake build is involved. `imgtool verify` accepts
both signed outputs, and the HEX data matches the signed BIN within the primary slot.

For the Black Pill STM32F411CE project:

- Link the current `examples/blackpill_app/main.c`, `examples/common/umcub_example.c`,
  `lib/umcub_app/umcub_app_all.c`, and the F4 CMSIS `startup_stm32f411xe.s` and `system_stm32f4xx.c`.
  Do not also compile the project's generated `main.c`, startup or system file.
- Use the library include paths above, `examples/common`, and the F4 CMSIS / LL headers. Define `STM32F411xE`
  and `APP_VERSION_STR="1.2.3"` in the compiler's **Preprocessor** settings (literal quotes, no backslashes).
  Keep that version equal to the signing version. Leave `APP_NODE_ADDR` undefined to preserve a provisioned
  address; the example takes the UART and RS485 DE settings from the bootloader configuration.
- Use Cortex-M4, `fpv4-sp-d16`, hard-float, `-Og -g3`, function/data sections and linker garbage collection.
  The example supplies `_init` / `_fini`, so link with `-nostartfiles`, `--specs=nano.specs` and
  `--specs=nosys.specs`. Include the generated slot MEMORY fragment as described above; the repository's
  `port/stm32f4/ld/app_cm4_sections.ld` supplies the remaining sections (also add `port/arch/cortexm` to `-L`).
- In **Properties → C/C++ Build → Settings → Build Steps → Post-build steps**, use the same Python environment
  as the host tool and the installed bootloader's generated configuration:

  ```sh
  "<python>" "<umcub>/tools/host/umcub" image sign --board "<config-dir>" --image 0 --version 1.2.3 "${BuildArtifactFileName}"
  ```

  The command runs in the build output directory and produces `blackpill_app.signed.bin` and
  `blackpill_app.signed.hex`. Keep the unsigned ELF for symbols, not for download.

A clean headless import/build uses the same managed builder; keep Eclipse's writable directories separate from
the IDE installation:

```sh
"<cubeide>/headless-build.sh" -configuration "<scratch>/configuration" \
  -data "<scratch>/workspace" -user "<scratch>/user" \
  -import "<project-dir>" -cleanBuild blackpill_app/Debug
```

Check the build log for both compilation/linking and the post-build `image sign` command, then verify the signed
outputs with `imgtool verify -k <signing-key> <file>`. Check the vector address in the map against
`umcub image info --board <config-dir>` and all HEX data addresses against the primary slot. Import alone, or a
zero process exit status with no matching build configuration, does not prove a build.

For debug setup, keep the ELF entry in **Startup → Load Image and Symbols** for symbols only and add the signed
HEX for download only. Enable download verification; do not mass erase or override PC with the application's
entry point. After downloading, do a system reset (`monitor reset` with ST-LINK GDB Server, not OpenOCD's
`monitor reset halt`); execution must start in the bootloader. Disable the default stop at `main()` and set a
hardware breakpoint on the first statement in `ex_run()` after UART and RS485 DE initialization, before the
application starts transmitting. At that stop, the transceiver is in receive mode.

The CubeIDE launch downloaded and verified the signed HEX and stopped at that source line using ELF symbols
after the bootloader handed off to the application. After resuming, `i` reported the new application version over
RS485 and `b` returned to recovery. USB CDC reported the new primary image confirmed and the secondary slot
empty; flash outside the primary slot was unchanged.

### Keil MDK projects

Verified on a Black Pill STM32F411CE with µVision (MDK 5.43a, Arm Compiler 6.24, STM32F4xx DFP 3.1.1): a
clean rebuild of `examples/blackpill_app` without CMake, post-build signing, signed HEX programming with
ST-LINK, and a breakpoint in the running application using AXF symbols.

- Create a project for `STM32F411CEUx` with the sources, definitions and include paths above. Use C11 and
  the `armasm` assembler for ST's Arm-syntax `startup_stm32f411xe.s`. For the Arm C library,
  the verified project added a project-local `sys/types.h` declaring `off_t` as `int32_t`, and an `errno.h`
  wrapper that includes the compiler's header (`#include_next <errno.h>`) and defines `ENOENT` as 2 and
  `EIO` as 5 if missing. The application and umcub sources were unchanged.
- Place the startup `RESET` section first in IROM1. Use the flash window and RAM limits reported by
  `umcub image info` and the generated linker fragment; exclude the handoff area from IRAM1.
- In **Options for Target → User → After Build/Rebuild**, run a script like this from the project directory
  (put `fromelf` on `PATH` and set `UMCUB_ROOT` and `UMCUB_CONFIG_DIR` to the checkout and configuration):

  ```bat
  fromelf --i32combined --output=Objects\app.load.hex Objects\app.axf
  if errorlevel 1 exit /b 1
  python "%UMCUB_ROOT%\tools\host\umcub" image sign --board "%UMCUB_CONFIG_DIR%" --image 0 --version 1.2.3 --output Objects\app Objects\app.load.hex
  ```

  `fromelf` preserves the flash load address of initialized RAM data. Some Arm linker AXFs cannot be signed
  directly because the section's execution address is in RAM but its load bytes are in flash. Verify the signed
  output and check all HEX addresses against the slot before programming.
- Use a separate, source-free µVision programming project for the same device: in **Output → Name of
  Executable**, set the signed HEX filename (including `.hex`), relative to the output directory. In the
  flash settings select **Erase Sectors**, **Program** and **Verify**, not **Erase Full Chip**. Run **Flash →
  Download** or `UV4.exe -f <programming-project.uvprojx> -o <flash.log>`. Only download an image signed with
  a key the installed bootloader trusts.
- In the application project, disable **Update Target before Debugging** and **Load Application at Startup**.
  Start an ST-LINK debug session and run `LOAD Objects\app.axf NOCODE` in the Command window. Start from the
  bootloader's reset entry, not by setting PC to the application. In the verified run, `BS ex_run` stopped in
  the application with UART initialized and RS485 in receive mode. After resuming, `i` reported the new version
  over RS485 and `b` returned to recovery. USB CDC confirmed the primary image and reported an empty secondary
  slot.

**Dual-core H745/H755 with CubeMX dual-core projects.** Each core's project signs its own image. With `SINGLE_BOOT`
that is `--core cm7 --image 0` for the CM7 and `--core cm4 --image 1` for the CM4. Program the option bytes with
`tools/hw/h755_option_bytes.py`, not the CubeMX defaults. The bootloader starts the CM4 application first, then jumps
to the CM7 one, so the CubeMX start-up handshake finds the CM4 in STOP as it expects (CM4 enters STOP, the CM7
waits for `RCC_FLAG_D2CKRDY` to drop, configures the clocks and wakes the CM4 through HSEM 0). Verified on the
NUCLEO-H755ZI-Q with ST's `BootCM4_CM7` template (STM32CubeH7, NUCLEO-H745ZI-Q) and the CubeMX system file
`system_stm32h7xx_dualcore_boot_cm4_cm7.c`, signed with `umcub image sign`, in `SINGLE_BOOT` and in `PER_CORE`
(there: `--core cm4 --image 0` with the fragment `variants/per_core.conf`). Without a valid CM4 image, the CM4 stays parked in the bootloader. In that case the CubeMX CM7 code that
waits for `RCC_FLAG_D2CKRDY` times out into `Error_Handler()`; make that wait non-fatal if the CM7 must run alone.

## Build trees (CMake presets) and Windows

Every preset in `CMakePresets.json` builds the bootloader target `umcub_<board>_<core>` and, with
`UMCUB_BUILD_EXAMPLES=ON` (set in the presets), the example applications of that board in the same tree:
`build/<preset>/examples/<app>/<app>.{elf,map,signed.bin,signed.hex}`. Every `.elf` has its `.map` next to it. The examples remain standalone projects (`cmake -S examples/<app>`).

Presets: `h755-cm7` (one bootloader for both cores; `h755-cm7-debug`: the same at -Og), `h755-per-core-cm7` +
`h755-per-core-cm4` (a bootloader per core), `bluepill` (UART), `bluepill-usb` (USB CDC + DFU, larger bootloader), `blackpill` (UART), `custom` (your board:
`-DUMCUB_BOARD=<board directory>` or the environment variable `UMCUB_BOARD`; no examples). Presets of your own go
into `CMakeUserPresets.json` (not in git).

On Windows (no `setup.sh`): `git submodule update --init`, `py -m venv .venv`,
`.venv\Scripts\pip install -r tools\requirements.txt -e third_party\mcuboot\scripts -e tools\host`; CMake finds Python and
imgtool in `.venv\Scripts`.
