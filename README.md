# lake-s3coalesce

**Lake Kernel MOD-10: byte-range coalescer and slice splitter.** `lake-s3coalesce` merges nearby byte spans of one object into a few HTTP range requests, then slices each response back into the original spans without copying.

Status: specification version 1.0 (5 December 2026). Nothing is implemented yet; this repository is where the module gets built.

## Start here

Read these in order. Together they are everything needed to build this module without the other teams.

| Step | Document | What it gives you |
| --- | --- | --- |
| 1 | [spec/PROJECT.md](spec/PROJECT.md) | What the lake kernel is for and how the 13 modules fit together |
| 2 | [spec/COMMON-CONTRACT.md](spec/COMMON-CONTRACT.md) | Rules every module obeys: system requirements, shared definitions, registries, CI gates. Binding |
| 3 | [spec/MODULE-SPEC.md](spec/MODULE-SPEC.md) | This module's wire layout, Python API, requirements and golden vectors. Binding |
| 4 | Reference model (below) | Executable Python version of the rules, to seed your tests |

## What to build

- One C11 library exposed to CPython 3.13 or later as one extension module. Suggested names: distribution `lake-s3coalesce`, import package `lake_s3coalesce`.
- The public API exactly as listed under "Python API" in the module specification.
- No file, socket or HTTP access, no threads, and no import or link of any other `lake-*` module (REQ-SYS-001, REQ-SYS-012). Shared algorithms are vendored and pinned by the vectors in the Common contract, section 3.
- Identical bytes on x86_64 and aarch64, and identical behaviour on default and free-threaded CPython builds (REQ-SYS-009, REQ-SYS-010).

## Where it fits

Tier 2: compression, deletes, schema change and batched reads. Read path, step 2 (Locate).

- Spans usually come from the `lake-s3writer` directory: one span per frame the query needs.

## Definition of done

The module is done when it passes the five CI gates in the Common contract, section 6:

1. **Golden vectors:** output matches the frozen hex fixtures byte for byte on x86_64 and aarch64.
2. **Differential property tests:** at least 10,000 randomised inputs agree with a pure-Python reference model.
3. **Fuzzing under sanitisers:** every decode or deserialise entry point, under ASAN and UBSAN, with no leak, out-of-bounds access or undefined behaviour.
4. **Concurrency stress:** sixteen threads for 10 seconds, on the default and the free-threaded build.
5. **Integration scenarios:** every cross-module scenario that names this module.

Scenarios that name this module (Common contract, section 7):

- **I-2** Read: tail bytes, trailer, directory, coalesced ranges, slices, frames, values.

## Open decisions

None of the open design decisions affects this module.

## Reference model

A pure-Python model of this module's rules is included. It is a starting point for the gate 2 reference model, not a finished one: it favours clarity over speed and does not cover every API. Where the model and the specification disagree, the specification wins; report the difference.

| File | What it does |
| --- | --- |
| [spec/s3_ref.py](spec/s3_ref.py) | `coalesce()` and `split()` model the procedure and `sim_coalesce()` checks 20,000 random plans. The file also models the writer and the planner, which this module does not need. |
| [spec/codec_ref.py](spec/codec_ref.py) | Imported by `s3_ref.py`. |

```sh
pip install crc32c xxhash
python3 spec/s3_ref.py
```

## Working rules

- **What is binding.** Wire layouts, requirement text, status names and golden vectors are normative. Sections titled Notes or Guidance are advice.
- **Cite requirement IDs.** Tests, commits and reviews refer to them, for example `REQ-S3C-001`.
- **Gaps and contradictions.** Open an issue in this repository with the requirement ID in the title. Do not patch the documents under `spec` locally; they are replaced as a whole when a new version is issued.
- **Shared definitions.** Payload types, stream kinds, logical types, hash bytes and predicate semantics change only in the Common contract, for every team at once.

## Suggested layout

This layout is a suggestion, not a requirement.

```
src/             C11 sources and headers
lake_s3coalesce/ CPython extension glue and the importable package
tests/golden/    frozen hex fixtures from the specification
tests/property/  differential tests against the reference model
fuzz/            one harness per decode or deserialise entry point
spec/            the hand-over documents and reference model
```

## Sibling repositories

| Module | Repository |
| --- | --- |
| MOD-01 | [lake-frame](https://github.com/rodmena-limited/lake-frame) |
| MOD-02 | [lake-zonemap](https://github.com/rodmena-limited/lake-zonemap) |
| MOD-03 | [lake-roaring](https://github.com/rodmena-limited/lake-roaring) |
| MOD-04 | [lake-codec](https://github.com/rodmena-limited/lake-codec) |
| MOD-05 | [lake-sketch](https://github.com/rodmena-limited/lake-sketch) |
| MOD-06 | [lake-fst](https://github.com/rodmena-limited/lake-fst) |
| MOD-07 | [lake-kmerge](https://github.com/rodmena-limited/lake-kmerge) |
| MOD-08 | [lake-schema](https://github.com/rodmena-limited/lake-schema) |
| MOD-09 | [lake-compact](https://github.com/rodmena-limited/lake-compact) |
| MOD-10 | [lake-s3coalesce](https://github.com/rodmena-limited/lake-s3coalesce) (this repository) |
| MOD-11 | [lake-s3writer](https://github.com/rodmena-limited/lake-s3writer) |
| `datashard` | [DataShard](https://github.com/rodmena-limited/DataShard) |
