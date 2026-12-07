# Your own board

Adding a board to umcub: its configuration, its identity on a bus, external controllers and transports of your own.

## Adding a board

Ported families: STM32H7 (H742/H743/H753 and the dual-core H745/H755/H747/H757; not H7A3/B0/H72x/H73x yet),
STM32F1 (F103x8/xB) and STM32F4 (F411xC/xE). For another series the port comes first, see [Porting](porting.md).

**1. Describe the board.** Configure without a board, pick the part in menuconfig (the menus then offer only what it
has: its USARTs, USB / CAN / Ethernet, for every pin the pins that carry the signal on that package), set the clock, a
way into the bootloader, one transport and the slots, and keep the result:

```sh
cmake -S umcub -B build/boot -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build/boot --target menuconfig
cmake --build build/boot --target savedefconfig     # build/boot/defconfig -> boards/my_board/defconfig
```

The board directory can live in your own repository (umcub as a submodule): `boards/my_board/defconfig`, optional
`Kconfig` (board options, defaults per core or mode), `umcub_board.c` and other `.c` files, `variants/*.conf`,
`umcub_examples.cmake`. [Configuration](configuration.md) explains the groups; every option has its help text in
menuconfig.

**2. Keys.** The first configure with the board generates the signing key in `keys/my_board/` (git-ignored, never
replaced; keep it and a backup; a tree without a board has its own in `keys/<part>/`). With umcub as a submodule, keep
them with your project rather than in the umcub checkout, which is replaced with the submodule: `UMCUB_CFG_KEYS_DIR`
in the `defconfig` (a relative path starts at the umcub root, e.g. `../keys/my_board`; git-ignore it there - a
private key is never committed). Your own file or the public development key: menu *Keys*, see
[Keys](configuration.md#kconfig).

**3. Build the bootloader.**

```sh
cmake -S umcub -B build/boot -G Ninja -DCMAKE_BUILD_TYPE=Release -DUMCUB_BOARD=$PWD/boards/my_board
cmake --build build/boot                # build/boot/umcub_my_board_<core>.{elf,hex,bin} (cm7, cm4, cm3)
```

The same with the preset `custom` (builds in `build/custom`): `cmake --preset custom -DUMCUB_BOARD=$PWD/boards/my_board`,
or the board in the environment variable `UMCUB_BOARD`.

`arm-none-eabi-gcc` is taken from `PATH`. A toolchain that is not there is set with `-DUMCUB_TOOLCHAIN_PREFIX=<path>/arm-none-eabi-`.
The build ends with a summary (`umcub image size`): what the bootloader takes of its region, whether a smaller region
would do, and how large an application can be. Signing an application tells how much of that it uses.

Without `CMAKE_BUILD_TYPE` the build is `Release` (`-Os`), what the regions and the [size tables](size.md) assume.

Configuration mistakes stop the build with a message: any two of the bootloader, the slots (image 1's when it is
built) and the scratch area overlapping, regions off sector boundaries, the wrong slot sizes for the mode, a primary
slot without a secondary one, a missing scratch area, an HSE the port cannot use, and so on.

**4. Adapt the application.** Use the same board directory and key: CMake with `umcub::app`,
`umcub_add_application()` (see [Application library](application.md#application-library)), or any other
build with `umcub image sign` (see [Applications built without CMake](application.md#applications-built-without-cmake)).
`python tools/host/umcub image info --board boards/my_board` prints where to link it.

**5. Program and protect.** Program the bootloader `.hex` and the signed application `.hex`. On dual-core H7 parts,
also program the option bytes (`tools/hw/h755_option_bytes.py`). For production, write-protect the bootloader sector
(WRP) and enable RDP.

**6. Optional: `boards/my_board/umcub_board.c`.** It, and any other `.c` file next to it (e.g. a driver in its own
file), is compiled automatically when present. Use it for your own text
commands (`USER<n>` in `UMCUB_CFG_CMD_TABLE`), drivers for external controllers (`UMCUB_CFG_CAN_DRIVER_BOARD`,
`UMCUB_CFG_ETH_DRIVER_BOARD`) or a transport of your own
(`UMCUB_CFG_TRANSPORT_USER`); see [External controllers and custom transports](#external-controllers-and-custom-transports).

**7. Optional: an example application.** The console examples share
[`examples/common/umcub_example.c`](../examples/common/umcub_example.c): keys `i c b u w r`, the info from
`umcub_boot_info()`, the upload protocol of `examples/common/app_upload.py`. A board's example only brings the clock,
the pins and five functions (`ex_putc`, `ex_getc`, `ex_millis`, `ex_led_toggle`, `ex_watchdog_feed`), then calls
`ex_run()`: copy `examples/blackpill_app` (about 70 lines). `boards/my_board/umcub_examples.cmake` lists the
examples `-DUMCUB_BUILD_EXAMPLES=ON` builds with the bootloader (`list(APPEND UMCUB_BOARD_EXAMPLES my_app)`, a
directory under `examples/` or an absolute path). The examples link for the board they are built with
(`UMCUB_BOARD`), so a board on the same MCU can reuse one, e.g. `examples/blackpill_app` for any F411 board with
USART1 on PA9/PA10 and a LED on PC13. The examples hand `-DAPP_NODE_ADDR=<n>` to the
bootloader with `umcub_set_node_address()`, which beats the bootloader's own sources; the default 0 and
`-DAPP_NODE_ADDR=none` (no call) leave the address to the bootloader.

Things that are easy to get wrong:
- **Slots.** Slots start and end on sector boundaries (checked also where sectors differ in size, as on the F4).
  MCUboot refuses every upgrade between slots whose sectors do not line up, and the application simply stays
  ("Cannot upgrade: ..." in the log), so configure stops on such a layout: on the F411 (16, 16, 16, 16, 64, 128, 128, 128
  KiB) the largest image that can be upgraded is one 128 KiB sector, whatever is free around it. Without upgrades from the
  secondary slot (recovery uploads straight into the primary) a larger primary slot works:
  `UMCUB_CFG_LAYOUT_NO_UPGRADE`, a 200 KiB image over sectors 2-5 was checked on a Black Pill. The secondary slot can
  then also be left out (address and size 0, `boards/blackpill_f411ce/variants/no_secondary.conf`; a 250 KiB image in
  a 384 KiB primary slot was checked): the log says
  `Cannot upgrade` on every boot, an application writing the missing slot gets an error from `umcub_slot_begin()`.
  swap-offset needs a secondary slot one sector larger than the primary and at least two sectors in the primary
  (its image size limit is 0 with one), so it needs three sectors of one size or more: not on the F411. Only
  swap-scratch needs a scratch sector. The last `UMCUB_CFG_TRAILER_RESERVE` bytes of a slot belong to MCUboot.
  The F1 port defaults it to 1 KiB (small slots), the others to 8 KiB; swap modes need more than overwrite
  (imgtool `--slot-size` checks it). The build checks that a watchdog (`UMCUB_CFG_WATCHDOG_MS`) outlasts one
  sector erase.
- **Clocks and power.**
  - STM32H7: HSE must be a multiple of 2 MHz (8, 12, 16, 24 MHz; not 25 MHz). The application must select the same
    power supply (`UMCUB_CFG_PWR_SUPPLY`): it can be set only once per power-up.
  - STM32F1: HSE of 8, 12 or 16 MHz, otherwise HSI.
  - STM32F4: HSE of 4..26 MHz in whole MHz (25 MHz works), otherwise HSI; 96 MHz (48 MHz for USB).
- **Pins.** Menuconfig offers for every pin option only the pins that carry its signal on the chosen part's package
  (`UMCUB_CFG_UART_TX_PA9=y`), from ST's pin data (`third_party/st/stm32_open_pin_data`). When CMake configures the
  bootloader, `tools/build/check_pins.py` checks them again and fills in the alternate function of the signal (USART1_TX,
  AF7 on PA9), in `umcub_probe/umcub_pins.h` in the build tree; the configure output lists the filled-in AFs. Plain
  GPIOs (entry button, LED, a software-switched DE) need no AF. The hardware DE of a USART has its own menu entries
  (`UMCUB_CFG_UART_DE_PD12_HW`); any other DE pin is switched by software. A board's own options take strings: `"PA4"`,
  or `"PD12:7"` with the AF. F1 has no AF numbers: the remap is chosen from the TX pin and checked against the port's
  remap tables. A pin used by two options (the status LED on the UART TX pin, the entry button on USB D+ PA11/PA12,
  ...) stops the configuration.
- **RAM.** The handoff area (`UMCUB_CFG_SHARED_RAM_ADDR`, 256 bytes) must stay out of the application's RAM. The
  generated application linker scripts already exclude it.
- **Image header.** `UMCUB_CFG_IMAGE_HEADER_SIZE` is also the offset of the application vector table: it must meet
  the VTOR alignment of the core. The ports set it (0x200 on the F1 / F4 / G4 with up to 128 vectors, 0x400 on the H7);
  a part with more vectors needs the next power of two.
- **Watchdog.** If `UMCUB_CFG_WATCHDOG_MS` is set, the application must feed the IWDG: once started it cannot be
  stopped.
- **Log.** The boot log is off by default. For bring-up set `UMCUB_CFG_LOG_LEVEL=3` (info, about 3.5 K) and watch
  the UART; switch it off again for production (it also never shares a UART with a umcub link). Without a log, the
  status LED (`UMCUB_CFG_STATUS_LED`) still shows a transport that did not come up (N blinks).

## Board identity: board type and node address

**Board type.** `UMCUB_CFG_BOARD_TYPE` (u32 product id) and `UMCUB_CFG_BOARD_REV` (hardware revision) are reported
by the text command `i` and to the application (`umcub_boot_info()->board_type`, `->board_rev`).

With a board type other than 0, every image must carry the same value in a signed TLV (tag `0xA0`, u32 little
endian). `umcub_sign_image()` and `umcub image sign` add it automatically from the board configuration.
MCUboot rejects an image with another board type, without one or with a malformed or unreadable one, before
installing it. This holds even when the image is signed with the right key, so firmware of another product cannot be
booted:

```
E: image 0 slot 0 is for board type 0x46103002, this is 0x46103001
E: Image in the primary slot is not valid!
```

`verify` applies the same rule. Images signed before a board type was set lack the TLV and have to be re-signed.

**Image in its slot.** With `UMCUB_CFG_IMAGE_VECTOR_CHECK` (default on, about 250 bytes) an image is also rejected
when the reset vector of its vector table is not a Thumb address inside the image as it lies in the slot it runs from
(the primary slot; the slot itself with direct-xip), when the vector table (slot start + the image's header size,
`--header-size` of the signing) is not on the family's VTOR alignment (0x200; H7 0x400), or when the initial stack
pointer is not a word-aligned address in the SRAM region (0x10000000-0x3FFFFFFF). This catches a valid, signed image
under the wrong image number - e.g. the CM7 application uploaded as image 1 of a dual-core part - and applications not
linked for the slot. An encrypted update is checked for the alignment (its header is plain) already in the secondary
slot, its vectors once it is plain in the primary slot. On the dual-core H7 the CM4 then stays parked and the CM7
application runs:

```
E: image 1 slot 0: vector table at 0x08100400 SP 0x24080000 reset 0x08020ba5 not for this slot
W: boot_go failed, trying image 0 alone
W: second core stays parked (no valid image 1)
```

**Node address.** The address of a device on a shared bus (RS485, CAN, ...). The bootloader takes the first of:

1. the application: `umcub_set_node_address(addr)` stores it in the handoff RAM, where it survives resets but not
   power cycles, so call it on every start;
2. `UMCUB_CFG_NODE_ADDR_FLASH`: the address of a 32-bit word in flash holding `UMCUB_NODE_ADDR_WORD(addr)`
   (`umcub.h`, `addr | ~addr << 16`). Put it into a field of the application's own settings structure at a fixed
   address and the node is addressable right after power-up, before the application has run - no flash page of
   its own. The word must lie outside the image slots (checked at compile time); erased flash means "no address";
3. the board hook `bool umcub_board_node_address(uint16_t *addr)` in `umcub_board.c` (DIP switches, EEPROM);
4. `UMCUB_CFG_NODE_ADDR`, the address of this build (default 0): one build per node, addressable after power-up
   without a flash word.

0 and 0xFFFF (broadcast) count as not set in a source: the next one decides, so a stale request for 0 in the handoff
RAM does not hide the flash word.

A second board hook, `void umcub_board_init(void)` (`umcub_port.h`), runs once per boot right after the clocks and the
watchdog are up and before MCUboot touches the slots: the place for option bytes (write protection of the
bootloader, boot source, brown-out level) or board power that must be set early. It may reset the MCU, e.g. to load
new option bytes; the default does nothing.

Only umcub link and the CAN IDs use the address: a bootloader with neither has none (0, the sources above are
not compiled). 0 means unassigned: the node is then reachable by its UID only. The bootloader reports the address it uses (`i`,
`umcub_boot_info()->node_addr`).

## Reference boards

**NUCLEO-H755ZI-Q** ([`boards/nucleo_h755zi_q/defconfig`](../boards/nucleo_h755zi_q/defconfig), what depends on the core and
the dual-core mode in [`Kconfig`](../boards/nucleo_h755zi_q/Kconfig); [Kconfig](configuration.md#kconfig)): one
bootloader for both cores (CM7 and CM4 images), all transports, log on the ST-LINK virtual COM port (USART3,
115200), recovery by B1 held during reset. Before the first start the option bytes must let the CM4 wait in the
bootloader: `tools/hw/h755_option_bytes.py single` (see [Configuration](configuration.md#dual-core-h745h755h747h757)).

**Blue Pill** ([`boards/bluepill_f103c8/defconfig`](../boards/bluepill_f103c8/defconfig); configured with Kconfig,
see [Kconfig](configuration.md#kconfig)): STM32F103C8T6, SMP over USART1 (PA9 TX, PA10 RX, the pins of
the ROM bootloader), overwrite mode, bootloader 32 KiB + two 16 KiB slots.

There is no user button. Recovery mode starts on a request from the application (key `b` in the example), when there
is no valid image, or when `b` arrives within 300 ms after reset (`UMCUB_CFG_ENTRY_WAIT_MS`).
`--line-buffers 4` matches `UMCUB_CFG_SMP_MTU` = 512 (20 KiB SRAM).

RS485 through a MAX485 on USART3 (PB10 TX, PB11 RX, DE on PB12): fragment `boards/bluepill_f103c8/variants/rs485.conf`.
The example's console follows the bootloader's UART - instance, pins, baud rate, DE pin - so on an RS485 bus it
answers there and `b` sends it back to the bootloader.

USB (CDC with SMP and DFU, micro-USB connector) needs more room: preset `bluepill-usb` (fragment
`boards/bluepill_f103c8/variants/usb.conf`: bootloader 44 KiB, two 10 KiB slots; the example in the same tree uses the same
layout):

```sh
cmake --preset bluepill-usb && cmake --build --preset bluepill-usb
smpmgr --port /dev/ttyACM0 --line-buffers 4 image upload build/bluepill-usb/examples/bluepill_app/bluepill_app.signed.bin
dfu-util -a 0 -D build/bluepill-usb/examples/bluepill_app/bluepill_app.signed.bin -R
```

The F1 has no switchable D+ pull-up and the Blue Pill ties D+ to 3.3 V, so the board looks attached whenever it is
powered, and a host would try to enumerate a device that does not answer. The STM32F1 port therefore drives D+ low
(detached) from reset on, and whenever its USB is not running. That includes the application: an application that
uses USB itself must make PA12 an input before enabling its USB peripheral. The USB preset has no wait window
(`UMCUB_CFG_ENTRY_WAIT_MS=0`): USB would attach and vanish again on every boot (see the option's help).
While a debugger holds the MCU in reset (`mode=UR`) D+ floats high again: flash with `mode=HOTPLUG`, or with the
USB cable unplugged.

CAN (bxCAN, classic CAN, ISO-TP like on the H7) on PB9 TX / PB8 RX with an external transceiver: fragment
`boards/bluepill_f103c8/variants/can.conf` (+2.6 K, [Bootloader size](size.md); still in the 32 KiB region), host side `umcub -d can:...` ([host tool](host.md)). Not together with
USB: on the F103 both share the same 512 bytes of SRAM (the build refuses it).

**Black Pill** ([`boards/blackpill_f411ce/defconfig`](../boards/blackpill_f411ce/defconfig), WeAct; configured
with Kconfig, see [Kconfig](configuration.md#kconfig)):
STM32F411CEU6, 25 MHz crystal, SMP over USART1 (PA9 TX, PA10 RX), overwrite mode, bootloader in sectors 0-1
(32 KiB), slots in sectors 5 and 6 (128 KiB each; sectors 2-4 and 7 stay free, e.g. for application data). A slot
spanning sectors of different sizes does not work with upgrades, see "Slots" above. Recovery by KEY (PA0) held during
reset, LED PC13. A slot is one sector, so SMP upload erases it on the first chunk (about 2 s); the CPU stalls meanwhile, so a watchdog (`UMCUB_CFG_WATCHDOG_MS`) needs at
least 3 s (LSI 17..47 kHz). RS485 through a MAX485 (RO PA10, DI PA9, DE and /RE on PA8): fragment
`boards/blackpill_f411ce/variants/rs485.conf`; SMP and log on USART2 instead (PA2 TX, PA3 RX, e.g. a USB-UART adapter):
`boards/blackpill_f411ce/variants/usart2.conf`. The console in [`examples/blackpill_app`](../examples/blackpill_app)
uses the bootloader's UART instance, pins, baud rate and RS485 DE pin and polarity. With the bootloader's UART
disabled, the example uses USART1 on PA9/PA10 at 115200 baud. The console uses 16× oversampling at the application's
25 MHz peripheral clock, giving a maximum of 1.56 Mbaud (1 Mbaud on the 16 MHz HSI fallback).
These commands build and upload the default example.

```sh
cmake --preset blackpill && cmake --build --preset blackpill --target flash
smpmgr --port /dev/ttyUSB0 --timeout 5 image upload build/blackpill/examples/blackpill_app/blackpill_app.signed.bin
```

The F411 has no RNG: nonces (umcub link) and the key unwrap of encrypted images use ADC noise of the temperature
sensor, like the F1 (`port/stm32f4/entropy.c`). umcub link on RS485: `variants/rs485.conf` + `variants/rs485_link.conf`.
An own upload protocol instead of SMP (`UMCUB_CFG_PROTO_USER`, see [Recovery mode](recovery.md)):
`boards/blackpill_f411ce/variants/proto_user.conf` with the host script `examples/board_protocol/proto_upload.py`.
Ethernet through an ENC28J60 module on SPI1 (SCK PA5, SO PA6, SI PA7, CS PA4, RESET PB0; log on USART2):
`variants/usart2.conf` + `variants/enc28j60.conf`, see [External controllers](#1-board-driver-under-a-built-in-transport).
Encrypted images need a 48 KiB bootloader (`boards/blackpill_f411ce/variants/encrypt.conf`, sectors 0-2) and go through the
secondary slot: no in-place decryption on the F4 (it would buffer a 128 KiB sector in RAM).

USB (CDC with SMP and DFU on the USB-C socket, OTG FS PA11/PA12) needs a 48 KiB bootloader (sectors 0-2) and the
crystal: the 48 MHz come from the PLL, and on the HSI they would be too far off for USB (the port then refuses USB
and the bootloader goes on without it). Fragment `boards/blackpill_f411ce/variants/usb.conf`; the slots stay where they are, so
the example of the default build works unchanged. VBUS sensing is off (PA9 stays free for USART1); the board has a
switchable D+ pull-up inside the MCU, so unlike the Blue Pill it detaches cleanly in reset:

```sh
cmake -S . -B build/blackpill-usb -G Ninja -DCMAKE_BUILD_TYPE=Release -DUMCUB_BOARD=blackpill_f411ce \
      -DUMCUB_CONF=boards/blackpill_f411ce/variants/usb.conf
cmake --build build/blackpill-usb
smpmgr --port /dev/ttyACM0 image upload build/blackpill/examples/blackpill_app/blackpill_app.signed.bin
dfu-util -a 0 -D build/blackpill/examples/blackpill_app/blackpill_app.signed.bin -R
```

**NUCLEO-G474RE** ([`boards/nucleo_g474re/defconfig`](../boards/nucleo_g474re/defconfig), MB1367, UM2505; built in the
test matrix, not run on this board yet - the G4 port runs FDCAN updates on a custom STM32G474RET6 board): 24 MHz
crystal, SMP over USART2 on PA2 TX / PA3 RX (where the ST-LINK virtual COM port is by default, SB17 / SB23), B1 USER
(PC13) held at reset stays in recovery, LD2 (PA5) blinks. Overwrite mode, slots of 224 KiB at 0x08008000 and 0x08040000. FDCAN1 on PA12 TX / PA11 RX with an
external transceiver: `variants/can.conf`.

The G4 flash has two bank modes, set by the option bit DBANK: two banks of 2 KiB pages (the factory setting; bank 2
always from 0x08040000, so on the 128 and 256 KiB parts a gap lies between the banks) or one bank of 4 KiB pages.
`UMCUB_CFG_FLASH_DUAL_BANK` must match the device's option bit: the layout is checked for that mode (a slot in the gap
or off the pages stops the configuration), and a device in the other mode refuses every flash write and erase.
`variants/single_bank.conf` is the single-bank build. A double ECC error (a double word cut by a power loss) raises an
NMI; the port turns it into a read error, so MCUboot treats the slot as damaged instead of hanging. Nonces (umcub
link) and the key unwrap of encrypted images come from the RNG on the HSI48. RS485 with the umcub link like on the
other boards: `variants/rs485_link.conf` (USART2 PA2 / PA3, hardware DE on PA1, a transceiver such as a MAX485);
SECURE link with encryption and encrypted images in a 48 KiB bootloader: `variants/secure.conf`. The handoff area lies
in the CCM SRAM (its alias at the end of the 128 KiB): keep the option bits as they leave the factory, `CCMSRAM_RST`
= 1 (a reset that erases the CCM SRAM loses the requests to the bootloader) and SRAM parity off (`SRAM_PE` = 1; with
parity the startup's reads of never-written SRAM raise an NMI on every power-on: a reset loop until `SRAM_PE` is set
back over SWD). The startup reads every
SRAM block once before its first write (erratum ES0430 2.2.6); an application's own startup needs the same.

## External controllers and custom transports

Interfaces are often attached through a separate chip: a CAN controller on SPI (MCP2515, MCP2518FD), an Ethernet
MAC on SPI (ENC28J60, LAN9250), a W5500 with its own TCP/IP, an RS-485 line with its own framing, a BLE module.
The bootloader supports this at two levels. Both live in the board code - `boards/<board>/umcub_board.c` and any
other `.c` file in the board directory, all added to the build automatically. Board code may use LL / registers: it
is tied to the MCU anyway.

Verified on hardware: level 1 for Ethernet with an ENC28J60 on the Black Pill (below). The CAN board driver and the
board transport (level 2) are exercised by the build matrix and the host test `umcub_host_board` only.

### 1. Board driver under a built-in transport

ISO-TP + SMP (CAN) and the IPv4/ARP/DHCP/UDP stack + SMP (Ethernet) sit on a small driver interface. Select the
board driver and implement that interface:

```
UMCUB_CFG_TRANSPORT_CAN=y
UMCUB_CFG_CAN_DRIVER_BOARD=y     # the on-chip CAN driver (FDCAN / bxCAN) is not compiled
UMCUB_CFG_TRANSPORT_ETH=y
UMCUB_CFG_ETH_DRIVER_BOARD=y     # the on-chip MAC driver is not compiled
```

| Transport | Functions to implement (`port/include/...`) | Contract |
|---|---|---|
| CAN | `umcub_port_can_init(cfg)`, `_deinit()`, `_send(id, data, len)`, `_tx_idle()`, `_recv(&id, data, &len)` (`umcub_port_can.h`) | receive only `cfg->rx_id`; `send` returns `UMCUB_EBUSY` when the TX buffer is full; `tx_idle` is true once every sent frame is on the bus (ISO-TP STmin); `len` up to 8 (classic) or 64 (`cfg->fd`) |
| Ethernet | `umcub_port_eth_init(mac, phy, pins, npins)`, `_deinit()`, `_link()`, `_tx(frame, len)`, `_rx(buf, max)` (`umcub_port_eth.h`) | whole Ethernet frames without FCS; `pins` is `NULL` when `UMCUB_CFG_ETH_RMII_PINS` is not set; `rx` returns 0 when nothing arrived |

All CAN settings from the config (`UMCUB_CFG_CAN_BITRATE`, `_FD`, `_RX_ID`, `_EXT_ID`, ...) reach the
driver through `umcub_can_cfg_t`; `_TX_ID` (plus the node address) comes as `id` of `send`. Everything above
the driver works as with the on-chip controller, including the `umcub` tool, `mcumgr --conntype udp`, text commands and verify/hash.

Example: [`boards/blackpill_f411ce/enc28j60.c`](../boards/blackpill_f411ce/enc28j60.c), an ENC28J60 module on SPI1
(fragment `boards/blackpill_f411ce/variants/enc28j60.conf`; the pins are board options in
[`boards/blackpill_f411ce/Kconfig`](../boards/blackpill_f411ce/Kconfig)).
About 380 lines, polled, with the chip's errata handled in the driver; the bootloader with the IPv4 / DHCP / UDP stack
is about 30 K and still fits the Black Pill's 32 KiB. Typical: DHCP lease about 0.2 s after reset, a 110 K image
over `umcub upload` in 1.6 s.

### 2. Board transport

For anything that is not CAN or raw Ethernet, write a whole transport. It is polled together with the built-in
ones; responses go back to the transport the request came from.

Set `UMCUB_CFG_TRANSPORT_USER=y` and:

```c
/* umcub_board.c - a packet transport, e.g. a W5500 UDP socket */
#include "umcub_cfg.h"            /* UMCUB_CFG_* */
#include "umcub_transport.h"      /* also declares umcub_transport_user */
#include "umcub_handoff.h"

/* a full SMP packet; on a umcub link (UMCUB_CFG_USER_LINK) a link frame around one */
static uint8_t rx[UMCUB_CFG_USER_LINK ? UMCUB_TRANSPORT_LINK_PACKET_MAX : UMCUB_CFG_SMP_MTU];

static int  w5500_init(void)   { /* SPI + chip setup, open UDP socket */ return 0; }
static void w5500_deinit(void) { /* close socket, SPI/GPIO/EXTI back to reset state */ }
static void w5500_poll(void)
{
    size_t n = /* non-blocking: datagram waiting? read it into rx */ 0;
    if (n) {
        umcub_smp_packet_rx(&umcub_transport_user, rx, n);   /* raw SMP or a text command */
    }
}
static int w5500_send(const uint8_t *pkt, size_t len) { /* send to the last sender */ return 0; }

const umcub_transport_t umcub_transport_user = {
    .id = UMCUB_TRANSPORT_USER,
    .init = w5500_init, .deinit = w5500_deinit, .poll = w5500_poll, .send_packet = w5500_send,
    .link = UMCUB_CFG_USER_LINK,  /* must match the option, or the transport stays off (not polled or heard) */
};
```

There are two kinds of transport, matching the built-in ones:
- **packet** (`poll` + `send_packet`, like CAN and UDP): whole SMP packets in and out. A packet that is not SMP is
  treated as a text command.
- **stream** (`read` + `write`, like UART and USB CDC): bytes of the SMP serial protocol (NLIP lines, base64) plus
  typed text commands. `read` is non-blocking and returns what is available; `write` may block until sent, with a
  timeout.

After an update over it, `umcub_boot_info()->last_transport` in the application is `UMCUB_TRANSPORT_USER`.

### Rules for board drivers and transports

- The bootloader is a single polled loop without an RTOS. Nothing may block without a bound: use
  `umcub_port_millis()` timeouts.
- Interrupts are optional. If you use them, the ISR only moves data into a buffer.
- `deinit` must put every peripheral, pin, EXTI line and DMA channel it touched back into reset state (RCC reset is
  the simplest way). It runs right before the jump into the application.
- No heap, static buffers only.
- A transparent UART↔CAN or UART↔RS-485 bridge that just forwards bytes needs nothing: for the bootloader it is
  the UART transport.

Checked by the build matrix (`tests/boards/custom_drivers`: board CAN + Ethernet drivers + board transport, the
on-chip drivers left out) and by the host test `umcub_host_board` (SMP over a board CAN driver, SMP and commands
over a board transport, DHCP through a board Ethernet driver, deinit of all three). The CAN board driver and the board
transport have not been run with a real external controller yet (the Ethernet one has, above).
