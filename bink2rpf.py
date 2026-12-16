"""bink2rpf: patches Bink2Scarlett.dll so that its DllMain makes the game accept custom RPFs.

The DLL gets a new section (.rpf9) with a small stub and an import table that adds
GetModuleHandleW and VirtualProtect. The entry point runs the stub, which patches the
game's RPF signature verifier in memory and jumps to the original entry point.
The .exe on disk stays untouched, so VODKA still recognises the build.

    python bink2rpf.py "E:\\path\\to\\game"

The original is kept as Bink2Scarlett.dll.orig; copy it back to undo.
"""
import struct
import sys
from pathlib import Path

import pefile

# Series X 1.0.2.1 (BLAKE3 b99f876b...), same site and bytes as SRC\rpf9.rs.
RVA = 0x28CE530
EXPECT = bytes.fromhex("564883ec208339024889ce7201cc")
SECTION = b".rpf9"
# (DLL, function): the names the game itself links them under.
IMPORTS = [
    ("api-ms-win-core-libraryloader-l1-2-0.dll", "GetModuleHandleW"),
    ("api-ms-win-core-memory-l1-1-0.dll", "VirtualProtect"),
]


def align(value, to):
    return (value + to - 1) // to * to


def stub(va, iat_get_module, iat_protect, entry):
    """x64 code at RVA `va`, called as DllMain(rcx=instance, edx=reason, r8=reserved).

    shortcut: no unwind info, and no image-size check before reading RVA; add both if
    this has to survive other game builds.
    """
    code = bytearray()
    jumps, labels = [], {}

    def emit(text):
        code.extend(bytes.fromhex(text))

    def short_jump(opcode, label):
        emit(opcode + "00")
        jumps.append((len(code), label))

    def rip(opcode, target):
        emit(opcode)
        code.extend(struct.pack("<i", target - (va + len(code) + 4)))

    emit("83fa01")                      # cmp edx, DLL_PROCESS_ATTACH
    rip("0f85", entry)                  # any other reason: straight to the original
    emit("51 52 4150 4883ec30")         # save rcx, rdx, r8; stack stays 16-byte aligned
    emit("31c9")                        # xor ecx, ecx
    rip("ff15", iat_get_module)         # GetModuleHandleW(NULL): the game's image
    emit("4805")                        # add rax, RVA
    code.extend(struct.pack("<I", RVA))
    emit("4889442428")                  # mov [rsp+28h], rax
    for at in (0, len(EXPECT) - 8):     # two overlapping qword compares cover EXPECT
        emit("48ba")                    # mov rdx, imm64
        code.extend(EXPECT[at:at + 8])
        emit("483950" + f"{at:02x}")    # cmp [rax+at], rdx
        short_jump("75", "done")
    emit("4889c1 ba03000000 41b840000000 4c8d4c2420")  # (site, 3, RWX, &old)
    rip("ff15", iat_protect)
    emit("85c0")
    short_jump("74", "done")
    emit("488b4c2428 66c701b001 c64102c3")             # mov al,1; ret
    emit("488b4c2428 ba03000000 448b442420 4c8d4c2420")  # (site, 3, old, &old)
    rip("ff15", iat_protect)
    labels["done"] = len(code)
    emit("4883c430 4158 5a 59")
    rip("e9", entry)                    # original DllMain

    for end, label in jumps:
        assert 0 <= labels[label] - end < 128, "short jump out of range"
        code[end - 1] = labels[label] - end
    return bytes(code)


def patch(data, make_stub=None, imports=IMPORTS, section=SECTION):
    """Returns the patched image of the DLL `data`.

    make_stub(va, iat_rvas, entry) returns the new section's code; its length must not
    depend on the addresses. iat_rvas follow the order of `imports`.
    """
    make_stub = make_stub or (lambda va, iat, entry: stub(va, iat[0], iat[1], entry))
    pe = pefile.PE(data=data)
    opt = pe.OPTIONAL_HEADER
    if any(s.Name.rstrip(b"\0") == section for s in pe.sections):
        raise SystemExit("already patched")
    header_at = pe.sections[-1].get_file_offset() + 40
    if header_at + 40 > opt.SizeOfHeaders or any(data[header_at:header_at + 40]):
        raise SystemExit("no room for another section header")
    if opt.DATA_DIRECTORY[4].Size:
        raise SystemExit("signed DLL: not handled")

    va = align(opt.SizeOfImage, opt.SectionAlignment)
    raw = align(len(data), opt.FileAlignment)

    # Section layout: stub, new IAT slots, then the whole import table. VODKA's PE parser
    # wants descriptors, lookup tables and names in one section, so the old ones are copied.
    stub_size = len(make_stub(va, [0] * len(imports), 0))
    iat_at = align(stub_size, 16)
    body = bytearray(iat_at + 16 * len(imports))
    iats = [va + iat_at + 16 * i for i in range(len(imports))]

    def add(blob):
        body.extend(bytes(align(len(body), 8) - len(body)))
        rva = va + len(body)
        body.extend(blob)
        return rva

    # (DLL, functions by name or ordinal thunk, IAT RVA). Old IATs stay where code expects them.
    tables = [
        (d.dll, [1 << 63 | i.ordinal if i.import_by_ordinal else i.name for i in d.imports], d.struct.FirstThunk)
        for d in pe.DIRECTORY_ENTRY_IMPORT
    ]
    tables += [(dll.encode(), [f.encode()], iat) for iat, (dll, f) in zip(iats, imports)]

    descriptors = bytearray()
    for dll, functions, first_thunk in tables:
        thunks = [f if isinstance(f, int) else add(b"\0\0" + f + b"\0") for f in functions]
        lookup = add(struct.pack(f"<{len(thunks) + 1}Q", *thunks, 0))
        descriptors += struct.pack("<5I", lookup, 0, 0, add(dll + b"\0"), first_thunk)
        if first_thunk >= va:
            struct.pack_into("<Q", body, first_thunk - va, thunks[0])
    descriptors += bytes(20)
    body += bytes(align(len(body), 4) - len(body))
    table_at = len(body)
    body += descriptors
    body[:stub_size] = make_stub(va, iats, opt.AddressOfEntryPoint)

    raw_size = align(len(body), opt.FileAlignment)
    out = bytearray(data) + bytes(raw - len(data)) + body + bytes(raw_size - len(body))
    # Code, execute, read, write (the loader writes the new IAT).
    struct.pack_into("<8s6I2HI", out, header_at, section, len(body), va, raw_size, raw, 0, 0, 0, 0, 0xE0000020)

    opt_at = opt.get_file_offset()
    struct.pack_into("<H", out, pe.FILE_HEADER.get_file_offset() + 2, len(pe.sections) + 1)
    struct.pack_into("<I", out, opt_at + 16, va)                                      # entry point
    struct.pack_into("<I", out, opt_at + 56, align(va + len(body), opt.SectionAlignment))  # SizeOfImage
    struct.pack_into("<2I", out, opt_at + 112 + 8 * 1, va + table_at, len(descriptors))    # imports
    struct.pack_into("<2I", out, opt_at + 112 + 8 * 11, 0, 0)                              # bound imports
    struct.pack_into("<I", out, opt_at + 64, 0)                                            # checksum
    return bytes(out)


def main(game_dir):
    dll = Path(game_dir) / "Bink2Scarlett.dll"
    backup = dll.with_name(dll.name + ".orig")
    exe = pefile.PE(str(Path(game_dir) / "game_scarlett_master.exe"), fast_load=True)
    if exe.get_data(RVA, len(EXPECT)) != EXPECT:
        raise SystemExit("game_scarlett_master.exe is another build (or already patched): nothing changed")
    data = dll.read_bytes()
    patched = patch(data)
    if backup.exists() and backup.read_bytes() != data:
        raise SystemExit(f"{backup.name} holds a different DLL: move it away first")
    backup.write_bytes(data)
    dll.write_bytes(patched)
    print(f"patched {dll} (original in {backup.name})")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
