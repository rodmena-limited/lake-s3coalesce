# Lake Kernel v1.0: project description

The lake kernel lets a Python program use a bucket of files in S3 as a set of database tables. Rows can be appended, changed and deleted, and a query downloads only the data it needs.

## What it is, in plain terms

A data lake keeps tables as ordinary files in object storage instead of inside a database server. That is cheap and grows without limit, but a naive reader must download whole files to find a few rows.

The kernel is the logic that avoids this. It packs rows into compact, checksummed files, records a small summary of each file, and uses those summaries to open only the files and columns a question needs. It plays the part a columnar file format such as Parquet plays in other stacks, together with the skipping, delete and clean-up logic around it.

The 13 modules are building blocks. What people actually use is the table layer assembled from them: `datashard` on top, the kernel underneath, and an S3 client and a catalog at the edges.

## What people can use it for

| Use | Example | Kernel pieces behind it |
| --- | --- | --- |
| Keep huge, growing datasets and still search them | Event logs, audit trails, transactions or sensor readings kept for years. Finding one customer's records for one week opens only the files that can contain them. | `datashard`, Bloom filter, MOD-02 |
| Run reports straight from storage | A dashboard that needs three columns for one month downloads those columns for that month, not the whole table. | MOD-01, MOD-04, MOD-10, MOD-11 |
| Keep a current copy of data that changes | Changes from an operational database are appended as they happen. Readers see the latest version of each record. | MOD-07 |
| Delete or correct single records | An erasure request hides the row from every query as soon as it is committed. Its bytes go when that file is next rewritten. | MOD-03, MOD-07, MOD-09 |
| Change a table's columns over the years | Add, rename, widen or drop a column without rewriting old files. | MOD-08 |
| Get quick estimates without reading the data | "How many distinct users?" or "what is the 95th percentile?" is estimated from summaries stored beside the data. | MOD-05 |
| Trust what comes back | Every block is checksummed. A damaged file or a cut-off download is refused rather than returned as a wrong answer. | MOD-01, MOD-10, MOD-11 |
| Keep storage and request costs down | Integer, timestamp and dictionary columns are compressed, reads are batched into few requests, and small files are merged in the background. | MOD-04, MOD-06, MOD-09, MOD-10 |

The people who benefit are developers and data engineers who need very large tables without running a database cluster, and anyone who reads reports built on that data.

## One question, end to end

A table holds three years of payment events, one partition per day. Someone asks for one merchant's payments last week.

1. `datashard` keeps only last week's partitions.
2. Zone maps and Bloom filters rule out every file that cannot contain that merchant.
3. For each file left, one small read of its footer shows where each column sits.
4. A few range requests fetch only the columns the question names.
5. Each block is checksummed, decompressed and handed to the caller.

Most of the table is never downloaded.

## Why we are building it

Object storage is cheap and durable, but every request is slow and nothing can be appended or edited in place. A table on S3 is fast only when the reader skips most objects and most bytes inside the objects it opens. It is correct only when every byte that comes back is verified.

Those decisions are pure computation over small pieces of metadata. The kernel is that computation, isolated from networking, so each piece can be specified as a byte layout, tested against fixed vectors, fuzzed, and built by a separate team.

Three design choices follow from that:

- **Python orchestrates, C computes.** `datashard`, our Iceberg implementation, is Python. The hot loops live in C11 behind the buffer protocol, run without holding the interpreter lock, and never copy the caller's data.
- **Zero I/O.** No module opens a file, socket or HTTP connection. The same code runs in an ingest worker, a query worker, a compaction job or a test, with identical results.
- **Independent modules.** Modules never link to each other. They meet only at documented byte layouts, so teams work in parallel and any module can be replaced.

## What it is not

The kernel does not run SQL, hold the catalog or talk to S3. A query engine or application code sits above it and asks for rows. Two thin pieces sit beside it: a Python HTTP wrapper for S3, and an atomic catalog such as PostgreSQL that swaps manifest pointers on commit.

It is also not an operational database. It suits large tables that are mostly appended and read in bulk. An application that reads and writes single rows many times a second still needs a database.

## How the modules fit

Each path through the lake is four steps of pure computation. S3 and the catalog sit only at the ends: the HTTP client uploads the emitted parts and fetches the planned ranges, and the catalog commits the result.

| Path | Step 1 | Step 2 | Step 3 | Step 4 |
| --- | --- | --- | --- | --- |
| **Write:** rows become one verified object | Encode: `lake-codec`, `lake-fst` compress columns | Frame: `lake-frame` checksums payloads | Emit: `lake-s3writer` produces parts plus a footer | Summarise: `lake-zonemap`, Bloom filter, `lake-sketch` produce manifest statistics |
| **Read:** fetch only the bytes a query needs | Prune: `datashard`, Bloom filter, `lake-zonemap` skip unneeded objects | Locate: `lake-s3writer`, `lake-s3coalesce` plan a few range requests | Decode: `lake-frame`, `lake-codec` verify and decompress | Project: `lake-schema` reads old files under the new schema |
| **Maintain:** deletes and small files are merged away | Delete: `lake-roaring` marks rows in bitmaps | Plan: `lake-compact` picks what to rewrite | Merge: `lake-kmerge` drops stale rows | Rewrite: the write path produces new compact objects |

## Module map

Thirteen modules make up the kernel: two exist and eleven are specified. Every team also builds to the Common contract (`COMMON-CONTRACT.md`, beside this file).

| Module | Repository | Tier | Role | Shared contract it must match |
| --- | --- | --- | --- | --- |
| `datashard` (built) | [DataShard](https://github.com/rodmena-limited/DataShard) | 1 | Iceberg table metadata and partition routing | Field IDs for MOD-08; one MOD-09 call per partition |
| Bloom filter (nearly built) | existing module | 1 | Point-lookup pruning | Canonical hash bytes; payload type `0x09` |
| MOD-01 `lake-frame` | [lake-frame](https://github.com/rodmena-limited/lake-frame) | 1 | Frame header, CRC-32C, XXH3 | Payload-type registry |
| MOD-02 `lake-zonemap` | [lake-zonemap](https://github.com/rodmena-limited/lake-zonemap) | 1 | Min, max and null pruning | Logical-type mapping; predicate semantics |
| MOD-11 `lake-s3writer` | [lake-s3writer](https://github.com/rodmena-limited/lake-s3writer) | 1 | Multipart parts, footer writer and parser | MOD-01 header layout; stream kinds |
| MOD-03 `lake-roaring` | [lake-roaring](https://github.com/rodmena-limited/lake-roaring) | 2 | Delete bitmaps | Portable Roaring format, read by MOD-07 |
| MOD-04 `lake-codec` | [lake-codec](https://github.com/rodmena-limited/lake-codec) | 2 | Integer and boolean compression | Varint and bit-order definitions |
| MOD-08 `lake-schema` | [lake-schema](https://github.com/rodmena-limited/lake-schema) | 2 | Schema evolution and read projection | Logical-type codes |
| MOD-10 `lake-s3coalesce` | [lake-s3coalesce](https://github.com/rodmena-limited/lake-s3coalesce) | 2 | Range coalescing and response slicing | None |
| MOD-05 `lake-sketch` | [lake-sketch](https://github.com/rodmena-limited/lake-sketch) | 3 | HyperLogLog and KLL sketches | Canonical hash bytes |
| MOD-06 `lake-fst` | [lake-fst](https://github.com/rodmena-limited/lake-fst) | 3 | String dictionary | None |
| MOD-07 `lake-kmerge` | [lake-kmerge](https://github.com/rodmena-limited/lake-kmerge) | 3 | K-way merge with deletes and deduplication | MOD-03 64-bit layout |
| MOD-09 `lake-compact` | [lake-compact](https://github.com/rodmena-limited/lake-compact) | 3 | Compaction planner | None |

Tier 1 is the minimum write and read path. Tier 2 adds compression, deletes, schema change and batched reads. Tier 3 adds compaction and planner statistics.

## What done looks like

Every module passes the five CI gates in the Common contract on x86_64 and aarch64. The six cross-module scenarios there then pass end to end: write, read, prune, delete, evolve, compact.

## How to use the specifications

Each repository carries the Common contract and its own module specification. Together they are the complete specification for that module.

- **What is binding.** Wire layouts, requirement text, status names and golden vectors are normative. Sections titled Notes or Guidance are advice.
- **Shared definitions change in one place.** Payload types, stream kinds, logical types, hash bytes and predicate semantics live only in the Common contract. A change there is announced to every team before any module adopts it.
- **Requirement IDs are stable.** Tests and reviews cite them, for example REQ-FRM-005.
- **Open decisions.** Each repository's README lists the design choices that still await the owner's confirmation and affect that module. Do not freeze fixtures that depend on an open decision until it is closed.
- **Reference models.** CI gate 2 needs a pure-Python model per module. Where one exists it sits beside the specification as a starting point.
