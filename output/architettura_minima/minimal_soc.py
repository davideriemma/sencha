#!/usr/bin/env python3
import os
os.environ['VIRTUAL_ENV'] = '/Users/davideriemma/.venvs/thesis'

#
# Architettura minima LiteX per il BSP Zephyr (tesi).
#
# Un'unica definizione dell'architettura (ARCH) viene istanziata su due target:
#   - sim      : simulazione Verilator (stessa piattaforma di litex_sim);
#   - gatemate : Olimex GateMate A1-EVB (target litex-boards).
# In questo modo mappa di memoria, CSR e interrupt, cioe' tutto cio' che il BSP Zephyr
# deve conoscere, restano identici tra simulazione e scheda; cambiano solo clock e I/O.
#
# Esempi:
#   ./minimal_soc.py --target sim --run                       # BIOS LiteX in simulazione
#   ./minimal_soc.py --target sim --run --ram-init zephyr.bin # avvio diretto di Zephyr
#   ./minimal_soc.py --target gatemate --run                  # sintesi per la scheda
#   ./minimal_soc.py --target sim --no-compile                # solo Verilog + CSR + overlay
#

import os
import argparse

from migen import *

from litex.gen import *

from litex.build.sim        import SimPlatform
from litex.build.sim.config import SimConfig

from litex.soc.integration.common   import get_mem_data, get_boot_address
from litex.build.io                 import CRG
from litex.soc.integration.soc_core import SoCCore
from litex.soc.integration.builder  import Builder

from litex.tools.litex_sim            import _io as sim_io
from litex.tools.litex_json2dts_zephyr import generate_dts_config, _overlay_handlers

# Architettura minima ------------------------------------------------------------------------------

ARCH = dict(
    # CPU: VexRiscv "standard" = RV32IM, cache I/D, 32 linee di interrupt. E' la CPU attesa dal
    # SoC "litex_vexriscv" di Zephyr.
    cpu_type                 = "vexriscv",
    cpu_variant              = "standard",

    # Bus di sistema: Wishbone 32 bit. E' il punto in cui inserire il Bus Firewall.
    bus_standard             = "wishbone",
    bus_data_width           = 32,
    bus_address_width        = 32,

    # CSR a 32 bit: valore predefinito di Zephyr (CONFIG_LITEX_CSR_DATA_WIDTH).
    csr_data_width           = 32,

    # Memorie.
    integrated_rom_size      = 0x2_0000, # 128 KiB, BIOS LiteX (ridimensionata al contenuto).
    integrated_sram_size     = 0x2000,   #   8 KiB, stack/dati del BIOS.
    integrated_main_ram_size = 0x1_0000, #  64 KiB, RAM in cui Zephyr viene caricato ed eseguito.

    # Periferiche richieste da Zephyr.
    with_uart                = True,     # litex,uart           -> console.
    uart_baudrate            = 115200,
    with_timer               = True,     # litex,timer0         -> system tick.
    timer_uptime             = True,     #   registri uptime_*  -> richiesti dal driver timer Zephyr.
    with_ctrl                = True,     # litex,soc-controller -> reset/reboot.
)

# Target: simulazione ------------------------------------------------------------------------------

SIM_CLK_FREQ = int(1e6)

class SimMinimalSoC(SoCCore):
    def __init__(self, **kwargs):
        platform = SimPlatform("SIM", sim_io)
        self.crg = CRG(platform.request("sys_clk"))
        SoCCore.__init__(self, platform, clk_freq=SIM_CLK_FREQ,
            ident     = "Minimal LiteX SoC (sim)",
            uart_name = "sim",
            **kwargs)

def sim_config():
    config = SimConfig()
    config.add_clocker("sys_clk", freq_hz=SIM_CLK_FREQ)
    config.add_module("serial2console", "serial")
    return config

# Target: Olimex GateMate A1-EVB -------------------------------------------------------------------

def gatemate_soc(with_ethernet=False, with_i2c=False, with_can=False, with_can_spi=False, eth_slots=2, **kwargs):
    from litex_boards.targets.olimex_gatemate_a1_evb import BaseSoC
    soc = BaseSoC(sys_clk_freq=24e6, with_led_chaser=False, uart_name="serial", toolchain="peppercorn",
        **kwargs)
    # I2C (bitbang, litex,i2c) sul connettore UEXT: pin 5 SCL, pin 6 SDA.
    if with_i2c:
        from litex.build.generic_platform import Subsignal, Pins
        from litex.soc.cores.bitbang import I2CMaster
        soc.platform.add_extension([("i2c", 0, Subsignal("scl", Pins("UEXT:4")), Subsignal("sda", Pins("UEXT:5")))])
        soc.i2c0 = I2CMaster(soc.platform.request("i2c", 0))
    # CAN: controller compatibile SJA1000 (freecores/can) sul connettore UEXT: pin 3 TX, pin 4 RX.
    if with_can:
        from litex.build.generic_platform import Subsignal, Pins
        from litex.soc.interconnect import wishbone
        from litex.soc.integration.soc import SoCRegion
        can_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "eval_max_pheripherals", "can")
        can_dir  = os.path.join(can_root, "rtl", "verilog")
        soc.platform.add_verilog_include_path(can_dir)
        soc.platform.add_verilog_include_path(os.path.join(can_root, "bench", "verilog"))
        soc.platform.add_source(os.path.join(can_root, "..", "can_wishbone.v"))
        soc.platform.add_source_dir(can_dir)
        soc.platform.add_extension([("can", 0, Subsignal("tx", Pins("UEXT:2")), Subsignal("rx", Pins("UEXT:3")))])
        pads    = soc.platform.request("can", 0)
        can_wb  = wishbone.Interface(data_width=8, address_width=32, addressing="word")
        soc.bus.add_slave("can0", can_wb, SoCRegion(origin=0x8200_0000, size=0x100, cached=False))
        can_irq = Signal()
        soc.specials += Instance("can_top",
            i_wb_clk_i = ClockSignal("sys"),
            i_wb_rst_i = ResetSignal("sys"),
            i_wb_dat_i = can_wb.dat_w,
            o_wb_dat_o = can_wb.dat_r,
            i_wb_cyc_i = can_wb.cyc,
            i_wb_stb_i = can_wb.stb,
            i_wb_we_i  = can_wb.we,
            i_wb_adr_i = can_wb.adr[0:8],
            o_wb_ack_o = can_wb.ack,
            i_clk_i    = ClockSignal("sys"),
            i_rx_i     = pads.rx,
            o_tx_o     = pads.tx,
            o_irq_on   = can_irq,
        )
    # CAN external via SPI (MCP2515) sul connettore UEXT: pin 7 MISO, 8 MOSI, 9 SCK, 10 CS (pins 3V3/GND).
    if with_can_spi:
        from litex.soc.cores.spi import SPIMaster
        from litex.build.generic_platform import Subsignal, Pins

        # Define SPI pins on UEXT connector
        soc.platform.add_extension([("spi", 0,
            Subsignal("miso", Pins("UEXT:6")),
            Subsignal("mosi", Pins("UEXT:7")),
            Subsignal("clk",  Pins("UEXT:8")),
            Subsignal("cs_n", Pins("UEXT:9")))])

        # Create SPI master instance
        pads = soc.platform.request("spi", 0)
        spi_master = SPIMaster(pads, data_width=8, sys_clk_freq=24e6, spi_clk_freq=1e6)
        soc.spimaster = spi_master
    # Ethernet handling - add it after the soc is created, following litex-boards pattern:
    if with_ethernet:
        from litex_boards.extensions.pmod import PmodLAN8720
        from liteeth.phy.rmii import LiteEthPHYRMII
        soc.platform.add_extension(PmodLAN8720("PMOD"))
        soc.ethphy = LiteEthPHYRMII(clock_pads=soc.platform.request("eth_rmii_clocks"), pads=soc.platform.request("eth_rmii"), refclk_cd=None)
        soc.add_ethernet(phy=soc.ethphy, nrxslots=eth_slots, ntxslots=eth_slots)
    return soc

# Overlay Zephyr -----------------------------------------------------------------------------------

def generate_zephyr_overlay(csr_json, output_dir):
    import json
    with open(csr_json) as f:
        csr = json.load(f)
    dts, config = generate_dts_config(csr, _overlay_handlers)
    with open(os.path.join(output_dir, "overlay.dts"), "w") as f:
        f.write(dts)
    with open(os.path.join(output_dir, "overlay.config"), "w") as f:
        f.write(config)

# Build --------------------------------------------------------------------------------------------

def main():
    here   = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(description="Architettura minima LiteX per BSP Zephyr.")
    parser.add_argument("--target",      default="sim", choices=["sim", "gatemate"], help="Target.")
    parser.add_argument("--output-dir",  default=None,                               help="Cartella di build (default: build/<target>).")
    parser.add_argument("--run",         action="store_true",                        help="sim: compila ed esegue Verilator; gatemate: esegue la toolchain FPGA.")
    parser.add_argument("--no-compile",  action="store_true",                        help="Non compila BIOS e gateware: genera solo Verilog, CSR e overlay.")
    parser.add_argument("--ram-init",    default=None,                               help="sim: binario (es. zephyr.bin) precaricato in main_ram e avviato dal BIOS.")
    parser.add_argument("--main-ram-size", default=None, type=lambda v: int(v, 0),   help="Dimensione main_ram (default: {:#x}).".format(ARCH["integrated_main_ram_size"]))
    parser.add_argument("--with-ethernet", action="store_true",                        help="gatemate: Ethernet RMII (Pmod LAN8720 su PMOD).")
    parser.add_argument("--with-i2c",      action="store_true",                        help="gatemate: I2C master su UEXT.")
    parser.add_argument("--with-can",      action="store_true",                        help="gatemate: controller CAN SJA1000 (freecores/can) su UEXT.")
    parser.add_argument("--with-can-spi",  action="store_true",                        help="gatemate: controller CAN MCP2515 via SPI su UEXT.")
    parser.add_argument("--eth-slots",     type=int, default=2,                        help="gatemate: slots Ethernet (default 2).")
    parser.add_argument("--bios-small",    action="store_true",                        help="gatemate: smaller BIOS (lto + console lite).")
    args = parser.parse_args()

    kwargs = dict(ARCH)
    if args.main_ram_size is not None:
        kwargs["integrated_main_ram_size"] = args.main_ram_size

    # SoC.
    if args.target == "sim":
        if args.ram_init is not None:
            kwargs["integrated_main_ram_init"] = get_mem_data(args.ram_init,
                data_width = 32,
                endianness = "little",
                offset     = 0x4000_0000)
        soc = SimMinimalSoC(**kwargs)
        if args.ram_init is not None:
            soc.add_constant("ROM_BOOT_ADDRESS", get_boot_address(args.ram_init) or soc.mem_map["main_ram"])
    else:
        if args.ram_init is not None:
            parser.error("--ram-init e' disponibile solo con --target sim.")
        soc = gatemate_soc(with_ethernet=args.with_ethernet, with_i2c=args.with_i2c, with_can=args.with_can, 
                           with_can_spi=args.with_can_spi, eth_slots=args.eth_slots, **kwargs)

    # Build.
    output_dir = args.output_dir or os.path.join(here, "build", args.target)
    
    # Create builder with appropriate options
    builder = Builder(soc,
        output_dir       = output_dir,
        compile_software = not args.no_compile,
        compile_gateware = not args.no_compile,
        csr_json         = os.path.join(output_dir, "csr.json"),
        csr_csv          = os.path.join(output_dir, "csr.csv"),
        bios_lto         = args.bios_small,
        bios_console     = "lite" if args.bios_small else "full",
    )
    
    if args.target == "sim":
        builder.build(sim_config=sim_config(), interactive=True, run=args.run)
    else:
        builder.build(run=args.run)

    # Overlay Zephyr (device tree + Kconfig) ricavato dalla mappa CSR appena generata.
    generate_zephyr_overlay(builder.csr_json, output_dir)

if __name__ == "__main__":
    main()
