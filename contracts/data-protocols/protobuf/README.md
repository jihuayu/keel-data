# Protobuf interop

`interop.proto` is the frozen schema for three wire-compatibility families:

- `Presence` pins proto3 implicit presence against `optional` explicit presence.
  An absent `optional` scalar is `null`; a present scalar with its default value
  is not `null`.
- `EvolutionV1` and `EvolutionV2` pin field-number, wire-type, and unknown-field
  evolution. Fields 3, 4, and 1000 are unknown to `EvolutionV1` and MUST survive
  an unmarshal/marshal cycle byte-for-byte.
- `UnknownEnvelope` exercises every protobuf wire type, including a deprecated
  group. Unknown groups are retained with their complete start and end tags.

Every `wire_hex` and `*_hex` value is the exact concatenation of encoded bytes,
not a protobuf text-format approximation. No whitespace or uppercase hex is
permitted.

Run all checks with `python3 ../verify.py`. The verifier parses the wire, checks
presence and decoded values, reconstructs the message from the reader's known
fields plus the retained unknown slices, and requires an exact byte match.
