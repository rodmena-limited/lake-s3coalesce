# Lake Kernel v1.0: Common contract (SYS)

Every module implements the twelve system requirements and the shared definitions in this document. A module specification adds to them and never overrides them.

This is version 1.0 of the contract, dated 5 December 2026. Every `lake-*` repository carries the same copy. Do not change it locally: raise an issue, and the kernel owner will issue a new version to every team.

## 1. Conventions

- "Shall" marks a requirement. Requirements use EARS forms: WHEN, WHILE, WHERE, IF/THEN.
- All multi-byte integers and floats on the wire are little-endian unless a field says otherwise.
- A "buffer" is any Python object that exports C-contiguous bytes through the buffer protocol.
- Sizes: 1 MiB = 2^20 bytes, 1 GiB = 2^30 bytes.
- Ranges written `[a, b)` include `a` and exclude `b`.

## 2. System requirements

- **REQ-SYS-001 (Zero-I/O purity):** Every module shall operate only on caller-supplied buffers, scalars and in-memory iterators, and shall make no filesystem, socket or HTTP system call. Modules shall start no threads and keep no mutable global state.
- **REQ-SYS-002 (Buffer protocol):** WHEN a caller passes input data, the module shall accept any object exporting a C-contiguous buffer and shall not copy it. IF a buffer is not C-contiguous, or an output buffer is not writable, THEN the module shall raise `BufferError`. Typed buffers are read as raw bytes; a length that is not a multiple of the element width raises `ValueError`.
- **REQ-SYS-003 (Pinning and thread-state release):** WHILE a C computation runs over more than 4096 input bytes, the module shall hold a `Py_buffer` on every input and output view, release the thread state with `Py_BEGIN_ALLOW_THREADS`, and re-attach before releasing any `Py_buffer` or touching any Python object.
- **REQ-SYS-004 (Wire encoding):** Serialised integers and IEEE-754 values shall be little-endian, and C code shall load them with `memcpy`, never through pointer casts. Supported hosts are little-endian x86_64 and aarch64; the build shall fail on a big-endian host. One exception: a 16-byte XXH3-128 digest is stored in the xxHash canonical order (big-endian).
- **REQ-SYS-005 (Checked arithmetic and caps):** IF a length calculation, offset addition or allocation size overflows `size_t` or exceeds a caller-supplied ceiling, THEN the module shall stop before allocating and raise `OverflowError` or `ValueError`. A failed allocation raises `MemoryError`.
- **REQ-SYS-006 (Error mapping):** Each module shall define a C status enum (`0 = OK`) and map every non-zero status to one Python exception: `ValueError` for corrupt or invalid data and argument values, `OverflowError` for limits, `TypeError` for wrong types, `BufferError` for buffer-contract violations, `RuntimeError` for invalid object state, `MemoryError` for allocation failure. The message shall start with the status name and the exception shall carry it as `.status`. No input shall terminate the process.
- **REQ-SYS-007 (Single-fetch decoding):** Every decoder shall read each length, count, offset and flag from its input exactly once into a local variable, validate the local, and use only the local afterwards. Another thread writing to a pinned `bytearray` may then cause a wrong result or a `ValueError`, never an out-of-bounds access.
- **REQ-SYS-008 (No over-read):** No module shall read a byte outside `[0, len(buf))`, including in SIMD and word-at-a-time fast paths.
- **REQ-SYS-009 (Object thread safety):** Stateless functions shall be re-entrant. Every stateful object shall guard its state with a per-object `PyMutex` held for the whole of each method, including while the thread state is released. Methods that take two objects shall lock both in ascending address order. Modules shall declare `Py_MOD_GIL_NOT_USED` and behave identically on default and free-threaded CPython builds.
- **REQ-SYS-010 (Determinism):** Identical inputs shall produce byte-identical outputs on every supported platform, compiler and thread count. Floating-point code shall be compiled with contraction disabled (`-ffp-contract=off`, no `-ffast-math`).
- **REQ-SYS-011 (Versioning):** Every wire layout carries a version. Decoders shall reject unknown versions with `ValueError`. Reserved bits and bytes shall be written as zero and rejected when non-zero. Each module exposes `__version__` and `WIRE_VERSION`.
- **REQ-SYS-012 (Independence):** Each module is one C11 library exposed to CPython 3.13 or later as one extension module. No module shall import or link another kernel module. Shared algorithms are vendored per module and pinned by the vectors in section 3.

## 3. Shared definitions

### CRC-32C

Castagnoli polynomial `0x1EDC6F41` (reflected `0x82F63B78`), initial value `0xFFFFFFFF`, final XOR `0xFFFFFFFF`. Chaining holds: `crc32c(b, crc32c(a)) == crc32c(a + b)`.

### XXH3

`XXH3_64bits_withSeed` and `XXH3_128bits_withSeed` as implemented by xxHash 0.8.0 or later. A 128-bit digest is 16 bytes: high 64 bits first, each half big-endian.

| Function | Input | Seed | Result |
| --- | --- | --- | --- |
| CRC-32C | `"123456789"` | n/a | `0xE3069283` |
| XXH3-64 | empty | 0 | `0x2D06800538D394C2` |
| XXH3-64 | `"abc"` | 0 | `0x78AF5F94892F3950` |
| XXH3-128 | empty | 0 | `99aa06d3014798d86001c324468d497f` |
| XXH3-128 | `"abc"` | 0 | `06b05ab6733a618578af5f94892f3950` |

### Varints and ZigZag

- **Varint:** unsigned LEB128, at most 10 bytes. The tenth byte shall be `0x00` or `0x01`. A multi-byte varint ending in `0x00` is overlong and invalid. Example: 300 is `ac 02`.
- **ZigZag** of a signed W-bit value `s`: `(s << 1) XOR (s >> (W - 1))` with an arithmetic right shift, taken as unsigned W-bit. So 0, -1, 1, -2 map to 0, 1, 2, 3.

### Bit order

Bit streams are LSB-first: stream bit `j` is bit `j mod 8` of byte `j div 8`. Value `i` of width `b` occupies stream bits `[i*b, (i+1)*b)`. Validity bitmaps use the same order: bit `i` is row `i`, and 1 means the row is not null.

### Orderings

- **Bytes:** unsigned byte-wise lexicographic order. A proper prefix sorts before its extensions.
- **FLOAT64 totalOrder:** take the 64 raw bits `u`. The sort key is `NOT u` when the sign bit is set, otherwise `u OR 2^63`; compare keys as unsigned integers. The resulting order is: negative NaN, negative infinity, negative finite, -0.0, +0.0, positive finite, positive infinity, positive NaN.

## 4. Registries

### Frame payload types (MOD-01 `payload_type`)

| Code | Name | Payload | COMPRESSED flag |
| --- | --- | --- | --- |
| `0x01` | RAW | Opaque bytes or fixed-width little-endian values (float columns, string heaps) | 0 |
| `0x02` | CODEC | One or more concatenated MOD-04 blocks | 1 |
| `0x03` | ZONEMAP | Array of 48-byte MOD-02 entries | 0 |
| `0x04` | ROARING32 | MOD-03 32-bit portable bitmap | 0 |
| `0x05` | ROARING64 | MOD-03 64-bit portable bitmap | 0 |
| `0x06` | HLL | MOD-05 HyperLogLog sketch | 0 |
| `0x07` | KLL | MOD-05 quantile sketch | 0 |
| `0x08` | FST | MOD-06 transducer | 0 |
| `0x09` | BLOOM | Existing Bloom filter module | 0 |
| `0x0A` to `0x7F` | reserved | Assigned only by amending this table | |
| `0x80` to `0xFF` | application | Free for callers | caller's choice |

### Directory stream kinds (MOD-11 `stream_kind`)

| Code | Name | Meaning |
| --- | --- | --- |
| 0 | VALUES | Column values |
| 1 | VALIDITY | Validity bitmap |
| 2 | OFFSETS | Offsets of a variable-length column |
| 3 | HEAP | Bytes of a variable-length column |
| 4 | DICTIONARY | Dictionary for a dictionary-encoded column |
| 5 | STATS | Zone-map entries |
| 6 | FILTER | Bloom filter |
| 7 | SKETCH | HLL or KLL sketch |
| 8 | DELETES | Delete bitmap |
| 9 to 127 | reserved | |
| 128 to 255 | application | |

### Logical types

This table binds MOD-08 logical types to stored widths, MOD-02 statistics and the bytes that Bloom filters and HLL sketches hash. Statistics and hashes use the widened form, so widening a column later leaves every old zone map, Bloom filter and sketch valid.

| Code | Logical type | Stored value | Zone-map type | Canonical hash bytes |
| --- | --- | --- | --- | --- |
| 1 | BOOL | 1 bit | BOOL | 1 byte, `00` or `01` |
| 2 | INT32 | 4 B signed | INT64, sign-extended | 8 B, sign-extended |
| 3 | INT64 | 8 B signed | INT64 | 8 B |
| 4 | UINT32 | 4 B unsigned | UINT64, zero-extended | 8 B, zero-extended |
| 5 | UINT64 | 8 B unsigned | UINT64 | 8 B |
| 6 | FLOAT32 | 4 B IEEE | FLOAT64, exact widening | 8 B of the float64 value, normalised |
| 7 | FLOAT64 | 8 B IEEE | FLOAT64 | 8 B, normalised |
| 8 | DECIMAL(p, s), p at most 18 | 8 B unscaled signed integer | INT64 | 8 B unscaled |
| 9 | DATE (days since 1970-01-01) | 4 B signed | INT64, sign-extended | 8 B, sign-extended |
| 10 | TIMESTAMP_MICROS (UTC) | 8 B signed | INT64 | 8 B |
| 11 | STRING (UTF-8) | variable | BYTES16 | the UTF-8 bytes |
| 12 | BINARY | variable | BYTES16 | the bytes |

Float normalisation for hashing: -0.0 becomes +0.0 and every NaN becomes `0x7FF8000000000000`. Version 1 supports flat schemas only; nested types are out of scope.

### Column chunk convention

A column chunk of N rows is a validity bitmap of N bits, omitted when no row is null, plus N values. Null slots hold zero for fixed-width types and an empty value for variable-length types. A variable-length column is an OFFSETS stream of N+1 integers plus a HEAP stream.

### Predicate semantics

Pruning follows SQL three-valued logic: a comparison with NULL is never true. Floats compare by IEEE-754 rules: NaN is unequal to everything, ordered comparisons with NaN are false, and -0.0 equals +0.0. An engine that orders NaN differently shall rewrite its predicates before calling MOD-02.

## 5. Obligations on the two existing modules

- **Bloom filter:** hash the canonical bytes from the logical-type table, store filters under payload type `0x09`, and meet REQ-SYS-001 to REQ-SYS-011 at its Python boundary.
- **datashard:** supply the `field_id` and `last_assigned_field_id` values MOD-08 consumes, and call MOD-09 once per table partition.

## 6. CI acceptance gates

Every module repository passes all five gates before integration.

1. **Golden vectors.** Wire output matches frozen hex fixtures byte for byte on x86_64 and aarch64, including the shared vectors in section 3 and the vectors in the module specification.
2. **Differential property tests.** At least 10,000 randomised inputs compare the C extension with a pure-Python reference model. Inputs include empty and 1-byte buffers, NaN, -0.0, infinities and `UINT64_MAX`.
3. **Fuzzing under sanitisers.** Each decode or deserialise entry point is fuzzed for 60 seconds per pull request and at least one hour nightly with a saved corpus, under ASAN and UBSAN. Every input ends in a return value or a mapped exception, with no leak, out-of-bounds access or undefined behaviour.
4. **Concurrency stress.** Sixteen threads run for 10 seconds over shared read-only buffers and over shared stateful objects, on the default build and the free-threaded build, the latter under TSAN. No race, deadlock or corrupted result.
5. **Integration scenarios.** The module passes every scenario in section 7 that names it.

## 7. Integration scenarios

The integrator owns these tests and the shared fixture repository. Each scenario is checked against a pure-Python model.

| ID | Scenario | Modules | Pass condition |
| --- | --- | --- | --- |
| I-1 | Write: encode column chunks, frame them, emit parts, join parts into an object | 04, 01, 11 | Object parses; every frame verifies; non-final parts are exactly `part_size` |
| I-2 | Read: tail bytes, trailer, directory, coalesced ranges, slices, frames, values | 11, 10, 01, 04 | Decoded values equal the input |
| I-3 | Prune: zone maps built from the same chunks, random predicates | 02 | No skipped unit holds a matching row; no all-match unit holds a non-matching row |
| I-4 | Delete: bitmap serialised, then merge with deletes | 03, 07 | Output equals the model; the same bitmap bytes load in CRoaring |
| I-5 | Evolve: widen INT32 to INT64 and add a column, then query old objects | 08, 02, 05, Bloom | Old zone maps, Bloom filters and sketches still answer correctly |
| I-6 | Compact: plan, merge the planned inputs, write the output object | 09, 07, 11 | Output rows equal the live rows of the inputs, in key order |
