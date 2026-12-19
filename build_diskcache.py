"""Builds diskcache.bin (flat position-independent code, entry at offset 0) from diskcache.c.

    python build_diskcache.py [gcc]      # a 64-bit MinGW gcc; only needed after changing diskcache.c
"""
import subprocess
import sys
import tempfile
from pathlib import Path

import pefile

HERE = Path(__file__).parent
SCRIPT = """SECTIONS { . = __image_base__ + 0x1000;
  .text : { *(.text.start) *(.text*) *(.rdata*) *(.data*) *(.bss*) *(COMMON) LONG(0) }
  /DISCARD/ : { *(*) } }"""


def build(gcc="gcc"):
    with tempfile.TemporaryDirectory() as folder:
        script, image = Path(folder, "flat.ld"), Path(folder, "flat.dll")
        script.write_text(SCRIPT)
        subprocess.run([gcc, "-m64", "-O2", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-fno-builtin", "-fno-strict-aliasing",
                        "-fno-tree-loop-distribute-patterns", "-mno-stack-arg-probe", "-fno-ident",
                        "-fno-stack-protector", "-fno-asynchronous-unwind-tables", "-nostdlib", "-shared",
                        "-Wl,--disable-dynamicbase", "-Wl,-e,start", f"-Wl,-T,{script}", "-o", image,
                        HERE / "diskcache.c"], check=True)
        pe = pefile.PE(data=image.read_bytes())
        code = [s for s in pe.sections if s.Name.startswith(b".text")][0]
        assert pe.OPTIONAL_HEADER.AddressOfEntryPoint == code.VirtualAddress, "start is not at offset 0"
        relocations = [e for b in getattr(pe, "DIRECTORY_ENTRY_BASERELOC", []) for e in b.entries if e.type]
        assert not relocations, "absolute addresses: not position independent"
        return code.get_data()[:code.Misc_VirtualSize].ljust(code.Misc_VirtualSize, b"\0")


if __name__ == "__main__":
    out = build(*sys.argv[1:2])
    (HERE / "diskcache.bin").write_bytes(out)
    print(f"diskcache.bin: {len(out)} bytes")
