# MOD-10 `lake-s3coalesce`: byte-range coalescer and slice splitter

`lake-s3coalesce` merges nearby byte spans of one object into a few HTTP range requests, then slices each response back into the original spans without copying.

Tier 2. It depends on no other module and performs no I/O: it produces range header strings and checks the bodies the caller's HTTP client returns. The [Common contract](COMMON-CONTRACT.md) applies in full.

## Descriptors

```python
Span             = (span_id: int, offset: int, length: int)
CoalescedRequest = (start: int, end_inclusive: int, http_range_header: str, expected_bytes: int,
                    slices: tuple[tuple[int, int, int], ...])     # (span_id, relative_offset, length)
CoalescePlan     = (requests: tuple[CoalescedRequest, ...], empty_span_ids: tuple[int, ...])
```

## Coalescing procedure

1. Zero-length spans go to `empty_span_ids` in ascending order and take no further part.
2. The remaining spans are sorted by `(offset, length, span_id)`.
3. Spans are taken in that order. With `span_end = offset + length`, a span joins the current group when both conditions hold; otherwise it starts a new group.
    - `offset <= group_end + hole_tolerance_bytes`
    - `span_end <= group_end`, or `span_end - group_start <= max_coalesced_bytes`
4. After a span joins, `group_end` becomes the larger of `group_end` and `span_end`.
5. Each group becomes one request covering `[group_start, group_end)`.

A span longer than `max_coalesced_bytes` is never split; it forms a request of its own. Spans already inside the current group always join it, because they add no bytes.

## Python API

```python
coalesce_ranges(spans, hole_tolerance_bytes: int = 65536, max_coalesced_bytes: int = 8388608,
                object_size: int | None = None) -> CoalescePlan
split_response(coalesced_req, response_buf, content_range: str | None = None) -> dict[int, memoryview]
```

## Requirements

- **REQ-S3C-001:** WHEN `coalesce_ranges` is called with spans of a single object, the module shall produce the plan defined by the coalescing procedure. Requests shall be in ascending `start` order.
- **REQ-S3C-002:** Each `CoalescedRequest` shall carry `http_range_header` formatted exactly as `bytes=<start>-<end_inclusive>` in decimal with no spaces, `expected_bytes = end_inclusive - start + 1`, and its slices in the sorted order of step 2 with `relative_offset = offset - start`.
- **REQ-S3C-003:** IF two spans share a `span_id`; a `span_id` is outside `[0, 2^64 - 1]`; an offset or length is negative; `hole_tolerance_bytes` is negative; `max_coalesced_bytes` is less than 1; or `object_size` is given and a span ends beyond it, THEN the module shall raise `ValueError`. IF `offset + length` exceeds 2^63 - 1 THEN it shall raise `OverflowError`.
- **REQ-S3C-004:** All comparisons in the procedure shall use checked addition on the larger side. The module shall never compute `next_offset - group_end` in unsigned arithmetic.
- **REQ-S3C-005:** WHEN `split_response(coalesced_req, response_buf)` is called and `len(response_buf) == expected_bytes`, the module shall return a dict mapping each `span_id` in the request to a read-only `memoryview` of its bytes inside `response_buf`, with no copying.
- **REQ-S3C-006:** IF `len(response_buf) != expected_bytes` THEN `split_response` shall raise `ValueError` (`ERR_TRUNCATED_RANGE_RESPONSE`) before creating any slice.
- **REQ-S3C-007:** WHERE `content_range` is supplied, the module shall parse it as `bytes <first>-<last>/<total>`, where `<total>` may be `*`. IF it does not parse, or `first != start`, or `last != end_inclusive`, THEN `split_response` shall raise `ValueError` (`ERR_S3C_CONTENT_RANGE`) before creating any slice.
- **REQ-S3C-008:** Returned views shall keep `response_buf` alive. The same inputs shall always give the same plan.

## Acceptance cases

Defaults apply unless stated.

| Spans `(id, offset, length)` | Plan |
| --- | --- |
| `(1, 0, 100)`, `(2, 150, 50)`, `(3, 70000, 10)`, `(4, 5, 0)` | `bytes=0-199` with 200 expected bytes and slices `(1, 0, 100)`, `(2, 150, 50)`; `bytes=70000-70009` with slice `(3, 0, 10)`; empty IDs `(4)` |
| `(1, 0, 10)`, `(2, 5, 10)` with tolerance 0 | `bytes=0-14` with slices `(1, 0, 10)`, `(2, 5, 10)` |
| `(1, 0, 100)`, `(2, 100, 100)` with `max_coalesced_bytes` 150 | `bytes=0-99` and `bytes=100-199` |
| `(1, 0, 500)`, `(2, 10, 20)` with `max_coalesced_bytes` 100 | `bytes=0-499` with both slices |

For the first request above, a 199-byte body shall raise `ERR_TRUNCATED_RANGE_RESPONSE`, and `content_range` `bytes 0-199/5000` shall pass while `bytes 0-4999/5000` shall raise `ERR_S3C_CONTENT_RANGE`.

## Guidance for the HTTP client

This part is outside the module and not normative.

- Accept only status 206 for range requests, and pass the `Content-Range` header to `split_response`. A server that ignores the range and replies 200 with the whole object is then caught even when the lengths happen to match.
- Send `If-Match` with the object's ETag from the manifest, so a replaced object fails the request instead of mixing versions.
- A range that runs past the end of the object returns fewer bytes than requested; REQ-S3C-006 turns that into an error.
