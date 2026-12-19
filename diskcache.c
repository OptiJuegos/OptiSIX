/* diskcache: keeps the game's archive reads, in the order it first asks for them, in one file
 * (optisix_cache.bin), serves them from there on the next starts and reads that file ahead into
 * Windows' file cache. On a hard disk this turns scattered reads into one sequential run.
 *
 * Position-independent code embedded in Bink2Scarlett.dll by bink2optisix.py. Build: build_diskcache.py.
 * It replaces NtReadFile in the import table of the host program (VODKA reads every archive with it).
 *
 * optisix_cache.idx names what optisix_cache.bin holds. An entry is an exact request: the file's identity
 * (volume, index, size, modification time), offset and length; its bytes are hashed and checked when
 * served. Anything that does not match goes to the original read, so a bad cache only costs time.
 *
 * shortcut: one fixed budget and no eviction (entries of a modified archive stay as dead weight); delete
 * the two files to start over. Add eviction if archives change often.
 */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef long long i64;
typedef void *H;

#define MIN_READ 512u                 /* smaller reads are headers, not worth an entry */
#define MAX_READ (2u << 20)           /* a longer read is mostly transfer, not seek */
#define MIN_FILE (1u << 20)
#define SLOTS (1u << 20)              /* power of two */
#define CHUNK (1u << 20)
#define FILES 512
#define INVALID ((H)(i64)-1)
#define MAGIC 0x3130484341434f53ull   /* format 1 */

typedef struct { u64 id, offset, at, hash; u32 len, check; } Entry;          /* also the idx record */
typedef struct { i64 status; u64 information; } Iosb;
typedef struct { u64 internal, internal_high, offset; H event; } Overlapped;
typedef struct { u32 attributes, times[6], volume, size_high, size_low, links, index_high, index_low; } FileInfo;
typedef struct { u32 length, load; u64 values[7]; } Memory;
typedef u32 (*NtRead)(H, H, void *, void *, Iosb *, void *, u32, i64 *, u32 *);

typedef struct {
    volatile u64 hits, hit_bytes, hit_ticks, misses, miss_bytes, miss_ticks, stored, stored_bytes, bad, preloaded;
} Stats;

static struct {
    NtRead read;
    H (*CreateFileW)(const u16 *, u32, u32, void *, u32, u32, H);
    int (*WriteFile)(H, const void *, u32, u32 *, Overlapped *);
    int (*GetFileInformationByHandle)(H, FileInfo *);
    int (*GetFileSizeEx)(H, i64 *);
    u32 (*GetFinalPathNameByHandleW)(H, u16 *, u32, u32);
    void *(*VirtualAlloc)(void *, u64, u32, u32);
    int (*VirtualFree)(void *, u64, u32);
    int (*VirtualProtect)(void *, u64, u32, u32 *);
    H (*CreateThread)(void *, u64, void *, void *, u32, u32 *);
    int (*SetThreadPriority)(H, int);
    int (*CloseHandle)(H);
    void (*Sleep)(u32);
    int (*GlobalMemoryStatusEx)(Memory *);
    int (*QueryPerformanceCounter)(i64 *);
    int (*QueryPerformanceFrequency)(i64 *);
    void (*Lock)(void **);
    void (*Unlock)(void **);
    int (*Format)(char *, u64, const char *, ...);
} api;

static Stats stats;
static Entry *table;
static void *lock;
static H data, index_file, ahead;
static u64 data_end, index_end, budget, preload_limit;
static u32 entries;
static volatile int missing;                    /* reads of the archives running now */
static struct { u64 id; u32 kept; } files[FILES];
static u32 file_count;
static u16 game[1100], text_path[1100];
static u32 game_length;

void *memcpy(void *to, const void *from, u64 n) { u8 *a = to; const u8 *b = from; while (n--) *a++ = *b++; return to; }
void *memset(void *to, int v, u64 n) { u8 *a = to; while (n--) *a++ = (u8)v; return to; }

static u64 mix(u64 h, u64 v) { h = (h ^ v) * 0x9ddfea08eb382d69ull; return h ^ h >> 47; }

static u64 hash_bytes(const u8 *p, u32 n) {
    u64 h = n, v;
    for (; n >= 8; n -= 8, p += 8) h = mix(h, *(const u64 *)p);
    for (v = 0; n; n--) v = v << 8 | *p++;
    return mix(h, v);
}

static u32 check_of(const Entry *e) {
    return (u32)mix(mix(mix(mix(mix(MAGIC, e->id), e->offset), e->at), e->hash), e->len);
}

static u16 lower(u16 c) { return c >= 'A' && c <= 'Z' ? c + 32 : c; }

/* The slot of that request, or the free one where it goes. */
static Entry *slot(u64 id, u64 offset, u32 len) {
    u32 i = (u32)mix(mix(id, offset), len);
    for (;; i++) {
        Entry *e = &table[i & (SLOTS - 1)];
        if (!e->len || (e->id == id && e->offset == offset && e->len == len)) return e;
    }
}

static int read_at(H file, void *to, u32 len, u64 at) {
    Iosb io = {0, 0};
    i64 offset = (i64)at;
    return api.read(file, 0, 0, 0, &io, to, len, &offset, 0) == 0 && io.information == len;
}

static int write_at(H file, const void *from, u32 len, u64 at) {
    Overlapped o = {0, 0, at, 0};
    u32 done = 0;
    return api.WriteFile(file, from, len, &done, &o) && done == len;
}

/* The identity of an archive inside the game's folder, 0 for any other file. */
static u64 archive(H file) {
    FileInfo f;
    u16 path[1100];
    u64 id;
    u32 i, n, kept = 0;
    if (!api.GetFileInformationByHandle(file, &f) || (!f.size_high && f.size_low < MIN_FILE)) return 0;
    id = mix(mix(mix(mix(f.volume, (u64)f.index_high << 32 | f.index_low), (u64)f.size_high << 32 | f.size_low),
                 (u64)f.times[5] << 32 | f.times[4]), MAGIC);
    api.Lock(&lock);
    n = file_count;
    for (i = 0; i < n && files[i].id != id; i++) {}
    if (i < n) kept = files[i].kept;
    api.Unlock(&lock);
    if (i < n) return kept ? id : 0;

    n = api.GetFinalPathNameByHandleW(file, path, 1100, 0);
    if (n > game_length && n < 1100) {
        static const char own[] = "\\optisix_";
        for (i = 0; i < game_length && lower(path[i]) == lower(game[i]); i++) {}
        if (i == game_length && path[i] == '\\') {
            for (i = 0; i < sizeof own - 1 && lower(path[game_length + i]) == (u16)own[i]; i++) {}
            kept = i < sizeof own - 1;
        }
    }
    api.Lock(&lock);
    if (file_count < FILES) { files[file_count].kept = kept; files[file_count++].id = id; }
    api.Unlock(&lock);
    return kept ? id : 0;
}

static void store(u64 id, u64 offset, const void *bytes, u32 len) {
    Entry e = {id, offset, 0, 0, len, 0}, *s;
    u64 record;
    api.Lock(&lock);
    s = slot(id, offset, len);
    if (s->len || data_end + len > budget || entries >= SLOTS / 4 * 3) { api.Unlock(&lock); return; }
    e.at = data_end;
    data_end += len;
    api.Unlock(&lock);

    e.hash = hash_bytes(bytes, len);
    e.check = check_of(&e);
    if (!write_at(data, bytes, len, e.at)) return;
    api.Lock(&lock);
    s = slot(id, offset, len);
    if (s->len) { api.Unlock(&lock); return; }
    record = index_end;
    index_end += sizeof e;
    *s = e;
    entries++;
    api.Unlock(&lock);
    write_at(index_file, &e, sizeof e, record);
    __sync_fetch_and_add(&stats.stored, 1);
    __sync_fetch_and_add(&stats.stored_bytes, len);
}

static u32 hooked(H file, H event, void *apc, void *context, Iosb *io, void *buffer, u32 len, i64 *offset, u32 *key) {
    u64 id, at;
    u32 status;
    i64 from, to;
    Entry e;
    if (event || apc || !offset || *offset < 0 || len < MIN_READ || len > MAX_READ || !(id = archive(file)))
        return api.read(file, event, apc, context, io, buffer, len, offset, key);
    at = (u64)*offset;
    api.Lock(&lock);
    e = *slot(id, at, len);
    api.Unlock(&lock);
    api.QueryPerformanceCounter(&from);
    if (e.len) {
        if (read_at(data, buffer, len, e.at) && hash_bytes(buffer, len) == e.hash) {
            io->status = 0;
            io->information = len;
            api.QueryPerformanceCounter(&to);
            __sync_fetch_and_add(&stats.hits, 1);
            __sync_fetch_and_add(&stats.hit_bytes, len);
            __sync_fetch_and_add(&stats.hit_ticks, to - from);
            return 0;
        }
        __sync_fetch_and_add(&stats.bad, 1);
    }
    __sync_fetch_and_add(&missing, 1);
    status = api.read(file, event, apc, context, io, buffer, len, offset, key);
    __sync_fetch_and_sub(&missing, 1);
    api.QueryPerformanceCounter(&to);
    __sync_fetch_and_add(&stats.misses, 1);
    __sync_fetch_and_add(&stats.miss_bytes, len);
    __sync_fetch_and_add(&stats.miss_ticks, to - from);
    if (status == 0 && io->information == len && !e.len) store(id, at, buffer, len);
    return status;
}

/* Reads the cache ahead of the game, giving way to the reads that still need the archives. */
static void preload(void) {
    u64 at, end = data_end < preload_limit ? data_end : preload_limit;
    void *chunk = end ? api.VirtualAlloc(0, CHUNK, 0x3000, 4) : 0;
    Memory m;
    int wait;
    if (!chunk) return;
    for (at = 0; at < end; at += CHUNK) {
        u32 n = end - at < CHUNK ? (u32)(end - at) : CHUNK;
        m.length = sizeof m;
        if (!api.GlobalMemoryStatusEx(&m) || m.load > 85) break;
        for (wait = 0; missing && wait < 50; wait++) api.Sleep(2);
        if (!read_at(ahead, chunk, n, at)) break;
        stats.preloaded += n;
    }
    api.VirtualFree(chunk, 0, 0x8000);
}

static void background(void *unused) {
    static char text[1024];
    i64 frequency;
    (void)unused;
    api.QueryPerformanceFrequency(&frequency);
    preload();
    for (;;) {
        H out = api.CreateFileW(text_path, 0x40000000, 1, 0, 2, 0x80, 0);
        u64 per_ms = (u64)frequency / 1000 ? (u64)frequency / 1000 : 1;
        int n = api.Format(text, sizeof text,
            "OptiSIX: cache de disco\r\n"
            "desde la cache:  %I64u lecturas, %I64u MB, %I64u ms en total\r\n"
            "desde los .rpf:  %I64u lecturas, %I64u MB, %I64u ms en total\r\n"
            "precargado:      %I64u MB\r\n"
            "guardado ahora:  %I64u lecturas, %I64u MB\r\n"
            "cache:           %I64u de %I64u MB%s\r\n"
            "entradas malas:  %I64u\r\n",
            stats.hits, stats.hit_bytes >> 20, stats.hit_ticks / per_ms,
            stats.misses, stats.miss_bytes >> 20, stats.miss_ticks / per_ms,
            stats.preloaded >> 20, stats.stored, stats.stored_bytes >> 20,
            data_end >> 20, budget >> 20, data_end + MAX_READ > budget ? " (llena)" : "", stats.bad);
        if (out != INVALID) {
            if (n > 0) write_at(out, text, (u32)n, 0);
            api.CloseHandle(out);
        }
        api.Sleep(15000);
    }
}

/* ---- set-up ---- */

static int same(const char *a, const char *b) { while (*a && *a == *b) a++, b++; return *a == *b; }

/* A loaded system DLL by name, from the process's own list (the emulator answers GetModuleHandle its way). */
static u8 *module(const char *name) {
    u8 *peb, *head, *link;
    __asm__("mov %%gs:0x60, %0" : "=r"(peb));
    head = *(u8 **)(peb + 0x18) + 0x20;
    for (link = *(u8 **)head; link != head; link = *(u8 **)link) {
        u16 n = *(u16 *)(link + 0x48) / 2, i;
        const u16 *text = *(const u16 **)(link + 0x50);
        for (i = 0; i < n && name[i] && lower(text[i]) == (u16)name[i]; i++) {}
        if (i == n && !name[i]) return *(u8 **)(link + 0x20);
    }
    return 0;
}

static u8 *directory(u8 *base, int which, u32 *size) {
    u8 *entry = base + *(u32 *)(base + 0x3c) + 24 + 112 + 8 * which;
    if (size) *size = *(u32 *)(entry + 4);
    return *(u32 *)entry ? base + *(u32 *)entry : 0;
}

static void *export(u8 *base, const char *name) {
    u32 size, i, rva;
    u8 *d = base ? directory(base, 0, &size) : 0;
    if (!d) return 0;
    for (i = 0; i < *(u32 *)(d + 24); i++)
        if (same(name, (char *)base + ((u32 *)(base + *(u32 *)(d + 32)))[i])) {
            rva = ((u32 *)(base + *(u32 *)(d + 28)))[((u16 *)(base + *(u32 *)(d + 36)))[i]];
            return base + rva >= d && base + rva < d + size ? 0 : base + rva;    /* 0: a forwarder */
        }
    return 0;
}

/* The host program's import slot of ntdll's NtReadFile. */
static void **import_slot(void) {
    u8 *peb, *base, *d;
    u32 i;
    __asm__("mov %%gs:0x60, %0" : "=r"(peb));
    base = *(u8 **)(peb + 0x10);
    for (d = directory(base, 1, 0); d && *(u32 *)(d + 12); d += 20) {
        const char *dll = (char *)base + *(u32 *)(d + 12), *want = "ntdll.dll";
        u64 *names = (u64 *)(base + *(u32 *)d);
        for (i = 0; want[i] && lower((u8)dll[i]) == (u16)want[i]; i++) {}
        if (want[i] || !*(u32 *)d) continue;
        for (i = 0; names[i]; i++)
            if (!(names[i] >> 63) && same("NtReadFile", (char *)base + names[i] + 2))
                return (void **)(base + *(u32 *)(d + 16)) + i;
    }
    return 0;
}

static H open(const u16 *folder, u32 n, const char *name, u32 access, u32 share, u32 how) {
    u16 path[1100];
    u32 i;
    for (i = 0; i < n; i++) path[i] = folder[i];
    do path[n++] = (u8)*name; while (*name++);
    return api.CreateFileW(path, access, share, 0, how, 0x80, 0);
}

/* Loads the index: every whole record whose bytes are inside the data file. */
static int load(void) {
    u64 header = MAGIC, size, at;
    i64 index_size = 0, data_size = 0;
    Entry *block;
    if (!api.GetFileSizeEx(index_file, &index_size) || !api.GetFileSizeEx(data, &data_size)) return 0;
    index_end = sizeof header;
    if (index_size < (i64)sizeof header) return write_at(index_file, &header, sizeof header, 0);
    if (!read_at(index_file, &header, sizeof header, 0) || header != MAGIC) return 0;
    if (!(block = api.VirtualAlloc(0, 1000 * sizeof *block, 0x3000, 4))) return 0;
    for (at = sizeof header; entries < SLOTS / 4 * 3 && (size = ((u64)index_size - at) / sizeof *block); ) {
        u32 n = size < 1000 ? (u32)size : 1000, i;
        if (!read_at(index_file, block, n * sizeof *block, at)) break;
        for (i = 0; i < n; i++) {
            Entry *e = &block[i], *s;
            if (e->check != check_of(e) || e->len < MIN_READ || e->len > MAX_READ || e->at > (u64)data_size
                || e->at + e->len > (u64)data_size) continue;
            s = slot(e->id, e->offset, e->len);
            if (!s->len) entries++;
            *s = *e;
            if (e->at + e->len > data_end) data_end = e->at + e->len;
        }
        at += n * sizeof *block;
    }
    index_end = at;                              /* a torn last record is overwritten */
    api.VirtualFree(block, 0, 0x8000);
    return 1;
}

/* Called from DllMain. `ini` is <game folder>\optisix.ini. Returns the counters, or null if it stayed off. */
__attribute__((section(".text.start"))) Stats *start(const u16 *ini, u32 cache_mb, u32 preload_mb) {
    u8 *kernel = module("kernel32.dll"), *nt = module("ntdll.dll");
    void **import = import_slot();
    u32 n, old, i;
    H folder, thread;
    if (!import || !cache_mb || !kernel || !nt) return 0;
#define GET(from, field, name) if (!(*(void **)&api.field = export(from, name))) return 0
    GET(nt, Lock, "RtlAcquireSRWLockExclusive");
    GET(nt, Unlock, "RtlReleaseSRWLockExclusive");
    GET(nt, Format, "_snprintf");
    GET(kernel, CreateFileW, "CreateFileW");
    GET(kernel, WriteFile, "WriteFile");
    GET(kernel, GetFileInformationByHandle, "GetFileInformationByHandle");
    GET(kernel, GetFileSizeEx, "GetFileSizeEx");
    GET(kernel, GetFinalPathNameByHandleW, "GetFinalPathNameByHandleW");
    GET(kernel, VirtualAlloc, "VirtualAlloc");
    GET(kernel, VirtualFree, "VirtualFree");
    GET(kernel, VirtualProtect, "VirtualProtect");
    GET(kernel, CreateThread, "CreateThread");
    GET(kernel, SetThreadPriority, "SetThreadPriority");
    GET(kernel, CloseHandle, "CloseHandle");
    GET(kernel, Sleep, "Sleep");
    GET(kernel, GlobalMemoryStatusEx, "GlobalMemoryStatusEx");
    GET(kernel, QueryPerformanceCounter, "QueryPerformanceCounter");
    GET(kernel, QueryPerformanceFrequency, "QueryPerformanceFrequency");
    api.read = (NtRead)*import;
    budget = (u64)cache_mb << 20;
    preload_limit = (u64)preload_mb << 20;

    for (n = 0; ini[n]; n++) {}
    while (n && ini[n - 1] != '\\') n--;
    if (!n || n > 1000) return 0;
    for (i = 0; i < n; i++) text_path[i] = game[i] = ini[i];
    for (i = 0; i < sizeof "optisix_disk.txt"; i++) text_path[n + i] = (u8)"optisix_disk.txt"[i];
    folder = api.CreateFileW(game, 0, 7, 0, 3, 0x02000000, 0);
    if (folder == INVALID) return 0;
    game_length = api.GetFinalPathNameByHandleW(folder, game, 1100, 0);
    api.CloseHandle(folder);
    if (!game_length || game_length >= 1100) return 0;
    if (game[game_length - 1] == '\\') game_length--;

    /* Others may only read them: a second copy of the game runs without the cache. */
    data = open(ini, n, "optisix_cache.bin", 0xC0000000, 1, 4);
    if (data == INVALID) return 0;
    index_file = open(ini, n, "optisix_cache.idx", 0xC0000000, 1, 4);
    ahead = open(ini, n, "optisix_cache.bin", 0x80000000, 3, 3);
    table = api.VirtualAlloc(0, (u64)SLOTS * sizeof *table, 0x3000, 4);
    if (index_file == INVALID || ahead == INVALID || !table || !load()) goto off;
    if (!api.VirtualProtect(import, 8, 4, &old)) goto off;
    *import = (void *)hooked;
    api.VirtualProtect(import, 8, old, &old);
    thread = api.CreateThread(0, 0, (void *)background, 0, 0, 0);
    if (thread) { api.SetThreadPriority(thread, -1); api.CloseHandle(thread); }
    return &stats;
off:
    api.CloseHandle(data);
    if (index_file != INVALID) api.CloseHandle(index_file);
    if (ahead != INVALID) api.CloseHandle(ahead);
    if (table) api.VirtualFree(table, 0, 0x8000);
    return 0;
}
