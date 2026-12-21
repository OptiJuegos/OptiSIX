"""bink2optisix: bink2rpf (custom RPFs) plus graphics switches and a disk cache read from optisix.ini.

Bink2Scarlett.dll gets one section (.optisix) whose stub runs before the original DllMain.
It patches the RPF signature verifier, then each site its ini key asks for.
The ini is read at every game start from the DLL's folder, so editing it or moving the game needs
no re-patching.

    python bink2optisix.py "E:\\path\\to\\game"

Works on an unpatched DLL or over bink2rpf (it starts again from Bink2Scarlett.dll.orig).
An optisix.ini with the old key names is converted; the old one is kept as optisix.ini.old.
Undo: copy Bink2Scarlett.dll.orig back.
"""
import re
import struct
import sys
from pathlib import Path

import pefile

import bink2rpf

SECTION = b".optisix"
IMPORTS = bink2rpf.IMPORTS + [
    ("kernel32.dll", "GetPrivateProfileIntW"),
    ("api-ms-win-core-libraryloader-l1-2-0.dll", "GetModuleFileNameW"),
    ("kernel32.dll", "SetEnvironmentVariableW"),
]
INI_NAME = "optisix.ini"
PATH_CHARS = 1024
# The disk cache ([Disk] in the ini): diskcache.c built by build_diskcache.py, called at its first byte
# as start(ini path, cache MB, preload MB). It finds its own imports.
DISK_CODE = Path(__file__).with_name("diskcache.bin").read_bytes()
DISK_DEFAULTS = {"DiskCache": 0, "DiskCacheMaxMB": 4096, "PreloadMaxMB": 2048}    # for a missing key

# (ini key, RVA, expected bytes, written bytes). Key None = always. Same build, sites and
# bytes as _old_optisix\SRC\lib.rs. Each applies when its key is 1 to 255.
FMADD_OPACITY, ZERO_XMM2 = "c4e279a9d1", "c5e857d290"
SWITCHES = [
    (None, bink2rpf.RVA, bink2rpf.EXPECT.hex(), "b001c3"),  # RPF9, first
    ("DisableMainShadows", 0x146E4C9, "4180e001", "4180e000"),
    ("DisableWorldContactShadows", 0x5AD0BC5, FMADD_OPACITY, ZERO_XMM2),
    ("DisableWorldContactShadows", 0x5AD0C2E, FMADD_OPACITY, ZERO_XMM2),
    ("DisableWorldContactShadows", 0x5AD0C97, FMADD_OPACITY, ZERO_XMM2),
    ("DisablePedContactShadows", 0x5AD0D00, FMADD_OPACITY, ZERO_XMM2),
    ("DisableLocalLightShadows", 0x16C8A1A, "7417", "eb17"),
    ("DisableLocalLightShadows", 0x16C8A70, "4584ff", "4531ff"),
    ("DisableLocalLightShadows", 0x3E280E, "4885c9742b", "31c990"),
    ("DisableScreenSpaceReflections", 0x359653A, "0f857b100000", "90e9"),  # reflections pass
    ("DisableScreenSpaceReflections", 0x4D57CD, "0f8594000000", "90e9"),  # their denoiser
    ("DisableMotionBlur", 0x88DC60, "4883ec28", "31c0c3"),  # "enabled?" returns 0
    # More post effects and passes, sites and bytes from _old_optisix (never tested in game).
    # Its water reflections patch is left out: it crashes.
    ("DisableBloom", 0x17BF400, "e8bb331201", "0f1f440000"),  # downsample call
    ("DisableBloom", 0x17BF4C1, "e8da471201", "0f1f440000"),  # upsample call
    ("DisableLensFlares", 0x28F5D1E, "0f849d000000", "90e9"),  # sun flare
    ("DisableLensFlares", 0x28F699B, "0f8582160000", "90e9"),  # screen flares
    ("DisableHeatHaze", 0x17BDEA7, "0f840f010000", "90e9"),
    ("DisablePuddles", 0x328EF62, "0f8429050000", "90e9"),
    ("DisableLightCoronas", 0x146C320, "5541574156", "c3"),  # light halo sprites
    ("DisableBlurredEdges", 0x17C1354, "7448", "eb48"),
    ("DisableWaterFoam", 0xD30DE7, "0f85fe010000", "90e9"),  # wakes: compute pass
    ("DisableWaterFoam", 0xD9FAA2, "0f85a2040000", "90e9"),  # and draw pass
    # Exposure spot meter 0x496970: the guards of its aiming and fast-movement blocks, each of which
    # brings a black vignette (VODKA's aim_vignette).
    ("DisableAimVignette", 0x496AAF, "803df60f7007017527", "803df60f700701eb27"),
    ("DisableAimVignette", 0x496B47, "a8400f94c108d9f6c1017543", "a8400f94c108d9f6c101eb43"),
    ("DisableTurbulentDistortion", 0x290A3C3, "743c", "eb3c"),
    ("DisableLocalExposure", 0x10D4716, "0f855b030000", "90e9"),  # may leave exposure wrong
    ("DisableSubsurfaceScattering", 0x25EE9DE, "e81da1ffff", "0f1f440000"),  # subsurface: skin may go black
    ("DisableSubsurfaceScattering", 0x25EE9E8, "e853d3ffff", "0f1f440000"),
    ("DisableClouds", 0x12592CD, "e84e260202", "0f1f440000"),  # clouds: call 0x327B920 skipped
    ("DisableSkyDome", 0x337C9A3, "740d4883c468", "9090"),  # sky dome draw: its own early return
    # Ray-tracing structures: the two BuildRaytracingAccelerationStructureBatched2X wrappers and
    # the bvh_skinning pass, each made to return at once. Alone this can leave the lighting black:
    # see ENVIRONMENT.
    ("DisableRayTracing", 0xFE4E50, "55415741564155", "c3"),
    ("DisableRayTracing", 0x2490110, "55415741564155", "c3"),
    ("DisableRayTracing", 0x3260DB0, "55415741564155", "c3"),
]

# (ini key, variable, value): what DisableRayTracing also sets in VODKA's process. With LARP_RT=off
# every ray is traced against an empty structure, so it misses and the game's shaders light the scene
# by their miss path (sky, probes) instead of reading structures nobody built. VODKA reads it at the
# first ray-tracing call, after this DllMain. A card without DXR 1.1 gets the same misses from the
# custom VODKA's translator (`ray_miss` in larp-shader); stock VODKA drops those programs (black).
# Not covered: a Radeon with ray tracing, where VODKA drops programs over structures not built yet
# (LARP_DROP_UNBUILT_RT, on by default there because tracing the empty one can hang the card).
# LARP_MIP_BIAS is added to the bias of every sampler the game makes, so it reads that many levels
# coarser, also in textures without streaming bands. It saves GPU texture reads, not memory or disk.
# (ini key, variable, value, (lowest, highest) ini value that applies it)
ON = (1, 255)
ENVIRONMENT = [
    ("DisableRayTracing", "LARP_RT", "off", ON),
    ("TextureReduction", "LARP_MIP_BIAS", "3", (3, 3)),
    ("TextureReduction", "LARP_MIP_BIAS", "6", (4, 255)),
    # VODKA's fill light, off unless its launcher sets it (crates/larp-gpu/src/ambient.rs). 1 = the values of its
    # ambient-live.txt. 2 = the neutral fill not bounded by the scene's own light, so darkness gets it whole.
    ("Fullbright", "LARP_AMBIENT", "6", ON),
    ("Fullbright", "LARP_AMBIENT_NIGHT", "0.9", ON),
    ("Fullbright", "LARP_PROBE_NEUTRAL", "2", ON),
    # The most light the air scatters, as a multiple of the light around. VODKA applies it with LARP_AMBIENT on.
    ("DisableAirGlow", "LARP_AMBIENT_AIR", "0.05", ON),
    ("Fullbright", "LARP_AMBIENT_SCENE", "6", (1, 1)),
    ("Fullbright", "LARP_AMBIENT_SCENE", "0", (2, 255)),
]

# (ini key, RVA, expected, written, (lowest, highest) ini value that applies it)
PATCHES = [(*switch, ON) for switch in SWITCHES]

# LOD. 0x3E571F0 computes the frame's LOD distance scale as factors x the settings' LOD scale.
# `call 0x45F460 / mov rax, [0xA02CF00] / vmovaps xmm7, xmm0` (that setting, clamped to >= 1 in
# some modes) becomes `vmovss xmm7, [one of the game's constants] / mov rax, [0xA02CF00] / nop`.
LOD_RVA, LOD_INSN = 0x3E573E6, "e8758060fc488b050e5b1d06c5f828f8"
LOD_CONSTS = {1: (0.25, 0x6159CA4), 2: (0.1, 0x5FC7020), 3: (0.05, 0x6159B18),
              4: (0.02, 0x614F7D0), 5: (0.5, 0x5FC6EDC), 6: (0.75, 0x6159B04)}    # by LODReduction


def lod_write(constant_rva):
    load = b"\xc5\xfa\x10\x3d" + struct.pack("<i", constant_rva - (LOD_RVA + 8))
    mov = b"\x48\x8b\x05" + struct.pack("<i", 0xA02CF00 - (LOD_RVA + 15))
    return (load + mov + b"\x90").hex()


PATCHES += [("LODReduction", LOD_RVA, LOD_INSN, lod_write(at), (n, n)) for n, (_, at) in LOD_CONSTS.items()]

# Render scale of the game's own upscaler (from the Victory plugin). 0x7E93F0 GetRenderSize clamps the
# dynamic scale to [0.2, bound]; the bound is `vmovss xmm1,[rip+1.0]` at SCALE_RVA. Slot 9 0x28F1E70 seeds
# the dynamic scale (2/3) and 0x1FB4300 returns 1.0 or 2/3 by console: all four become the chosen constant.
# RenderScale is a percentage, rounded up to the next one listed; over 90 the game is left as it is.
# Needs the DLL to load before the upscaler starts, so it is not testable on a running game.
SCALE_RVA, SCALE_INSN = 0x7E9448, "c5fa100d88da7d05"
SCALE_SEED_RVA, SCALE_SEED = 0x28F1E78, "c78190000000abaa2a3f"
SCALE_SOURCE = [(0x1FB430D, "c5fa100547961a04"), (0x1FB4317, "c5fa1005b92b0104")]
SCALE_CONSTS = {25: (0.25, 0x6159CA4), 33: (1 / 3, 0x615A240), 40: (0.4, 0x5FC6F90),
                50: (0.5, 0x5FC6EDC), 60: (0.6, 0x615A220), 67: (2 / 3, 0x615D95C),
                75: (0.75, 0x6159B04), 80: (0.8, 0x5FC6F8C), 90: (0.9, 0x5FC6F98)}


def repoint(rva, insn, at):
    """The 8-byte `vmovss xmm,[rip+disp32]` at `rva`, repointed to the constant at `at`."""
    return (bytes.fromhex(insn)[:4] + struct.pack("<i", at - (rva + 8))).hex()


below = 0
for percent, (value, at) in SCALE_CONSTS.items():
    values = (below + 1, percent)
    PATCHES.append(("RenderScale", SCALE_RVA, SCALE_INSN, repoint(SCALE_RVA, SCALE_INSN, at), values))
    PATCHES.append(("RenderScale", SCALE_SEED_RVA, SCALE_SEED,
                    SCALE_SEED[:12] + struct.pack("<f", value).hex(), values))
    PATCHES += [("RenderScale", rva, insn, repoint(rva, insn, at), values) for rva, insn in SCALE_SOURCE]
    below = percent

# Texture streaming distance: 0x4FD0680 multiplies every material's distance by the global texture
# LOD scale (`vmulss xmm1, xmm1, [0x7453E20]`, VODKA's tex_lod_scale_global, lowest 0.25).
TEX_RVA, TEX_CONST = 0x4FD06B6, (0.05, 0x6159B18)
TEX_WRITE = (b"\xc5\xf2\x59\x0d" + struct.pack("<i", TEX_CONST[1] - (TEX_RVA + 8))).hex()
PATCHES.append(("TextureReduction", TEX_RVA, "c5f2590d62374802", TEX_WRITE, ON))

# Distance alone never reaches what is near (distance ~0 is always the finest band). The five
# calls of 0x4F50520 (distance, thresholds, 3, scale in xmm3) get `vpcmpeqd xmm3, xmm3, xmm3`
# for their scale: NaN, so no threshold is above it and every texture takes the coarsest band.
# The calls, not the function: VODKA replaces the function itself (its own also gives 0 for NaN).
BAND_SITES = [
    (0x2542E8, "c5fa109c2438010000", "c5e176db0f1f440000"),
    (0x4F502ED, "c5fa109b3c0c0000", "c5e176db0f1f4000"),
    (0x4FCAC8F, "c5f828de", "c5e176db"),
    (0x4FD056C, "c5f828de", "c5e176db"),
    (0x548E5C2, "c5fa109f3c0c0000", "c5e176db0f1f4000"),
    # Not 0x4DAB6EA / 0x4DABF9C, where requests that name their band also end: forcing those to band 0
    # is the suspect for the first mission breaking. VODKA's LARP_TEXTURE_DETAIL leaves them alone too.
]
PATCHES += [("TextureReduction", rva, expect, write, (2, 255)) for rva, expect, write in BAND_SITES]

# People. 0x4F39600(out, distance, the model's switch distance, is it already simple) says whether a person
# is drawn with its simple whole-body model instead of its separate pieces: both answers become "yes".
# The simple model is a LOD of the first piece, chosen again by distance (close up that would be the head
# alone), so 0x4F39070 stores the last LOD itself instead of calling that choice (0x51BC0, shared with others):
# mov rcx,[rsp+68h] / movzx ecx,byte [rcx+127h] / and ecx,3 / xor eax,eax / bts eax,ecx / mov rcx,[rsp+70h] /
# mov [rcx],ax / jmp 0x4F393C9.
PATCHES += [
    ("CharacterReduction", 0x4F39632, "0f96c0", "b00190", ON),
    ("CharacterReduction", 0x4F39657, "0f97c2", "b20190", ON),
    ("CharacterReduction", 0x4F392A1, "488b4c24704889f24d89f84989c148894c2420488b4c2468e8028911fbe906010000",
     "488b4c24680fb6892701000083e10331c00fabc8488b4c2470668901e90701000090", ON),
]

# The game's own quality settings. 0x22434A0 copies its graphics block (rsi; VODKA's `advancedGraphics`
# offsets minus 0x450) to the globals the renderer reads, at start and at every settings change. Each
# load from the block becomes a load of the chosen value, so it also wins over VODKA's own setting.
ZERO_EAX, ZERO_ECX = "31c00f1f4000", "31c90f1f4000"
PATCHES += [
    ("DisableGrassShadows", 0x22436F4, "8b8e54010000", ZERO_ECX, ON),
    ("TreeReduction", 0x22436FF, "8b8e78010000", ZERO_ECX, ON),    # tree_quality, given to two functions
    ("TreeReduction", 0x2243715, "8b8e78010000", ZERO_ECX, ON),
    ("TreeReduction", 0x22436E9, "8a8e7c010000", ZERO_ECX, ON),    # tree_tessellation_enabled
    ("TessellationReduction", 0x2243738, "8b8e80000000", ZERO_ECX, ON),
    ("DecalReduction", 0x2243639, "8b86b0000000", ZERO_EAX, ON),   # below 2, decals lose a x1.5 distance
]
# Whole passes. 0x137470 schedules the frame's g-buffer passes and leaves out those with nothing to draw;
# these take that way out always. The lists are emptied elsewhere (0x42AE30), so nothing piles up.
# Only the g-buffer: shadows and collisions stay. VODKA names the passes (76 trees, 77 grass).
PATCHES += [
    ("DisableTrees", 0x1374FB, "0f8435020000", "e91d00000090", ON),    # jmp 0x13751D, after the tree pass
    ("DisableGrass", 0x137543, "741f", "eb1f", ON),                    # jmp 0x137564, after the grass pass
]
# Render phases: each is an object whose virtual method adds its work to the frame with 0x4FF02E0 and does
# nothing else. Returning at once leaves the phase out, on the CPU too; its texture keeps what it had.
PATCHES += [
    ("DisableMirrors", 0x329B6F0, "4883ec28", "c3", ON),          # phase 43, mirror reflection
    ("DisableTrails", 0x200F6C0, "4883ec28", "c3", ON),           # phase 44, trail map
    ("DisableReflectionMap", 0x798ED0, "564883ec30", "c3", ON),   # phase 18, the surroundings that shiny things reflect
]
# Local lights (lamps, cars, interiors). 0x16C8260 hands them to the lighting pass: `call 0x355D470` lists the
# visible ones and returns how many. It returns 0 instead, which the function already handles.
PATCHES.append(("DisableLocalLights", 0x16C84DA, "e8914fe901", "31c00f1f00", ON))
# small_cull_threshold (1 in the game's data): objects under this size on screen are not drawn.
CULL_RVA, CULL_INSN, CULL_CONSTS = 0x2243651, "c5fa10860c010000", {1: (2.0, 0x5FC2B38), 2: (4.0, 0x5FC6F88)}
# vehicle_lod_bias: 0x5518790 multiplies every vehicle LOD distance by 1 + bias.
VEHICLE_RVA, VEHICLE_INSN = 0x2243720, "c5fa108684010000"
VEHICLE_CONSTS = {1: (-0.5, 0x5FC6F08), 2: (-0.75, 0x615D78C), 3: (-0.9, 0x615D180)}


def rip_load(rva, at):
    """`vmovss xmm0, [rip+disp32]` at `rva`, reading the constant at `at`."""
    return (b"\xc5\xfa\x10\x05" + struct.pack("<i", at - (rva + 8))).hex()


PATCHES += [("SmallObjectReduction", CULL_RVA, CULL_INSN, rip_load(CULL_RVA, at), (n, n))
            for n, (_, at) in CULL_CONSTS.items()]
PATCHES += [("VehicleLODReduction", VEHICLE_RVA, VEHICLE_INSN, rip_load(VEHICLE_RVA, at), (n, n))
            for n, (_, at) in VEHICLE_CONSTS.items()]

# View distance. 0x1BCD9B0(camera frame) sets the frame's far clip (+0x58) from the time cycle's far_clip
# (0xAB4A204, 1500 by default) unless the frame has its own (flag 2 of +0xA4) or that is not above 0. Same
# function and choices here, in the same 64 bytes with its padding, ending in a `vminss` with the limit.
FAR_RVA, FAR_CONSTS = 0x1BCD9B0, {
    1: (1000, 0x6159C28), 2: (750, 0x615F040), 3: (500, 0x615A2D4),
    4: (300, 0x6159E20), 5: (200, 0x6159FE4), 6: (150, 0x615A7EC),
    7: (100, 0x6159C58), 8: (50, 0x6159C64), 9: (25, 0x615A7F8)}    # by ViewDistanceReduction, in metres
FAR_INSN = ("c5fa10054cc8f708c5f057c9c5f82ec176120fb781a400000083e0027506c5fa114158c3c5fa104158"
            "c5f82ec177efc5fa10059dd65804ebe5cccccccccccccc")


def far_write(limit):
    return ("c5fa10054cc8f708 c5f057c9 c5f82ec1 7609"      # xmm0 = far_clip / xmm1 = 0 / not above 0: frame's
            "f681a400000002 7413"                          # test byte [rcx+0xA4], 2 / je limit
            "c5fa104158 c5f82ec1 7708"                     # frame's: xmm0 = [rcx+0x58] / above 0: limit
            "c5fa1005" + struct.pack("<i", 0x615B084 - (FAR_RVA + 46)).hex() +     # the game's fallback
            "c5fa5d05" + struct.pack("<i", limit - (FAR_RVA + 54)).hex() +         # limit: vminss
            "c5fa114158 c3").replace(" ", "")


PATCHES += [("ViewDistanceReduction", FAR_RVA, FAR_INSN, far_write(at), (n, n)) for n, (_, at) in FAR_CONSTS.items()]

# Sun and moon. 0x52A9590 and 0xBB6AD0 make the frame's directional light: colour, and the time cycle's
# light_dir_mult (0xAB48D4C, 14.75 by default) as its strength. Both read a constant for the strength instead.
# Not 0: nothing says every reader takes a light with no strength.
SUN_CONSTS = {1: (2.0, 0x5FC2B38), 2: (0.01, 0x6159EF4)}    # by SunReduction
SUN_SITES = [(0x52A95F7, "c5fa59054df78905"), (0xBB6B1C, "c5fa100d2822f909")]
PATCHES += [("SunReduction", rva, insn, repoint(rva, insn, at), (n, n))
            for n, (_, at) in SUN_CONSTS.items() for rva, insn in SUN_SITES]

# Population. The final `ret` of each density getter (VODKA's crowd_density / traffic_density hooks) and the
# padding after it become `vmulss xmm0, xmm0, [constant] / ret`. The entry stays as it is: VODKA hooks it,
# and its scale multiplies with this one. A percentage, rounded up like RenderScale; over 75 = original.
DENSITY_RET = "c3" + "cc" * 8
DENSITY_SITES = [("CrowdDensity", 0x4ED4F10), ("CrowdDensity", 0xE9F50),    # ambient, scenario
                 ("TrafficDensity", 0x513F350)]                             # road
# The parked getter has padding for a jump only: it goes to the road getter's new tail (or its plain `ret`).
PARKED_RVA, ROAD_TAIL = 0x4F566C8, 0x513F350
PATCHES.append(("TrafficDensity", PARKED_RVA, "c3cccccccc",
                "e9" + struct.pack("<i", ROAD_TAIL - (PARKED_RVA + 5)).hex(), (1, 75)))
DENSITY_CONSTS = {10: (0.1, 0x5FC7020), 25: (0.25, 0x6159CA4), 50: (0.5, 0x5FC6EDC), 75: (0.75, 0x6159B04)}
below = 0
for percent, (_, at) in DENSITY_CONSTS.items():
    PATCHES += [(key, rva, DENSITY_RET, "c5fa5905" + struct.pack("<i", at - (rva + 8)).hex() + "c3",
                 (below + 1, percent)) for key, rva in DENSITY_SITES]
    below = percent

DISK_INI = """
[Disk]
; para discos HDD.
; 1 = la primera vez que el juego lee algo de los .rpf lo copia, en el orden en que lo pide, a
; optisix_cache.bin (en la carpeta del juego); en los arranques siguientes lo lee de ahi, de corrido.
; La primera partida escribe en el disco; la mejora se nota desde la segunda.
; Resultados en optisix_disk.txt. Para empezar de cero: borrar optisix_cache.bin y optisix_cache.idx
DiskCache=1
; tamano maximo del archivo, en MB
DiskCacheMaxMB=4096
; cuanto leer por adelantado a la RAM al arrancar, en MB. 0 = nada. Se frena si la RAM pasa el 85%
PreloadMaxMB=2048
"""

INI = """; OptiSIX - se lee en cada arranque del juego.
; Opciones DisableX:  1 = quitar el efecto   0 = dejar el efecto original

[Shadows]
; sombras principales del sol (cascadas)
DisableMainShadows=1
; sombras de contacto en pantalla: escenario / personajes
DisableWorldContactShadows=1
DisablePedContactShadows=1
; sombras de luces locales (faroles, autos, interiores)
DisableLocalLightShadows=1
; sin probar: sombras del pasto
DisableGrassShadows=0

[Lighting]
; sin probar: 1 = rellena las sombras y los interiores oscuros, 2 = brillo parejo en todos lados (fullbright)
; Lo hace VODKA; pisa los valores LARP_AMBIENT de vodka.ini
Fullbright=0
; sin probar: apaga las luces dinamicas (faroles, autos, interiores). Usar junto con Fullbright
DisableLocalLights=0
; sin probar: luz del sol y la luna, con sus destellos y reflejos: 0 = original, 1 = debil, 2 = casi nada
SunReduction=0
; sin probar: 1 = quita el velo de luz en el aire. Necesita Fullbright
DisableAirGlow=0

[RayTracing]
; no arma las estructuras de ray tracing y hace que los rayos no golpeen nada:
; la escena se ilumina con el cielo y los probes, en vez de quedar en negro.
; En una placa sin ray tracing hace falta el VODKA custom (el original deja negro).
DisableRayTracing=1

[Reflections]
; reflejos en pantalla (SSR) y su filtrado
DisableScreenSpaceReflections=1
; sin probar: espejos
DisableMirrors=0
; sin probar, con riesgo: mapa del entorno que reflejan autos y vidrios. Pueden quedar negros o congelados
DisableReflectionMap=0

[LOD]
; distancia de detalle: 0 = original, 6 = 75%, 5 = 50%, 1 = 25%, 2 = 10%, 3 = 5%, 4 = 2%
LODReduction=2
; sin probar: hasta donde se dibuja; mas alla no se ve nada. 0 = original (1500 m por defecto)
; 1 = 1000 m, 2 = 750 m, 3 = 500 m, 4 = 300 m, 5 = 200 m, 6 = 150 m, 7 = 100 m, 8 = 50 m, 9 = 25 m
ViewDistanceReduction=0
; sin probar: distancia de detalle de los vehiculos: 0 = original, 1 = 50%, 2 = 25%, 3 = 10%
VehicleLODReduction=0
; sin probar: no dibuja objetos chicos en pantalla: 0 = original, 1 = algunos, 2 = mas
SmallObjectReduction=0
; sin probar: 1 = arboles en calidad baja y sin teselado
TreeReduction=0
; sin probar: no dibuja arboles / pasto. Las colisiones siguen, y las sombras tambien
; (se quitan con DisableMainShadows=1)
DisableTrees=0
DisableGrass=0
; sin probar: 1 = teselado (relieve de superficies) en calidad baja
TessellationReduction=0
; sin probar: 1 = calcomanias (manchas, grietas, carteles) desaparecen antes
DecalReduction=0

[Population]
; sin probar: cantidad de gente y de autos (circulando y estacionados), en porcentaje. 100 = original
; valores: 75 50 25 10 (otro numero sube al siguiente). Se multiplica con la densidad de VODKA
CrowdDensity=100
TrafficDensity=100

[Textures]
; recorte de texturas: 0 = original, 1 = baja antes con la distancia,
; 2 = minima tambien de cerca (menos VRAM y menos lectura de disco),
; 3 = ademas borrosas, 4 = ademas casi lisas (3 y 4 alivian la placa, no la VRAM ni el disco)
TextureReduction=1

[Resolution]
; escala de render del upscaler del juego, en porcentaje. 100 = original
; valores: 90 80 75 67 60 50 40 33 25 (otro numero sube al siguiente de la lista)
RenderScale=100

[Sky]
DisableClouds=1
; cupula del cielo (otra via que las nubes)
DisableSkyDome=1

[PostProcessing]
; desenfoque de movimiento
DisableMotionBlur=1
; de aca para abajo, sin probar en el juego: activar de a pocos
; resplandor, destellos de lente, halos de luces
DisableBloom=0
DisableLensFlares=0
DisableLightCoronas=0
; vineta negra al apuntar o ir rapido
DisableAimVignette=0
; calor en el aire, bordes borrosos, distorsion turbulenta
DisableHeatHaze=0
DisableBlurredEdges=0
DisableTurbulentDistortion=0
; con riesgo: puede dejar la exposicion rara
DisableLocalExposure=0

[Water]
; sin probar: charcos, espuma de estelas
DisablePuddles=0
DisableWaterFoam=0

[World]
; sin probar: huellas y marcas en el suelo
DisableTrails=0

[Characters]
; sin probar: 1 = las personas usan siempre su modelo simple, el que el juego usa de lejos
CharacterReduction=0
; con riesgo: la piel puede quedar negra
DisableSubsurfaceScattering=0
""" + DISK_INI


def settings(text):
    """{key: (section, value)} of an ini's text."""
    out, section = {}, None
    for line in map(str.strip, text.splitlines()):
        if line.startswith("["):
            section = line.strip("[]")
        elif "=" in line and not line.startswith(";"):
            key, value = line.split("=", 1)
            out.setdefault(key.strip(), (section, value.strip()))
    return out


SECTION_OF = {key: section for key, (section, _) in settings(INI).items()}


PERCENTAGES = ("RenderScale", "CrowdDensity", "TrafficDensity")    # 100 = original; for the rest, 0


def add_missing(text):
    """`text` plus the keys of INI it lacks, each in its section with its comment and its original value."""
    have = {key.lower() for key in settings(text)}
    if text and not text.endswith("\n"):
        text += "\n"
    for key, section in reversed(SECTION_OF.items()):
        if section == "Disk" or key.lower() in have:
            continue
        comment = re.search(rf"(?m)((?:^;.*\n)*)^{key}=", INI)[1]
        header = re.search(rf"(?mi)^[ \t]*\[{section}\].*\n", text)
        if not header:
            text += f"\n[{section}]\n"
        at = header.end() if header else len(text)
        text = text[:at] + f"{comment}{key}={100 if key in PERCENTAGES else 0}\n" + text[at:]
    return text


# Key names before the sections (all in [OptiSIX]; lod-N and rs-N are handled apart).
OLD_KEYS = {
    "shadows": "DisableMainShadows", "screenshadows": "DisableWorldContactShadows",
    "pedshadows": "DisablePedContactShadows", "lightshadows": "DisableLocalLightShadows",
    "ssr": "DisableScreenSpaceReflections", "motionblur": "DisableMotionBlur", "rtbuild": "DisableRayTracing",
    "skyclouds": "DisableClouds", "sky": "DisableSkyDome", "bloom": "DisableBloom",
    "lensflare": "DisableLensFlares", "coronas": "DisableLightCoronas", "heathaze": "DisableHeatHaze",
    "blurrededges": "DisableBlurredEdges", "turbulentdisplace": "DisableTurbulentDistortion",
    "puddles": "DisablePuddles", "waterfoam": "DisableWaterFoam", "localexposure": "DisableLocalExposure",
    "sss": "DisableSubsurfaceScattering",
}


# TextureQuality (3 original, 2 by distance, 1 lowest) became TextureReduction, which grows like LODReduction.
REDUCTION = {2: 1, 1: 2}


def rename_quality(text):
    """`text` with its TextureQuality line (and the comment lines above it) as TextureReduction."""
    def line(match):
        return "; recorte de texturas: 0 = original, 1 = por distancia, 2 = minima tambien de cerca, 3 = ademas borrosas, 4 = ademas casi lisas\n" \
               f"TextureReduction={REDUCTION.get(int(match[1] or 0), 0)}"
    return re.sub(r"(?mi)^(?:;.*\n)*TextureQuality *= *(\d*).*$", line, text)


def convert(old):
    """INI with the choices of `old`, the text of an ini with the old key names."""
    numbers = {}
    for key, (_, value) in settings(old).items():
        digits = re.match(r"\d+", value)           # as GetPrivateProfileInt reads it
        numbers.setdefault(key.lower(), int(digits[0]) if digits else 0)
    enabled = [key for key, value in numbers.items() if 1 <= value <= 255]
    new = {name: numbers.get(key, 0) for key, name in OLD_KEYS.items()}
    new["TextureReduction"] = REDUCTION.get(numbers.get("tex-quality"), 0)
    new["LODReduction"] = max((n for n in LOD_CONSTS if f"lod-{n}" in enabled), default=0)
    new["RenderScale"] = min((n for n in SCALE_CONSTS if f"rs-{n}" in enabled), default=100)
    text = INI
    for key, value in new.items():
        text = re.sub(rf"(?m)^{key}=.*$", f"{key}={value}", text)
    return text


def stub(va, iats, entry):
    """x64 code and data at RVA `va`, called as DllMain(rcx=instance, edx=reason, r8).

    shortcut: no unwind info, no image-size check, and each site is checked on its own
    (a group can apply in part); fix these before supporting other game builds.
    """
    get_module, protect, profile_int, module_name, set_variable = iats
    code = bytearray()
    fixups, labels = [], {}

    def emit(text):
        code.extend(bytes.fromhex(text))

    def ref(opcode, target):
        """An instruction ending in a rel32 to a label (str) or an RVA (int)."""
        emit(opcode)
        code.extend(bytes(4))
        fixups.append((len(code), target))

    emit("83fa01")                          # cmp edx, DLL_PROCESS_ATTACH
    ref("0f85", entry)                      # any other reason: straight to the original
    emit("51 52 4150 53 56 57 4883ec38")    # save args and rbx, rsi, rdi; 16-byte aligned
    # ini path = the DLL's folder + INI_NAME; rcx is still hinstDLL.
    ref("488d15", "path")                   # lea rdx, [buffer]
    emit("41b8" + struct.pack("<I", PATH_CHARS).hex())  # mov r8d, PATH_CHARS
    ref("ff15", module_name)                # GetModuleFileNameW
    emit("89c0")                            # mov eax, eax: the upper half of rax is undefined
    ref("488d15", "path")                   # lea rdx, [buffer]
    labels["slash"] = len(code)
    emit("85c0")                            # test eax, eax
    ref("0f84", "name")
    emit("66837c42fe5c")                    # cmp word [rdx+rax*2-2], '\\'
    ref("0f84", "name")
    emit("ffc8")                            # dec eax
    ref("e9", "slash")
    labels["name"] = len(code)
    emit("488d3c42")                        # lea rdi, [rdx+rax*2]
    ref("488d35", INI_NAME)                    # lea rsi, [L"optisix.ini"]
    emit("b9" + struct.pack("<I", 2 * len(INI_NAME) + 2).hex() + "f3a4")  # mov ecx, n / rep movsb
    emit("31c9")                            # xor ecx, ecx
    ref("ff15", get_module)                 # GetModuleHandleW(NULL): the game's image
    emit("4889c6")                          # mov rsi, rax
    ref("488d1d", "table")                  # lea rbx, [table]
    # Record: i32 key name and i32 section name (from the record, key 0 = always), u32 site, u8 n, u8 w,
    # u8 lowest value, u8 highest - lowest, expect[n], write[w].
    # n = 0: not a site, set an environment variable; site = its name and write = its value, from the record.
    labels["next"] = len(code)
    emit("837b0800")                        # cmp dword [rbx+8], 0
    ref("0f84", "done")
    emit("8b03 85c0")                       # mov eax, [rbx] / test eax, eax
    ref("0f84", "check")
    emit("488d1403")                        # lea rdx, [rbx+rax]: key name
    emit("8b4304 488d0c03")                 # mov eax, [rbx+4] / lea rcx, [rbx+rax]: section name
    emit("4531c0")                          # xor r8d, r8d: missing = leave the effect on
    ref("4c8d0d", "path")                   # lea r9, [ini path]
    ref("ff15", profile_int)
    emit("0fb64b0e 29c8 0fb64b0f 39c8")     # apply if (unsigned)(value - lowest) <= highest - lowest
    ref("0f87", "skip")
    labels["check"] = len(code)
    emit("807b0c00")                        # cmp byte [rbx+12], 0
    ref("0f84", "variable")
    emit("8b7b08 4801f7")                   # rdi = rsi + site
    emit("0fb64b0c 31d2")                   # ecx = n, edx = 0
    labels["compare"] = len(code)
    emit("8a441310 3a0417")                 # mov al, [rbx+rdx+16] / cmp al, [rdi+rdx]
    ref("0f85", "skip")
    emit("ffc2 39ca")
    ref("0f85", "compare")
    emit("4889f9 0fb6530d 41b840000000 4c8d4c2420")    # (site, w, RWX, &old)
    ref("ff15", protect)
    emit("85c0")
    ref("0f84", "skip")
    emit("0fb6430c 0fb64b0d 488d540310 31c0")          # rdx = write bytes, ecx = w, eax = 0
    labels["copy"] = len(code)
    emit("448a0402 44880407 ffc0 39c8")                # byte loop rdx -> rdi
    ref("0f85", "copy")
    emit("4889f9 0fb6530d 448b442420 4c8d4c2420")      # (site, w, old, &old)
    ref("ff15", protect)
    labels["skip"] = len(code)
    emit("0fb6430c 0fb64b0d 4801c8 488d5c0310")        # rbx += 16 + n + w
    ref("e9", "next")
    labels["variable"] = len(code)
    emit("8b4b08 4801d9")                               # mov ecx, [rbx+8] / add rcx, rbx: name
    emit("8b5310 4801da")                               # mov edx, [rbx+16] / add rdx, rbx: value
    ref("ff15", set_variable)                           # SetEnvironmentVariableW
    ref("e9", "skip")
    labels["done"] = len(code)
    def disk_value(key):
        ref("488d0d", "Disk")                           # lea rcx, [L"Disk"]
        ref("488d15", key)                              # lea rdx, [L"key"]
        emit("41b8" + struct.pack("<I", DISK_DEFAULTS[key]).hex())         # mov r8d, default
        ref("4c8d0d", "path")                           # lea r9, [ini path]
        ref("ff15", profile_int)

    disk_value("DiskCache")
    emit("85c0")                                        # test eax, eax
    ref("0f84", "end")
    disk_value("DiskCacheMaxMB")
    emit("89c3")                                        # mov ebx, eax
    disk_value("PreloadMaxMB")
    emit("4189c0 89da")                                 # mov r8d, eax / mov edx, ebx
    ref("488d0d", "path")                               # lea rcx, [ini path]
    ref("e8", "disk")
    labels["end"] = len(code)
    emit("4883c438 5f 5e 5b 4158 5a 59")
    ref("e9", entry)                                    # original DllMain

    # Data.
    records = [(key, rva, bytes.fromhex(a), bytes.fromhex(b), values) for key, rva, a, b, values in PATCHES]
    records += [(key, name, b"", value, values) for key, name, value, values in ENVIRONMENT]
    code.extend(bytes(-len(code) % 4))
    labels["table"] = len(code)
    at = len(code) + sum(16 + len(a) + (len(b) if a else 4) for _, _, a, b, _ in records) + 16  # + terminator
    strings = bytearray()
    keys = [key for key, *_ in records if key]
    for text in dict.fromkeys([INI_NAME, *keys, "Disk", *DISK_DEFAULTS,
                               *(SECTION_OF[key] for key in keys),
                               *(text for _, *texts, _ in ENVIRONMENT for text in texts)]):
        labels[text] = at + len(strings)
        strings += (text + "\0").encode("utf-16-le")
    for key, rva, expect, write, (lowest, highest) in records:
        if not expect:
            rva, write = labels[rva] - len(code), struct.pack("<i", labels[write] - len(code))
        assert not expect or len(write) <= len(expect)
        names = [labels[text] - len(code) for text in (key, SECTION_OF[key])] if key else [0, 0]
        code.extend(struct.pack("<2iI4B", *names, rva, len(expect), len(write), lowest, highest - lowest))
        code.extend(expect + write)
    code.extend(bytes(16))
    assert len(code) == at
    code.extend(strings)
    code.extend(bytes(-len(code) % 16))
    labels["disk"] = len(code)
    code.extend(DISK_CODE)
    # Written at run time (the section is RWX, which the disk cache's own data needs too).
    for label, size in (("path", 2 * (PATH_CHARS + len(INI_NAME) + 1)),):
        labels[label] = len(code)
        code.extend(bytes(size))

    for end, target in fixups:
        to = va + labels[target] if isinstance(target, str) else target
        struct.pack_into("<i", code, end - 4, to - (va + end))
    return bytes(code)


def patch(data):
    """Returns the patched image of the unpatched DLL `data`."""
    return bink2rpf.patch(data, stub, IMPORTS, SECTION)


def main(game_dir):
    game = Path(game_dir).resolve()
    dll = game / "Bink2Scarlett.dll"
    backup = dll.with_name(dll.name + ".orig")
    exe = pefile.PE(str(game / "game_scarlett_master.exe"), fast_load=True)
    for key, rva, expect, *_ in PATCHES:
        if exe.get_data(rva, len(expect) // 2).hex() != expect:
            raise SystemExit(f"game_scarlett_master.exe differs at {rva:#x} ({key or 'rpf9'}): nothing changed")
    for value, at in [*LOD_CONSTS.values(), *SCALE_CONSTS.values(), TEX_CONST, *CULL_CONSTS.values(),
                      *VEHICLE_CONSTS.values(), *DENSITY_CONSTS.values(), *FAR_CONSTS.values(), *SUN_CONSTS.values()]:
        if exe.get_data(at, 4) != struct.pack("<f", value):
            raise SystemExit(f"no {value} constant at {at:#x}: nothing changed")

    data = dll.read_bytes()
    ours = {bink2rpf.SECTION, SECTION}
    if ours & {s.Name.rstrip(b"\0") for s in pefile.PE(data=data, fast_load=True).sections}:
        if not backup.exists():
            raise SystemExit(f"{dll.name} is already patched and {backup.name} is missing: restore the game file")
        data = backup.read_bytes()
    elif backup.exists() and backup.read_bytes() != data:
        raise SystemExit(f"{backup.name} holds a different DLL: move it away first")

    ini = game / INI_NAME
    old_ini = ini.with_name(INI_NAME + ".old")
    current = ini.read_text(encoding="latin-1") if ini.exists() else None
    converting = current is not None and "[optisix]" in current.lower()
    if converting and old_ini.exists():
        raise SystemExit(f"{INI_NAME} has the old key names and {old_ini.name} already exists: move it away first")
    patched = patch(data)
    backup.write_bytes(data)
    dll.write_bytes(patched)
    if converting:
        ini.rename(old_ini)
        print(f"{INI_NAME} converted to the new key names (the old one is {old_ini.name})")
    if converting or current is None:
        ini.write_text(convert(current) if converting else INI, encoding="ascii")
    elif rename_quality(current) != current:
        ini.write_text(rename_quality(current), encoding="latin-1")
        print("TextureQuality is now TextureReduction (0 original ... 2 lowest), same effect as before")
    current = ini.read_text(encoding="latin-1")
    if add_missing(current) != current:
        ini.write_text(add_missing(current), encoding="latin-1")
        print("added the new options to the ini, all left as original")
    if "[disk]" not in ini.read_text(encoding="latin-1").lower():
        with ini.open("a", encoding="ascii") as file:
            file.write("\n" + DISK_INI)
        print("added [Disk] to the options: disk cache on")
    print(f"patched {dll} (original in {backup.name})\noptions in {ini}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
